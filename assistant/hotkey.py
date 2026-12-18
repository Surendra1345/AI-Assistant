"""Push to talk: hold one keyboard shortcut (Control+Space unless PTT_KEY says otherwise) and talk; let go and
Jarvis answers. No wake word, and no guessing when you started or stopped talking, so a quiet microphone or a
noisy room can't cut you off or make Jarvis miss the start.

    PUSH_TO_TALK=on      hold the shortcut OR say the wake word (both work; the default)
    PUSH_TO_TALK=only    the microphone is only open while you hold the shortcut
    PUSH_TO_TALK=off     wake word only
    PTT_KEY=ctrl+space   any key plus modifiers: ctrl, option (alt), shift, cmd. e.g. option+space, f5, cmd+shift+j
                         Left empty: Control+Space, or Control+Shift+Space when macOS uses Control+Space to switch
                         the keyboard language on this Mac (as Freefall does).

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


# ---------------------------------------------------------------- which shortcut (Freefall's rule, MIT License)
# With more than one keyboard input source, macOS switches the source on Control+Space (and Control+Option+Space)
# and never passes the key to us: holding it changes the keyboard language instead of talking. Freefall then uses
# Control+Shift+Space instead; so do we, unless PTT_KEY names a shortcut.
DEFAULT_COMBO = "ctrl+space"
FALLBACK_COMBO = "ctrl+shift+space"
_NS_FLAGS = {0x20000: MODIFIERS["shift"], 0x40000: MODIFIERS["control"], 0x80000: MODIFIERS["option"],
             0x100000: MODIFIERS["cmd"]}


def _defaults(domain: str):
    """A macOS preferences domain as a dict, or None if it can't be read."""
    import plistlib
    try:
        r = subprocess.run(["defaults", "export", domain, "-"], capture_output=True, timeout=5)
        return plistlib.loads(r.stdout) if r.returncode == 0 and r.stdout else None
    except Exception:
        return None


def input_source_shortcuts(symbolic: dict | None) -> list:
    """(key code, Carbon modifiers) of the enabled input-source shortcuts (60 = previous, 61 = next source).
    A Mac that never changed them has no entry, and then the macOS defaults apply."""
    defaults = [("60", (49, MODIFIERS["control"])), ("61", (49, MODIFIERS["control"] | MODIFIERS["option"]))]
    out = []
    for sid, default in defaults:
        entry = (symbolic or {}).get(sid)
        if not isinstance(entry, dict):
            out.append(default)
            continue
        if not entry.get("enabled"):
            continue
        params = ((entry.get("value") or {}).get("parameters")) or []
        if len(params) < 3:
            out.append(default)
            continue
        mods = sum(bit for flag, bit in _NS_FLAGS.items() if int(params[2]) & flag)
        out.append((int(params[1]), mods))
    return out


def keyboard_sources(enabled: list | None) -> int:
    """Keyboard layouts and input methods turned on (the emoji palette and press-and-hold don't count)."""
    return sum(1 for s in (enabled or []) if isinstance(s, dict) and s.get("InputSourceKind") != "Non Keyboard Input Method")


def macos_holds(sc: Shortcut, symbolic=None, enabled=None, read=None) -> bool:
    """True when macOS acts on this shortcut itself (it switches the keyboard language), so we'd never see it."""
    if read is None and not macos.IS_MAC:
        return False
    read = read or _defaults
    if symbolic is None:
        symbolic = (read("com.apple.symbolichotkeys") or {}).get("AppleSymbolicHotKeys")
    if enabled is None:
        enabled = (read("com.apple.HIToolbox") or {}).get("AppleEnabledInputSources")
    return keyboard_sources(enabled) > 1 and (sc.key_code, sc.modifiers) in input_source_shortcuts(symbolic)


def combo(read=None) -> str:
    """The shortcut to use: PTT_KEY if set, else Control+Space unless macOS holds it on this Mac."""
    if config.PTT_KEY:
        return config.PTT_KEY
    return FALLBACK_COMBO if macos_holds(parse(DEFAULT_COMBO), read=read) else DEFAULT_COMBO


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
    # Push to talk is on by default, so this runs at a normal start: say why it's pausing (it takes a little while,
    # once, and again only after an update changes the helper).
    print("Setting up push to talk (once; this takes a few seconds)...", flush=True)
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
    chosen = combo()
    print(f"Push to talk test for {chosen!r}. Press and hold it, let go, a few times. Ctrl+C to finish.")
    hk = Hotkey(chosen, lambda: print("  pressed: Jarvis would listen now", flush=True),
                lambda: print("  released: Jarvis would answer now", flush=True))
    why = hk.start()
    if why:
        print(f"It doesn't work yet: {why}")
        return 1
    print(f"Ready: hold {hk.shortcut.display}.")
    if config.PTT_KEY and macos_holds(hk.shortcut):
        print(f"  macOS uses {hk.shortcut.display} to switch keyboard language on this Mac, so holding it may do that\n"
              "  instead. Remove PTT_KEY from .env to use Control+Shift+Space, or turn off 'Select the previous input\n"
              "  source' in System Settings > Keyboard > Keyboard Shortcuts > Input Sources.")
    elif not config.PTT_KEY and hk.shortcut.display != "Control+Space":
        print("  (Control+Shift+Space, because macOS uses Control+Space to switch keyboard language on this Mac.)")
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
