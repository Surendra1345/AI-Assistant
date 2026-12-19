"""Fast path: simple, unambiguous commands run directly with no model call (instant, free, works offline).
Anything that doesn't match returns None and goes to the full agent."""
import logging
import re
import time
from typing import Optional

from . import phrasing, tools

log = logging.getLogger("router")

_APP = re.compile(r"^\W*(?:(?:again|now|then|and|also|ok|okay)\W+)*(?:please\s+)?(?:open|launch|start)\s+(?!(?:it|this|that|them|those|one|again)\W*$)(?!(?:a|an|the|my)\s+(?:file|folder|email|note)\b)([\w .+&-]{2,40}?)\W*$", re.I)
_FILE = re.compile(r"^\W*(?:please\s+)?(?:open|show|pull up)\s+(?:me\s+)?(?:the\s+|my\s+)?(?:file\s+)?([\w .'&-]{2,60}?)\s+(?:file\s+)?(?:(?:in|on|from)\s+(?:my\s+|the\s+)?(downloads|desktop|documents)(?:\s+folder)?)\W*$", re.I)
_QUIT = re.compile(r"^\W*(?:please\s+)?(?:close|quit)\s+(?!(?:it|this|that|the\s+window|window|tab|file|folder)\b)(?:the\s+)?([\w .+&-]{2,40}?)(?:\s+app)?\W*$", re.I)
_PLAY = re.compile(r"^\W*(?:please\s+)?(?:play|resume|start)(?:\s+(?:the\s+|some\s+|my\s+)?(?:music|song|songs|spotify))?\W*$", re.I)
_PAUSE = re.compile(r"^\W*(?:please\s+)?(?:pause|stop)(?:\s+(?:the\s+|my\s+)?(?:music|song|songs|spotify|playing))?\W*$|^\W*pause\W*$", re.I)
_NEXT = re.compile(r"^\W*(?:please\s+)?(?:next|skip)(?:\s+(?:the\s+)?(?:song|track))?\W*$|^\W*play\s+(?:the\s+)?next\s+(?:song|track)\W*$", re.I)
_PREV = re.compile(r"^\W*(?:please\s+)?(?:previous|go\s+back)(?:\s+(?:song|track))?\W*$|^\W*play\s+(?:the\s+)?previous\s+(?:song|track)\W*$", re.I)
_NOWPLAYING = re.compile(r"^\W*(?:what(?:'s| is)\s+(?:this\s+song|playing|currently\s+playing|the\s+song)|what\s+song\s+is\s+(?:this|playing))\W*$", re.I)
_VOL = re.compile(r"^\W*(?:set\s+)?(?:the\s+)?volume\s+(?:to\s+)?(\d{1,3})\W*(?:percent|%)?\W*$", re.I)
_TIME = re.compile(r"^\W*(?:what(?:'s| is)?\s+the\s+(?:time|date|day)|what\s+(?:time|day|date)\s+is\s+it|(?:tell me\s+)?the time|"
                   r"time)(?:\s+(?:now|right now|today|please))?\W*$", re.I)
