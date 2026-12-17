"""Push to talk: hold one keyboard shortcut (Control+Space unless PTT_KEY says otherwise) and talk; let go and
Jarvis answers. No wake word, and no guessing when you started or stopped talking, so a quiet microphone or a
noisy room can't cut you off or make Jarvis miss the start.

    PUSH_TO_TALK=on      hold the shortcut OR say the wake word (both work)
    PUSH_TO_TALK=only    the microphone is only open while you hold the shortcut
    PUSH_TO_TALK=off     as before (the default)
    PTT_KEY=ctrl+space   any key plus modifiers: ctrl, option (alt), shift, cmd. e.g. option+space, f5, cmd+shift+j

On a Mac the shortcut is watched by a small helper (mac_audio/JarvisHotkey.swift, built with Apple's swiftc the
first time, like the echo cancelling helper). It uses macOS's own hotkey registration, which only ever sees this
one shortcut: no Accessibility or Input Monitoring permission is needed, and it can't see anything else you type.

    python -m assistant --ptt-test     shows "pressed" / "released" as you use the shortcut, to check it works
"""
from __future__ import annotations

import logging
import os
import queue
import shutil
import subprocess
import threading
from pathlib import Path

from . import config, macos

log = logging.getLogger("hotkey")

SOURCE = Path(__file__).parent / "mac_audio" / "JarvisHotkey.swift"

# macOS virtual key codes (the same table Freefall uses, MIT License).
KEYS = {
    "a": 0, "s": 1, "d": 2, "f": 3, "h": 4, "g": 5, "z": 6, "x": 7, "c": 8, "v": 9,
    "b": 11, "q": 12, "w": 13, "e": 14, "r": 15, "y": 16, "t": 17, "o": 31, "u": 32,
    "i": 34, "p": 35, "l": 37, "j": 38, "k": 40, "n": 45, "m": 46,
    "1": 18, "2": 19, "3": 20, "4": 21, "6": 22, "5": 23, "9": 25, "7": 26, "8": 28, "0": 29,
    "=": 24, "-": 27, "]": 30, "[": 33, "'": 39, ";": 41, "\\": 42, ",": 43, "/": 44, ".": 47, "`": 50,
    "return": 36, "tab": 48, "space": 49, "delete": 51, "escape": 53,
    "home": 115, "end": 119, "pageup": 116, "pagedown": 121, "left": 123, "right": 124, "down": 125, "up": 126,
    "f1": 122, "f2": 120, "f3": 99, "f4": 118, "f5": 96, "f6": 97, "f7": 98, "f8": 100,
    "f9": 101, "f10": 109, "f11": 103, "f12": 111,
}
# Carbon modifier bits (cmdKey, shiftKey, optionKey, controlKey).
MODIFIERS = {"cmd": 0x0100, "shift": 0x0200, "option": 0x0800, "control": 0x1000}
ALIASES = {
    "command": "cmd", "⌘": "cmd", "alt": "option", "opt": "option", "⌥": "option",
    "ctrl": "control", "ctl": "control", "⌃": "control", "⇧": "shift",
    "enter": "return", "esc": "escape", "spacebar": "space", "backspace": "delete",
}
SYMBOLS = {"control": "Control", "option": "Option", "shift": "Shift", "cmd": "Command"}


class Shortcut:
    def __init__(self, key_code: int, modifiers: int, display: str):
        self.key_code, self.modifiers, self.display = key_code, modifiers, display

    def __repr__(self):
        return f"Shortcut({self.display!r}, key={self.key_code}, mods={self.modifiers:#x})"


def parse(combo: str) -> Shortcut:
    """'ctrl+space' -> Shortcut. ValueError (with a message to show) for an unknown key or no main key."""
    parts = [p.strip().lower() for p in (combo or "").replace(" ", "").split("+")]
    if combo and combo.strip().endswith("++"):         # "cmd++": the plus key itself
        parts = parts[:-2] + ["="]
    mods, key, names = 0, None, []
    for p in parts:
        p = ALIASES.get(p, p)
        if not p:
            continue
        if p in MODIFIERS:
            mods |= MODIFIERS[p]
            names.append(SYMBOLS[p])
        elif p in KEYS:
            if key is not None:
                raise ValueError(f"'{combo}' has two main keys; use one key plus Control, Option, Shift or Command")
            key = p
        else:
            raise ValueError(f"'{p}' in PTT_KEY='{combo}' isn't a key I know (try ctrl+space, option+space or f5)")
    if key is None:
        raise ValueError(f"PTT_KEY='{combo}' has no main key: add one, e.g. ctrl+space")
    if not mods and len(key) == 1:
        raise ValueError(f"PTT_KEY='{combo}' would take the '{key}' key away from your typing everywhere: add ctrl, option or cmd")
    order = ["Control", "Option", "Shift", "Command"]
    names.sort(key=order.index)
    return Shortcut(KEYS[key], mods, "+".join(names + [key.capitalize() if len(key) > 1 else key.upper()]))


def binary_path() -> Path:
    return config.HOME / "bin" / "jarvis-hotkey"


