"""Start Jarvis when you log in, and start it again if it crashes. Off until you turn it on:

    python -m assistant --autostart on       # install the LaunchAgent and start Jarvis in the background now
    python -m assistant --autostart status   # is it installed, and is it running?
    python -m assistant --autostart off      # stop it and remove the LaunchAgent (and any other one that starts Jarvis)

How it behaves:
- It runs in the background (no Terminal window). What it prints goes to ~/Assistant/jarvis-login.log.
- If it crashes, macOS starts it again after 10 seconds. If you stop it on purpose ("shut down"), it stays stopped
  until your next login. When you start Jarvis in Terminal, the background copy steps aside (launchctl bootout, which
  macOS can't restart) until your next login, so the two never fight over the mic.
- Only one thing should start Jarvis. A LaunchAgent you made yourself for it (any plist in ~/Library/LaunchAgents
  that runs this project) is moved to ~/Assistant/old-launchagents by --autostart on and --autostart off, so you
  can put it back if you want it.
- It uses Jarvis.app when you've built it (python setup.py py2app -A), so macOS asks for the microphone under
  the name Jarvis; otherwise it runs this project's Python.

This module only changes anything when you run one of those commands; Jarvis never installs it by itself."""
from __future__ import annotations

import os
import plistlib
import re
import shutil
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
    extra = _retire_others(run)                                  # two LaunchAgents = two copies fighting
    _launchctl("bootout", _domain(), str(path), run=run)        # an older version of it: replace it
    with open(path, "wb") as f:
        plistlib.dump(agent(), f)
    r = _launchctl("bootstrap", _domain(), str(path), run=run)
    if r.returncode != 0:
        return (f"I wrote {path} but macOS didn't load it ({(r.stderr or r.stdout).strip()[:160]}). "
                f"It will still start at your next login.{extra}")
    how = "Jarvis.app" if program()[0].endswith("/Jarvis") else "this project's Python"
    return (f"Jarvis now starts when you log in and starts again if it crashes (using {how}). It's starting in the "
            f"background now; its log is {log_path()}. Turn it off with: python -m assistant --autostart off.{extra}")


def remove(run=subprocess.run) -> str:
    """Turn off every LaunchAgent that starts Jarvis: ours is deleted, any other one is moved aside."""
    path = plist_path()
    _launchctl("bootout", _domain(), str(path), run=run)
    extra = _retire_others(run).strip()
    if path.exists():
        path.unlink()
        return ("Jarvis no longer starts at login (I stopped the background copy and removed the LaunchAgent)."
                + (" " + extra if extra else ""))
    if extra:
        return "Jarvis no longer starts by itself." + " " + extra.replace("I also turned off", "I turned off")
    return "Jarvis wasn't set to start at login, so there was nothing to remove."


def status(run=subprocess.run) -> str:
    path = plist_path()
    if not path.exists():
        return "Off: Jarvis doesn't start at login. Turn it on with: python -m assistant --autostart on"
    r = _launchctl("print", f"{_domain()}/{LABEL}", run=run)
    pid = next((ln.split("=", 1)[1].strip() for ln in (r.stdout or "").splitlines() if ln.strip().startswith("pid =")), "")
    running = f"running now as process {pid}" if pid else "not running right now (it starts at your next login)"
    return f"On: Jarvis starts at login and after a crash; {running}. Log: {log_path()}"


# ---------------------------------------------------------------- every LaunchAgent that starts Jarvis

def _runs_jarvis(d: dict, name: str) -> bool:
    from .lifecycle import _JARVIS_WORDS
    words = " ".join([str(d.get("Program", ""))] + [str(a) for a in d.get("ProgramArguments", []) or []])
    return bool(_JARVIS_WORDS.search(words) or re.search(r"jarvis", name, re.I))


def jarvis_agents() -> list:
    """[(plist path, label)] of every LaunchAgent in ~/Library/LaunchAgents that starts Jarvis, ours included."""
    found = []
    try:
        plists = sorted(plist_path().parent.glob("*.plist"))
    except OSError:
        return found
    for p in plists:
        try:
            with open(p, "rb") as f:
                d = plistlib.load(f)
        except Exception:
            continue
        if isinstance(d, dict) and _runs_jarvis(d, p.name):
            found.append((p, str(d.get("Label") or p.stem)))
    return found


def job_pid(label: str, run=subprocess.run):
    """The process id launchd has for a loaded job, or None (not loaded, or loaded but not running)."""
    try:
        r = _launchctl("print", f"{_domain()}/{label}", run=run)
    except Exception:
        return None
    for ln in (r.stdout or "").splitlines():
        if ln.strip().startswith("pid ="):
            try:
                return int(ln.split("=", 1)[1].strip())
            except ValueError:
                return None
    return None


def step_aside(run=subprocess.run) -> list:
    """Unload every Jarvis LaunchAgent whose copy is running now: [(label, pid)]. Called when you start Jarvis in
    Terminal. A plain kill isn't enough: with KeepAlive, macOS starts the background copy again within seconds and
    the two keep pushing each other off the mic. bootout stops it and leaves it stopped until your next login (the
    plist stays where it is)."""
    stepped = []
    for path, label in jarvis_agents():
        pid = job_pid(label, run=run)
        if pid and pid != os.getpid():
            _launchctl("bootout", f"{_domain()}/{label}", run=run)
            stepped.append((label, pid))
    return stepped


def others() -> list:
    """Jarvis LaunchAgents that aren't ours: [(path, label)]."""
    return [(p, label) for p, label in jarvis_agents() if label != LABEL and p != plist_path()]


def retire(path: Path, label: str, run=subprocess.run) -> Path:
    """Stop a LaunchAgent and move its plist to ~/Assistant/old-launchagents (kept, so it can be put back)."""
    _launchctl("bootout", f"{_domain()}/{label}", run=run)
    keep = config.HOME / "old-launchagents"
    keep.mkdir(parents=True, exist_ok=True)
    dest = keep / path.name
    n = 1
    while dest.exists():
        dest, n = keep / f"{path.stem}.{n}{path.suffix}", n + 1
    shutil.move(str(path), str(dest))
    return dest


def _retire_others(run) -> str:
    moved = []
    for path, label in others():
        try:
            moved.append(f"{path.name} (now in {retire(path, label, run=run).parent})")
        except OSError as e:
            moved.append(f"{path.name} (couldn't move it: {e}; remove it with: rm \"{path}\")")
    if not moved:
        return ""
    return (" I also turned off the other LaunchAgent that started Jarvis, so only one copy starts: "
            + "; ".join(moved) + ".")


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