_LIST = re.compile(r"^\W*(?:what(?:'s| is)\s+on\s+my\s+(?:list|to-?do\s*list)|(?:show|read)\s+(?:me\s+)?my\s+(?:to-?dos?|list))\W*$", re.I)
_BRIEF = re.compile(r"^\W*(?:(?:give\s+me\s+)?(?:my\s+)?(?:briefing|brief\s+me)|what(?:'s| is)\s+(?:up|new)(?:\s+today)?)\W*$", re.I)
_WINDOWS = re.compile(r"^\W*(?:what(?:'s| is| are)?\s+(?:windows|apps|programs)?\s*(?:are\s+)?(?:open|running)(?:\s+(?:now|right now|on my (?:mac|screen)))?|(?:check|show|list)\s+(?:me\s+)?(?:my\s+)?(?:open\s+)?(?:windows|apps)|what(?:'s| is)\s+on\s+my\s+screen)\W*$", re.I)
_ACTIVE = re.compile(r"^\W*(?:what(?:'s| is)\s+(?:the\s+)?(?:active|current|front)\s+(?:window|app)|which\s+(?:window|app)\s+(?:am i|is)\s+(?:in|using|active|open|on|front).*|what\s+am\s+i\s+(?:using|looking at|working on))\W*$", re.I)
_MAIL_CHECK = re.compile(r"^\W*(?:(?:can you\s+)?(?:check|read|show)\s+(?:me\s+)?(?:my\s+)?(?:new\s+|unread\s+)?(?:mail|emails?|inbox)|(?:do i have|are there)\s+(?:any\s+)?(?:new\s+)?(?:mail|emails?)|any\s+(?:new\s+)?(?:mail|emails?))\W*$", re.I)
_MAIL_OPEN = re.compile(r"^\W*(?:can you\s+)?(?:go to|open|launch)\s+(?:the\s+|my\s+)?(?:mail|email|inbox)(?:\s+app)?\W*$", re.I)
# Everyday commands that need no thinking: no AI call at all, so they're instant and cost no Groq tokens.
_NUM = r"(\d+(?:\.\d+)?|a|an|one|two|three|four|five|ten|fifteen|twenty|thirty|half an?)"
_TIMER = re.compile(r"^\W*(?:set\s+|start\s+|put\s+)?(?:a\s+|an\s+)?(?:timer\s+(?:for\s+)?" + _NUM + r"\s*(min(?:ute)?s?|sec(?:ond)?s?|hours?|hrs?)|"
                    + _NUM + r"\s*(min(?:ute)?s?|sec(?:ond)?s?|hours?|hrs?)\s+timer)(?:\s+for\s+(?:the\s+)?(?P<label>[\w ]{1,30}?))?\W*$", re.I)
_ALARM = re.compile(r"^\W*(?:set\s+(?:an?\s+)?alarm\s+(?:for\s+|at\s+)?|wake\s+me\s+(?:up\s+)?at\s+)(?P<at>\d{1,2}(?::\d{2}|\s\d{2})?\s*(?:[ap]\.?\s?m\.?)?)"
                    r"(?:\s+(?:tomorrow|in the morning|morning))?\W*$", re.I)
_WORDNUM = {"a": 1, "an": 1, "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "ten": 10, "fifteen": 15, "twenty": 20,
            "thirty": 30, "half a": 0.5, "half an": 0.5}
_SYS = [(re.compile(r"^\W*(?:mute|mute (?:the )?(?:mac|sound|audio|volume))\W*$", re.I), "mute"),
        (re.compile(r"^\W*unmute(?: (?:the )?(?:mac|sound|audio))?\W*$", re.I), "unmute"),
        (re.compile(r"^\W*(?:turn (?:on )?dark mode(?: on)?|dark mode on|switch to dark mode)\W*$", re.I), "dark_mode_on"),
        (re.compile(r"^\W*(?:turn (?:off )?dark mode(?: off)?|dark mode off|light mode|switch to light mode)\W*$", re.I), "dark_mode_off"),
        (re.compile(r"^\W*lock (?:the |my )?(?:screen|mac|laptop|computer)\W*$", re.I), "lock_screen"),
        # The Mac's input volume at 27 out of 100 was why Jarvis heard him faintly (Dec 19): one sentence fixes it.
        (re.compile(r"^\W*(?:please\s+)?(?:turn|raise|put|set|bring)\s+(?:up\s+)?(?:the\s+|my\s+)?(?:mic|microphone)"
                    r"(?:\s+(?:volume|level|input))?(?:\s+up)?(?:\s+to\s+90(?:\s*(?:percent|%))?)?\W*$", re.I), "mic_up")]
