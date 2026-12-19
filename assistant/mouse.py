"""Jarvis's hands for screen control: the real mouse moves, clicks, drags and scrolls (mac_audio/JarvisInput.swift,
built on your Mac with Apple's swiftc the first time, like the push-to-talk and pointer helpers).

Points are in macOS points from the top-left of the main display. `at(x, y)` says what is there (button title and
description from the Accessibility tree) so the safety gate can ask before a click on Send, Delete or Pay.
Clicking needs Accessibility for the app that runs Jarvis (Terminal), the same permission typing already needs."""
from __future__ import annotations

import logging
import os
import select
import shutil
import subprocess
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from . import config, macos

log = logging.getLogger("mouse")
SOURCE = Path(__file__).parent / "mac_audio" / "JarvisInput.swift"

_lock = threading.Lock()
_state = {"proc": None, "size": None, "trusted": False, "recording": False, "failed": ""}


class MouseError(RuntimeError):
    pass


@dataclass
class Under:
    """What the Accessibility tree says is at a point."""
    role: str = ""
    title: str = ""
    description: str = ""

    def words(self) -> str:
        return " ".join(w for w in (self.title, self.description) if w)


def binary_path() -> Path:
    return config.HOME / "bin" / "jarvis-input"


def build(force: bool = False) -> tuple:
    if not macos.IS_MAC:
        return None, "screen control moves the Mac's own mouse, so it only works on a Mac"
    out = binary_path()
    try:
        if not force and out.exists() and out.stat().st_mtime >= SOURCE.stat().st_mtime:
            return out, ""
    except OSError:
        pass
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None, "Apple's Swift compiler isn't installed. Install it once with: xcode-select --install"
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".building")
    try:
        r = subprocess.run([swiftc, "-O", "-o", str(tmp), str(SOURCE)], capture_output=True, text=True, timeout=600)
    except Exception as e:
        return None, f"building the mouse helper failed ({type(e).__name__}: {e})"
    if r.returncode != 0:
        errors = [ln for ln in (r.stderr or r.stdout).splitlines() if "error:" in ln.lower()]
        first = errors[0] if errors else (r.stderr or "")[:200]
        return None, f"building the mouse helper failed: {first.strip()[:240]}"
    os.replace(tmp, out)
    return out, ""


def _proc():
    """The running helper, started (and built) on first use."""
    p = _state["proc"]
    if p is not None and p.poll() is None:
        return p
    if _state["failed"]:
        raise MouseError(_state["failed"])
    path, why = build()
    if path is None:
        _state["failed"] = why
        raise MouseError(why)
    p = subprocess.Popen([str(path)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                         text=True, bufsize=1)
    ready, _, _ = select.select([p.stdout], [], [], 10)
    first = p.stdout.readline().split() if ready else []
    if len(first) < 4 or first[0] != "READY":
        p.kill()
        raise MouseError("the mouse helper didn't start")
    _state.update(proc=p, size=(int(first[1]), int(first[2])), trusted=first[3] == "1",
                  recording=len(first) > 4 and first[4] == "1")
    return p


def _send(line: str, timeout: float = 10) -> str:
    with _lock:
        p = _proc()
        try:
            p.stdin.write(line + "\n")
            p.stdin.flush()
            ready, _, _ = select.select([p.stdout], [], [], timeout)
            answer = p.stdout.readline().rstrip("\n") if ready else ""
        except (OSError, ValueError) as e:
            _state["proc"] = None
            raise MouseError(f"the mouse helper stopped ({e})") from e
    if not answer:
        _state["proc"] = None
        raise MouseError("the mouse helper didn't answer")
    if answer.startswith("ERR"):
        raise MouseError(answer[4:])
    return answer


def screen_size() -> tuple:
    """(width, height) of the main display in points."""
    _proc()
    return _state["size"]


def trusted() -> bool:
    _proc()
    return _state["trusted"]


def can_record_screen() -> bool:
    """Whether macOS lets Jarvis see other apps' windows (Screen Recording for Terminal)."""
    _proc()
    return _state["recording"]


def at(x: float, y: float) -> Under:
    try:
        ans = _send(f"at {x:.0f} {y:.0f}")
    except MouseError:
        return Under()
    parts = [s.strip() for s in ans[3:].split("|")] + ["", "", ""]
    return Under(parts[0], parts[1], parts[2])


@dataclass
class Found:
    x: float            # the element's centre, in points
    y: float
    role: str
    title: str
    description: str

    def words(self) -> str:
        return " ".join(w for w in (self.title, self.description) if w)


def find(name: str) -> Optional[Found]:
    """The front app's button, link, tab or menu item (or text) best matching `name`, from the Accessibility tree."""
    ans = _send("find " + " ".join(str(name).split())[:120], timeout=15)
    if not ans.startswith("FOUND "):
        return None
    head, _, tail = ans[6:].partition(" ")
    nums = (head + " " + tail).split(" ", 4)
    try:
        x, y, w, h = (float(n) for n in nums[:4])
    except ValueError:
        return None
    parts = [p.strip() for p in nums[4].split("|")] + ["", "", ""]
    return Found(x + w / 2, y + h / 2, parts[0], parts[1], parts[2])


def move(x: float, y: float) -> None:
    _send(f"move {x:.0f} {y:.0f}")


def click(x: float, y: float, button: str = "left", count: int = 1) -> None:
    _send(f"click {x:.0f} {y:.0f} {button} {int(count)}")


def drag(x1: float, y1: float, x2: float, y2: float) -> None:
    _send(f"drag {x1:.0f} {y1:.0f} {x2:.0f} {y2:.0f}")


def scroll(x: float, y: float, dx: int, dy: int) -> None:
    _send(f"scroll {x:.0f} {y:.0f} {int(dx)} {int(dy)}")


def stop() -> None:
    p: Optional[subprocess.Popen] = _state["proc"]
    _state["proc"] = None
    if p is not None and p.poll() is None:
        try:
            p.stdin.close()
            p.wait(2)
        except Exception:
            p.kill()
