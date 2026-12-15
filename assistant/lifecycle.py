"""Starting and stopping cleanly.

- One Jarvis at a time: a pid file in ~/Assistant. Starting again stops a copy that is still running
  (it would hold the microphone and the visualizer port, and answer you twice), so a restart never
  needs pkill.
- Ctrl+C, `kill` (SIGTERM) and closing the Terminal window (SIGHUP) all end the same way: the visualizer
  server and its port are released, speech stops, background work is cancelled, and the process exits
  instead of lingering on a thread that never finishes.
"""
import atexit
import logging
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import config

log = logging.getLogger("lifecycle")


def pid_file() -> Path:
    return config.HOME / "jarvis.pid"


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True          # exists, but not ours to signal
    try:                     # a process that has exited but not been collected yet ("zombie") is gone
        stat = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True, timeout=3).stdout
        return bool(stat.strip()) and not stat.strip().startswith("Z")
    except Exception:
        return True


def _looks_like_jarvis(pid: int) -> bool:
    """The pid in the file may have been reused by an unrelated program since; only touch it if its
    command line is this assistant's."""
    try:
        cmd = subprocess.run(["ps", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return False
    cmd = cmd.lower()
    return any(k in cmd for k in ("-m assistant", "assistant/__main__", "jarvis_launcher", "jarvis.app", "mac assistant"))


def stop_previous(wait: float = 5.0) -> str:
    """If an earlier Jarvis is still running, ask it to quit (SIGTERM: it shuts down cleanly) and wait for it.
    Returns what happened, for the startup log ("" when there was nothing to do)."""
    path = pid_file()
    try:
        pid = int(path.read_text().strip())
    except (OSError, ValueError):
        return ""
    if pid == os.getpid() or not _alive(pid) or not _looks_like_jarvis(pid):
        return ""
    if not config.SINGLE_INSTANCE:
        return (f"An earlier Jarvis (process {pid}) is still running. Two at once will both answer you; "
                f"stop it with Ctrl+C in its window or: kill {pid}")
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:
        return f"An earlier Jarvis (process {pid}) is still running and I couldn't stop it ({e}). Run: kill {pid}"
    deadline = time.time() + wait
    while time.time() < deadline and _alive(pid):
        time.sleep(0.1)
    if _alive(pid):
        return f"An earlier Jarvis (process {pid}) didn't stop when asked. Run: kill -9 {pid}"
    return f"Stopped an earlier Jarvis that was still running (process {pid})."


def write_pid():
    try:
        pid_file().parent.mkdir(parents=True, exist_ok=True)
        pid_file().write_text(str(os.getpid()))
    except OSError as e:
        log.warning("couldn't write pid file: %s", e)


def remove_pid():
    try:
        if pid_file().read_text().strip() == str(os.getpid()):
            pid_file().unlink()
    except (OSError, ValueError):
        pass


class Shutdown:
    """Collects cleanup steps and runs each exactly once, whichever way the program ends."""

    def __init__(self):
        self._steps = []
        self._done = False
        self._lock = threading.Lock()

    def add(self, fn, name: str = ""):
        self._steps.append((name or getattr(fn, "__name__", "step"), fn))

    def run(self):
        with self._lock:
            if self._done:
                return
            self._done = True
        for name, fn in reversed(self._steps):        # last started, first stopped
            try:
                fn()
            except Exception as e:
                log.warning("shutdown step %s failed: %s", name, e)

    @property
    def done(self) -> bool:
        return self._done

    def install(self):
        """SIGTERM/SIGHUP behave like Ctrl+C (KeyboardInterrupt in the main thread, so the main loop's normal
        exit path runs); atexit covers any other way out."""
        def as_interrupt(signum, frame):
            raise KeyboardInterrupt
        for sig in (getattr(signal, "SIGTERM", None), getattr(signal, "SIGHUP", None)):
            if sig is not None:
                try:
                    signal.signal(sig, as_interrupt)
                except (ValueError, OSError):      # not the main thread / not supported
                    pass
        atexit.register(self.run)


def exit_now(code: int = 0):
    """Leave without waiting on worker threads (a background task mid-request, a stdin reader): everything
    that matters was closed by Shutdown.run(). Log files are flushed first."""
    try:
        sys.stdout.flush()
        sys.stderr.flush()
    except Exception:
        pass
    logging.shutdown()
    os._exit(code)
