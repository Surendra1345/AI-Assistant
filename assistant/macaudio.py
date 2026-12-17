"""Echo cancellation on a Mac: so you can talk over Jarvis even on the laptop speakers.

On the speakers the mic hears Jarvis much louder than it hears you, so telling "you" from "Jarvis's own voice"
by loudness only works if you shout. macOS has proper echo cancellation built in (the voice processing FaceTime
uses), but only for sound played and recorded through the same audio engine. So Jarvis's speech is played by a
small helper (mac_audio/JarvisAudio.swift, built on your Mac with Apple's swiftc the first time) that also hands
back the microphone with Jarvis's own voice taken out. While it talks, Jarvis listens to that clean mic.

If the helper can't be built or started (no Swift compiler, an old macOS, microphone access refused), Jarvis
says so once and goes back to playing with afplay and judging by loudness, as before. ECHO_CANCEL=0 turns it off."""
from __future__ import annotations

import logging
import os
import queue
import shutil
import subprocess
import threading
import time
from pathlib import Path

from . import config, macos

log = logging.getLogger("macaudio")

SOURCE = Path(__file__).parent / "mac_audio" / "JarvisAudio.swift"
BLOCK = 1600


def binary_path() -> Path:
    return config.HOME / "bin" / "jarvis-audio"


def enabled() -> bool:
    return macos.IS_MAC and config.ECHO_CANCEL not in ("0", "false", "off")


def build(force: bool = False) -> tuple:
    """(path to the helper, "") once it's built, or (None, why not). Rebuilds when the Swift source is newer."""
    if not macos.IS_MAC:
        return None, "echo cancellation uses macOS's own voice processing, so it only works on a Mac"
    out = binary_path()
    try:
        if not force and out.exists() and out.stat().st_mtime >= SOURCE.stat().st_mtime:
            return out, ""
    except OSError:
        pass
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None, ("Apple's Swift compiler isn't installed, so I can't build the echo cancelling helper. "
                      "Install it once with: xcode-select --install")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".building")
    try:
        r = subprocess.run([swiftc, "-O", "-o", str(tmp), str(SOURCE)], capture_output=True, text=True, timeout=600)
    except Exception as e:
        return None, f"building the echo cancelling helper failed ({type(e).__name__}: {e})"
    if r.returncode != 0:
        first = next((ln for ln in (r.stderr or r.stdout).splitlines() if "error" in ln.lower()), (r.stderr or "")[:200])
        return None, f"building the echo cancelling helper failed: {first.strip()[:240]}"
    os.replace(tmp, out)
    return out, ""


class Playback:
    """One file being played by the helper. Looks like a Popen (poll/terminate) so speak() can treat it the same,
    and pauses with pause()/resume() instead of SIGSTOP/SIGCONT."""

    pid = None

    def __init__(self, helper: "Helper", pid: int):
        self.h, self.id = helper, pid
        self.done = threading.Event()

    def poll(self):
        return 0 if self.done.is_set() or not self.h.alive() else None

    def terminate(self):
        if not self.done.is_set():
            self.h.send("stop")
            self.done.set()

    def pause(self):
        self.h.send("pause")

    def resume(self):
        self.h.send("resume")

    def wait(self, timeout=None):
        self.done.wait(timeout)


class MicStream:
    """The echo-free mic, read like a sounddevice InputStream (read(n) -> (array of shape (n, 1), overflowed))."""

    def __init__(self, helper: "Helper"):
        self.h = helper

    @property
    def read_available(self) -> int:
        return self.h.available()

    def read(self, n: int):
        return self.h.read(n), False

    def start(self):
        pass

    def stop(self):
        self.h.end()

    def close(self):
        pass


