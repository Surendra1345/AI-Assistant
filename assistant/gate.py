"""The safety gate every command passes before it runs: allow, ask first, or refuse. Freefall's rule
(src/freefall/safety/gate.py): it asks only before what can't be undone, such as sending a message, deleting, or
quitting an app; everything else runs without a question. One rule is Jarvis's own, after Dec 19: a message can
only go to someone named in the request you just made, never someone from an earlier conversation."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

from . import macos
from .commands import Command

MESSAGING_APPS = {"WhatsApp", "Messages", "Mail", "Slack", "Telegram", "Discord", "Microsoft Teams", "Signal"}
_CLOSE = [{"cmd", "q"}, {"command", "q"}, {"cmd", "w"}, {"command", "w"}, {"cmd", "delete"}, {"cmd", "backspace"},
          {"command", "delete"}, {"cmd", "shift", "delete"}]


@dataclass
class Verdict:
    action: str               # allow | confirm | deny
    question: str = ""        # what to ask (confirm)
    reason: str = ""          # why not (deny)


def _front_app() -> str:
    if not macos.IS_MAC:
        return ""
    try:
        return macos.osascript('tell application "System Events" to get name of first process whose frontmost is true',
                               timeout=5).strip()
    except Exception:
        return ""


def _named(name: str, request: str) -> bool:
    words = re.findall(r"[a-z0-9]+", name.lower())
    said = request.lower()
    return any(len(w) > 1 and re.search(rf"\b{re.escape(w)}", said) for w in words)


def check(cmd: Command, request: str, front_app: Callable[[], str] = _front_app) -> Verdict:
    """`request`: the words of the request being worked on (what you said or typed just now)."""
    if cmd.verb == "whatsapp":
        to, text = cmd.args["to"], cmd.args["text"]
        if not _named(to, request):
            return Verdict("deny", reason=f"you didn't ask to message {to} just now")
        return Verdict("confirm", question=f'WhatsApp {to}: "{text}". Should I?')
    if cmd.verb == "type":
        if "\n" in cmd.args["text"]:
            return Verdict("confirm", question=f'Type this, with Return in it (that can send it): '
                                               f'"{cmd.args["text"][:120]}". Should I?')
        return Verdict("allow")
    if cmd.verb == "press":
        keys = set(cmd.args["keys"])
        if keys in _CLOSE:
            return Verdict("confirm", question=f"Press {'+'.join(cmd.args['keys'])}? It closes, quits or deletes something.")
        if keys & {"return", "enter"} and front_app() in MESSAGING_APPS:
            return Verdict("confirm", question=f"Press Return in {front_app()}? That sends the message.")
    return Verdict("allow")


def run_checked(cmd: Command, request: str, ask: Callable[[str], bool],
                front_app: Callable[[], str] = _front_app) -> Optional[str]:
    """None when the command may run, else the reason it didn't (asked and you said no, or refused)."""
    v = check(cmd, request, front_app)
    if v.action == "deny":
        return f"Refused: {v.reason}."
    if v.action == "confirm" and not ask(v.question):
        return "You said no (or didn't answer), so I didn't do it."
    return None
