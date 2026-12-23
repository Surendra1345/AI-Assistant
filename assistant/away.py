"""Away mode: tell Jarvis you're stepping out, and it looks after your WhatsApp calls on the Mac.

    "I'm going for breakfast, back in an hour"      away mode on. Your words are kept as a private note (never told
                                                    to a caller). Callers who are saved contacts may hear one line
                                                    made by code: "Surendra is away until about 9:30". Unknown
                                                    numbers hear only that you can't take the call. Jarvis reads the
                                                    line back so you know exactly what will be said.
    "I'm back" / "end away mode"                    off, and Jarvis tells you who called, when and what they wanted.
    any other request while away                    you're back: the same, before doing the request.
    "who called?"                                   the calls you haven't heard about yet.

Calls are watched by callwatch.py, and answered by the call agent (callagent.py) only when CALL_ANSWER=1.
Only WhatsApp calls reach the Mac; your Android phone's own calls never do.
"""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from typing import Callable, Optional

from . import config, db

log = logging.getLogger("away")

db.add_schema([
    """CREATE TABLE IF NOT EXISTS away_notes (
        id INTEGER PRIMARY KEY, private_note TEXT NOT NULL, caller_line TEXT NOT NULL, starts_at REAL NOT NULL,
        until_at REAL, ended_at REAL)""",
    """CREATE TABLE IF NOT EXISTS calls (
        id INTEGER PRIMARY KEY, caller_name TEXT DEFAULT '', known INTEGER DEFAULT 0, rang_at REAL NOT NULL,
        ended_at REAL, answered_by TEXT DEFAULT 'nobody', summary TEXT DEFAULT '', urgent INTEGER DEFAULT 0,
        alerted_at REAL, told_you_at REAL)""",
    """CREATE TABLE IF NOT EXISTS alerts (
        id INTEGER PRIMARY KEY, call_id INTEGER, caller_name TEXT DEFAULT '', channel TEXT NOT NULL, text TEXT NOT NULL,
        sent_at REAL, proof TEXT DEFAULT '')""",
])

_ON = [
    re.compile(r"^\W*(?:(?:hey\s+)?jarvis[,\s]+)?(?:i'?m|i\s+am|i'll\s+be)\s+(?:going|heading|off|stepping\s+out|"
               r"leaving|away|out)\b(?!\s+to\s+(?:send|open|ask|check|tell|try|make|do|write|call|test|need|use|"
               r"be|have|show|see|say|type|start|look|play|search)\b)(?!\s+of\b)(?P<rest>.*)$", re.I),
    re.compile(r"^\W*(?:(?:hey\s+)?jarvis[,\s]+)?(?:set|turn\s+on|start|put\s+on)\s+(?:the\s+|an\s+|my\s+)?away\s+"
               r"(?:mode|note)\b[\s:,.-]*(?P<rest>.*)$", re.I),
    re.compile(r"^\W*away\s+mode(?:\s+on)?\b[\s:,.-]*(?P<rest>.*)$", re.I),
]
_OFF = re.compile(r"^\W*(?:(?:hey\s+)?jarvis[,\s]+)?(?:i'?m\s+back|i\s+am\s+back|(?:end|stop|turn\s+off|cancel)\s+"
                  r"(?:the\s+)?away\s+mode|away\s+mode\s+off)\b", re.I)
_WHO = re.compile(r"^\W*(?:who\s+called|did\s+anyone\s+call|any\s+(?:missed\s+)?calls|missed\s+calls)\b", re.I)
_IN = re.compile(r"\b(?:back\s+in|for|in)\s+(?:about\s+|around\s+)?(?P<n>an?|half\s+an?|\d+(?:\.\d+)?|one|two|three|"
                 r"four|five|ten|fifteen|twenty|thirty|forty|forty-five)\s+(?P<unit>minutes?|mins?|hours?|hrs?)\b", re.I)
_HALF = re.compile(r"\b(?:back\s+in|for|in)\s+half\s+an?\s+hour\b", re.I)
_AT = re.compile(r"\b(?:back\s+(?:at|by)|until|till|til)\s+(?:about\s+|around\s+)?(?P<h>\d{1,2})(?:[:.](?P<m>\d{2}))?\s*"
                 r"(?P<ampm>a\.?m\.?|p\.?m\.?)?", re.I)
_WORDS = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "fifteen": 15,
          "twenty": 20, "thirty": 30, "forty": 40, "forty-five": 45}


def parse_until(text: str, now: datetime = None) -> Optional[datetime]:
    """When he says he'll be back: "back in an hour", "for 20 minutes", "back at 9:30", "until 2 pm"."""
    now = now or datetime.now()
    if _HALF.search(text):
        return now + timedelta(minutes=30)
    if m := _IN.search(text):
        n = m.group("n").lower()
        amount = _WORDS.get(n) if n in _WORDS else (0.5 if n.startswith("half") else float(n))
        unit = m.group("unit").lower()
        return now + (timedelta(hours=amount) if unit.startswith("h") else timedelta(minutes=amount))
    if m := _AT.search(text):
        h, mins = int(m.group("h")), int(m.group("m") or 0)
        ampm = (m.group("ampm") or "").lower().replace(".", "")
        if h > 23 or mins > 59:
            return None
        if ampm == "pm" and h < 12:
            h += 12
        elif ampm == "am" and h == 12:
            h = 0
        t = now.replace(hour=h, minute=mins, second=0, microsecond=0)
        options = [t, t + timedelta(hours=12)] if (not ampm and 1 <= h <= 12) else [t]
        options += [o + timedelta(days=1) for o in options]
        return min(o for o in options if o > now)
    return None


