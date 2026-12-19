"""Screenshots of the main display for Gemini, the way Freefall sends the screen: a JPEG, its longest side at most
1280 pixels, taken with macOS's own `screencapture` (no sound, no shadow) and resized with `sips`.

Seeing other apps' windows needs Screen Recording for the app that runs Jarvis (System Settings > Privacy & Security
> Screen & System Audio Recording > Terminal). Without it macOS returns only the desktop picture."""
from __future__ import annotations

import hashlib
import os
import subprocess
import tempfile
from dataclasses import dataclass
from typing import Optional

from . import macos

MAX_SIDE = 1280
SCREEN_RECORDING_HOW = ("allow Terminal in System Settings > Privacy & Security > Screen & System Audio Recording, "
                        "then quit Terminal and open it again")


@dataclass
class Shot:
    jpeg: bytes
    width: int          # pixels in the picture
    height: int

    @property
    def digest(self) -> str:
        return hashlib.sha1(self.jpeg).hexdigest()


def _size(path: str) -> tuple:
    out = subprocess.run(["sips", "-g", "pixelWidth", "-g", "pixelHeight", path], capture_output=True, text=True,
                         timeout=10).stdout
    w = h = 0
    for line in out.splitlines():
        line = line.strip()
        if line.startswith("pixelWidth:"):
            w = int(line.split(":")[1])
        elif line.startswith("pixelHeight:"):
            h = int(line.split(":")[1])
    return w, h


def capture(max_side: int = MAX_SIDE) -> Optional[Shot]:
    """The main display now, or None when it can't be taken (not a Mac, or screencapture failed)."""
    if not macos.IS_MAC:
        return None
    fd, path = tempfile.mkstemp(prefix="jarvis-screen-", suffix=".jpg")
    os.close(fd)
    try:
        r = subprocess.run(["screencapture", "-x", "-m", "-t", "jpg", path], capture_output=True, timeout=15)
        if r.returncode != 0 or os.path.getsize(path) == 0:
            return None
        subprocess.run(["sips", "-Z", str(max_side), "-s", "formatOptions", "70", path], capture_output=True,
                       timeout=15)
        w, h = _size(path)
        with open(path, "rb") as f:
            data = f.read()
        return Shot(data, w, h) if data and w and h else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def grid_to_points(gx: float, gy: float, size: tuple) -> tuple:
    """A point on Gemini's 0-1000 grid over the screenshot to macOS points on the main display."""
    w, h = size
    gx, gy = min(max(gx, 0), 1000), min(max(gy, 0), 1000)
    return round(gx * w / 1000), round(gy * h / 1000)
