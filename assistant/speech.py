"""Speaking while the answer is still being written: each `say` line is printed and queued the moment it's complete,
and spoken one after another by the Mac's own voice (the `say` command), as Freefall speaks its `say` lines.
Pressing the push-to-talk key, or saying "stop", cuts it off."""
from __future__ import annotations

import queue
import subprocess
import threading

from . import config, macos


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
        cmd = ["say", "-r", str(config.TTS_RATE)] + (["-v", config.TTS_VOICE] if config.TTS_VOICE else []) + [text]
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
