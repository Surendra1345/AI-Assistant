"""The command lines the brain writes, one per line, each run the moment it is complete (Freefall's way: the model
writes short commands instead of prose and calls, and nothing waits for the whole answer).

    say "text"                    say it out loud (and print it)
    open "Safari"                 open an app, a folder or a web address ("https://..." or "github.com")
    search "query" [on youtube]   type the search into the browser, letter by letter, like a person
    read "query" | read "https://..."
                                  open the best page in the browser and read it; its text comes back next turn
    whatsapp "Name" "message"     type a WhatsApp message to someone (asks first)
    whatsapp "Name"               open someone's WhatsApp chat, nothing typed
    type "text"                   type into the app in front
    press KEY[+KEY]               press a key or shortcut (cmd+t, return, escape)
    wait MS                       wait (at most 10 seconds)
    done "summary"                the request is finished
    click "Name"                  click a button, link, tab or menu item by its name in the app in front (no screenshot)
    screen "task"                 hand a job that needs seeing and clicking on the screen to screen control (Gemini)

Screen control (assistant/screen_brain.py) also writes mouse lines, on a 0-1000 grid over the screenshot it sees:

    click X Y ["label"] [right|middle] [x2|x3]
    double X Y ["label"]          move X Y          drag X1 Y1 X2 Y2 ["label"]
    scroll X Y DX DY              (DY > 0 scrolls down, by about that many pixels)

The grammar and the parser follow Freefall's (src/freefall/commands.py, https://github.com/walidboulanouar/freefall,
MIT License, Copyright (c) 2026 Freefall contributors): quoted strings with \\n and \\" escapes, list markers and code
fences ignored, anything that isn't a command kept as prose.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Optional, Union

MAX_TEXT = 2000
MAX_WAIT_MS = 10_000
SITES = ("google", "youtube", "maps", "amazon", "github")
KEYS = {"return", "enter", "escape", "esc", "tab", "space", "delete", "backspace", "up", "down", "left", "right",
        "home", "end", "pageup", "pagedown"} | {f"f{i}" for i in range(1, 13)}
MODIFIERS = {"cmd", "command", "ctrl", "control", "alt", "option", "opt", "shift", "fn"}
VERBS = {"say", "open", "search", "read", "whatsapp", "type", "press", "wait", "done", "screen"}
MOUSE_VERBS = {"click", "double", "move", "drag", "scroll"}
MAX_SCROLL = 5000
_NUM = r"-?\d+(?:\.\d+)?"


@dataclass
class Command:
    verb: str
    args: dict
    raw: str


@dataclass
class Rejected:
    raw: str
    reason: str


Parsed = Union[Command, Rejected]

_SMART = str.maketrans({"“": '"', "”": '"', "„": '"', "‘": "'", "’": "'"})
_PREFIX = re.compile(r"^\s*(?:[-*•>]+\s*|\d+[.)]\s+|`+)?")


def quote(text: str) -> str:
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'


def _strings(rest: str) -> Optional[list[str]]:
    """The quoted strings in `rest`, in order, with escapes undone; None if a quote is left open."""
    out, i, s = [], 0, rest.strip()
    while i < len(s):
        if s[i].isspace():
            i += 1
            continue
        if s[i] not in "\"'":
            return out if out else None
        q, i, buf = s[i], i + 1, []
        while i < len(s) and s[i] != q:
            if s[i] == "\\" and i + 1 < len(s):
                buf.append({"n": "\n", "t": "\t"}.get(s[i + 1], s[i + 1]))
                i += 2
                continue
            buf.append(s[i])
            i += 1
        if i >= len(s):
            return None                                   # cut off mid-string
        out.append("".join(buf))
        i += 1
    return out or None


def _tail(rest: str, strings: list[str]) -> str:
    """What follows the quoted strings (for `search "x" on youtube`)."""
    m = re.match(r'^\s*(?:(["\']).*?(?<!\\)\1\s*)+(.*)$', rest.strip(), re.S)
    return (m.group(2) if m else "").strip().lower()


def _mouse(verb: str, rest: str, s: str) -> Parsed:
    """click / double / move / drag / scroll, with points on the 0-1000 grid."""
    label = ""
    m = re.search(r'(["\'])(.*?)(?<!\\)\1', rest)
    if m:
        label = " ".join(m.group(2).split())
        rest = rest[:m.start()] + " " + rest[m.end():]
    words = rest.lower().replace(",", " ").split()
    nums = []
    while words and re.fullmatch(_NUM, words[0]):
        nums.append(float(words.pop(0)))
    need = {"click": 2, "double": 2, "move": 2, "drag": 4, "scroll": 4}[verb]
    if len(nums) < need:
        return Rejected(s, f"{verb} needs {need} numbers")
    pts = nums[:need] if verb != "scroll" else nums[:2]
    if any(not -5 <= n <= 1005 for n in pts):
        return Rejected(s, "points are on the 0-1000 grid")
    pts = [min(max(n, 0.0), 1000.0) for n in pts]
    if verb == "scroll":
        dx, dy = (max(-MAX_SCROLL, min(MAX_SCROLL, int(n))) for n in nums[2:4])
        return Command("scroll", {"x": pts[0], "y": pts[1], "dx": dx, "dy": dy}, s)
    if verb == "drag":
        return Command("drag", {"x1": pts[0], "y1": pts[1], "x2": pts[2], "y2": pts[3], "label": label}, s)
    if verb == "move":
        return Command("move", {"x": pts[0], "y": pts[1]}, s)
    button, count = "left", 2 if verb == "double" else 1
    for w in words:
        if w in ("left", "right", "middle"):
            button = w
        elif re.fullmatch(r"x?[123]x?", w):
            count = int(w.strip("x"))
        elif w not in ("click",):
            return Rejected(s, f"unknown click option {w!r}")
    return Command("click", {"x": pts[0], "y": pts[1], "button": button, "count": count, "label": label}, s)


def parse_line(line: str, screen: bool = False) -> Optional[Parsed]:
    """A Command, a Rejected (looked like a command but wasn't valid), or None (prose).
    screen: also take the mouse lines (only screen control, which sees the screen, writes them)."""
    s = _PREFIX.sub("", line.translate(_SMART).strip(), count=1).rstrip("`").strip()
    if not s:
        return None
    m = re.match(r"^([A-Za-z_]+)\b\s*(.*)$", s, re.S)
    if not m:
        return None
    verb, rest = m.group(1).lower(), m.group(2)
    verb = {"speak": "say", "reply": "say", "launch": "open", "google": "search", "browse": "read",
            "message": "whatsapp", "finish": "done", "key": "press", "doubleclick": "double",
            "double_click": "double", "rightclick": "click", "right_click": "click"}.get(verb, verb)
    if verb == "click" and not re.match(r"^\s*-?\d", rest):
        # click "Name": a button, link, tab or menu item found by its name in the app in front (the Accessibility
        # tree), so no screenshot is needed. Any brain may write it.
        names = _strings(rest)
        if not names or not names[0].strip():
            return Rejected(s, 'click needs "Name" or X Y')
        return Command("click", {"name": " ".join(names[0].split())[:120]}, s)
    if screen and verb in MOUSE_VERBS:
        if re.match(r"^(?:right_?click)\b", s, re.I):
            rest += " right"
        return _mouse(verb, rest, s)
    if verb not in VERBS:
        return None
    strings = _strings(rest)
    if verb == "press":
        combo = rest.strip().strip("\"'").lower().replace(" ", "")
        parts = [p for p in combo.split("+") if p]
        if not parts or any(p not in KEYS | MODIFIERS and not re.fullmatch(r"[a-z0-9=\-\[\],./;']", p) for p in parts):
            return Rejected(s, f"unknown key {combo!r}")
        return Command("press", {"keys": parts}, s)
    if verb == "wait":
        if not re.fullmatch(r"\d{1,6}", rest.strip()):
            return Rejected(s, "wait needs milliseconds")
        return Command("wait", {"ms": min(int(rest.strip()), MAX_WAIT_MS)}, s)
    if strings is None:
        if verb == "done" and not rest.strip():
            return Command("done", {"text": ""}, s)
        if verb in ("say", "done") and rest.strip() and not rest.strip().startswith(("\"", "'")):
            strings = [rest.strip()]                       # say Hello there. (small models drop the quotes)
        else:
            return Rejected(s, "needs a quoted string")
    text = " ".join(strings[0].split()) if verb not in ("type",) else strings[0]
    if len(text) > MAX_TEXT:
        return Rejected(s, "too long")
    if verb == "whatsapp":
        if not strings[0].strip():
            return Rejected(s, 'whatsapp needs "Name" (and "message" to type one)')
        if len(strings) < 2:                              # whatsapp "Name": open the chat, type nothing
            return Command("whatsapp", {"to": strings[0].strip(), "text": ""}, s)
        if not strings[1].strip():
            return Rejected(s, 'whatsapp "Name" "message" needs a message')
        return Command("whatsapp", {"to": strings[0].strip(), "text": strings[1].strip()}, s)
    if verb == "search":
        site = _tail(rest, strings)
        site = re.sub(r"^(?:on|in)\s+", "", site).strip()
        return Command("search", {"query": text, "site": site if site in SITES else "google"}, s)
    if not text.strip() and verb not in ("done",):
        return Rejected(s, "empty")
    key = {"say": "text", "open": "target", "read": "target", "type": "text", "done": "text", "screen": "task"}[verb]
    return Command(verb, {key: text}, s)


@dataclass
class LineParser:
    """Feed streamed text; complete commands come back as soon as their line ends."""
    buffer: str = ""
    in_fence: bool = False
    prose: list = field(default_factory=list)
    screen: bool = False

    def feed(self, chunk: str) -> list:
        self.buffer += chunk
        out = []
        while "\n" in self.buffer:
            line, self.buffer = self.buffer.split("\n", 1)
            out.extend(self._line(line))
        return out

    def flush(self) -> list:
        line, self.buffer = self.buffer, ""
        return self._line(line) if line.strip() else []

    def _line(self, line: str) -> list:
        stripped = line.strip()
        if stripped.startswith("```"):
            self.in_fence = not self.in_fence
            rest = stripped.lstrip("`").strip()
            if not rest or re.fullmatch(r"[A-Za-z0-9_-]+", rest):
                return []
            line = rest
        p = parse_line(line, screen=self.screen)
        if p is None:
            if stripped:
                self.prose.append(stripped)
            return []
        return [p]


def parse_all(text: str, screen: bool = False) -> list:
    p = LineParser(screen=screen)
    return p.feed(text) + p.flush()
