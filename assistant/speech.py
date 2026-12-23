"""Speaking while the answer is still being written: each `say` line is printed and queued the moment it's complete,
and spoken one after another by the Mac's own voice (the `say` command), as Freefall speaks its `say` lines.
Pressing the push-to-talk key, or saying "stop", cuts it off."""
from __future__ import annotations

import queue
import re
import subprocess
import threading

from . import config, macos


_installed: "set[str] | None" = None


def installed_voices() -> "set[str]":
    """The voices `say -v ?` lists on this Mac, by name ("Ava (Premium)"). Read once."""
    global _installed
    if _installed is None:
        try:
            out = subprocess.run(["say", "-v", "?"], capture_output=True, text=True, timeout=10).stdout
        except Exception:
            out = ""
        _installed = {m.group(1) for m in re.finditer(r"^(.+?)\s+[a-z]{2,3}[_-][A-Za-z0-9]+\s+#", out, re.M)}
    return _installed


def pick_voice(wanted: str, installed: "set[str] | None" = None) -> str:
    """The first of the comma-separated voices that's installed, or "" (the Mac's default), so a voice that isn't
    downloaded never leaves Jarvis silent: `say -v` with an unknown voice says nothing."""
    names = [n.strip() for n in (wanted or "").split(",") if n.strip()]
    if not names:
        return ""
    have = installed_voices() if installed is None else installed
    return next((n for n in names if n in have), "")


class Speaker:
    def __init__(self, enabled: bool = None, run=None):
        self.enabled = config.SPEAK if enabled is None else enabled
        self._run = run or self._say_process
        self._queue: "queue.Queue[str]" = queue.Queue()
        self._proc = None
        self._lock = threading.Lock()
        self._busy = threading.Event()
        self._thread = threading.Thread(target=self._loop, daemon=True, name="speaker")
        self._thread.start()

    def say(self, text: str, show: bool = True):
        text = " ".join(str(text or "").split())
        if not text:
            return
        if show:
            print(f"{config.ASSISTANT_NAME}: {text}", flush=True)
        if self.enabled:
            self._busy.set()
            self._queue.put(text)

    def stop(self):
        """Stop talking now and drop whatever was waiting to be said."""
        try:
            while True:
                self._queue.get_nowait()
                self._queue.task_done()
        except queue.Empty:
            pass
        with self._lock:
            if self._proc is not None and self._proc.poll() is None:
                self._proc.terminate()

    def speaking(self) -> bool:
        return self._busy.is_set()

    def wait(self, timeout: float = 60.0):
        """Until everything queued has been said (so a question isn't answered over its own reading)."""
        end = threading.Event()

        def done():
            self._queue.join()
            end.set()
        threading.Thread(target=done, daemon=True).start()
        end.wait(timeout)

    def _say_process(self, text: str):
        if not macos.IS_MAC:
            return None
        voice = pick_voice(config.TTS_VOICE)
        cmd = ["say", "-r", str(config.TTS_RATE)] + (["-v", voice] if voice else []) + [text]
        return subprocess.Popen(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    def _loop(self):
        while True:
            text = self._queue.get()
            try:
                with self._lock:
                    self._proc = self._run(text)
                proc = self._proc
                if proc is not None:
                    proc.wait()
            except Exception:
                pass
            finally:
                with self._lock:
                    self._proc = None
                self._queue.task_done()
                if self._queue.unfinished_tasks == 0:
                    self._busy.clear()