_SCREENSHOT = re.compile(r"^\W*(?:take|grab|capture)\s+(?:a\s+)?screen\s?shot\W*$", re.I)
_STATUS = re.compile(r"^\W*(?:(?:how much|what'?s (?:the|my))\s+battery(?:\s+(?:left|percentage|do i have))?|battery(?:\s+percentage)?)\W*$", re.I)
_DONE = re.compile(r"^\W*mark\s+(?:to-?do\s+)?#?(\d+)\s+(?:as\s+)?done\W*$", re.I)
# "open chrome and search for cheap flights", "search cricket score in chrome", "search lofi music on youtube".
# Only when a browser or site is named: a plain "search X" wants a spoken answer, so it goes to the brain.
_SITES = r"(google|youtube|maps|google maps|amazon|github)"
_GO = r"(?:open(?:\s+up)?|go\s+to|goto|switch\s+to|launch|start|bring\s+up|use)"
_BROWSERS = r"(?P<browser>(?:google\s+)?chrome|safari|firefox|brave|(?:microsoft\s+)?edge|arc|the\s+browser|browser)"
_SEARCH_VERB = r"(?:search|google|look\s+up|look\s+for|find|type)"
_BROWSER_SEARCH = [
    # "open chrome and search for X", "go to Chrome and search for this one", "launch safari, then look up X"
    re.compile(r"^\W*(?:(?:hey\s+)?jarvis\W+)?(?:please\s+)?(?:can\s+you\s+)?" + _GO + r"\s+(?:the\s+)?" + _BROWSERS
               + r"\W+(?:and\s+)?(?:then\s+)?" + _SEARCH_VERB + r"\s+(?:for\s+|about\s+)?(?P<q>.+?)\W*$", re.I),
    re.compile(r"^\W*(?:please\s+)?(?:search|google|look\s+up)\s+(?:for\s+)?(?P<q>.+?)\s+(?:in|on|using)\s+" + _BROWSERS + r"\W*$", re.I),
    # "in chrome, search for X", "search in chrome for X"
    re.compile(r"^\W*(?:please\s+)?(?:in|on)\s+" + _BROWSERS + r"\W+" + _SEARCH_VERB + r"\s+(?:for\s+)?(?P<q>.+?)\W*$", re.I),
    re.compile(r"^\W*(?:please\s+)?" + _SEARCH_VERB + r"\s+(?:in|on)\s+" + _BROWSERS + r"\s+(?:for\s+)?(?P<q>.+?)\W*$", re.I),
    re.compile(r"^\W*(?:please\s+)?(?:open\s+" + _SITES + r"\s+(?:and\s+)?)?(?:search|look up|find)\s+(?:for\s+)?(?P<q>.+?)\s+(?:in|on)\s+(?P<site>"
               + _SITES[1:-1] + r")\W*$", re.I),
    re.compile(r"^\W*(?:please\s+)?open\s+(?P<site>" + _SITES[1:-1] + r")\s+(?:and\s+)?(?:then\s+)?(?:search|look up|find|type)\s+(?:for\s+)?(?P<q>.+?)\W*$", re.I),
]
# "send a whatsapp to amma saying I'll be late", "whatsapp Ravi that the meeting moved", "message Priya on whatsapp saying hi"
_WHATSAPP = [
    re.compile(r"^\W*(?:please\s+)?(?:send\s+)?(?:a\s+)?whats\s?app(?:\s+message)?\s+(?:to\s+)?(?P<who>[\w .'+-]{1,40}?)\s+"
               r"(?:saying|that says|that|telling (?:him|her|them)|:)\s*(?P<msg>.+?)\s*$", re.I),
    re.compile(r"^\W*(?:please\s+)?(?:send\s+)?(?:a\s+)?(?:message|text|msg)\s+(?:to\s+)?(?P<who>[\w .'+-]{1,40}?)\s+on\s+whats\s?app\s+"
               r"(?:saying|that says|that|:)\s*(?P<msg>.+?)\s*$", re.I),
    # "send hi message to Ramya on WhatsApp", "send a good morning message to Amma in whatsapp"
    re.compile(r"^\W*(?:please\s+)?send\s+(?:a\s+|an\s+)?(?P<msg>[\w' ]{1,30}?)\s+(?:message|msg|text)\s+to\s+(?P<who>[\w .'+-]{1,40}?)"
               r"\s+(?:in|on|via|through|using)\s+whats\s?app\W*$", re.I),
    # Without "WhatsApp" only a greeting counts ("send hi message to Ramya"): "send the report message to Ravi" is not one.
    re.compile(r"^\W*(?:please\s+)?send\s+(?:a\s+|an\s+)?(?P<msg>hi+|high|hai|hey|hello|good\s+(?:morning|night|evening|afternoon)|"
               r"thanks|thank you|bye)\s+(?:message|msg|text)\s+to\s+(?P<who>[\w .'+-]{1,40}?)\W*$", re.I),
]


