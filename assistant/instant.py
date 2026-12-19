"""Instant commands, as in Freefall (src/freefall/instant.py): a few plain requests are matched before any model call
and turned into the same command lines a model would write, so they run at once, with no AI and no wait, through
the same safety gate. Anything else, including a phrase that only looks like one of these ("open the settings and
turn on dark mode"), goes to the brain."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Optional

from .commands import SITES, quote

QUIT = re.compile(r"^\W*(?:quit|exit|shut ?down|shutdown|goodbye|good bye|bye(?: jarvis)?|turn (?:yourself )?off)\W*$",
                  re.I)
_POLITE = re.compile(r"^(?:please\s+|can you\s+|could you\s+|jarvis[,\s]+)+|\s+please$", re.I)
_TASKY = re.compile(r"\b(and|then|after|before|so|which|if|with|about)\b|[,;:!?]", re.I)
_BROWSERS = r"(?:google\s+)?chrome|the\s+browser|browser|safari"
# Only when a browser or a site is named ("open Chrome and search X", "search X on YouTube", "google X"): a plain
# "search X" or "check X" is looked up in the background and answered out loud, with no browser (Dec 19).
_SEARCH = [
    re.compile(rf"^(?P<open>open\s+(?:up\s+)?(?:{_BROWSERS})\s+and\s+)?(?P<verb>search|google|look\s+up)\s+(?:for\s+)?"
               rf"(?P<q>.+?)(?:\s+(?:in|on)\s+(?P<site>{'|'.join(SITES)}|{_BROWSERS}))?\W*$", re.I),
    re.compile(rf"^(?:go\s+to|open)\s+(?P<site>{'|'.join(SITES)})\s+and\s+search\s+(?:for\s+)?(?P<q>.+?)\W*$", re.I),
]
_OPEN = re.compile(r"^(?:open|launch|start|go\s+to)\s+(?:up\s+)?(?:the\s+|my\s+)?(?P<name>[\w .'&+/-]{2,60}?)"
                   r"(?:\s+app)?\W*$", re.I)
_TYPE = re.compile(r"^type\s+(?P<text>.+)$", re.I)
_PRESS = re.compile(r"^press\s+(?P<keys>[a-z0-9+\s=\-]+?)\W*$", re.I)
_TIME = re.compile(r"^(?:what(?:'s| is)\s+the\s+(?:time|date|day)(?:\s+(?:now|today))?|what\s+(?:time|day|date)\s+is"
                   r"\s+it(?:\s+(?:now|today))?|time)\W*$", re.I)


def match(text: str) -> Optional[str]:
    """Command lines for `text`, or None to ask the brain."""
    t = _POLITE.sub("", " ".join((text or "").split())).strip()
    t = t.rstrip(".!")
    if not t:
        return None
    if _TIME.match(t):
        now = datetime.now()
        return f'say {quote(now.strftime("It is %-I:%M %p, %A %-d %B."))}\ndone'
    for pat in _SEARCH:
        m = pat.match(t)
        named = m and (m.groupdict().get("open") or m.group("site") or (m.groupdict().get("verb") or "").lower() == "google"
                       or pat is not _SEARCH[0])
        if m and named and not re.search(r"\b(and|then)\b", m.group("q"), re.I):
            site = (m.group("site") or "google").lower()
            site = site if site in SITES else "google"
            return f"search {quote(m.group('q').strip())}" + (f" on {site}" if site != "google" else "") + "\ndone"
    if m := _TYPE.match(t):
        return f"type {quote(m.group('text'))}\ndone"
    if m := _PRESS.match(t):
        return f"press {m.group('keys').replace(' ', '')}\ndone"
    if (m := _OPEN.match(t)) and not _TASKY.search(m.group("name")):
        return f"open {quote(m.group('name').strip())}\ndone"
    return None