def _clock(t: datetime) -> str:
    return t.strftime("%-I:%M %p").replace(":00 ", " ")


def caller_line(until: Optional[float], now: float = None) -> str:
    """The one line a saved contact may hear. Made by code from the time alone: where he went is never in it."""
    name = config.USER_NAME or "The person you called"
    now = time.time() if now is None else now
    if until and until > now:
        return f"{name} is away until about {_clock(datetime.fromtimestamp(until))}."
    return f"{name} is away right now."


def unknown_line() -> str:
    return f"{config.USER_NAME or 'The person you called'} can't take your call right now."


# ---------------------------------------------------------------- the state

def current() -> Optional[dict]:
    with db.connect() as con:
        row = con.execute("SELECT * FROM away_notes WHERE ended_at IS NULL ORDER BY id DESC LIMIT 1").fetchone()
        return dict(row) if row else None


def active() -> bool:
    try:
        return current() is not None
    except Exception:
        return False


def start(words: str, now: datetime = None) -> dict:
    now = now or datetime.now()
    until = parse_until(words, now)
    until_ts = until.timestamp() if until else None
    with db.connect() as con:
        con.execute("UPDATE away_notes SET ended_at = ? WHERE ended_at IS NULL", (time.time(),))
        con.execute("INSERT INTO away_notes(private_note, caller_line, starts_at, until_at) VALUES (?, ?, ?, ?)",
                    (" ".join(words.split()), caller_line(until_ts, now.timestamp()), now.timestamp(), until_ts))
    return current()


def end() -> Optional[dict]:
    note = current()
    if note:
        with db.connect() as con:
            con.execute("UPDATE away_notes SET ended_at = ? WHERE id = ?", (time.time(), note["id"]))
    return note


def line_for(known: bool) -> str:
    """What a caller may hear right now: the caller line for a saved contact, the bare line for anyone else."""
    note = current()
    if not note or not known:
        return unknown_line()
    return caller_line(note["until_at"])


# ---------------------------------------------------------------- the call log

def log_ring(caller: str, known: bool) -> int:
    with db.connect() as con:
        return con.execute("INSERT INTO calls(caller_name, known, rang_at) VALUES (?, ?, ?)",
                           (caller, int(known), time.time())).lastrowid


def update_call(call_id: int, **fields) -> None:
    if not fields:
        return
    cols = ", ".join(f"{k} = ?" for k in fields)
    with db.connect() as con:
        con.execute(f"UPDATE calls SET {cols} WHERE id = ?", (*fields.values(), call_id))


def rang_recently(caller: str, minutes: float, before_id: int) -> bool:
    with db.connect() as con:
        return con.execute("SELECT 1 FROM calls WHERE caller_name = ? AND id < ? AND rang_at >= ? LIMIT 1",
                           (caller, before_id, time.time() - minutes * 60)).fetchone() is not None


def untold() -> list:
    with db.connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM calls WHERE told_you_at IS NULL ORDER BY id")]


def summary(mark_told: bool = True) -> str:
    calls = untold()
    if not calls:
        return "Nobody called on WhatsApp."
    parts = []
    for c in calls[:6]:
        who = c["caller_name"] or "An unknown number"
        at = _clock(datetime.fromtimestamp(c["rang_at"]))
        bit = f"{who} called at {at}"
        if c["summary"]:
            bit += f" and said: {c['summary'].rstrip('.')}"
        elif c["answered_by"] == "nobody":
            bit += ", no answer"
        if c["urgent"]:
            bit += " (urgent" + (", I alerted your phone)" if c["alerted_at"] else ")")
        parts.append(bit)
    more = f" And {len(calls) - 6} more." if len(calls) > 6 else ""
    if mark_told:
        with db.connect() as con:
            con.execute("UPDATE calls SET told_you_at = ? WHERE told_you_at IS NULL", (time.time(),))
    return "While you were away: " + ". ".join(parts) + "." + more


# ---------------------------------------------------------------- his words

def handle(words: str, ask: Callable[[str], bool], say: Callable[[str], None]) -> bool:
    """Away mode on or off, "who called", and coming back. True when the words were handled here (the request is
    done); False lets the request go on to the brain."""
    try:
        if _OFF.match(words):
            if end() is None:
                say("Away mode wasn't on.")
            else:
                say("Welcome back. " + summary())
            return True
        if _WHO.match(words):
            say(summary())
            return True
        for rule in _ON:
            if rule.match(words):
                note = start(words)
                how = ("If a call isn't picked up in about " + f"{int(config.CALL_ANSWER_AFTER)} seconds, I'll answer it."
                       if config.CALL_ANSWER else "I'll log your WhatsApp calls, and alert your phone if someone calls "
                                                 "twice." if config.NTFY_TOPIC else "I'll log your WhatsApp calls.")
                say(f"Away mode is on. Saved contacts who call will hear: \"{note['caller_line']}\" Unknown numbers "
                    f"only hear that you can't take the call. {how}")
                return True
        if active():                                 # he's talking to Jarvis: he's back
            end()
            say("Welcome back. " + summary())
        return False
    except Exception as e:
        log.exception("away mode")
        say(f"Away mode had a problem ({type(e).__name__}).")
        return False