DECLINED_SPOKEN = "Okay, I didn't do it."


def route(text: str) -> Optional[str]:
    r = _route(text)
    if isinstance(r, str) and r.startswith("ERROR:"):
        return spoken_error(r)
    if isinstance(r, str) and r.startswith("The user did not approve"):
        # That sentence is a note for the AI brain ("don't retry it"); said out loud it sounded like Jarvis talking
        # about someone else. The yes/no question already said why nothing happened.
        return DECLINED_SPOKEN
    return r


def spoken_error(out: str) -> str:
    """A tool's "ERROR: SomeError: details (hint)" as a short sentence to say. The full text was already printed."""
    body = re.sub(r"^ERROR:\s*(?:[A-Za-z_.]+(?:Error|Exception|Denied|Timeout)\w*:\s*)?", "", out).strip()
    if "macOS blocked it" in body:
        where = re.search(r"System Settings > ([^,]+?), then", body)
        return (f"macOS blocked that. Allow Terminal in System Settings, {where.group(1)}, then restart me."
                if where else "macOS blocked that. Run the doctor check to see which permission it needs.")
    body = re.split(r"(?<=[.!?])\s", body)[0][:140].rstrip(".")
    return f"That didn't work: {body}." if body else "That didn't work. The details are in the terminal."


_BROWSER_NAMES = {"chrome": "Google Chrome", "google chrome": "Google Chrome", "safari": "Safari", "firefox": "Firefox",
                  "brave": "Brave Browser", "edge": "Microsoft Edge", "microsoft edge": "Microsoft Edge", "arc": "Arc"}

# What the last command opened, so the next one can carry on in it: "open chrome" ... "search for cricket score"
# searches in Chrome; "open whatsapp" ... "send hi to Ramya" sends on WhatsApp. Only for a short while.
FOLLOW_ON_SECONDS = 90
_opened = {"app": "", "at": 0.0}


def remember_opened(app: str):
    _opened.update(app=(app or "").strip(), at=time.time())


def recently_opened() -> str:
    return _opened["app"] if time.time() - _opened["at"] < FOLLOW_ON_SECONDS else ""


def _browser_app(name):
    name = re.sub(r"\s+", " ", (name or "").strip().lower())
    if not name or name in ("browser", "the browser"):
        return None                                   # the default (BROWSER_APP, Google Chrome)
    return _BROWSER_NAMES.get(name, name.title())


_FOLLOW_SEARCH = re.compile(r"^\W*(?:(?:and|now|then|ok|okay)\W+)*(?:please\s+)?(?:can\s+you\s+)?(?:search|google|look\s+up|look\s+for)"
                            + r"\s+(?:for\s+|about\s+)?(?P<q>.+?)(?:\s+(?:there|in\s+it|in\s+there))?\W*$", re.I)


_VAGUE = re.compile(r"^(?:it|this|that|them|those|this one|that one|the same|what you (?:said|found)|that thing)$", re.I)


# Words people say around a search that aren't part of it: "search that when was ...", "search, um, the TTD dates".
_LEAD_FILLER = re.compile(r"^(?:(?:that|about|regarding|so|the\s+thing|um+|uh+|er+|okay|ok|please|just)\b[\s,]*)+",
                          re.I)
