"""Browser-based 'crystal ring' visualizer: serves a small HTML/CSS/JS page (assistant/webui/)
that draws a ring of crystal shapes rippling like waves, and pushes live mic/speech levels to it
over Server-Sent Events. Opens in the user's default browser.

Replaces the earlier Tkinter attempt: a browser tab is something we can actually verify renders
(unlike a native window spawned from a background process, which turned out unreliable on macOS
and impossible to test from this environment). Every public method is wrapped so a failure here
(port in use, browser won't open, client disconnects) can never crash or block the voice loop.
"""
import ipaddress
import json
import logging
import queue
import secrets
import threading
import time
import webbrowser
from collections import defaultdict, deque
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Optional
from urllib.parse import parse_qs, urlsplit

from . import config

log = logging.getLogger("webserver")

WEBUI_DIR = Path(__file__).parent / "webui"

_CONTENT_TYPES = {
    ".html": "text/html; charset=utf-8",
    ".css": "text/css; charset=utf-8",
    ".js": "application/javascript; charset=utf-8",
}


def _is_private_address(ip: str) -> bool:
    """Phone access is meant for 'same Wi-Fi as this Mac' only. True for RFC1918/loopback/link-local
    addresses, False for anything that looks like it arrived from the public internet (e.g. the server
    got port-forwarded by mistake)."""
    try:
        addr = ipaddress.ip_address(ip)
    except ValueError:
        return False
    return addr.is_private or addr.is_loopback or addr.is_link_local


