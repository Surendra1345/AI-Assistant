"""Real HTTP tests for the web server (visualizer + remote phone chat), not mocks of the code
under test - same approach used to verify the crystal-sphere visualizer during development."""
import json
import queue
import threading
import urllib.error
import urllib.request

import pytest

from assistant import config
from assistant.webserver import WebVisualizer


@pytest.fixture
def server(monkeypatch):
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)   # tests bind to 127.0.0.1 regardless
    rq = queue.Queue()
    v = WebVisualizer(port=0, open_browser=False, request_queue=rq)
    v.start()
    assert v._ok, "server failed to start"
    yield v, rq
    v.stop()


def _get(v, path):
    return urllib.request.urlopen(f"http://127.0.0.1:{v.port}{path}", timeout=5)


def _post(v, path, payload):
    req = urllib.request.Request(
        f"http://127.0.0.1:{v.port}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    return urllib.request.urlopen(req, timeout=5)


def test_chat_page_is_served(server):
    v, rq = server
    r = _get(v, "/chat")
    html = r.read().decode()
    assert r.status == 200 and "Jarvis" in html and 'id="bar"' in html


def test_chat_assets_are_served(server):
    v, rq = server
    css = _get(v, "/chat.css").read().decode()
    js = _get(v, "/chat.js").read().decode()
    assert "#bar" in css
    assert "api/message" in js and "SpeechRecognition" in js


def test_message_roundtrips_through_the_queue(server):
    """A POST should enqueue (text, confidence, respond) and wait for respond() to be called -
    exactly how main.py's loop will drive it, just with a fake backend here."""
    v, rq = server

    def fake_backend():
        text, conf, respond = rq.get(timeout=5)
        assert text == "what time is it" and conf == 1.0
        respond("It is 3:45 PM.")

    threading.Thread(target=fake_backend, daemon=True).start()
    r = _post(v, "/api/message", {"text": "what time is it"})
    assert json.loads(r.read()) == {"reply": "It is 3:45 PM."}


def test_empty_message_is_rejected(server):
    v, rq = server
    with pytest.raises(urllib.error.HTTPError) as e:
        _post(v, "/api/message", {"text": "  "})
    assert e.value.code == 400


def test_message_without_a_wired_queue_returns_503(monkeypatch):
    """When the visualizer runs without remote access (the default), /api/message must not hang
    or crash - it should clearly say this instance isn't wired up for it."""
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)
    v = WebVisualizer(port=0, open_browser=False, request_queue=None)
    v.start()
    try:
        with pytest.raises(urllib.error.HTTPError) as e:
            _post(v, "/api/message", {"text": "hello"})
        assert e.value.code == 503
    finally:
        v.stop()


def test_slow_backend_times_out_instead_of_hanging_forever(server, monkeypatch):
    """Nobody ever drains the queue / calls respond() - the HTTP client must still get an answer,
    not hang forever. Shrink the real timeout so the test itself stays fast."""
    from assistant.webserver import _Handler
    monkeypatch.setattr(_Handler, "REPLY_TIMEOUT", 0.2)
    v, rq = server   # nothing reads from rq, so the handler's result.get() will time out
    with pytest.raises(urllib.error.HTTPError) as e:
        _post(v, "/api/message", {"text": "hello"})
    assert e.value.code == 504


def test_remote_access_binds_to_every_interface(monkeypatch):
    """REMOTE_ACCESS=1 must bind 0.0.0.0 (phone-reachable); off (default) stays 127.0.0.1-only."""
    monkeypatch.setattr(config, "REMOTE_ACCESS", True)
    v = WebVisualizer(port=0, open_browser=False, request_queue=queue.Queue())
    v.start()
    try:
        assert v._ok and v._server.server_address[0] == "0.0.0.0"
    finally:
        v.stop()


# ------------------------------------------------------------ phone access: token, rate limit, origin

@pytest.fixture
def token_server(monkeypatch):
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)   # still bind to 127.0.0.1 for the test
    rq = queue.Queue()
    v = WebVisualizer(port=0, open_browser=False, request_queue=rq, token="secret-123")
    v.start()
    assert v._ok
    yield v, rq
    v.stop()


def _drain(rq, reply="ok"):
    threading.Thread(target=lambda: rq.get(timeout=5)[2](reply), daemon=True).start()


def test_message_without_token_is_rejected(token_server):
    v, rq = token_server
    with pytest.raises(urllib.error.HTTPError) as e:
        _post(v, "/api/message", {"text": "hello"})
    assert e.value.code == 401


def test_message_with_wrong_token_is_rejected(token_server):
    v, rq = token_server
    req = urllib.request.Request(
        f"http://127.0.0.1:{v.port}/api/message", data=json.dumps({"text": "hello"}).encode(),
        headers={"Content-Type": "application/json", "X-Jarvis-Token": "nope"}, method="POST")
    with pytest.raises(urllib.error.HTTPError) as e:
        urllib.request.urlopen(req, timeout=5)
    assert e.value.code == 401


def test_message_with_correct_token_header_is_accepted(token_server):
    v, rq = token_server
    _drain(rq, "hi there")
    req = urllib.request.Request(
        f"http://127.0.0.1:{v.port}/api/message", data=json.dumps({"text": "hello"}).encode(),
        headers={"Content-Type": "application/json", "X-Jarvis-Token": "secret-123"}, method="POST")
    r = urllib.request.urlopen(req, timeout=5)
    assert json.loads(r.read()) == {"reply": "hi there"}


