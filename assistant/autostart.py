"""Start Jarvis when you log in, and start it again if it crashes. Off until you turn it on:

    python -m assistant --autostart on       # install the LaunchAgent and start Jarvis in the background now
    python -m assistant --autostart status   # is it installed, and is it running?
    python -m assistant --autostart off      # stop it and remove the LaunchAgent

How it behaves:
- It runs in the background (no Terminal window). What it prints goes to ~/Assistant/jarvis-login.log.
- If it crashes, macOS starts it again after 10 seconds. If you stop it on purpose ("shut down", or a Jarvis you
  start in Terminal takes over), it stays stopped until your next login, so the two never fight over the mic.
- It uses Jarvis.app when you've built it (python setup.py py2app -A), so macOS asks for the microphone under
  the name Jarvis; otherwise it runs this project's Python.

This module only changes anything when you run one of those commands; Jarvis never installs it by itself."""
from __future__ import annotations

import os
import plistlib
import subprocess
import sys
from pathlib import Path

from . import config

LABEL = "local.jarvis.assistant"
LAUNCHD_ENV = "JARVIS_LAUNCHD"      # set for the copy that launchd starts, so it knows it has no Terminal


def plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{LABEL}.plist"


def project_dir() -> Path:
    return Path(__file__).resolve().parent.parent


def log_path() -> Path:
    return config.HOME / "jarvis-login.log"


def started_by_login() -> bool:
    return os.environ.get(LAUNCHD_ENV) == "1"


def program() -> list:
    app = project_dir() / "dist" / "Jarvis.app" / "Contents" / "MacOS" / "Jarvis"
    if app.exists():
        return [str(app)]
    return [sys.executable, "-m", "assistant"]


def agent() -> dict:
    """The LaunchAgent: start at login, start again only after a crash (a clean stop stays stopped)."""
    return {
        "Label": LABEL,
        "ProgramArguments": program(),
        "WorkingDirectory": str(project_dir()),          # where .env is
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},           # crashed (non-zero exit or killed): start again
        "ThrottleInterval": 10,
        "ProcessType": "Interactive",                     # it's a voice assistant: don't let macOS slow it down
        "EnvironmentVariables": {
            LAUNCHD_ENV: "1",
            "PYTHONUNBUFFERED": "1",
            "PATH": os.environ.get("PATH", "/usr/bin:/bin:/usr/sbin:/sbin"),
        },
        "StandardOutPath": str(log_path()),
        "StandardErrorPath": str(log_path()),
    }


def _domain() -> str:
    return f"gui/{os.getuid()}"


def _launchctl(*args, run=subprocess.run):
    return run(["launchctl", *args], capture_output=True, text=True, timeout=20)


def install(run=subprocess.run) -> str:
    """Write the LaunchAgent and load it (which starts Jarvis now). Returns what happened, in words."""
    path = plist_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    config.HOME.mkdir(parents=True, exist_ok=True)
    _launchctl("bootout", _domain(), str(path), run=run)        # an older version of it: replace it
    with open(path, "wb") as f:
        plistlib.dump(agent(), f)
    r = _launchctl("bootstrap", _domain(), str(path), run=run)
    if r.returncode != 0:
        return (f"I wrote {path} but macOS didn't load it ({(r.stderr or r.stdout).strip()[:160]}). "
                f"It will still start at your next login.")
    how = "Jarvis.app" if program()[0].endswith("/Jarvis") else "this project's Python"
    return (f"Jarvis now starts when you log in and starts again if it crashes (using {how}). It's starting in the "
            f"background now; its log is {log_path()}. Turn it off with: python -m assistant --autostart off")


def remove(run=subprocess.run) -> str:
    path = plist_path()
    _launchctl("bootout", _domain(), str(path), run=run)
    if path.exists():
        path.unlink()
        return "Jarvis no longer starts at login (I stopped the background copy and removed the LaunchAgent)."
    return "Jarvis wasn't set to start at login, so there was nothing to remove."


def status(run=subprocess.run) -> str:
    path = plist_path()
    if not path.exists():
        return "Off: Jarvis doesn't start at login. Turn it on with: python -m assistant --autostart on"
    r = _launchctl("print", f"{_domain()}/{LABEL}", run=run)
    pid = next((ln.split("=", 1)[1].strip() for ln in (r.stdout or "").splitlines() if ln.strip().startswith("pid =")), "")
    running = f"running now as process {pid}" if pid else "not running right now (it starts at your next login)"
    return f"On: Jarvis starts at login and after a crash; {running}. Log: {log_path()}"


def is_ours(text: str) -> bool:
    """True for our own LaunchAgent (so the doctor doesn't call it a stray copy)."""
    return LABEL in str(text)


def main(arg: str) -> int:
    from . import macos
    if not macos.IS_MAC:
        print("Starting at login uses macOS's launchd, so it only works on a Mac.")
        return 1
    arg = (arg or "status").lower()
    if arg in ("on", "install", "enable"):
        print(install())
    elif arg in ("off", "remove", "disable", "uninstall"):
        print(remove())
    else:
        print(status())
    return 0