def build(force: bool = False) -> tuple:
    """(path to the helper, "") once it's built, or (None, why not). Rebuilds when the Swift source is newer."""
    if not macos.IS_MAC:
        return None, "push to talk watches the shortcut with macOS's hotkey system, so it only works on a Mac"
    out = binary_path()
    try:
        if not force and out.exists() and out.stat().st_mtime >= SOURCE.stat().st_mtime:
            return out, ""
    except OSError:
        pass
    swiftc = shutil.which("swiftc")
    if not swiftc:
        return None, ("Apple's Swift compiler isn't installed, so I can't build the push to talk helper. "
                      "Install it once with: xcode-select --install")
    out.parent.mkdir(parents=True, exist_ok=True)
    tmp = out.with_name(out.name + ".building")
    try:
        r = subprocess.run([swiftc, "-O", "-o", str(tmp), str(SOURCE)], capture_output=True, text=True, timeout=600)
    except Exception as e:
        return None, f"building the push to talk helper failed ({type(e).__name__}: {e})"
    if r.returncode != 0:
        first = next((ln for ln in (r.stderr or r.stdout).splitlines() if "error" in ln.lower()), (r.stderr or "")[:200])
        return None, f"building the push to talk helper failed: {first.strip()[:240]}"
    os.replace(tmp, out)
    return out, ""


class Hotkey:
    """The running helper. on_down()/on_up() are called (from a reader thread) as the shortcut is pressed and let go.
    command: what to run instead of the built helper (tests use a stand-in script)."""

    def __init__(self, combo: str, on_down, on_up, command: list | None = None):
        self.combo = combo
        self.on_down, self.on_up = on_down, on_up
        self.command = command
        self.proc = None
        self.shortcut = None
        self.error = ""
        self.held = False

    def start(self, timeout: float = 10.0) -> str:
        """Start listening for the shortcut. Returns "" when it works, else why not (for the user)."""
        try:
            self.shortcut = parse(self.combo)
        except ValueError as e:
            self.error = str(e)
            return self.error
        cmd = self.command
        if cmd is None:
            path, why = build()
            if path is None:
                self.error = why
                return why
            cmd = [str(path), str(self.shortcut.key_code), str(self.shortcut.modifiers)]
        try:
            self.proc = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                         text=True, bufsize=1)
        except OSError as e:
            self.error = f"couldn't start the push to talk helper ({type(e).__name__}: {e})"
            return self.error
        first: queue.Queue = queue.Queue()
        threading.Thread(target=self._read, args=(first,), daemon=True, name="push to talk").start()
        try:
            line = first.get(timeout=timeout)
        except queue.Empty:
            line = "ERROR the push to talk helper didn't start in time"
        if line != "READY":
            self.error = (line[6:] if line.startswith("ERROR ") else line) or "the push to talk helper stopped at once"
            self.stop()
            return self.error
        log.info("push to talk ready on %s", self.shortcut.display)
        return ""

    def _read(self, first: queue.Queue):
        told = False
        for raw in self.proc.stdout:
            line = raw.strip()
            if not told:
                first.put(line)
                told = True
                continue
            if line == "DOWN" and not self.held:      # key repeat sends no second DOWN, but be safe
                self.held = True
                self._call(self.on_down)
            elif line == "UP" and self.held:
                self.held = False
                self._call(self.on_up)
            elif line.startswith("ERROR"):
                self.error = line[6:]
                log.warning("push to talk helper: %s", line)
        if not told:
            first.put("")
        if self.held:                                   # the helper died with the key down: don't record forever
            self.held = False
            self._call(self.on_up)

    @staticmethod
    def _call(fn):
        try:
            fn()
        except Exception:
            log.exception("push to talk callback failed")

    def alive(self) -> bool:
        return self.proc is not None and self.proc.poll() is None

    def stop(self):
        p, self.proc = self.proc, None
        if p is None:
            return
        try:
            p.stdin.close()                             # the helper exits when its stdin closes
        except Exception:
            pass
        try:
            p.wait(timeout=1)
        except Exception:
            p.terminate()


def main() -> int:
    """python -m assistant --ptt-test: check the shortcut works before relying on it."""
    import time
    combo = config.PTT_KEY
    print(f"Push to talk test for {combo!r}. Press and hold it, let go, a few times. Ctrl+C to finish.")
    hk = Hotkey(combo, lambda: print("  pressed: Jarvis would listen now", flush=True),
                lambda: print("  released: Jarvis would answer now", flush=True))
    why = hk.start()
    if why:
        print(f"It doesn't work yet: {why}")
        return 1
    print(f"Ready: hold {hk.shortcut.display}.")
    if hk.shortcut.display == "Control+Space":
        print("  (If nothing shows when you press it, macOS is using Control+Space to switch keyboard language. Turn off\n"
              "   'Select the previous input source' in System Settings > Keyboard > Keyboard Shortcuts > Input Sources,\n"
              "   or put PTT_KEY=ctrl+shift+space in .env.)")
    try:
        while hk.alive():
            time.sleep(0.2)
        print(f"The helper stopped: {hk.error or 'no reason given'}")
        return 1
    except KeyboardInterrupt:
        print("\nDone.")
        return 0
    finally:
        hk.stop()