_FILLER = re.compile(r"\b(?:um+|uh+|er+|you\s+know|i\s+mean|basically|actually)\b[\s,]*", re.I)
_TAIL_FILLER = re.compile(r"(?:[\s,]+(?:please|for\s+me|now|okay|ok|right\s+now|quickly))+$", re.I)
# Talk rather than a search: a second sentence, or the speaker's own opinion ("I don't agree with that").
_NOT_A_QUERY = re.compile(r"[.!?;]\s+\S|\b(?:i\s+(?:don'?t|do\s+not|think|agree|disagree|feel|guess|want|need|was|am)|"
                          r"i'?m|you\s+(?:said|told))\b", re.I)
MAX_QUERY_WORDS = 12


def tidy_query(q: str) -> Optional[str]:
    """What to type into the search box, from what was said: filler words around it dropped. None when what was said
    isn't a clean search ("that TTD. I don't agree with that much when the date and time"): the AI brain then works
    out the search from the conversation instead of typing the whole sentence into Google."""
    q = " ".join((q or "").split()).strip(" ,.")
    q = _LEAD_FILLER.sub("", q)
    q = _FILLER.sub("", q)
    q = _TAIL_FILLER.sub("", q).strip(" ,.?!")
    if not q or _VAGUE.match(q) or _NOT_A_QUERY.search(q) or len(q.split()) > MAX_QUERY_WORDS:
        return None
    return q


def _browser_search(text: str):
    for pat in _BROWSER_SEARCH:
        if m := pat.match(text):
            q = tidy_query(m.group("q"))
            if q is None:
                return None        # "search for this one", or a muddled sentence: the brain knows the topic
            site = (m.groupdict().get("site") or "google").lower()
            return q, site, _browser_app(m.groupdict().get("browser"))
    app = recently_opened()
    if app and _is_browser(app) and (m := _FOLLOW_SEARCH.match(text)) and (q := tidy_query(m.group("q"))):
        return q, "google", app
    return None


def _is_browser(app: str) -> bool:
    return bool(re.search(r"chrome|safari|firefox|brave|edge|\barc\b|browser", app or "", re.I))


# "open whatsapp and send hi to Ramya", and Whisper's "WhatsApp and send hi to Ramya" (it heard "what's up and send...")
_OPEN_WA = re.compile(r"^\W*(?:please\s+)?(?:" + _GO + r"\s+)?whats\s?app\W+(?:and\s+)?(?:then\s+)?(?=send|message|text|msg|tell)", re.I)
# After WhatsApp was named or just opened: "send hi to Ramya", "message Ravi saying I'm late", "tell Amma I'll call later"
_WA_SHORT = [
    re.compile(r"^\W*(?:please\s+)?send\s+(?:a\s+|an\s+)?(?!(?:the|my|this|that|these|those|a file|file)\b)(?P<msg>[\w' ]{1,30}?)"
               r"(?:\s+(?:message|msg|text))?\s+to\s+(?P<who>[\w .'+-]{1,40}?)\W*$", re.I),
    re.compile(r"^\W*(?:please\s+)?(?:message|text|msg)\s+(?P<who>[\w .'+-]{1,40}?)\s+(?:saying|that says|that|:)\s*(?P<msg>.+?)\s*$", re.I),
]


def _whatsapp(text: str):
    for pat in _WHATSAPP:
        if m := pat.match(text):
            return m.group("who").strip(), m.group("msg").strip()
    opened = _OPEN_WA.match(text)
    rest = text[opened.end():] if opened else (text if re.search(r"whats\s?app", recently_opened(), re.I) else "")
    if rest:
        for pat in _WHATSAPP + _WA_SHORT:
            if m := pat.match(rest):
                return m.group("who").strip(), m.group("msg").strip()
    return None