class _Handler(BaseHTTPRequestHandler):
    server: "VisualizerHTTPServer"
    REPLY_TIMEOUT = 90   # seconds to wait for the assistant's reply before giving the phone a 504

    def log_message(self, fmt, *args):
        log.debug("%s - %s", self.address_string(), fmt % args)

    def _serve_file(self, name: str):
        path = WEBUI_DIR / name
        try:
            data = path.read_bytes()
        except OSError:
            self.send_error(404)
            return
        self.send_response(200)
        self.send_header("Content-Type", _CONTENT_TYPES.get(path.suffix, "application/octet-stream"))
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _client_ip(self) -> str:
        return self.client_address[0]

    def _query_token(self) -> str:
        return (parse_qs(urlsplit(self.path).query).get("token") or [""])[0]

    def _authorized(self) -> bool:
        """No token configured (the visualizer-only, non-remote case) means auth is a no-op.
        Once remote access is on, main.py always sets a token, so this is the real gate."""
        token = self.server.token
        if not token:
            return True
        return self.headers.get("X-Jarvis-Token", "") == token or self._query_token() == token

    def _check_remote_request(self) -> Optional[dict]:
        """Shared guard for every endpoint a phone can reach: origin, auth, then rate limit, in that
        order so a request from off-network never even gets to try a token. Returns an error payload
        (status, body) to send back, or None if the request may proceed."""
        ip = self._client_ip()
        if not _is_private_address(ip):
            log.warning("remote request refused: %s is not on a private network", ip)
            return (403, {"error": "Only reachable from your own network."})
        if not self._authorized():
            log.warning("remote request refused: bad or missing token from %s", ip)
            return (401, {"error": "Missing or wrong token. Open the link Jarvis printed on your Mac."})
        if not self.server.allow_request(ip):
            log.warning("remote request refused: %s is sending too fast", ip)
            return (429, {"error": "Too many requests - slow down a little."})
        return None

    def _route(self) -> str:
        """The request path without its ?query. The links Jarvis prints carry ?token=..., so every
        route has to be matched on the bare path, or /chat?token=... would 404."""
        return urlsplit(self.path).path

    def do_GET(self):
        path = self._route()
        if path == "/":
            self._serve_file("index.html")
        elif path in ("/style.css", "/app.js", "/chat.html", "/chat.css", "/chat.js"):
            self._serve_file(path.lstrip("/"))
        elif path == "/chat":
            self._serve_file("chat.html")
        elif path == "/events":
            if self.server.request_queue is not None:   # SSE carries live conversation text - gate it like the API
                err = self._check_remote_request()
                if err:
                    self._json(*err)
                    return
            self._handle_sse()
        else:
            self.send_error(404)

    def do_POST(self):
        path = self._route()
        if path == "/api/approval":
            self._handle_approval()
            return
        if path != "/api/message":
            self.send_error(404)
            return
        if self.server.request_queue is None:
            self._json(503, {"error": "Remote chat isn't wired up on this run."})
            return
        err = self._check_remote_request()
        if err:
            self._json(*err)
            return
        log.info("phone request from %s", self._client_ip())
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            text = str(body.get("text", "")).strip()
        except (ValueError, json.JSONDecodeError):
            self._json(400, {"error": "Bad request."})
            return
        if not text:
            self._json(400, {"error": "Empty message."})
            return
        exchange = PhoneExchange(self.server)
        self.server.request_queue.put((text, 1.0, exchange))
        self._send_next(exchange)

    def _send_next(self, exchange: "PhoneExchange"):
        """Answer the phone with whatever the assistant produces next: the final reply, or a
        yes/no question it needs answered first (the phone then answers via /api/approval)."""
        try:
            item = exchange.next_item(timeout=self.REPLY_TIMEOUT)
        except queue.Empty:
            self._json(504, {"error": "Jarvis took too long to reply."})
            return
        self._json(200, item)

    def _handle_approval(self):
        """The phone's answer to a yes/no question that a request it sent is waiting on. Only the
        request that asked can be answered this way (its id is random and short-lived); background
        task approvals stay voice/Mac-only."""
        if self.server.request_queue is None:
            self._json(503, {"error": "Remote chat isn't wired up on this run."})
            return
        err = self._check_remote_request()
        if err:
            self._json(*err)
            return
        try:
            length = int(self.headers.get("Content-Length", 0))
            body = json.loads(self.rfile.read(length) or b"{}")
            approval_id = str(body.get("id", ""))
            approve = body.get("approve") is True     # anything but a real true is a no
        except (ValueError, json.JSONDecodeError, AttributeError):
            self._json(400, {"error": "Bad request."})
            return
        exchange = self.server.pop_phone_approval(approval_id)
        if exchange is None:
            self._json(404, {"error": "That question has expired. Send your request again."})
            return
        log.info("phone answered approval %s: %s", approval_id, "approve" if approve else "deny")
        exchange.answer(approve)
        self._send_next(exchange)

    def _json(self, status: int, payload: dict):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _handle_sse(self):
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        q = self.server.register_client()
        try:
            while True:
                msg = q.get()
                if msg is None:   # server shutting down
                    return
                self.wfile.write(f"data: {msg}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            self.server.unregister_client(q)


class PhoneExchange:
    """One phone request in flight. main.py calls it like the old respond() function to send the
    final reply, and calls ask() when a risky action needs a yes/no: the question goes to the phone
    (as the answer to its pending HTTP call) and ask() waits for the phone's /api/approval answer.
    No answer in time, or anything but an explicit approve, is a no."""

    APPROVAL_TIMEOUT = 120   # seconds the phone has to answer a yes/no question

    def __init__(self, server: "VisualizerHTTPServer"):
        self._server = server
        self._out: "queue.Queue" = queue.Queue()
        self._answers: "queue.Queue" = queue.Queue()

    def __call__(self, reply: str):
        self._out.put({"reply": reply})

    def ask(self, description: str) -> bool:
        approval_id = self._server.register_phone_approval(self)
        self._out.put({"approval": {"id": approval_id, "description": description}})
        try:
            approved = self._answers.get(timeout=self.APPROVAL_TIMEOUT)
        except queue.Empty:
            approved = False
        finally:
            self._server.pop_phone_approval(approval_id)
        return approved is True

    def answer(self, approve: bool):
        self._answers.put(approve is True)

    def next_item(self, timeout: float) -> dict:
        return self._out.get(timeout=timeout)


class VisualizerHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, *a, request_queue=None, token: str = "", rate_limit: int = 30, **kw):
        super().__init__(*a, **kw)
        self._clients: list = []
        self._lock = threading.Lock()
        self.request_queue = request_queue   # set when remote chat (phone access) is wired up; None otherwise
        self.token = token                   # required on every phone request once request_queue is set
        self.rate_limit = rate_limit         # max requests per IP per 60s
        self._requests_by_ip: dict = defaultdict(deque)
        self._rate_lock = threading.Lock()
        self._phone_approvals: dict = {}     # approval id -> PhoneExchange waiting on the phone's yes/no

    def register_phone_approval(self, exchange: "PhoneExchange") -> str:
        approval_id = secrets.token_urlsafe(9)
        with self._lock:
            self._phone_approvals[approval_id] = exchange
        return approval_id

    def pop_phone_approval(self, approval_id: str) -> Optional["PhoneExchange"]:
        with self._lock:
            return self._phone_approvals.pop(approval_id, None)

    def allow_request(self, ip: str) -> bool:
        """Fixed 60s window per IP: drop timestamps older than a minute, then check the count."""
        now = time.time()
        with self._rate_lock:
            q = self._requests_by_ip[ip]
            while q and now - q[0] > 60:
                q.popleft()
            if len(q) >= self.rate_limit:
                return False
            q.append(now)
            return True

    def register_client(self) -> "queue.Queue":
        q = queue.Queue()
        with self._lock:
            self._clients.append(q)
        return q

    def unregister_client(self, q: "queue.Queue"):
        with self._lock:
            if q in self._clients:
                self._clients.remove(q)

    def broadcast(self, payload: dict):
        msg = json.dumps(payload)
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            q.put_nowait(msg)

    def close_all_clients(self):
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            q.put_nowait(None)


