"""Jarvis's own pointer on screen, so you can watch where it acts, one step at a time, as Freefall shows its work.

When Jarvis types a search into Chrome, the pointer glides to the address bar first and the label shows what it
is typing; when it opens a page to read, the pointer goes to the page with "Reading <site>"; every step it starts
shows in the label too. It is drawn by a small helper (mac_audio/JarvisPointer.swift, built on your Mac with
Apple's swiftc the first time) on a see-through layer above everything that clicks pass through. Your own mouse
is never moved.

If the helper can't be built or started (not a Mac, no Swift compiler), nothing is drawn and nothing else changes.
SHOW_POINTER=0 turns it off."""
from __future__ import annotations

import logging
import os
import select
import shutil
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from . import config, macos

log = logging.getLogger("pointer")

SOURCE = Path(__file__).parent / "mac_audio" / "JarvisPointer.swift"

_lock = threading.Lock()
_state = {"proc": None, "starting": False, "failed": "", "at": None}

# Where the focused box is (Chrome's address bar right after a new tab, WhatsApp's message box), or else the front
# window, from System Events. Needs the same Accessibility permission that typing already needs.
_WHERE = """on run argv
  set p to item 1 of argv
  tell application "System Events" to tell process p
    try
      set f to value of attribute "AXFocusedUIElement"
      set {x, y} to position of f
      set {w, h} to size of f
      return "F " & x & " " & y & " " & w & " " & h
    end try
    set {x, y} to position of front window
    set {w, h} to size of front window
    return "W " & x & " " & y & " " & w & " " & h
  end tell
end run"""


def binary_path() -> Path:
    return config.HOME / "bin" / "jarvis-pointer"


def enabled() -> bool:
    return macos.IS_MAC and config.SHOW_POINTER


def build(force: bool = False) -> tuple:
    """(path to the helper, "") once it's built, or (None, why not). Rebuilds when the Swift source is newer."""
    if not macos.IS_MAC:
        return None, "the on-screen pointer is drawn with macOS's own windows, so it only works on a Mac"
    out = binary_path()
    try:
        if not force and out.exists() and out.stat().st_mtime >= SOURCE.stat().st_mtime:
            return out, ""
    except OSError:
        pass
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None, ("Apple's Swift compiler isn't installed, so I can't build the on-screen pointer. "
                      "Install it once with: xcode-select --install")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".building")
    try:
        r = subprocess.run([swiftc, "-O", "-o", str(tmp), str(SOURCE)], capture_output=True, text=True, timeout=600)
    except Exception as e:
        return None, f"building the on-screen pointer failed ({type(e).__name__}: {e})"
    if r.returncode != 0:
        errors = [ln for ln in (r.stderr or r.stdout).splitlines() if "error:" in ln.lower()]
        first = errors[0] if errors else (r.stderr or "")[:200]
        more = f" (and {len(errors) - 1} more)" if len(errors) > 1 else ""
        return None, f"building the on-screen pointer failed: {first.strip()[:240]}{more}"
    os.replace(tmp, out)
    return out, ""


def _start():
    """Build (the first time) and start the helper, in the background so no action waits on swiftc."""
    try:
        path, why = build()
        if path is None:
            raise RuntimeError(why)
        proc = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                text=True, bufsize=1)
        ready, _, _ = select.select([proc.stdout], [], [], 10)
        first = proc.stdout.readline().strip() if ready else ""
        if first != "READY":
            proc.kill()
            raise RuntimeError(first[6:] if first.startswith("ERROR ") else "it didn't start")
        with _lock:
            _state["proc"] = proc
    except Exception as e:
        _state["failed"] = str(e)
        log.info(f"on-screen pointer off: {e}")
        print(f"(The on-screen pointer is off: {e}. Everything else works as before.)")
    finally:
        _state["starting"] = False


def warm():
    """Start building and launching the helper now, so the pointer is there by the first action."""
    if not enabled() or _state["failed"]:
        return
    with _lock:
        if _state["starting"] or (_state["proc"] is not None and _state["proc"].poll() is None):
            return
        _state["starting"] = True
    threading.Thread(target=_start, daemon=True, name="pointer-start").start()


def _send(line: str) -> bool:
    """One command to the helper. False (and nothing drawn) when it isn't running yet or can't run."""
    if not enabled() or _state["failed"]:
        return False
    proc = _state["proc"]
    if proc is None or proc.poll() is not None:
        _state["proc"] = None
        warm()                                       # not up yet (or it stopped): start it for next time
        return False
    try:
        with _lock:
            proc.stdin.write(" ".join(line.split()) + "\n")
            proc.stdin.flush()
        return True
    except (OSError, ValueError):
        _state["proc"] = None
        return False


def _label(text: str) -> str:
    return " ".join(str(text or "").split())[:120]


def go(x: float, y: float, label: str = "") -> bool:
    _state["at"] = (x, y)
    return _send(f"go {x:.0f} {y:.0f} {_label(label)}")


def tap(x: float, y: float, label: str = "") -> bool:
    _state["at"] = (x, y)
    return _send(f"tap {x:.0f} {y:.0f} {_label(label)}")


def say(label: str) -> bool:
    return _send(f"say {_label(label)}")


def hide() -> bool:
    return _send("hide")


def running() -> bool:
    proc = _state["proc"]
    return enabled() and proc is not None and proc.poll() is None


def where(process: str) -> Optional[tuple]:
    """("F" or "W", x, y, w, h): the focused box in `process`, or its front window. None when it can't be read."""
    if not enabled() or not process:
        return None
    try:
        parts = macos.osascript(_WHERE, process, timeout=4).replace(",", ".").split()
        if len(parts) != 5 or parts[0] not in ("F", "W"):
            return None
        return (parts[0], *[float(v) for v in parts[1:]])
    except Exception:
        return None


def spot(found: Optional[tuple], aim: str = "center") -> Optional[tuple]:
    """The point to aim at in what where() found. aim: center, address (a browser's address bar), page (the page's
    text, top left), bottom (a chat's message box)."""
    if not found:
        return None
    kind, x, y, w, h = found
    if kind == "F" and aim in ("address", "focus", "bottom"):
        return x + min(w / 2, 120), y + h / 2        # the box being typed in: near where the words go
    if aim == "address":
        return x + min(w * 0.3, 320), y + 58
    if aim == "page":
        return x + min(w * 0.3, 360), y + min(h * 0.3, 260)
    if aim == "bottom":
        return x + w * 0.62, y + h - 36
    return x + w / 2, y + h / 2


def point_at(process: str, label: str, aim: str = "center", press: bool = False, settle: float = 0.35) -> bool:
    """Glide to the spot in `process` (see spot()) with a label; a ring there too when `press`. Waits `settle`
    seconds so the pointer has arrived before the action it shows. False when nothing was drawn."""
    if not running():                                # not drawn (yet): don't spend time asking where things are
        warm()
        return False
    target = spot(where(process), aim)
    if target is None:
        return say(label)
    shown = (tap if press else go)(*target, label)
    if shown and settle:
        time.sleep(settle)
    return shown