class Helper:
    """The running jarvis-audio process: commands in, echo-free mic samples and events out."""

    def __init__(self, path):
        import numpy as np
        self._np = np
        self.proc = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.PIPE, bufsize=0)
        self.events = queue.Queue()
        self._buf = bytearray()
        self._lock = threading.Condition()
        self._plays = {}
        self._next = 0
        self.error = ""
        threading.Thread(target=self._read_mic, daemon=True, name="jarvis-audio mic").start()
        threading.Thread(target=self._read_events, daemon=True, name="jarvis-audio events").start()

    # ------------------------------------------------------------ plumbing
    def alive(self) -> bool:
        return self.proc.poll() is None

    def send(self, line: str) -> bool:
        try:
            self.proc.stdin.write((line + "\n").encode())
            self.proc.stdin.flush()
            return True
        except (OSError, ValueError, AttributeError):
            return False

    def _read_mic(self):
        while True:
            try:
                chunk = self.proc.stdout.read(4096)
            except (OSError, ValueError):
                chunk = b""
            if not chunk:
                break
            with self._lock:
                self._buf.extend(chunk)
                if len(self._buf) > 16000 * 4 * 10:          # never hold more than 10 s nobody read
                    del self._buf[:len(self._buf) - 16000 * 4 * 10]
                self._lock.notify_all()
        with self._lock:
            self._lock.notify_all()

    def _read_events(self):
        for raw in iter(self.proc.stderr.readline, b""):
            line = raw.decode(errors="replace").strip()
            if not line:
                continue
            word, _, rest = line.partition(" ")
            if word == "DONE":
                p = self._plays.pop(rest.strip(), None)
                if p is not None:
                    p.done.set()
                continue
            if word == "ERROR":
                self.error = rest
                log.info("echo cancelling helper: %s", rest)     # EchoFree says it once, in plain words
            self.events.put((word, rest))
        for p in list(self._plays.values()):                 # the helper ended: nothing is playing any more
            p.done.set()
        self._plays.clear()
        self.events.put(("EXIT", ""))

    def _wait_event(self, wanted: set, timeout: float):
        end = time.time() + timeout
        while time.time() < end:
            try:
                word, rest = self.events.get(timeout=max(0.01, end - time.time()))
            except queue.Empty:
                break
            if word in wanted or word in ("ERROR", "EXIT"):
                return word, rest
        return None, ""

    # ------------------------------------------------------------ what speak() uses
    def begin(self, timeout: float = 3.0) -> bool:
        """Start the audio engine for one reply. False if it didn't start (the caller falls back to afplay)."""
        while not self.events.empty():
            try:
                self.events.get_nowait()
            except queue.Empty:
                break
        with self._lock:
            self._buf.clear()
        if not self.alive() or not self.send("begin"):
            return False
        word, rest = self._wait_event({"READY"}, timeout)
        if word != "READY":
            self.error = self.error or rest or "it didn't answer"
            return False
        return True

    def end(self):
        self.send("end")

    def play(self, path: str) -> Playback:
        self._next += 1
        p = Playback(self, self._next)
        self._plays[str(p.id)] = p
        if not self.send(f"play {p.id} {path}"):
            p.done.set()
        return p

    def available(self) -> int:
        with self._lock:
            return len(self._buf) // 4

    def read(self, n: int, timeout: float = 2.0):
        """n samples of the echo-free mic, shape (n, 1). Silence if the helper stops sending (it never blocks forever)."""
        np = self._np
        need = n * 4
        end = time.time() + timeout
        with self._lock:
            while len(self._buf) < need and self.alive() and time.time() < end:
                self._lock.wait(timeout=max(0.01, end - time.time()))
            got = bytes(self._buf[:need])
            del self._buf[:need]
        x = np.frombuffer(got, dtype="<f4").astype("float32")
        if len(x) < n:
            x = np.concatenate([x, np.zeros(n - len(x), dtype="float32")])
        return x.reshape(-1, 1)

    def mic(self) -> MicStream:
        return MicStream(self)

    def quit(self):
        self.send("quit")
        try:
            self.proc.wait(timeout=2)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass


class EchoFree:
    """Builds the helper in the background at startup and starts it on first use; None-safe for callers."""

    def __init__(self):
        self.helper = None
        self.why_not = ""
        self.ready = threading.Event()
        self._told = False
        self._failures = 0
        if enabled():
            threading.Thread(target=self._prepare, daemon=True, name="jarvis-audio build").start()
        else:
            self.why_not = "ECHO_CANCEL is off" if macos.IS_MAC else "not a Mac"
            self.ready.set()

    def _prepare(self):
        try:
            path, why = build()
            if path is None:
                self.why_not = why
                return
            self.helper = Helper(path)
        except Exception as e:
            self.why_not = f"the echo cancelling helper couldn't start ({type(e).__name__}: {e})"
        finally:
            self.ready.set()

    def get(self):
        """The running helper, or None (still building, or not available: then say why, once)."""
        if not self.ready.is_set():
            return None
        h = self.helper
        if h is not None and not h.alive():
            self.why_not = f"the echo cancelling helper stopped ({h.error or 'no reason given'})"
            self.helper = h = None
        if h is None and self.why_not and not self._told and enabled():
            self._told = True
            print(f"(Talking over me on the laptop speakers isn't working on this Mac right now ({self.why_not}), so "
                  f"I'll listen for you by loudness instead: say 'stop' or 'wait' clearly, press Enter, or use headphones.)")
            log.info("echo cancellation off: %s", self.why_not)
        return h

    def failed(self, why: str):
        """The helper misbehaved during a reply. The first time, start a fresh copy (a new process gets a fresh audio
        engine, which clears the "-10875, couldn't set up" error macOS gives now and then); after that, stop using it
        for this run and say so once."""
        h, self.helper = self.helper, None
        if h is not None:
            h.quit()
        self._failures += 1
        if self._failures == 1 and enabled():
            try:
                path, _ = build()
                if path is not None:
                    self.helper = Helper(path)
                    log.info("echo cancelling helper restarted after: %s", why)
                    return
            except Exception as e:
                log.info("echo cancelling helper couldn't restart: %s", e)
        self.why_not = why
        self._told = False

    def retry(self) -> bool:
        """After failed(): a fresh helper is running and can be tried for this same reply."""
        return self.helper is not None

    def close(self):
        if self.helper is not None:
            self.helper.quit()