def _lan_ip() -> str:
    """Best-effort LAN IP to show the user (e.g. 'open this on your phone'). Doesn't actually send
    anything - connecting a UDP socket just makes the OS pick the right local interface for us."""
    import socket
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


class WebVisualizer:
    """Non-blocking handle, same interface as the old Tkinter Visualizer: start()/set_mode()/
    set_level()/stop(). Every method swallows its own errors so the voice loop never breaks.

    Pass request_queue to also serve /chat (a mobile-friendly page) and /api/message - this is how a
    phone on the same Wi-Fi talks to the SAME assistant conversation. Only reachable from another
    device when config.REMOTE_ACCESS is on, which binds the server to every interface instead of just
    this machine; off (the default), everything here behaves exactly as before."""

    def __init__(self, port: int = None, open_browser: bool = True, request_queue=None, token: str = ""):
        self.port = port if port is not None else config.VISUALIZER_PORT
        self._open_browser = open_browser
        self._request_queue = request_queue
        self._token = token
        self._server = None
        self._thread = None
        self._ok = False

    def start(self):
        try:
            host = "0.0.0.0" if config.REMOTE_ACCESS else "127.0.0.1"
            self._server = VisualizerHTTPServer((host, self.port), _Handler, request_queue=self._request_queue,
                                                 token=self._token, rate_limit=config.REMOTE_ACCESS_RATE_LIMIT)
            self.port = self._server.server_address[1]
            self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
            self._thread.start()
            self._ok = True
            log.info(f"visualizer serving on http://127.0.0.1:{self.port}/")
            if config.REMOTE_ACCESS and self._request_queue is not None:
                print(f"Remote access on: open http://{_lan_ip()}:{self.port}/chat?token={self._token} on your "
                      "phone (same Wi-Fi). Keep that link private - anyone who has it can use Jarvis as you.")
            if self._open_browser:
                local_url = f"http://127.0.0.1:{self.port}/"
                webbrowser.open(f"{local_url}?token={self._token}" if self._token else local_url)
        except Exception as e:
            log.warning(f"visualizer unavailable: {e}")
            self._ok = False

    def set_mode(self, mode: str):
        if self._ok:
            try:
                self._server.broadcast({"type": "mode", "value": mode})
            except Exception:
                pass

    def set_level(self, level: float):
        if self._ok:
            try:
                self._server.broadcast({"type": "level", "value": level})
            except Exception:
                pass

    def stop(self):
        if self._ok:
            try:
                self._server.close_all_clients()
                self._server.shutdown()
            except Exception:
                pass
            self._ok = False