# "open google careers", "open linkedin", "open github.com": not an app, but plainly a web page. Answered here with a
# browser search or the site itself, so it needs no AI call (on Groq's free plan that call often meant a 7 to 19 second
# wait). "open my resume" and other file-like things still go to the AI, which can look for the file.
_SITE_URLS = {"google": "google.com", "youtube": "youtube.com", "gmail": "mail.google.com", "linkedin": "linkedin.com",
              "github": "github.com", "naukri": "naukri.com", "indeed": "indeed.com", "amazon": "amazon.in",
              "flipkart": "flipkart.com", "instagram": "instagram.com", "facebook": "facebook.com", "netflix": "netflix.com",
              "google maps": "maps.google.com", "maps": "maps.google.com", "chatgpt": "chatgpt.com", "claude": "claude.ai"}
_WEBBY = re.compile(r"\b(google|careers?|jobs?|web\s*site|site|page|portal|log\s*in|login|sign\s*in|linkedin|youtube|gmail|"
                    r"naukri|indeed|github|amazon|flipkart|netflix|instagram|facebook|twitter|news|official)\b", re.I)
_FILEISH = re.compile(r"\b(my|file|files|folder|document|documents|doc|docs|pdf|resume|cv|photo|photos|picture|pictures|"
                      r"image|images|video|videos|downloads|desktop|spreadsheet|notes?|recording|screenshot)\b|\.\w{2,4}$", re.I)
_DOMAIN = re.compile(r"^[a-z0-9-]+(?:\.[a-z0-9-]+)+(?:/\S*)?$", re.I)
PENDING_SECONDS = 60
_pending = {"q": "", "at": 0.0}       # "I couldn't find an app called X. Should I search the web for it?"
_YES_SEARCH = re.compile(r"^\W*(?:yes|yeah|yep|yup|sure|please|go ahead|do it|do that|search(?: it| for it| the web| online)?|"
                         r"google it|look it up|web)\b[\w\s]*?\W*$", re.I)


_ANSWER = re.compile(r"^\W*(?:yes|yeah|yep|no|nope|okay|ok|sure|thanks|thank you|stop|wait|cancel|go ahead|send it|do it)\b"
                     r"(?:\W+\w+){0,2}\W*$", re.I)


def is_answer(text: str) -> bool:
    """A short yes, no, thanks or stop: never worth a "Did you say ...?" back."""
    return bool(_ANSWER.match(text or ""))


def _browser_for_web():
    app = recently_opened()
    return app if _is_browser(app) else None


def _not_an_app(name: str) -> Optional[str]:
    """"open X" where X isn't an installed app: a web page when it plainly is one, a short question when it's one
    unknown word ("open virtual"), and the AI for anything that may be a file."""
    words = name.split()
    low = " ".join(words).lower()
    browser = _browser_for_web()
    dotted = re.sub(r"\s+dot\s+", ".", low)
    if _DOMAIN.match(dotted) or low in _SITE_URLS:
        url = dotted if _DOMAIN.match(dotted) else _SITE_URLS[low]
        args = {"url": url, **({"browser": browser} if browser else {})}
        remember_opened(browser or "Google Chrome")
        return tools.execute_tool("open_url", args)
    if _FILEISH.search(low):
        return None
    if _WEBBY.search(low) or (len(words) >= 2 and browser):
        return _search(name, "google", browser)
    if len(words) == 1:
        _pending.update(q=name, at=time.time())
        return f"I couldn't find an app called {name}. Should I search the web for it?"
    return None


# What the last search was, so "no, it's not 8 bus, it's Airbus" searches again with the right words.
CORRECT_SECONDS = 180
_last_search = {"q": "", "site": "google", "browser": None, "at": 0.0}


