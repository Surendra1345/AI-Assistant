"""App actions: things Jarvis does inside other Mac apps (Chrome, WhatsApp).

Rules every action here follows:
- Anything that reaches another person (a WhatsApp message) is a risky tool, so it always goes
  through the approval gate in tools.execute_tool: you hear (and see on screen) exactly who it
  goes to and the exact words, and nothing is sent unless you clearly say yes.
- The real recipient is worked out BEFORE that question (prepare=...), so you approve the actual
  contact and number, not a guess. Two matching contacts or no number = a question back, nothing sent.
- AppleScript always gets text through argv, never pasted into the script, so message text can't
  turn into commands.
"""
import re
import subprocess
import time
from typing import Optional
from urllib.parse import quote, quote_plus

from . import config, macos
from .tools import NeedsInfo, tool

# ---------------------------------------------------------------- Chrome / browser

SEARCH_SITES = {
    "google": "https://www.google.com/search?q={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "maps": "https://www.google.com/maps/search/{q}",
    "amazon": "https://www.amazon.in/s?k={q}",
    "github": "https://github.com/search?q={q}",
}


def search_url(query: str, site: str = "google") -> str:
    site = (site or "google").strip().lower().replace("google maps", "maps")
    template = SEARCH_SITES.get(site, SEARCH_SITES["google"])
    return template.format(q=quote_plus(query.strip()))


@tool("browser_search", "Open the browser (Google Chrome by default) and search for something, so the user sees the results page. "
                        "Use for 'open chrome and search X', 'search X on youtube', 'look up X in chrome'. For a spoken answer "
                        "instead of a page, use web_search or news_search.",
      {"query": {"type": "string"},
       "site": {"type": "string", "enum": sorted(SEARCH_SITES), "description": "where to search (default google)"},
       "browser": {"type": "string", "description": "optional app name; default Google Chrome"}}, ["query"])
def browser_search(query: str, site: str = "google", browser: Optional[str] = None) -> str:
    if not query.strip():
        raise NeedsInfo("What should I search for?")
    url = search_url(query, site)
    app = browser or config.BROWSER_APP
    r = subprocess.run(["open", "-a", app, url], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:     # Chrome not installed: fall back to the default browser rather than failing
        subprocess.run(["open", url], check=True, capture_output=True, timeout=15)
        app = "your default browser"
    where = "" if (site or "google") == "google" else f" on {site.title()}"
    return f"Searching{where} for {query.strip()} in {app}."


# ---------------------------------------------------------------- contacts

_CONTACTS_SCRIPT = """on run argv
  set q to item 1 of argv
  set out to ""
  tell application "Contacts"
    repeat with p in (every person whose name contains q)
      set nm to name of p
      repeat with ph in phones of p
        set lb to ""
        try
          set lb to label of ph
        end try
        set out to out & nm & tab & lb & tab & (value of ph) & linefeed
      end repeat
    end repeat
  end tell
  return out
end run"""


def lookup_contacts(name: str) -> list[dict]:
    """[{name, label, number}] from the Mac's Contacts app (any person whose name contains `name`)."""
    out = macos.osascript(_CONTACTS_SCRIPT, name.strip(), timeout=20)
    rows = []
    for line in out.splitlines():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2].strip():
            rows.append({"name": parts[0].strip(), "label": parts[1].strip(), "number": parts[2].strip()})
    return rows


def normalize_number(raw: str, country_code: Optional[str] = None) -> str:
    """Digits WhatsApp understands: country code + number, no '+', spaces or dashes.
    '98765 43210' -> '919876543210' (default country 91); '+1 (415) 555-0100' -> '14155550100'."""
    cc = (country_code if country_code is not None else config.DEFAULT_COUNTRY_CODE).lstrip("+")
    s = raw.strip()
    digits = re.sub(r"\D", "", s)
    if s.startswith("+"):
        return digits
    if digits.startswith("00"):
        return digits[2:]
    if len(digits) == 11 and digits.startswith("0"):
        digits = digits[1:]
    if len(digits) == 10 and cc:
        return cc + digits
    return digits


_MOBILE = re.compile(r"mobile|iphone|cell|whatsapp|main", re.I)


