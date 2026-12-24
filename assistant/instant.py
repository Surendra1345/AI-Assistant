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


# ---------------------------------------------------------------- WhatsApp (Dec 22 run)
# Anything that names WhatsApp goes to the WhatsApp step, never to the Notes app or to "open an app": on Dec 22
# "send something to my notes" opened a question about the Notes app (his own WhatsApp chat is called "my notes"),
# and "open Afzal chat in WhatsApp" (heard as "Afzal Charta in WhatsApp") was taken as an app's name.
_WA = r"what'?s\s?app"
WHATSAPP = re.compile(rf"\b{_WA}\b", re.I)
_WA_STRIP = [
    re.compile(rf"\b(?:(?:open|go\s+to|switch\s+to)\s+(?:up\s+)?)?(?:the\s+)?{_WA}(?:\s+app)?\b", re.I),
    re.compile(r"\b(?:in|on|via|through|inside)\s+(?:that|it|there)\b", re.I),
]
_WA_SEND = [
    # send hi to my notes / send hi message to Afzal / send a message hi to Afzal
    re.compile(r"^send\s+(?:a\s+|an\s+)?(?:message\s+(?:saying\s+)?)?(?P<msg>.+)\s+to\s+(?P<to>.+)$", re.I),
    # open my notes and send hi / open Afzal's chat and send hi message
    re.compile(r"^open\s+(?:the\s+)?(?:chat\s+(?:with|of)\s+)?(?P<to>.+?)(?:'s)?(?:\s+chat)?\s+(?:(?:and|then)\s+)+"
               r"send\s+(?:a\s+|an\s+)?(?P<msg>.+?)(?:\s+message)?$", re.I),
]
_WA_OPEN = [
    re.compile(r"^open\s+(?:the\s+)?(?:chat\s+(?:with|of)\s+)?(?P<to>.+?)(?:'s)?(?:\s+(?:chat|contact))?$", re.I),
    re.compile(r"^(?P<to>.+?)(?:'s)?\s+(?:chat|contact)$", re.I),
]
_NOT_A_NAME = re.compile(r"^(?:it|that|this|him|her|them|me|someone|somebody|a\s+chat|chat|contact|the\s+chat)$|"
                         r"\b(?:and|then|or|message|send)\b", re.I)


# "chart" is "chat" when it's plainly about a person's chat ("open the chart with Manvita", "open Afzal's chart"),
# unless the request is about a real chart (Excel, stocks, a graph).
_CHART_OF_SOMEONE = re.compile(r"\b(?:open|go\s+to|show)\s+(?:me\s+)?(?:the\s+|my\s+|a\s+)?(?:charts?\s+(?:with|of)\s+\w|"
                               r"[\w ]{1,30}?'s\s+charts?\b)", re.I)
_REAL_CHART = re.compile(r"\b(?:excel|numbers|sheets?|spreadsheet|stocks?|nifty|sensex|graph|prices?|sales|data|pie|bar|"
                         r"line|tradingview|market|candle\w*|growth|weather|chord|music|billboard|top)\b", re.I)
# A chat with someone when no app is named is a WhatsApp chat: the only chats Jarvis opens.
_CHAT_WITH = re.compile(r"^open\s+(?:up\s+)?(?:a\s+|the\s+|my\s+)?chat\s+(?:with|of|for)\s+(?P<to>.+)$|"
                        r"^open\s+(?:up\s+)?(?P<to2>.+?)'s\s+chat$", re.I)


def tidy(text: str) -> str:
    """Words as heard, with "chart" read as "chat" when WhatsApp is named, or when it's someone's chart (Whisper's
    usual slip there)."""
    if text and (WHATSAPP.search(text) or (_CHART_OF_SOMEONE.search(text) and not _REAL_CHART.search(text))):
        return re.sub(r"\bcharts?\b", "chat", text, flags=re.I)
    return text


def _whatsapp_line(t: str) -> Optional[str]:
    """`whatsapp "Name" "message"` or `whatsapp "Name"` for a request that names WhatsApp, else None (the brain)."""
    if not WHATSAPP.search(t):
        return None
    s = t
    for pat in _WA_STRIP:
        s = pat.sub(" ", s)
    s = re.sub(r"\b(?:in|on|via|through|inside)\s*(?=$|\s(?:and|then)\b)", " ", s, flags=re.I)
    s = " ".join(s.split()).strip(" ,.")
    s = re.sub(r"^(?:(?:and|then|now|ok|okay|so|in)\s+)+", "", s, flags=re.I)
    s = re.sub(r"\s+(?:in|on|via)$", "", s, flags=re.I)
    if not s:
        return None                                     # just "open WhatsApp": an app to open
    for pat in _WA_SEND:
        if m := pat.match(s):
            to = re.sub(r"^(?:a|an|the)\s+", "", m.group("to").strip(" ,."), flags=re.I)
            msg = re.sub(r"\s+message$", "", m.group("msg").strip(" ,.\"'"), flags=re.I)
            if to and msg and not _NOT_A_NAME.search(to) and len(to) <= 40:
                msg = "Hi" if msg.lower() in ("hi", "high", "hai") else msg[:1].upper() + msg[1:]
                return f"whatsapp {quote(to)} {quote(msg)}\ndone"
            return None
    for pat in _WA_OPEN:
        if m := pat.match(s):
            to = re.sub(r"^(?:a|an|the)\s+", "", m.group("to").strip(" ,."), flags=re.I)
            if to and not _NOT_A_NAME.search(to) and len(to) <= 40:
                return f"whatsapp {quote(to)}\ndone"
            return None
    return None


# Dec 24: "Good morning" was met with "Did you say: Good morning?". Checking the words first is worth it only when a
# mishearing would do something: send to the wrong person, type the wrong thing, open or press the wrong thing.
# Small talk and questions just get an answer, and a misheard one is fixed by asking again.
_ACTS = re.compile(r"\b(?:send|message|messages|text|whats?\s?app|call|ring|reply|forward|email|mail|post|type|write|"
                   r"press|click|tap|delete|remove|erase|close|quit|kill|open|launch|start|play|pause|turn|switch|set|"
                   r"move|drag|scroll|search|buy|pay|book|order|share|upload|install|answer|decline|remind|schedule)\b",
                   re.I)


def worth_checking(text: str) -> bool:
    """Whether a request whose words Whisper wasn't sure of should be read back ("Did you say ...?") before acting:
    only when it asks Jarvis to do something, not for chat or a question."""
    return bool(_ACTS.search(text or ""))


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
    if WHATSAPP.search(t):
        if line := _whatsapp_line(t):
            return line
        if not re.fullmatch(rf"(?:(?:open|launch|start|go\s+to)\s+(?:up\s+)?(?:the\s+)?)?{_WA}(?:\s+app)?", t, re.I):
            return None                                 # names WhatsApp, but not a plain "open WhatsApp": the brain
    if m := _CHAT_WITH.match(t):
        to = re.sub(r"^(?:a|an|the)\s+", "", (m.group("to") or m.group("to2")).strip(" ,."), flags=re.I)
        if to and not _NOT_A_NAME.search(to) and len(to) <= 40:
            return f"whatsapp {quote(to)}\ndone"       # "open Manvita's chat" isn't an app called that
        return None
    if (m := _OPEN.match(t)) and not _TASKY.search(m.group("name")):
        return f"open {quote(m.group('name').strip())}\ndone"
    return None