def note_tool(name: str, args: dict, out: str):
    """Called after a tool ran (by the AI or by this file): remember what was opened or searched for the next turn."""
    if not isinstance(out, str) or out.startswith(("ERROR", "Blocked", "The user did not approve")):
        return
    args = args or {}
    if name == "browser_search" and args.get("query"):
        _last_search.update(q=str(args["query"]).strip(), site=(args.get("site") or "google"),
                            browser=args.get("browser"), at=time.time())
        remember_opened(args.get("browser") or "Google Chrome")
    elif name == "open_url":
        remember_opened(args.get("browser") or "Google Chrome")
    elif name == "open_app" and args.get("name"):
        remember_opened(_BROWSER_NAMES.get(str(args["name"]).strip().lower(), str(args["name"]).strip()))


def _search(q: str, site: str = "google", browser=None) -> str:
    args = {"query": q, "site": site}
    if browser:
        args["browser"] = browser
    remember_opened(browser or "Google Chrome")
    return tools.execute_tool("browser_search", args)


_NO = r"(?:(?:oh\s+)?(?:no+|nope|sorry|wait|wrong)\W+)"
_CORRECTION = [
    # "oh no, it's not 8 bus, it's Airbus", "not 8 bus, Airbus", "no, not carriers, careers"
    re.compile(r"^\W*" + _NO + r"*(?:(?:it'?s|it\s+is|that'?s|i\s+said)\s+)?not\s+(?P<wrong>[^,.;!?]+?)\W+"
               r"(?:(?:it'?s|it\s+is|but|i\s+said|i\s+meant|i\s+mean)\s+)?(?P<right>[^,;!?]+?)\W*$", re.I),
    # "no, I said Airbus careers", "no I meant Airbus", "sorry, it's Airbus careers"
    re.compile(r"^\W*" + _NO + r"+(?:i\s+(?:said|meant|mean)|it'?s|it\s+is|it\s+should\s+be|search\s+for)\s+(?P<right>[^;!?]+?)\W*$", re.I),
    re.compile(r"^\W*i\s+(?:said|meant)\s+(?P<right>[^;!?]+?)\W*$", re.I),
]


_COMMAND = re.compile(r"^\W*(?:send|open|call|message|text|play|tell|ask|set|close|quit|turn|show|read|check|email|whatsapp)\b", re.I)


def _spelled(text: str) -> str:
    """"A I R B U S" or "A-I-R-B-U-S" (spelling a word out) back into "AIRBUS"."""
    return re.sub(r"\b(?:[A-Za-z][\s.-]+){2,}[A-Za-z]\b", lambda m: re.sub(r"[\s.-]", "", m.group(0)), text)


def _norm(s: str) -> str:
    return re.sub(r"\W+", " ", (s or "").lower()).strip()


def _correction(text: str) -> Optional[str]:
    if not _last_search["q"] or time.time() - _last_search["at"] > CORRECT_SECONDS:
        return None
    for pat in _CORRECTION:
        m = pat.match(text)
        if not m:
            continue
        right = _spelled(m.group("right")).strip(" .")
        wrong = (m.groupdict().get("wrong") or "").strip(" .")
        last = _last_search["q"]
        if not right or _VAGUE.match(right) or _COMMAND.match(right):
            return None                                   # "no, not Amma, send it to Ramya": a new request, not a fix
        if wrong and _norm(wrong) not in _norm(last):
            return None                                   # it isn't correcting the search
        if _norm(right) == _norm(wrong) or _norm(right) == _norm(last) or (not wrong and _norm(right) in _norm(last)):
            # Heard the same thing again: searching again would show the same wrong page.
            return (f"I heard \"{right}\" again, so I'm still getting that word wrong. Could you spell it out, "
                    f"letter by letter, or say it another way?")
        if wrong and _norm(wrong) in _norm(last):
            q = re.sub(re.escape(wrong), right, last, count=1, flags=re.I)
            if q == last:                                  # different spacing or punctuation: rebuild from words
                q = _norm(last).replace(_norm(wrong), right, 1)
        else:
            q = right
        return _search(q, _last_search["site"], _last_search["browser"])
    return None