def test_message_with_correct_token_as_query_param_is_accepted(token_server):
    v, rq = token_server
    _drain(rq, "hi there")
    req = urllib.request.Request(
        f"http://127.0.0.1:{v.port}/api/message?token=secret-123", data=json.dumps({"text": "hello"}).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    r = urllib.request.urlopen(req, timeout=5)
    assert json.loads(r.read()) == {"reply": "hi there"}


def test_rate_limit_blocks_excess_requests(monkeypatch):
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)
    monkeypatch.setattr(config, "REMOTE_ACCESS_RATE_LIMIT", 2)
    rq = queue.Queue()
    v = WebVisualizer(port=0, open_browser=False, request_queue=rq, token="t")
    v.start()
    try:
        for _ in range(2):
            _drain(rq)
            req = urllib.request.Request(
                f"http://127.0.0.1:{v.port}/api/message", data=json.dumps({"text": "hi"}).encode(),
                headers={"Content-Type": "application/json", "X-Jarvis-Token": "t"}, method="POST")
            urllib.request.urlopen(req, timeout=5)
        req = urllib.request.Request(
            f"http://127.0.0.1:{v.port}/api/message", data=json.dumps({"text": "hi"}).encode(),
            headers={"Content-Type": "application/json", "X-Jarvis-Token": "t"}, method="POST")
        with pytest.raises(urllib.error.HTTPError) as e:
            urllib.request.urlopen(req, timeout=5)
        assert e.value.code == 429
    finally:
        v.stop()


def test_non_private_address_is_refused():
    from assistant.webserver import _is_private_address
    assert _is_private_address("192.168.1.42") is True
    assert _is_private_address("127.0.0.1") is True
    assert _is_private_address("10.0.0.5") is True
    assert _is_private_address("8.8.8.8") is False
    assert _is_private_address("1.1.1.1") is False


def test_chat_page_itself_needs_no_token(token_server):
    """The static shell page is fine to load unauthenticated; only the API/SSE that can read or
    change anything require the token."""
    v, rq = token_server
    r = _get(v, "/chat")
    assert r.status == 200


# ------------------------------------------------------------ the printed links carry ?token=...

def test_printed_phone_link_with_token_opens_the_chat_page(token_server):
    """Jarvis prints /chat?token=... for the phone, and opens /?token=... locally. Both used to 404
    because routes were matched on the full path including the query string."""
    v, rq = token_server
    r = _get(v, "/chat?token=secret-123")
    assert r.status == 200 and 'id="bar"' in r.read().decode()
    r = _get(v, "/?token=secret-123")
    assert r.status == 200


# ------------------------------------------------------------ yes/no questions go to the phone

def _post_token(v, path, payload, token="secret-123"):
    req = urllib.request.Request(
        f"http://127.0.0.1:{v.port}{path}", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", "X-Jarvis-Token": token}, method="POST")
    return json.loads(urllib.request.urlopen(req, timeout=5).read())


def _backend_that_asks(rq, answers):
    """Fake main loop: takes the phone request, asks for approval via the exchange, replies with the answer."""
    def run():
        text, conf, exchange = rq.get(timeout=5)
        approved = exchange.ask("send an email to Priya")
        answers.append(approved)
        exchange("Sent." if approved else "Okay, I won't send it.")
    threading.Thread(target=run, daemon=True).start()


def test_phone_gets_the_question_and_its_approve_goes_through(token_server):
    v, rq = token_server
    answers = []
    _backend_that_asks(rq, answers)
    first = _post_token(v, "/api/message", {"text": "email Priya"})
    assert first["approval"]["description"] == "send an email to Priya"
    final = _post_token(v, "/api/approval", {"id": first["approval"]["id"], "approve": True})
    assert final == {"reply": "Sent."} and answers == [True]


def test_phone_deny_and_anything_but_true_is_a_no(token_server):
    v, rq = token_server
    answers = []
    _backend_that_asks(rq, answers)
    first = _post_token(v, "/api/message", {"text": "email Priya"})
    final = _post_token(v, "/api/approval", {"id": first["approval"]["id"], "approve": "yes"})   # a string, not true
    assert final == {"reply": "Okay, I won't send it."} and answers == [False]


def test_approval_answer_needs_the_token_and_a_live_id(token_server):
    v, rq = token_server
    with pytest.raises(urllib.error.HTTPError) as e:
        _post_token(v, "/api/approval", {"id": "whatever", "approve": True}, token="wrong")
    assert e.value.code == 401
    with pytest.raises(urllib.error.HTTPError) as e:
        _post_token(v, "/api/approval", {"id": "not-a-real-id", "approve": True})
    assert e.value.code == 404


def test_unanswered_phone_question_times_out_as_a_no(token_server, monkeypatch):
    from assistant.webserver import PhoneExchange
    monkeypatch.setattr(PhoneExchange, "APPROVAL_TIMEOUT", 0.2)
    ex = PhoneExchange(v._server) if (v := token_server[0]) else None
    assert ex.ask("delete 40 files") is False
    assert ex.next_item(timeout=1)["approval"]["description"] == "delete 40 files"
    assert v._server._phone_approvals == {}          # the expired question can't be answered later
