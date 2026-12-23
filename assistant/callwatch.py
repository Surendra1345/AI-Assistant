"""Watches WhatsApp on the Mac for an incoming call while away mode is on.

It reads WhatsApp's windows as text (the Accessibility tree, no screenshot) about once a second: a window with an
Accept and a Decline button is a ringing call, and its texts give the caller's name. Button names can differ
between WhatsApp versions: CALL_ACCEPT_LABELS, CALL_DECLINE_LABELS and CALL_END_LABELS set them, and
`python -m assistant --call-watch-test` prints what it sees during a real call, to check them.

While away:
  - every ring is logged (who, when) and told to him when he's back;
  - someone calling again within CALL_REPEAT_MINUTES counts as urgent: his phone gets an ntfy alert;
  - with CALL_ANSWER=1, a call still ringing after CALL_ANSWER_AFTER seconds is answered by the call agent, which
    owns calls and the audio devices (the "audio" lock); a ringing call outranks the keyboard: whoever is typing
    stops at the next step.
"""
from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Optional

from . import alerts, away, config, macos

log = logging.getLogger("callwatch")

_READ = """on run argv
tell application "System Events"
    if not (exists process "WhatsApp") then return "none"
    set out to ""
    tell process "WhatsApp"
        repeat with w in windows
            set out to out & "window=" & (name of w) & linefeed
            try
                repeat with e in (entire contents of w)
                    try
                        set r to role of e
                        if r is "AXButton" then
                            set t to ""
                            try
                                set t to (name of e) as text
                            end try
                            if t is "" or t is "missing value" then
                                try
                                    set t to (description of e) as text
                                end try
                            end if
                            set out to out & "button=" & t & linefeed
                        else if r is "AXStaticText" then
                            set out to out & "text=" & ((value of e) as text) & linefeed
                        end if
                    end try
                end repeat
            end try
        end repeat
    end tell
    return out
end tell
end run"""

_PRESS = """on run argv
set wanted to item 1 of argv
tell application "System Events" to tell process "WhatsApp"
    repeat with w in windows
        repeat with e in (entire contents of w)
            try
                if role of e is "AXButton" then
                    set t to ""
                    try
                        set t to (name of e) as text
                    end try
                    if t is "" or t is "missing value" then set t to (description of e) as text
                    if t is wanted then
                        perform action "AXPress" of e
                        return "pressed"
                    end if
                end if
            end try
        end repeat
    end repeat
end tell
return "none"
end run"""

_NOT_A_NAME = {"whatsapp", "incoming voice call", "incoming video call", "voice call", "video call", "calling",
               "is calling", "ringing", "accept", "decline", "reject", "answer", "missing value", ""}


@dataclass
class Ring:
    caller: str
    accept: str                   # the Accept button's label, to press it


def parse(dump: str) -> Optional[Ring]:
    """A ringing call from WhatsApp's windows as text, or None."""
    if not dump or dump == "none":
        return None
    buttons, texts, titles = [], [], []
    for line in dump.splitlines():
        key, _, val = line.partition("=")
        val = val.strip()
        if key == "button":
            buttons.append(val)
        elif key == "text":
            texts.append(val)
        elif key == "window":
            titles.append(val)
    low = [b.lower() for b in buttons]
    accept = next((b for b in buttons if b.lower() in [a.lower() for a in config.CALL_ACCEPT_LABELS]), None)
    decline = any(b in low for b in [d.lower() for d in config.CALL_DECLINE_LABELS])
    if not accept or not decline:
        return None
    names = [t for t in texts + titles if t.lower().strip(" .…") not in _NOT_A_NAME and len(t) <= 60]
    return Ring(names[0] if names else "", accept)


def read() -> str:
    if not macos.IS_MAC:
        return "none"
    try:
        return macos.osascript(_READ, timeout=5)
    except Exception as e:
        log.debug("whatsapp read failed: %s", e)
        return "none"


def press(label: str) -> bool:
    try:
        return macos.osascript(_PRESS, label, timeout=8) == "pressed"
    except Exception as e:
        log.warning("couldn't press %r: %s", label, e)
        return False