def _route(text: str) -> Optional[str]:
    try:
        if _pending["q"] and time.time() - _pending["at"] < PENDING_SECONDS and _YES_SEARCH.match(text):
            q = _pending["q"]
            _pending.update(q="", at=0.0)
            return _search(q, "google", _browser_for_web())
        _pending.update(q="", at=0.0)
        if fixed := _correction(_spelled(text)):
            return fixed
        if wa := _whatsapp(text):
            # Through execute_tool, so the contact lookup and the spoken yes/no happen exactly as when
            # the AI brain sends it: you hear who and what, and nothing goes without a clear yes.
            return tools.execute_tool("whatsapp_send", {"contact": wa[0], "message": wa[1]})
        if bs := _browser_search(text):
            return _search(*bs)
        if m := _VOL.match(text):
            return phrasing.humanize("set_volume", tools.set_volume(int(m.group(1))))
        if _TIME.match(text):
            return phrasing.humanize("get_time", tools.get_time())
        if _LIST.match(text):
            return phrasing.humanize("list_todos", tools.list_todos())
        if _BRIEF.match(text):
            return tools.get_briefing_text()
        if _MAIL_OPEN.match(text):
            return phrasing.humanize("open_app", tools.open_app("Mail"))
        if _MAIL_CHECK.match(text):
            return phrasing.humanize("check_mail", tools.check_mail())
        if _ACTIVE.match(text):
            return tools.active_window()
        if _WINDOWS.match(text):
            return tools.list_windows()
        if m := _TIMER.match(text):
            n, unit = next(g for g in m.groups()[0::2] if g), next(g for g in m.groups()[1::2] if g)
            n = _WORDNUM.get(n.lower(), None) or float(n)
            minutes = n * (60 if unit.lower().startswith("h") else 1 / 60 if unit.lower().startswith("s") else 1)
            return tools.execute_tool("set_timer", {"minutes": minutes, "label": (m.group("label") or "").strip()})
        if m := _ALARM.match(text):
            return tools.execute_tool("set_timer", {"at": m.group("at")})
        for pat, action in _SYS:
            if pat.match(text):
                return tools.execute_tool("system_control", {"action": action})
        if _SCREENSHOT.match(text):
            return tools.execute_tool("take_screenshot", {})
        if _STATUS.match(text):
            return tools.execute_tool("system_status", {})
        if m := _DONE.match(text):
            return phrasing.humanize("complete_todo", tools.complete_todo(int(m.group(1))))
        if _NEXT.match(text):
            return phrasing.humanize("music_control", tools.music_control("next"))
        if _PREV.match(text):
            return phrasing.humanize("music_control", tools.music_control("previous"))
        if _NOWPLAYING.match(text):
            return phrasing.humanize("music_control", tools.music_control("status"))
        if _PLAY.match(text):
            return phrasing.humanize("music_control", tools.music_control("play"))
        if _PAUSE.match(text):
            return phrasing.humanize("music_control", tools.music_control("pause"))
        if m := _QUIT.match(text):
            try:
                return phrasing.humanize("quit_app", tools.quit_app(m.group(1).strip()))
            except Exception:
                return None      # "close the door": not an app, let the agent decide
        if m := _FILE.match(text):
            return phrasing.humanize("open_file", tools.open_file(m.group(1).strip(), m.group(2)))
        if m := _APP.match(text):
            try:
                name = _BROWSER_NAMES.get(m.group(1).strip().lower(), m.group(1).strip())   # "chrome" is "Google Chrome"
                said = phrasing.humanize("open_app", tools.open_app(name))
                remember_opened(name)
                return said
            except Exception:
                return _not_an_app(m.group(1).strip())   # a web page, a short question, or (a file?) the full agent
    except Exception as e:
        print(f"  (fast route for {text[:60]!r} failed: {type(e).__name__}: {e})")
        log.info("fast route failed for %r", text[:200], exc_info=True)
        return spoken_error(f"ERROR: {type(e).__name__}: {e}" + tools.permission_hint(str(e)))
    return None