def resolve_recipient(who: str, lookup=None) -> tuple[str, str]:
    """(display name, number digits) for `who`, or NeedsInfo with the question to ask instead."""
    lookup = lookup or lookup_contacts
    who = (who or "").strip()
    if not who:
        raise NeedsInfo("Who should I send it to?")
    if len(re.sub(r"\D", "", who)) >= 8 and not re.search(r"[A-Za-z]", who):     # they said a number
        number = normalize_number(who)
        return who, number
    try:
        rows = lookup(who)
    except Exception as e:
        raise NeedsInfo(f"I couldn't read your Contacts ({str(e)[:120]}). Allow Jarvis to use Contacts in "
                        "System Settings, Privacy and Security, or tell me their number.")
    if not rows and re.match(r"(?i)my\s+", who):          # "my mom" -> try "mom"
        who = re.sub(r"(?i)^my\s+", "", who)
        rows = lookup(who)
    if not rows:
        raise NeedsInfo(f"I couldn't find {who} in your Contacts. Tell me their number, or add them to Contacts first.")
    people: dict[str, list[dict]] = {}
    for r in rows:
        people.setdefault(r["name"], []).append(r)
    exact = [n for n in people if n.lower() == who.lower()]
    if exact:
        people = {exact[0]: people[exact[0]]}
    if len(people) > 1:
        names = sorted(people)[:5]
        raise NeedsInfo(f"I found more than one contact for {who}: {', '.join(names)}. Which one did you mean?")
    name, phones = next(iter(people.items()))
    numbers = {normalize_number(p["number"]): p for p in phones}
    if len(numbers) > 1:
        mobile = [n for n, p in numbers.items() if _MOBILE.search(p["label"] or "")]
        if len(mobile) == 1:
            return name, mobile[0]
        raise NeedsInfo(f"{name} has {len(numbers)} numbers in Contacts. Which one should I use? "
                        + ", ".join(f"{_label(p['label'])} ending {n[-4:]}" for n, p in numbers.items()))
    return name, next(iter(numbers))


def _label(label: str) -> str:
    return re.sub(r"[_$!<>]", "", label or "").strip().lower() or "number"


def pretty_number(digits: str) -> str:
    return "+" + digits


# ---------------------------------------------------------------- WhatsApp

def _prepare_whatsapp(args: dict) -> dict:
    message = (args.get("message") or "").strip()
    if not message:
        raise NeedsInfo("What should the message say?")
    if len(message) > 1000:
        raise NeedsInfo("That message is very long for WhatsApp by voice. Can you shorten it?")
    name, number = resolve_recipient(args.get("contact", ""))
    if not 8 <= len(number) <= 15:
        raise NeedsInfo(f"The number for {name} doesn't look complete. Can you tell me the full number with country code?")
    # Always overwritten here, so the model can never supply its own number behind a contact's name.
    return {"contact": args.get("contact", ""), "message": message, "_name": name, "_number": number}


def _describe_whatsapp(a: dict) -> str:
    number = pretty_number(a["_number"])
    who = f"{a['_name']} ({number})" if re.search(r"[A-Za-z]", a["_name"]) else number
    return f'send a WhatsApp message to {who} saying: "{a["message"]}"'


def _frontmost_app() -> str:
    return macos.osascript('tell application "System Events" to return name of first process whose frontmost is true')


@tool("whatsapp_send", "Send a WhatsApp message from the Mac's WhatsApp app to a person in the user's Contacts (or a phone number). "
                       "Always asks the user first: they hear and see the exact recipient and words, and it only sends on a clear yes. "
                       "Pass the person's name as the user said it; the number is looked up in Contacts.",
      {"contact": {"type": "string", "description": "the person's name as in Contacts, or a phone number"},
       "message": {"type": "string", "description": "the exact words to send"}},
      ["contact", "message"], risky=True, describe=_describe_whatsapp, prepare=_prepare_whatsapp)
def whatsapp_send(contact: str, message: str, _name: str = "", _number: str = "") -> str:
    if not _number:          # only reachable if prepare didn't run; never send to an unchecked recipient
        raise RuntimeError("recipient was not looked up")
    url = f"whatsapp://send?phone={_number}&text={quote(message, safe='')}"
    r = subprocess.run(["open", url], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        return "I couldn't open WhatsApp. Is the WhatsApp app installed on this Mac?"
    if not config.WHATSAPP_AUTO_SEND:
        return f"WhatsApp is open with your message to {_name} typed in. Press Enter in WhatsApp to send it."
    time.sleep(config.WHATSAPP_SEND_DELAY)      # let WhatsApp open the chat and fill in the text
    try:
        front = _frontmost_app()
    except Exception:
        front = ""
    if front != "WhatsApp":
        # Never press Enter in some other app: the keystroke would go wherever the cursor happens to be.
        return (f"I opened WhatsApp with your message to {_name} typed in, but WhatsApp didn't come to the front, "
                "so I didn't press send. Press Enter in WhatsApp to send it.")
    macos.osascript('tell application "System Events" to tell process "WhatsApp" to key code 36')   # Return
    return f"I pressed send in WhatsApp for your message to {_name}."
