"""Starting and stopping cleanly.

- One Jarvis at a time: a pid file in ~/Assistant. Starting again stops a copy that is still running
  (it would hold the microphone and the visualizer port, and answer you twice), so a restart never
  needs pkill.
- Ctrl+C, `kill` (SIGTERM) and closing the Terminal window (SIGHUP) all end the same way: the visualizer
  server and its port are released, speech stops, background work is cancelled, and the process exits
  instead of lingering on a thread that never finishes.
"""
import atexit
import json
import logging
import os
import re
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
        cmd = subprocess.run(["ps", "-ww", "-o", "command=", "-p", str(pid)], capture_output=True, text=True, timeout=3).stdout
    except Exception:
        return False
    cmd = cmd.lower()
    return any(k in cmd for k in ("-m assistant", "assistant/__main__", "jarvis_launcher", "jarvis.app", "mac assistant"))


# Why this Jarvis is stopping. main() prints it before "Bye." so Jarvis never quits without saying why.
STOP_REASON = ""

# A running copy younger than this is never stopped: if one appeared that recently while you were starting me,
# something is starting Jarvis again by itself, and stopping it would just start a fight where each copy keeps
# stopping the other (the bug where Jarvis said "Bye." right after "Listening for 'hey jarvis'").
TAKEOVER_GRACE = 20.0


def set_reason(reason: str):
    """Record why Jarvis is stopping. The first reason wins: a Ctrl+C after a takeover keeps the takeover."""
    global STOP_REASON
    if reason and not STOP_REASON:
        STOP_REASON = reason
        log.warning("stopping: %s", reason)


class AlreadyRunning(Exception):
    """Another Jarvis is running and this copy should leave it alone and exit, with this message."""


def takeover_file() -> Path:
    return config.HOME / "jarvis.takeover"


def _ps(pid: int, field: str) -> str:
    try:
        return subprocess.run(["ps", "-ww", "-o", f"{field}=", "-p", str(pid)], capture_output=True, text=True,
                              timeout=3).stdout.strip()
    except Exception:
        return ""


def age_seconds(pid: int):
    """How long the process has been running, from ps's etime ([[dd-]hh:]mm:ss). None if unknown."""
    etime = _ps(pid, "etime")
    m = re.fullmatch(r"(?:(\d+)-)?(?:(\d+):)?(\d+):(\d+)", etime)
    if not m:
        return None
    d, h, mi, s = (int(x) if x else 0 for x in m.groups())
    return float(((d * 24 + h) * 60 + mi) * 60 + s)


_LAUNCHD = "macOS itself (launchd), so something starts it automatically: a Login Item, a LaunchAgent or Jarvis.app"


def started_by(pid: int) -> str:
    """What started a process, in words: a Terminal shell, launchd (started automatically), or the parent's command."""
    try:
        ppid = int(_ps(pid, "ppid") or 0)
    except ValueError:
        ppid = 0
    if ppid <= 1:
        own = _ps(pid, "command")
        if "jarvis.app" in own.lower():
            return "Jarvis.app, opened by macOS (from Finder, the Dock or a Login Item)"
        return _LAUNCHD
    cmd = _ps(ppid, "command")
    name = os.path.basename(cmd.split()[0]).lstrip("-") if cmd else ""
    if name in ("zsh", "bash", "sh", "fish", "login"):
        return f"a Terminal window ({name}, process {ppid})"
    if "launchd" in name:
        return _LAUNCHD
    return f"{cmd[:90] or 'an unknown program'} (process {ppid})"


_JARVIS_WORDS = re.compile(r"-m assistant|assistant/__main__|jarvis_launcher|jarvis\.app|mac assistant", re.I)


def running_copies() -> list:
    """Other Jarvis processes on this Mac: [(pid, started_by, command)]. This process is left out."""
    try:
        out = subprocess.run(["ps", "-axww", "-o", "pid=,command="], capture_output=True, text=True, timeout=5).stdout
    except Exception:
        return []
    found = []
    for line in out.splitlines():
        parts = line.strip().split(None, 1)
        if len(parts) != 2 or not parts[0].isdigit():
            continue
        pid, cmd = int(parts[0]), parts[1]
        if pid == os.getpid() or not _JARVIS_WORDS.search(cmd) or "ps -axww" in cmd or "--doctor" in cmd or ".doctor" in cmd:
            continue
        found.append((pid, started_by(pid), cmd[:160]))
    return found


def auto_starts() -> list:
    """What would start Jarvis by itself: [(what, how to turn it off)]. Only looks; changes nothing."""
    import plistlib
    found = []
    for folder in (Path.home() / "Library" / "LaunchAgents", Path("/Library/LaunchAgents")):
        try:
            plists = sorted(folder.glob("*.plist"))
        except OSError:
            continue
        for p in plists:
            try:
                with open(p, "rb") as f:
                    d = plistlib.load(f)
            except Exception:
                continue
            words = " ".join([str(d.get("Program", ""))] + [str(a) for a in d.get("ProgramArguments", []) or []])
            if _JARVIS_WORDS.search(words) or re.search(r"jarvis", p.name, re.I):
                sudo = "sudo " if str(folder).startswith("/Library") else ""
                found.append((f"LaunchAgent {p} (runs: {words.strip()[:100]})",
                              f'{sudo}launchctl bootout gui/$(id -u) "{p}"; {sudo}rm "{p}"'))
    try:
        r = subprocess.run(["osascript", "-e", 'tell application "System Events" to get the name of every login item'],
                           capture_output=True, text=True, timeout=10)
        for name in (n.strip() for n in r.stdout.split(",")):
            if name and re.search(r"jarvis|assistant", name, re.I):
                found.append((f'Login Item "{name}"',
                              f"System Settings > General > Login Items, select {name} and press minus, or run: "
                              f"osascript -e 'tell application \"System Events\" to delete login item \"{name}\"'"))
    except Exception:
        pass
    return found


