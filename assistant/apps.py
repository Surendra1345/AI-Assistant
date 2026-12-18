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
    if (site or "google") == "google" and type_in_browser(app, query.strip()):
        return f"Searching for {query.strip()} in {app}."
    r = subprocess.run(["open", "-a", app, url], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:     # Chrome not installed: fall back to the default browser rather than failing
        subprocess.run(["open", url], check=True, capture_output=True, timeout=15)
        app = "your default browser"
    where = "" if (site or "google") == "google" else f" on {site.title()}"
    return f"Searching{where} for {query.strip()} in {app}."


# Typing a search the way a person does, as Freefall does: the browser comes to the front, a new tab opens, and the
# words go into its address bar one letter at a time while the terminal shows them, then Return. Before every letter
# it checks the browser is still the app in front, so if you click somewhere else the typing stops instead of landing
# in another app (the results page is then opened directly).
_FRONT_THEN = """on run argv
  set want to item 1 of argv
  set what to item 2 of argv
  tell application "System Events"
    set front to name of first process whose frontmost is true
    if front is not want then return "moved:" & front
    if what is "newtab" then
      keystroke "t" using command down
    else if what is "return" then
      key code 36
    else
      keystroke what
    end if
  end tell
  return "ok"
end run"""

_PROCESS_NAMES = {"Google Chrome": "Google Chrome", "Brave Browser": "Brave Browser", "Microsoft Edge": "Microsoft Edge",
                  "Safari": "Safari", "Firefox": "firefox", "Arc": "Arc"}


def type_in_browser(app: str, query: str) -> bool:
    """Bring the browser forward and type the search into a new tab's address bar, letter by letter. False (and nothing
    typed) when it can't: not a Mac, TYPE_SEARCHES=0, no Accessibility permission, or the browser isn't installed."""
    if not macos.IS_MAC or not config.TYPE_SEARCHES or app not in _PROCESS_NAMES or not macos.accessibility_ok():
        return False
    proc = _PROCESS_NAMES[app]
    if subprocess.run(["open", "-a", app], capture_output=True, timeout=15).returncode != 0:
        return False
    for _ in range(30):                                   # wait up to 3 s for it to come to the front
        if macos.osascript('tell application "System Events" to get name of first process whose frontmost is true',
                           timeout=5).strip() == proc:
            break
        time.sleep(0.1)
    else:
        return False

    def press(what: str) -> bool:
        try:
            return macos.osascript(_FRONT_THEN, proc, what, timeout=5).strip() == "ok"
        except Exception:
            return False

    if not press("newtab"):
        return False
    time.sleep(0.25)                                       # the new tab's address bar takes a moment to take keys
    print(f"  ⌨ typing into {app}: ", end="", flush=True)
    for ch in query:
        if not press(ch):
            print("  (you switched apps, so I stopped typing and opened the results page instead)")
            return False
        print(ch, end="", flush=True)
        time.sleep(config.TYPE_DELAY)
    print("", flush=True)
    return press("return")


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


class NotInContacts(NeedsInfo):
    """Nobody by that name in the Mac's Contacts (or Contacts can't be read). WhatsApp can still search its own chats."""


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
        raise NotInContacts(f"I couldn't read your Contacts ({str(e)[:120]}). Allow Jarvis to use Contacts in "
                        "System Settings, Privacy and Security, or tell me their number.")
    if not rows and re.match(r"(?i)my\s+", who):          # "my mom" -> try "mom"
        who = re.sub(r"(?i)^my\s+", "", who)
        rows = lookup(who)
    if not rows:
        raise NotInContacts(f"I couldn't find {who} in your Contacts. Tell me their number, or add them to Contacts first.")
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
    message = _fix_greeting(message)
    who = (args.get("contact") or "").strip()
    try:
        name, number = resolve_recipient(who)
    except NotInContacts as e:
        # Not in the Mac's Contacts (or Contacts is blocked): WhatsApp may still know them, so look them up in
        # WhatsApp's own search instead of asking for a number. Only for a name, never a half-typed number.
        if not re.search(r"[A-Za-z]", who):
            raise
        why = "blocked" if "couldn't read" in str(e) else "missing"
        return {"contact": who, "message": message, "_name": re.sub(r"(?i)^my\s+", "", who), "_number": "",
                "_via": "whatsapp_search", "_why": why}
    if not 8 <= len(number) <= 15:
        raise NeedsInfo(f"The number for {name} doesn't look complete. Can you tell me the full number with country code?")
    # Always overwritten here, so the model can never supply its own number behind a contact's name.
    return {"contact": args.get("contact", ""), "message": message, "_name": name, "_number": number, "_via": "", "_why": ""}


# "send high message to Ramya": Whisper hears "hi" as "high" (or "hai", "hii"). A one-word message like that is a greeting.
_GREETING_MISHEARD = {"high": "Hi", "hai": "Hi", "hii": "Hi", "hiii": "Hi", "hy": "Hi", "hello": "Hello", "hey": "Hey"}


def _fix_greeting(message: str) -> str:
    key = re.sub(r"[^a-z]", "", message.lower())
    return _GREETING_MISHEARD.get(key, message) if len(message.split()) == 1 else message


def _describe_whatsapp(a: dict) -> str:
    if a.get("_via") == "whatsapp_search":
        where = ("Contacts is blocked for me" if a.get("_why") == "blocked" else f"{a['_name']} isn't in your Contacts")
        return (f'search WhatsApp for {a["_name"]} ({where}), open the top match and type: "{a["message"]}". '
                f"You press Enter in WhatsApp once you see it's the right chat")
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
def whatsapp_send(contact: str, message: str, _name: str = "", _number: str = "", _via: str = "", _why: str = "") -> str:
    if _via == "whatsapp_search" and _name:
        return _whatsapp_via_search(_name, message)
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
    if not macos.accessibility_ok():
        # Without it the key press below fails, and before this you only saw an error in the terminal.
        return (f"WhatsApp is open with your message to {_name} typed in, but I can't press send: "
                f"{macos.ACCESSIBILITY_HOW}. For now, press Enter in WhatsApp to send it.")
    macos.osascript('tell application "System Events" to tell process "WhatsApp" to key code 36')   # Return
    return f"I pressed send in WhatsApp for your message to {_name}."


# ---------------------------------------------------------------- WhatsApp's own search (name not in Contacts)

# Cmd+F puts the cursor in WhatsApp's "Search or start a new chat" box. The name and the message come in through argv,
# so neither can turn into script. Down then Return opens the top result; the message is typed into its chat box.
_SEARCH_SCRIPT = """on run argv
  set who to item 1 of argv
  set msg to item 2 of argv
  tell application "WhatsApp" to activate
  delay 0.8
  tell application "System Events"
    if name of first process whose frontmost is true is not "WhatsApp" then return "not-front"
    tell process "WhatsApp"
      keystroke "f" using command down
      delay 0.4
      keystroke "a" using command down
      key code 51
      keystroke who
      delay 1.6
      key code 125
      delay 0.3
      key code 36
      delay 1.2
      if name of first process whose frontmost is true is not "WhatsApp" then return "not-front"
      keystroke msg
    end tell
  end tell
  return "typed"
end run"""


def _whatsapp_via_search(name: str, message: str) -> str:
    """Find `name` with WhatsApp's own search, open the top match and type the message. Enter is left to the user:
    the top match of a search can be someone else (two Ramyas, a group called Ramya's birthday), and a message
    that reaches the wrong person can't be taken back, so the user looks at the chat and sends it."""
    r = subprocess.run(["open", "-a", "WhatsApp"], capture_output=True, text=True, timeout=15)
    if r.returncode != 0:
        return "I couldn't open WhatsApp. Is the WhatsApp app installed on this Mac?"
    time.sleep(min(config.WHATSAPP_SEND_DELAY, 3))
    if not macos.accessibility_ok():
        return (f"I opened WhatsApp, but I can't search or type in it: {macos.ACCESSIBILITY_HOW}. For now, search for "
                f"{name} in WhatsApp and send it yourself.")
    out = macos.osascript(_SEARCH_SCRIPT, name, message, timeout=30)
    if out == "not-front":
        return (f"WhatsApp didn't come to the front, so I stopped before typing anything. Open WhatsApp, search for "
                f"{name} and send it yourself, or add {name} to Contacts with their number so I can send it directly.")
    return (f"I searched WhatsApp for {name}, opened the top match and typed your message. Check it's {name}'s chat, "
            f"then press Enter in WhatsApp to send it. To have me send straight away next time, add {name} to Contacts "
            f"with their WhatsApp number.")
