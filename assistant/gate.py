"""The safety gate every command passes before it runs: allow, ask first, or refuse. Freefall's rule
(src/freefall/safety/gate.py): it asks only before what can't be undone, such as sending a message, deleting, or
quitting an app; everything else runs without a question. One rule is Jarvis's own, after Dec 19: a message can
only go to someone named in the request you just made, never someone from an earlier conversation.

Clicks: before a click, the gate reads what is under the pointer (the button's title and description from the
Accessibility tree) as well as the label the model wrote. A click on something like Send, Delete, Pay, Buy, Post or
Submit is asked about first, every time, even when you asked for it."""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Callable, Optional

from . import macos
from .commands import Command

MESSAGING_APPS = {"WhatsApp", "Messages", "Mail", "Slack", "Telegram", "Discord", "Microsoft Teams", "Signal"}
_CLOSE = [{"cmd", "q"}, {"command", "q"}, {"cmd", "w"}, {"command", "w"}, {"cmd", "delete"}, {"cmd", "backspace"},
          {"command", "delete"}, {"cmd", "shift", "delete"}]


# Buttons that send, delete, pay, post or can't be undone. Matched as whole words in the label the model wrote and
# in what the Accessibility tree says is under the pointer.
RISKY = re.compile(r"\b(send|sent|reply all|delete|deleted|remove|erase|trash|bin|discard|empty|pay|payment|buy|"
                   r"purchase|order|checkout|check out|place order|book|reserve|donate|subscribe|unsubscribe|"
                   r"transfer|submit|post|publish|tweet|share|confirm|accept|agree|install|uninstall|"
                   r"sign out|log out|logout|reset|format|overwrite|replace|end call|leave)\b", re.I)


class Correction:
    """An answer to a yes/no question that isn't a yes but says what to do instead ("no, Manvita"). It is falsy, so
    everywhere a plain no is handled it stays a no; the brain also reads `fix` and redoes the request with it."""

    def __init__(self, fix: str):
        self.fix = fix

    def __bool__(self) -> bool:
        return False

    def __repr__(self) -> str:
        return f"Correction({self.fix!r})"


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


def _no_under(cmd: Command) -> str:
    return ""


def check(cmd: Command, request: str, front_app: Callable[[], str] = _front_app,
          under: Callable[[Command], str] = _no_under) -> Verdict:
    """`request`: the words of the request being worked on (what you said or typed just now).
    under: what the Accessibility tree says a click lands on (screen control passes one)."""
    if cmd.verb == "click":
        said = " ".join(w for w in (cmd.args.get("label", ""), cmd.args.get("name", ""), under(cmd)) if w)
        hit = RISKY.search(said)
        if hit:
            what = (cmd.args.get("name") or cmd.args.get("label") or under(cmd) or hit.group(0)).strip()
            return Verdict("confirm", question=f'Click "{what[:80]}"? That can {hit.group(0).lower()} something. '
                                               "Should I?")
        return Verdict("allow")
    if cmd.verb == "whatsapp":
        to, text = cmd.args["to"], cmd.args["text"]
        if not _named(to, request):
            return Verdict("deny", reason=f"you didn't ask to message {to} just now")
        if not text:
            return Verdict("allow")                     # only opens the chat: nothing is typed or sent
        from . import config
        if config.WHATSAPP_AUTO_SEND:
            return Verdict("confirm", question=f'Send "{text}" to {to} on WhatsApp?')
        # Jarvis types it and you press Enter (Dec 21: "Yes, send it" expected a send that this setting leaves to you).
        return Verdict("confirm", question=f'Type "{text}" to {to} in WhatsApp? You press Enter to send it.')
    if cmd.verb == "type":
        if "\n" in cmd.args["text"]:
            return Verdict("confirm", question=f'Type this, with Return in it (that can send it): '
                                               f'"{cmd.args["text"][:120]}". Should I?')
        return Verdict("allow")
    if cmd.verb == "press":
        keys = set(cmd.args["keys"])
        if keys in _CLOSE:
            return Verdict("confirm", question=f"Press {'+'.join(cmd.args['keys'])}? It closes, quits or deletes something.")
        if keys & {"return", "enter"} and keys & {"cmd", "command"}:
            return Verdict("confirm", question=f"Press {'+'.join(cmd.args['keys'])}? In most apps that sends.")
        if keys & {"return", "enter"} and front_app() in MESSAGING_APPS:
            return Verdict("confirm", question=f"Press Return in {front_app()}? That sends the message.")
    return Verdict("allow")


def run_checked(cmd: Command, request: str, ask: Callable[[str], bool],
                front_app: Callable[[], str] = _front_app, under: Callable[[Command], str] = _no_under) -> Optional[str]:
    """None when the command may run, else the reason it didn't: "Refused: ...", "Corrected: <what you said
    instead>" (it isn't done, and the brain redoes the request with your words), or "You said no ..."."""
    v = check(cmd, request, front_app, under)
    if v.action == "deny":
        return f"Refused: {v.reason}."
    if v.action == "confirm":
        answer = ask(v.question)
        if not answer:
            fix = getattr(answer, "fix", "")
            if fix:
                return f"Corrected: {fix}"
            return "You said no (or didn't answer), so I didn't do it."
    return None
