"""Thin wrappers around macOS features (AppleScript, notifications, speech). Degrades to prints elsewhere."""
import subprocess
import sys

IS_MAC = sys.platform == "darwin"


def osascript(script: str, *args: str, timeout: int = 30) -> str:
    """Run AppleScript. Arguments are passed via argv, never string-built, so text can't inject script."""
    if not IS_MAC:
        raise RuntimeError("AppleScript is only available on macOS.")
    r = subprocess.run(["osascript", "-e", script, *args], capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0:
        raise RuntimeError(r.stderr.strip() or "osascript failed")
    return r.stdout.strip()


def input_volume():
    """The Mac's microphone level (System Settings > Sound > Input > Input volume), 0 to 100, or None if unknown.
    Only reads it: changing it is the user's choice."""
    if not IS_MAC:
        return None
    try:
        out = osascript("input volume of (get volume settings)", timeout=5)
        return int(float(out)) if out and out != "missing value" else None
    except Exception:
        return None


_AX = {"at": 0.0, "ok": True}


def accessibility_ok(max_age: float = 10.0) -> bool:
    """Can Jarvis press keys and type in other apps? macOS only allows it when the app Jarvis runs from (Terminal, or
    Jarvis.app at login) is on in System Settings > Privacy & Security > Accessibility. Reading this needs no
    permission. True when it can't be checked, so a check that fails never blocks anything by itself."""
    import time
    if not IS_MAC:
        return True
    if time.time() - _AX["at"] < max_age:
        return _AX["ok"]
    try:
        ok = osascript('tell application "System Events" to get UI elements enabled', timeout=10).strip().lower() != "false"
    except Exception:
        ok = True
    _AX.update(at=time.time(), ok=ok)
    return ok


ACCESSIBILITY_HOW = ("macOS needs Accessibility turned on for Terminal: System Settings, Privacy and Security, "
                     "Accessibility, switch on Terminal, then restart Terminal and me")


def notification(title: str, message: str) -> None:
    if not IS_MAC:
        print(f"[notification] {title}: {message}")
        return
    try:
        osascript(
            "on run argv\n display notification (item 2 of argv) with title (item 1 of argv)\nend run",
            title, message[:200],
        )
    except Exception:
        pass


def say(text: str, voice: str = "Samantha") -> None:
    if not IS_MAC:
        print(f"[say] {text}")
        return
    subprocess.run(["say", "-v", voice, text])