def has_terminal() -> bool:
    try:
        return bool(sys.stdin) and sys.stdin.isatty()
    except (ValueError, OSError):
        return False


def _pause_login_copies(wait: float) -> str:
    """Jarvis started in Terminal: unload any LaunchAgent copy that's running (it stays off until the next login), so
    macOS can't start it again a few seconds later and the two don't take turns pushing each other off the mic."""
    from . import autostart, macos
    if not macos.IS_MAC:
        return ""
    try:
        stepped = autostart.step_aside()
    except Exception as e:
        logging.getLogger("lifecycle").info("couldn't pause the login copy: %s", e)
        return ""
    if not stepped:
        return ""
    deadline = time.time() + wait
    while time.time() < deadline and any(_alive(pid) for _, pid in stepped):
        time.sleep(0.1)
    pids = ", ".join(str(pid) for _, pid in stepped)
    return (f"Paused the Jarvis that runs in the background (process {pids}) so it doesn't fight this one over the "
            f"microphone. It starts again at your next login.")


def stop_previous(wait: float = 5.0, interactive=None) -> str:
    """If an earlier Jarvis is still running, ask it to quit (SIGTERM: it shuts down cleanly) and wait for it.
    Returns what happened, for the startup log ("" when there was nothing to do).

    Raises AlreadyRunning instead of stopping the other copy when this copy has no terminal (a copy started in the
    background never pushes out the one you're talking to), or when the other copy started moments ago (something
    keeps restarting Jarvis: stopping it again would only make the two copies stop each other forever)."""
    if interactive is None:
        interactive = has_terminal()
    paused = _pause_login_copies(wait) if interactive and config.SINGLE_INSTANCE else ""
    path = pid_file()
    try:
        pid = int(path.read_text().strip())
    except (OSError, ValueError):
        return paused
    if pid == os.getpid() or not _alive(pid) or not _looks_like_jarvis(pid):
        return paused
    if not config.SINGLE_INSTANCE:
        return (f"An earlier Jarvis (process {pid}) is still running. Two at once will both answer you; "
                f"stop it with Ctrl+C in its window or: kill {pid}")
    who = started_by(pid)
    if not interactive:
        raise AlreadyRunning(f"Another Jarvis (process {pid}, started by {who}) is already running. This copy has no "
                             f"terminal, so it is leaving that one alone and stopping.")
    age = age_seconds(pid)
    if age is not None and age < TAKEOVER_GRACE:
        raise AlreadyRunning(f"Another Jarvis (process {pid}) started only {int(age)} seconds ago, started by {who}. "
                             f"Something is starting Jarvis again by itself, and stopping it would make the two copies "
                             f"keep stopping each other. Stop that one first (Ctrl+C in its window, or: kill {pid}), "
                             f"then start me again.")
    try:
        takeover_file().write_text(json.dumps({"pid": os.getpid(), "started_by": started_by(os.getpid()),
                                               "at": time.time()}))
    except OSError:
        pass
    try:
        os.kill(pid, signal.SIGTERM)
    except OSError as e:
        return f"An earlier Jarvis (process {pid}) is still running and I couldn't stop it ({e}). Run: kill {pid}"
    deadline = time.time() + wait
    while time.time() < deadline and _alive(pid):
        time.sleep(0.1)
    if _alive(pid):
        return f"An earlier Jarvis (process {pid}) didn't stop when asked. Run: kill -9 {pid}"
    from . import autostart
    if ("launchd" in who or "Jarvis.app" in who) and autostart.plist_path().exists():
        return (f"Took over from the Jarvis that started at login (process {pid}). It stays stopped while you use this "
                f"one and starts again at your next login, or now with: python -m assistant --autostart on")
    hint = (" To see what starts it and how to turn that off, run: python -m assistant --doctor"
            if "launchd" in who or "Jarvis.app" in who else "")
    return (f"Stopped an earlier Jarvis that was still running (process {pid}, started by {who}). "
            f"If you didn't start that one, it may start again by itself; this copy won't fight it.{hint}")


def _signal_reason(signum) -> str:
    if signum == getattr(signal, "SIGHUP", None):
        return "the Terminal window was closed (SIGHUP)"
    try:
        note = json.loads(takeover_file().read_text())
        if note.get("pid") != os.getpid() and time.time() - float(note.get("at", 0)) < 15:
            return (f"a newer Jarvis (process {note.get('pid')}, started by {note.get('started_by')}) started and asked "
                    f"this one to stop")
    except (OSError, ValueError, TypeError, AttributeError):
        pass
    return "another program asked Jarvis to stop (SIGTERM)"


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
            set_reason(_signal_reason(signum))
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
