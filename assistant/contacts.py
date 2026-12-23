"""People Jarvis may message, so a misheard name can't reach the wrong person.

Dec 22: "Manvita" was heard as "Manitha", and the message went into Manitha's chat. Two fixes live here:

  1. The names Jarvis knows go to speech to text as expected words (hearing._vocabulary), so it spells them right
     more often.
  2. Before a WhatsApp step, the name it heard is checked against the names it knows. A name that isn't known but is
     close to one that is ("Manitha" and Manvita) is asked about first: "Did you mean Manvita?". A nickname written
     next to a name ("Manvita | Manu") is turned into that name.

Where the names come from:
  ~/Assistant/contacts.txt     one person a line, nicknames after a bar: `Manvita | Manu, Manvi`. Edit it any time.
                               `python -m assistant --import-contacts` fills it from the Mac's Contacts app once.
  ~/Assistant/contacts-seen.txt  chats WhatsApp really opened (its header showed the name), newest last. Written by
                               Jarvis; delete a line to forget a name.
"""
from __future__ import annotations

import logging
import re
import unicodedata
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional

from . import config

log = logging.getLogger("contacts")
SEEN_MAX = 200


def contacts_file() -> Path:
    return config.HOME / "contacts.txt"


def seen_file() -> Path:
    return config.HOME / "contacts-seen.txt"


@dataclass
class Person:
    name: str
    aliases: list = field(default_factory=list)


def _norm(text: str) -> str:
    s = unicodedata.normalize("NFD", (text or "").lower().replace("’", "'"))
    s = "".join(ch for ch in s if unicodedata.category(ch) != "Mn")
    s = re.sub(r"'s\b", "", s)
    return " ".join(re.sub(r"[^a-z0-9 ]+", " ", s).split())


def _read_lines(path: Path) -> list:
    try:
        return [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines()
                if ln.strip() and not ln.strip().startswith("#")]
    except OSError:
        return []


def people() -> list:
    """Everyone Jarvis knows: contacts.txt first, then chats WhatsApp opened (newest first), each name once."""
    out, have = [], set()
    for line in _read_lines(contacts_file()):
        name, _, rest = line.partition("|")
        name = name.strip()
        if not name or _norm(name) in have:
            continue
        aliases = [a.strip() for a in rest.split(",") if a.strip()]
        out.append(Person(name, aliases))
        have.add(_norm(name))
    for name in reversed(_read_lines(seen_file())):
        if _norm(name) not in have:
            out.append(Person(name))
            have.add(_norm(name))
    return out


def names(limit: int = 40) -> list:
    return [p.name for p in people()][:limit]


def remember(name: str) -> None:
    """WhatsApp opened `name`'s chat and showed the name: it's a real chat, so remember it."""
    name = " ".join((name or "").split()).strip(" .,!?\"'")
    if not _norm(name) or len(name) > 60:
        return
    try:
        lines = [ln for ln in _read_lines(seen_file()) if _norm(ln) != _norm(name)] + [name]
        seen_file().parent.mkdir(parents=True, exist_ok=True)
        seen_file().write_text("\n".join(lines[-SEEN_MAX:]) + "\n", encoding="utf-8")
    except OSError as e:
        log.warning("couldn't save %r as a contact: %s", name, e)


def _likeness(a: str, b: str) -> float:
    """0..1: how alike two names sound, from their letters. The whole name and each word of it are compared, so
    "Manitha" is close to "Manvita Reddy"."""
    a, b = _norm(a), _norm(b)
    if not a or not b:
        return 0.0
    best = SequenceMatcher(None, a, b).ratio()
    for w in b.split():
        if len(w) >= 3 and len(a.split()) == 1:
            best = max(best, SequenceMatcher(None, a, w).ratio())
    return best


@dataclass
class Match:
    name: str                  # the name to use
    how: str                   # "known" (as heard), "alias" (a nickname of `name`), "close" (ask first), "unknown"
    score: float = 1.0


def match(heard: str, everyone: Optional[list] = None) -> Match:
    """What the heard name is: a known name, a nickname of one, close to one (ask "Did you mean ...?"), or unknown."""
    everyone = people() if everyone is None else everyone
    h = _norm(heard)
    if not h:
        return Match(heard, "unknown", 0.0)
    for p in everyone:
        if _norm(p.name) == h:
            return Match(p.name, "known")
    for p in everyone:
        if any(_norm(a) == h for a in p.aliases):
            return Match(p.name, "alias")
    for p in everyone:                                   # "Ramya" for "Ramya Reddy": WhatsApp finds it as heard
        if _norm(p.name).split()[0] == h or h.split()[0] == _norm(p.name):
            return Match(heard, "known")
    best, score = None, 0.0
    for p in everyone:
        for n in [p.name, *p.aliases]:
            s = _likeness(heard, n)
            if s > score:
                best, score = p.name, s
    if best is not None and score >= config.CONTACT_MATCH:
        return Match(best, "close", score)
    return Match(heard, "unknown", score)


# ---------------------------------------------------------------- the Mac's Contacts app

_CONTACTS_SCRIPT = 'tell application "Contacts" to get name of every person'


def import_from_mac() -> int:
    """python -m assistant --import-contacts: add the names in the Mac's Contacts app to contacts.txt (macOS asks
    once whether Terminal may read Contacts). Names already there are kept as they are. Returns how many were added."""
    from . import macos
    out = macos.osascript(_CONTACTS_SCRIPT, timeout=60)
    found = [n.strip() for n in out.split(", ") if n.strip() and n.strip() != "missing value"]
    lines = _read_lines(contacts_file())
    have = {_norm(ln.partition("|")[0]) for ln in lines}
    new = [n for n in dict.fromkeys(found) if _norm(n) and _norm(n) not in have]
    if new:
        contacts_file().parent.mkdir(parents=True, exist_ok=True)
        header = [] if contacts_file().exists() else [
            "# One person a line. Nicknames after a bar, comma separated:  Manvita | Manu, Manvi"]
        with contacts_file().open("a", encoding="utf-8") as f:
            f.write("\n".join(header + new) + "\n")
    return len(new)


def main() -> int:
    try:
        added = import_from_mac()
    except Exception as e:
        print(f"Couldn't read the Contacts app: {e}\nAllow Terminal in System Settings > Privacy & Security > "
              "Contacts, then run this again.")
        return 1
    print(f"Added {added} names to {contacts_file()} ({len(people())} people known now). Edit it to add nicknames.")
    return 0