class Watcher:
    """Runs in its own thread; looks only while away mode is on. read/press/answer/alert are swappable for tests."""

    def __init__(self, preempt: Callable[[], None] = None, read_fn=None, press_fn=None, answer_fn=None,
                 alert_fn=None, clock=time.time):
        self.preempt = preempt or (lambda: None)
        self.read = read_fn or read
        self.press = press_fn or press
        self.answer = answer_fn
        self.alert = alert_fn or alerts.urgent_call
        self.clock = clock
        self.ring: Optional[Ring] = None
        self.call_id: Optional[int] = None
        self.since = 0.0
        self.known = False
        self.stop = threading.Event()

    def start(self) -> threading.Thread:
        t = threading.Thread(target=self._loop, daemon=True, name="call watch")
        t.start()
        return t

    def _loop(self):
        while not self.stop.wait(config.CALL_POLL):
            try:
                if away.active():
                    self.tick()
                elif self.ring:
                    self.ring = None
            except Exception:
                log.exception("call watch")

    def tick(self):
        """One look at WhatsApp."""
        from . import contacts
        ring = parse(self.read())
        now = self.clock()
        if ring and not self.ring:                              # it started ringing
            self.ring, self.since = ring, now
            # WhatsApp shows the name exactly as saved, so only an exact name or nickname counts as a saved contact
            # (a name merely close to one is someone else).
            m = contacts.match(ring.caller) if ring.caller else None
            self.known = bool(m and m.how in ("known", "alias"))
            name = m.name if self.known else ring.caller
            self.call_id = away.log_ring(name, self.known)
            log.info("ringing: %r (known=%s)", ring.caller, self.known)
            if name and away.rang_recently(name, config.CALL_REPEAT_MINUTES, self.call_id):
                away.update_call(self.call_id, urgent=1)
                if self.alert(name, now, self.call_id) == "alert sent":
                    away.update_call(self.call_id, alerted_at=now)
            return
        if not ring and self.ring:                              # it stopped ringing without us
            away.update_call(self.call_id, ended_at=now)
            self.ring = None
            return
        if ring and config.CALL_ANSWER and self.answer and now - self.since >= config.CALL_ANSWER_AFTER:
            self._take(ring, now)

    def _take(self, ring: Ring, now: float):
        from .agents import store
        if not store.acquire("audio", "call"):
            return
        try:
            self.preempt()                                       # a call outranks typing: stop at the next step
            if not self.press(ring.accept):
                log.warning("couldn't press %r", ring.accept)
                return
            away.update_call(self.call_id, answered_by="call_agent")
            state = self.answer(ring.caller, away.line_for(self.known))
            for label in config.CALL_END_LABELS:
                if self.press(label):
                    break
            fields = {"ended_at": self.clock(), "summary": state.summary}
            if state.urgent:
                fields["urgent"] = 1
                if self.alert(ring.caller, now, self.call_id) == "alert sent":
                    fields["alerted_at"] = self.clock()
            away.update_call(self.call_id, **fields)
        finally:
            store.release("audio", "call")
            self.ring = None


def watch_test(seconds: float = 90.0) -> int:
    """python -m assistant --call-watch-test: have someone call the Mac on WhatsApp and see what Jarvis reads."""
    print(f"Watching WhatsApp for {int(seconds)} s. Have someone call you on WhatsApp now; don't pick up.")
    end = time.time() + seconds
    last = None
    while time.time() < end:
        dump = read()
        ring = parse(dump)
        seen = f"ringing: caller {ring.caller!r}, accept button {ring.accept!r}" if ring else "no ringing call seen"
        if seen != last:
            print(time.strftime("%H:%M:%S"), seen)
            if not ring and "button=" in dump:
                print("  buttons:", ", ".join(l[7:] for l in dump.splitlines() if l.startswith("button="))[:300])
            last = seen
        time.sleep(1)
    print("If it never saw the call, paste the buttons lines above to me (the labels may differ on your Mac).")
    return 0
