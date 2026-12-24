"""Doing each command on the Mac. Every action says what happened in one line (that line goes back to the brain),
and Jarvis's pointer glides to where it acts first, so you can watch it work step by step."""
from __future__ import annotations

import logging
import re
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
from urllib.parse import quote_plus, urlsplit

from . import config, macos, mouse, pointer

log = logging.getLogger("actions")


@dataclass
class Result:
    ok: bool
    text: str                 # what happened, in a line; for `read`, the page text too
    look: bool = False        # the brain should see this and go on (the page it read)


SEARCH_SITES = {
    "google": "https://www.google.com/search?q={q}",
    "youtube": "https://www.youtube.com/results?search_query={q}",
    "maps": "https://www.google.com/maps/search/{q}",
    "amazon": "https://www.amazon.in/s?k={q}",
    "github": "https://github.com/search?q={q}",
}
PROCESS_NAMES = {"Google Chrome": "Google Chrome", "Brave Browser": "Brave Browser", "Microsoft Edge": "Microsoft Edge",
                 "Safari": "Safari", "Firefox": "firefox", "Arc": "Arc"}
_DOMAIN = re.compile(r"^(?:https?://)?[a-z0-9-]+(?:\.[a-z0-9-]+)*\.[a-z]{2,}(?:[/?#]\S*)?$", re.I)
_FOLDERS = {"downloads": "~/Downloads", "desktop": "~/Desktop", "documents": "~/Documents", "home": "~",
            "applications": "/Applications", "pictures": "~/Pictures", "music": "~/Music", "movies": "~/Movies"}


def _run(cmd: list, timeout: int = 15):
    return subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)


def _host(url: str) -> str:
    host = (urlsplit(url).hostname or "").lower()
    return host[4:] if host.startswith("www.") else host


def is_web(target: str) -> bool:
    t = target.strip()
    return t.lower().startswith(("http://", "https://")) or bool(_DOMAIN.match(t))


def web_address(target: str) -> str:
    t = target.strip().rstrip(".")
    return t if t.lower().startswith(("http://", "https://")) else "https://" + t


# ---------------------------------------------------------------- apps and browsers

# What people call an app, to the name macOS knows it by ("open Chrome" failed on Dec 21: the app is Google Chrome).
APP_NAMES = {"chrome": "Google Chrome", "google chrome": "Google Chrome", "google": "Google Chrome",
             "safari": "Safari", "firefox": "Firefox", "brave": "Brave Browser", "edge": "Microsoft Edge",
             "microsoft edge": "Microsoft Edge", "arc": "Arc", "vs code": "Visual Studio Code",
             "vscode": "Visual Studio Code", "code": "Visual Studio Code", "settings": "System Settings",
             "system preferences": "System Settings", "app store": "App Store", "whatsapp": "WhatsApp",
             "word": "Microsoft Word", "excel": "Microsoft Excel", "powerpoint": "Microsoft PowerPoint",
             "teams": "Microsoft Teams", "outlook": "Microsoft Outlook", "files": "Finder", "finder": "Finder"}
_BROWSER_WORDS = re.compile(r"\b(google chrome|chrome|safari|firefox|brave|microsoft edge|edge|arc)\b", re.I)


def app_name(name: str) -> str:
    n = re.sub(r"(?i)\s+(?:app|application|browser)$", "", " ".join(str(name).split())).strip()
    return APP_NAMES.get(n.lower(), n)


def browser_named(text: str) -> Optional[str]:
    """The browser named in what he said ("open Safari and search Nifty" -> "Safari"), or None."""
    m = _BROWSER_WORDS.search(text or "")
    return APP_NAMES[m.group(1).lower()] if m else None


def installed(app: str) -> bool:
    if not macos.IS_MAC:
        return False
    try:
        return _run(["open", "-Ra", app], timeout=10).returncode == 0
    except Exception:
        return False


def _find_app(name: str) -> Optional[str]:
    """An installed app whose name contains `name` ("Telegram" finds "Telegram Desktop"), via Spotlight."""
    word = re.sub(r"[^A-Za-z0-9 .+&-]", "", name).strip()
    if len(word) < 2 or not macos.IS_MAC:
        return None
    try:
        out = _run(["mdfind", f"kMDItemContentType == 'com.apple.application-bundle' && kMDItemDisplayName == "
                              f"'*{word}*'cd"], timeout=10).stdout
    except Exception:
        return None
    names = sorted({Path(line.strip()).stem for line in out.splitlines()
                    if line.strip().endswith(".app") and "/Library/" not in line}, key=len)
    return names[0] if names else None


def pick_browser(named: Optional[str] = None) -> tuple:
    """(the browser to use, or None for the Mac's default browser; a note when it isn't the one he named)."""
    if named:
        if installed(named):
            return named, ""
        fallback = config.BROWSER_APP if config.BROWSER_APP != named and installed(config.BROWSER_APP) else None
        if fallback is None and named != "Safari" and installed("Safari"):
            fallback = "Safari"
        return fallback, f"{named} isn't installed, so I used {fallback or 'your default browser'}. "
    if installed(config.BROWSER_APP):
        return config.BROWSER_APP, ""
    return (("Safari", "") if installed("Safari") else (None, ""))


# ---------------------------------------------------------------- open

def open_target(target: str, browser: Optional[str] = None) -> Result:
    target = " ".join(target.split()).rstrip(".")
    if is_web(target):
        url = web_address(target)
        app, note = pick_browser(browser)
        if app is not None and _run(["open", "-a", app, url]).returncode == 0:
            remember(app)
            point_at_window(PROCESS_NAMES.get(app, app), f"Opened {_host(url)}", "page")
            return Result(True, f"{note}Opened {_host(url)} in {app}.")
        if _run(["open", url]).returncode != 0:
            return Result(False, f"Couldn't open {url}.")
        return Result(True, f"{note}Opened {_host(url)} in your default browser.")
    folder = _FOLDERS.get(re.sub(r"(?i)^(?:the|my)\s+|\s+folder$", "", target).lower())
    if folder:
        path = str(Path(folder).expanduser())
        return Result(_run(["open", path]).returncode == 0, f"Opened {path}.")
    name = app_name(target)
    r = _run(["open", "-a", name])
    if r.returncode != 0:
        found = _find_app(name)
        if found is None or _run(["open", "-a", found]).returncode != 0:
            return Result(False, f"There's no app called {name} on this Mac.")
        name = found
    remember(name)
    point_at_window(name, f"Opened {name}", "center", wait=0.6)
    return Result(True, f"Opened {name}.")


def point_at_window(process: str, label: str, aim: str = "center", wait: float = 0.8):
    if pointer.running():
        time.sleep(wait)                                   # its window takes a moment to come up
        pointer.point_at(process, label, aim=aim, settle=0)


# ---------------------------------------------------------------- searching like a person

# Before every letter it checks the browser is still in front, so if you click somewhere else the typing stops
# instead of landing in another app.
_FRONT_THEN = """on run argv
  set want to item 1 of argv
  set what to item 2 of argv
  tell application "System Events"
    set nowFront to name of first process whose frontmost is true
    if nowFront is not want then return "moved:" & nowFront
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


def type_in_browser(app: str, query: str) -> bool:
    """The browser comes forward, a new tab opens and the search is typed into its address bar letter by letter,
    with the pointer at the address bar. False (and nothing typed) when it can't."""
    proc = PROCESS_NAMES.get(app)
    if not macos.IS_MAC or not proc or not macos.accessibility_ok():
        return False
    if _run(["open", "-a", app]).returncode != 0:
        return False
    for _ in range(30):                                    # up to 3 s for it to come to the front
        try:
            if macos.osascript('tell application "System Events" to get name of first process whose frontmost is true',
                               timeout=5).strip() == proc:
                break
        except Exception:
            return False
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
    time.sleep(0.25)
    drawn = pointer.point_at(proc, f"Typing into {app}", aim="address", press=True)
    print(f"  ⌨ {query}", end="", flush=True)
    typed = ""
    for ch in query:
        if not press(ch):
            print("  (you switched apps, so I stopped typing)")
            return False
        typed += ch
        if drawn:
            pointer.say(f"⌨ {typed}")
        time.sleep(config.TYPE_DELAY)
    print("", flush=True)
    return press("return")


def search(query: str, site: str = "google", browser: Optional[str] = None) -> Result:
    """Search in the browser he named (or the usual one). The reply names the browser that was really used."""
    query = " ".join(query.split())
    if not query:
        return Result(False, "Nothing to search for.")
    app, note = pick_browser(browser)
    remember(app)
    if app is not None and site == "google" and type_in_browser(app, query):
        pointer.say(f"Searching Google for {query}")
        return Result(True, f"{note}Searched Google for {query} in {app}.")
    url = SEARCH_SITES.get(site, SEARCH_SITES["google"]).format(q=quote_plus(query))
    where = "" if site == "google" else f" on {site.title()}"
    if app is not None and _run(["open", "-a", app, url]).returncode == 0:
        return Result(True, f"{note}Searched{where} for {query} in {app}.")
    if _run(["open", url]).returncode != 0:
        return Result(False, f"Couldn't open a browser to search for {query}.")
    return Result(True, f"{note}Searched{where} for {query} in your default browser.")


# ---------------------------------------------------------------- reading a page to answer from it

_SKIP = re.compile(r"(^|\.)(youtube\.com|youtu\.be|facebook\.com|instagram\.com|x\.com|twitter\.com|tiktok\.com|"
                   r"pinterest\.com|linkedin\.com)$", re.I)


_NEWSY = re.compile(r"\b(latest|news|today|todays|this week|this morning|update[sd]?|happening|current|right now|"
                    r"headlines?|market|markets|stocks?|sensex|nifty|price|score|results?)\b", re.I)


def _ddg_text(query: str, n: int) -> list:
    from ddgs import DDGS
    for backend in ("auto", "duckduckgo", "bing", "brave"):
        try:
            got = DDGS().text(query, max_results=n, backend=backend) or []
        except TypeError:                                   # an older ddgs without backends
            got = DDGS().text(query, max_results=n) or []
        except Exception as e:
            log.info("web search (%s) failed: %s", backend, e)
            continue
        got = [r for r in got if str(r.get("href", "")).startswith("http")]
        if got:
            return got
    return []


def _ddg_news(query: str, n: int) -> list:
    from ddgs import DDGS
    try:
        try:
            got = DDGS().news(query, region=config.NEWS_REGION, max_results=n) or []
        except TypeError:                                   # an older ddgs without region
            got = DDGS().news(query, max_results=n) or []
    except Exception as e:
        log.info("news search failed: %s", e)
        return []
    return [{"title": r.get("title"), "href": r.get("url") or r.get("href"), "body": r.get("body"),
             "source": r.get("source"), "date": r.get("date")} for r in got if str(r.get("url") or r.get("href") or "").startswith("http")]


def _google_news(query: str, n: int) -> list:
    """Google News' public RSS feed: headlines with their source and time, no key needed."""
    import xml.etree.ElementTree as ET
    import httpx
    r = httpx.get("https://news.google.com/rss/search", timeout=15, follow_redirects=True,
                  params={"q": query, "hl": "en-IN", "gl": "IN", "ceid": "IN:en"})
    r.raise_for_status()
    out = []
    for item in ET.fromstring(r.text).iter("item"):
        source = item.find("source")
        out.append({"title": (item.findtext("title") or "").strip(), "href": (item.findtext("link") or "").strip(),
                    "body": "", "source": source.text if source is not None else "",
                    "date": (item.findtext("pubDate") or "").strip()})
        if len(out) >= n:
            break
    return out


def web_results(query: str, n: int = 6) -> list:
    """Search results, from the first search that gives any: DuckDuckGo's backends in turn, then news searches."""
    got = _ddg_text(query, n)
    if not got:
        got = _ddg_news(query, n)
    if not got:
        try:
            got = _google_news(query, n)
        except Exception as e:
            log.info("Google News failed: %s", e)
    return got


# "today's news", "latest headlines December 24 2026": news with no subject and no place. Dec 24: the brain wrote
# read "today's news December 24 2026" and the news search, with no region, answered with Australian local stories.
_MONTHS = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*"
_JUST_NEWS = re.compile(
    r"^(?:(?:what(?:'s| is| are| was| were)?|tell me|give me|read|the|today'?s|todays|latest|top|current|breaking|big|"
    r"main|important|this morning'?s|morning|evening|daily)\s+)*(?:news|headlines?|news headlines)"
    r"(?:\s+(?:today|now|for today|this morning|of the day|update))*"
    rf"(?:\s+(?:on\s+)?(?:\d{{1,2}}\s+{_MONTHS}|{_MONTHS}\s+\d{{1,2}})(?:,?\s+\d{{4}})?)?\W*$", re.I)


def news_query(query: str) -> str:
    """The search for `query`: plain "today's news" becomes the top news of NEWS_COUNTRY (India unless set)."""
    q = " ".join((query or "").split())
    if config.NEWS_COUNTRY and _JUST_NEWS.match(q):
        return f"{config.NEWS_COUNTRY} top news today"
    return q


def news_results(query: str, n: int = 8) -> list:
    """The latest headlines: a news search first, then Google News, then an ordinary search."""
    query = news_query(query)
    got = _ddg_news(query, n)
    if not got:
        try:
            got = _google_news(query, n)
        except Exception as e:
            log.info("Google News failed: %s", e)
    return got or _ddg_text(query, n)


def page_text(url: str, limit: int = 6000) -> str:
    import httpx
    from bs4 import BeautifulSoup
    r = httpx.get(url, timeout=20, follow_redirects=True, headers={"User-Agent": "Mozilla/5.0 (personal assistant)"})
    r.raise_for_status()
    soup = BeautifulSoup(r.text, "html.parser")
    for t in soup(["script", "style", "nav", "footer", "header", "aside", "form", "noscript"]):
        t.decompose()
    text = re.sub(r"\n{3,}", "\n\n", soup.get_text("\n", strip=True))
    return text[:limit]


def _listing(results: list) -> str:
    rows = []
    for r in results:
        when = f", {r['date']}" if r.get("date") else ""
        src = f" ({r['source']}{when})" if r.get("source") else (f" ({r['date']})" if r.get("date") else "")
        body = f": {r['body']}" if r.get("body") else ""
        rows.append(f"- {r.get('title')}{src}{body} [{_host(r.get('href') or '')}]")
    return "\n".join(rows)


def read(target: str) -> Result:
    """Look something up in the background (no browser, nothing on screen, as asked on Dec 19): search, read the best
    pages, and hand their text to the brain to answer from. For news ("latest", "today", "market"), the latest
    headlines with their sources and times come first."""
    target = " ".join(target.split())
    pointer.say(f"Looking up {target}")
    if is_web(target):
        results, pages = [], [web_address(target)]
    else:
        newsy = bool(_NEWSY.search(target))
        try:
            results = news_results(target) if newsy else web_results(target)
        except Exception as e:
            return Result(False, f"The web search failed ({type(e).__name__}).", look=True)
        if not results:
            return Result(False, f"No results for {target}: the searches gave nothing back.", look=True)
        pages = [r["href"] for r in results if r.get("href") and not _SKIP.search(_host(r["href"]))
                 and _host(r["href"]) != "news.google.com"][:3]
        if newsy:
            # Headlines are an answer by themselves; the top article, if it reads, adds the detail.
            text = ""
            for url in pages[:2]:
                try:
                    text = page_text(url, limit=3500)
                    if len(text.strip()) >= 200:
                        break
                except Exception:
                    text = ""
            detail = f"\nTop article ({url}):\n{text}" if text and len(text.strip()) >= 200 else ""
            return Result(True, f"Latest headlines for {target}:\n{_listing(results)}{detail}", look=True)
    failed = []
    for url in pages:
        try:
            text = page_text(url)
        except Exception as e:
            failed.append(f"{_host(url)} ({type(e).__name__})")
            continue
        if len(text.strip()) < 200:
            failed.append(f"{_host(url)} (almost no text)")
            continue
        others = _listing([r for r in results if r.get("href") != url])
        note = f" Couldn't read: {', '.join(failed)}." if failed else ""
        return Result(True, f"Read {url}.{note}\nPage text:\n{text}" + (f"\nOther results:\n{others[:1500]}" if others else ""),
                      look=True)
    listing = _listing(results)[:2500]
    return Result(bool(listing), (f"Couldn't read the pages ({', '.join(failed)}), but the search results say:\n{listing}"
                                  if listing else f"Couldn't read {', '.join(failed) or 'the page'}."), look=True)


# ---------------------------------------------------------------- typing and keys in the app in front

_TYPE = """on run argv
  tell application "System Events" to keystroke (item 1 of argv)
end run"""
_KEY_CODES = {"return": 36, "enter": 76, "tab": 48, "space": 49, "delete": 51, "backspace": 51, "escape": 53,
              "esc": 53, "left": 123, "right": 124, "down": 125, "up": 126, "home": 115, "end": 119,
              "pageup": 116, "pagedown": 121, **{f"f{i}": c for i, c in zip(range(1, 13),
                                                                           (122, 120, 99, 118, 96, 97, 98, 100, 101, 109, 103, 111))}}
_MODS = {"cmd": "command down", "command": "command down", "ctrl": "control down", "control": "control down",
         "alt": "option down", "option": "option down", "opt": "option down", "shift": "shift down"}


def _accessibility() -> Result | None:
    if not macos.IS_MAC:
        return Result(False, "Typing and keys only work on a Mac.")
    if not macos.accessibility_ok():
        return Result(False, f"I can't type or press keys yet: {macos.ACCESSIBILITY_HOW}.")
    return None


# ---------------------------------------------------------------- where typing goes
# Dec 22: "type ..." went into Terminal, because Terminal (where Jarvis runs, and where he types requests) was in
# front. Typing or pressing keys never goes into the window Jarvis runs in: the app he was last working in comes
# forward first (the app in front when he pressed the talk key, or the last one Jarvis opened or used), and with
# none known, nothing is typed and he's asked which app. Typing into Terminal can also run a command line.

_HOSTS = {"terminal", "iterm", "iterm2", "warp", "alacritty", "kitty", "wezterm", "wezterm-gui", "ghostty", "hyper",
          "python", "python3", "jarvis"}
TARGET = {"app": None}
_ACTIVATE = """on run argv
  tell application (item 1 of argv) to activate
end run"""


def front_app() -> str:
    """The name of the app in front, or "" when it can't be read."""
    if not macos.IS_MAC:
        return ""
    try:
        return macos.osascript('tell application "System Events" to get name of first process whose frontmost is true',
                               timeout=5).strip()
    except Exception:
        return ""


def is_host(app: str) -> bool:
    """Is this the app Jarvis itself runs in (Terminal and the like)?"""
    return (app or "").strip().lower() in _HOSTS


def remember(app: Optional[str]) -> None:
    """The app he is working in, for typing and keys. Terminal and the like are never remembered."""
    if app and not is_host(app):
        TARGET["app"] = app


def _into_target(what: str) -> Result | None:
    """Bring the app he was working in to the front when the window Jarvis runs in is there. None when typing can go
    ahead, else why it didn't."""
    front = front_app()
    if not front:
        return None                                  # can't tell: as before
    if not is_host(front):
        remember(front)
        return None
    app = TARGET["app"]
    if not app:
        return Result(False, f"{front} is in front, and that's where I run, so I didn't {what} there. "
                             "Say which app first, like \"open Chrome\", or click into it and ask again.")
    try:
        macos.osascript(_ACTIVATE, app, timeout=5)
    except Exception:
        pass
    for _ in range(20):                              # up to 2 s for it to come to the front
        time.sleep(0.1)
        now = front_app()
        if now and not is_host(now):
            print(f"  ({app} brought to the front to {what} there, not in {front})", flush=True)
            time.sleep(0.15)
            return None
    return Result(False, f"I couldn't bring {app} to the front, so I didn't {what} into {front}.")


def type_text(text: str) -> Result:
    if (no := _accessibility()) is not None:
        return no
    if (no := _into_target("type")) is not None:
        return no
    for i, line in enumerate(text.split("\n")):
        if i and is_host(front_app()):
            return Result(False, "You switched to Terminal while I was typing, so I stopped.")
        if i:
            macos.osascript('tell application "System Events" to key code 36')
        if line:
            macos.osascript(_TYPE, line)
    where = front_app()
    return Result(True, f"Typed {len(text)} characters" + (f" in {where}." if where else "."))


def press(keys: list) -> Result:
    if (no := _accessibility()) is not None:
        return no
    if (no := _into_target(f"press {'+'.join(keys)}")) is not None:
        return no
    mods = [_MODS[k] for k in keys if k in _MODS]
    main = [k for k in keys if k not in _MODS and k != "fn"]
    if len(main) != 1:
        return Result(False, f"Can't press {'+'.join(keys)}.")
    key = main[0]
    using = f" using {{{', '.join(mods)}}}" if mods else ""
    if key in _KEY_CODES:
        script = f'tell application "System Events" to key code {_KEY_CODES[key]}{using}'
    else:
        script = f'tell application "System Events" to keystroke "{key.replace(chr(34), "")}"{using}'
    macos.osascript(script)
    return Result(True, f"Pressed {'+'.join(keys)}.")


# ---------------------------------------------------------------- the mouse

def under(cmd) -> str:
    """What a click lands on (title and description from the Accessibility tree), for the safety gate. A named click
    keeps what it found in cmd.args["_found"], so it clicks the same thing it was checked on."""
    if getattr(cmd, "verb", "") != "click" or not macos.IS_MAC:
        return ""
    try:
        if "name" in cmd.args:
            if "_found" not in cmd.args:
                cmd.args["_found"] = mouse.find(cmd.args["name"])
            found = cmd.args["_found"]
            return found.words() if found else ""
        if "px" in cmd.args:
            return mouse.at(cmd.args["px"], cmd.args["py"]).words()
    except mouse.MouseError:
        return ""
    return ""


def click(args: dict) -> Result:
    """click "Name" (found in the app in front), or a point in macOS points (px, py) from screen control."""
    if (no := _accessibility()) is not None:
        return no
    try:
        if "name" in args:
            found = args["_found"] if "_found" in args else mouse.find(args["name"])
            if found is None:
                return Result(False, f'There\'s no "{args["name"]}" I can find in the app in front.')
            mouse.click(found.x, found.y)
            what = found.title or args["name"]
            return Result(True, f'Clicked "{what}"' + (f" ({found.role[2:].lower()})" if found.role else "") + ".")
        mouse.click(args["px"], args["py"], args.get("button", "left"), args.get("count", 1))
        what = f' "{args["label"]}"' if args.get("label") else ""
        return Result(True, f"Clicked{what}.")
    except mouse.MouseError as e:
        return Result(False, f"I couldn't click: {e}.")


def mouse_step(verb: str, args: dict) -> Result:
    """move / drag / scroll, with points already in macOS points."""
    if (no := _accessibility()) is not None:
        return no
    try:
        if verb == "move":
            mouse.move(args["px"], args["py"])
            return Result(True, "Moved the pointer.")
        if verb == "drag":
            mouse.drag(args["px1"], args["py1"], args["px2"], args["py2"])
            return Result(True, "Dragged.")
        if verb == "scroll":
            mouse.scroll(args["px"], args["py"], args["dx"], args["dy"])
            return Result(True, "Scrolled.")
    except mouse.MouseError as e:
        return Result(False, f"I couldn't move the mouse: {e}.")
    return Result(False, f"Nothing runs {verb}.")


# ---------------------------------------------------------------- WhatsApp
#
# Dec 22 run: the name showed in WhatsApp's search results, but the old script's blind Down and Return never opened
# the chat, so "Ok" was typed nowhere and Jarvis still said it was sent. Now every step is checked on the screen
# (through the Accessibility tree) before the next one, and Jarvis stops and says which check failed:
#   1. search for the name, then open the top result (Return first, then Down and Return)
#   2. check: WhatsApp is in front, the selected box is the message box (not the search box), and the name shows on
#      the right side of the window, where the open chat's header is (search results are on the left)
#   3. type the message, then check the message box holds it
#   4. Enter only with WHATSAPP_AUTO_SEND=1 and only after check 3, then check the box emptied
# The name and the message come in through argv, so neither can turn into script.

_WA_SEARCH = """on run argv
  set who to item 1 of argv
  tell application "WhatsApp" to activate
  delay 0.8
  tell application "System Events"
    set nowFront to name of first process whose frontmost is true
    if nowFront is not "WhatsApp" then return "not-front"
    tell process "WhatsApp"
      keystroke "f" using command down
      delay 0.4
      keystroke "a" using command down
      key code 51
      keystroke who
      delay 1.6
    end tell
  end tell
  return "ok"
end run"""

# How to open the top search result, tried in this order. Which one works depends on the WhatsApp version.
WA_OPEN_WAYS = {
    "Return": "key code 36",
    "Down then Return": "key code 125\n      delay 0.3\n      key code 36",
}

# Click the top search result whose text starts with the name, on the left part of the window (the chat list and
# search results; the search box itself is skipped). Dec 22: Return and Down then Return both left the chat closed
# on his WhatsApp, so this is tried first. Answers "clicked N" (N results matched), "none", or "not-front".
_WA_CLICK = """property visited : 0
property bestY : 100000
property best : {}
property matched : 0

on run argv
  set who to item 1 of argv
  set visited to 0
  set bestY to 100000
  set best to {}
  set matched to 0
  tell application "System Events"
    set nowFront to name of first process whose frontmost is true
    if nowFront is not "WhatsApp" then return "not-front"
    tell process "WhatsApp"
      set {wx, wy} to position of front window
      set {ww, wh} to size of front window
      my findLeft(front window, who, wx + ww * 0.45, 0)
      if best is {} then return "none"
      set {bx, by, bw, bh} to best
      click at {(bx + bw / 2) as integer, (by + bh / 2) as integer}
    end tell
  end tell
  delay 1.2
  return "clicked " & matched
end run

on findLeft(el, who, maxX, depth)
  if depth > 12 or visited > 2000 then return
  tell application "System Events"
    try
      set kids to UI elements of el
    on error
      return
    end try
    repeat with k in kids
      set visited to visited + 1
      set r to ""
      try
        set r to role of k as text
      end try
      if r is not in {"AXTextField", "AXSearchField", "AXTextArea"} then
        set words_ to {}
        try
          set end of words_ to (name of k as text)
        end try
        try
          set end of words_ to (description of k as text)
        end try
        try
          set end of words_ to (value of k as text)
        end try
        repeat with w in words_
          if (w as text) starts with who then
            try
              set {kx, ky} to position of k
              set {kw, kh} to size of k
              if kx < maxX and kw > 0 and kh > 0 then
                set matched to matched + 1
                if ky < bestY then
                  set bestY to ky
                  set best to {kx, ky, kw, kh}
                end if
              end if
            end try
            exit repeat
          end if
        end repeat
      end if
      my findLeft(k, who, maxX, depth + 1)
    end repeat
  end tell
end findLeft"""

_WA_OPEN = """on run argv
  tell application "System Events"
    set nowFront to name of first process whose frontmost is true
    if nowFront is not "WhatsApp" then return "not-front"
    tell process "WhatsApp"
      {keys}
      delay 1.2
    end tell
  end tell
  return "ok"
end run"""

# What's on the screen now, one fact a line, so a failed check can say exactly what it saw. `hits` counts texts that
# start with the name on the right part of the window (left of 35% of the width is the chat list and search results).
_WA_STATE = """property visited : 0

on run argv
  set who to item 1 of argv
  set visited to 0
  set fRole to ""
  set fDesc to ""
  set fHint to ""
  set fVal to ""
  set hits to 0
  tell application "System Events"
    set nowFront to name of first process whose frontmost is true
    tell process "WhatsApp"
      try
        set f to value of attribute "AXFocusedUIElement"
        try
          set fRole to role of f as text
        end try
        try
          set fDesc to description of f as text
        end try
        try
          set fHint to value of attribute "AXPlaceholderValue" of f as text
        end try
        try
          set v to value of f
          if v is not missing value then set fVal to v as text
        end try
      end try
      try
        set {wx, wy} to position of front window
        set {ww, wh} to size of front window
        set hits to my countName(front window, who, wx + ww * 0.35, 0)
      end try
    end tell
  end tell
  return "front=" & nowFront & linefeed & "role=" & fRole & linefeed & "desc=" & fDesc & linefeed & "hint=" & fHint & linefeed & "hits=" & hits & linefeed & "value=" & fVal
end run

on countName(el, who, minX, depth)
  if depth > 12 or visited > 2000 then return 0
  set n to 0
  tell application "System Events"
    try
      set kids to UI elements of el
    on error
      return 0
    end try
    repeat with k in kids
      set visited to visited + 1
      set words_ to {}
      try
        set end of words_ to (name of k as text)
      end try
      try
        set end of words_ to (description of k as text)
      end try
      try
        set end of words_ to (value of k as text)
      end try
      repeat with w in words_
        if (w as text) starts with who then
          try
            set {kx, ky} to position of k
            if kx is greater than or equal to minX then set n to n + 1
          end try
          exit repeat
        end if
      end repeat
      set n to n + (my countName(k, who, minX, depth + 1))
    end repeat
  end tell
  return n
end countName"""

_WA_TYPE = """on run argv
  set msg to item 1 of argv
  tell application "System Events"
    set nowFront to name of first process whose frontmost is true
    if nowFront is not "WhatsApp" then return "not-front"
    tell process "WhatsApp" to keystroke msg
  end tell
  delay 0.4
  return "ok"
end run"""

_WA_ENTER = 'tell application "System Events" to tell process "WhatsApp" to key code 36'


@dataclass
class ChatState:
    """What the Accessibility tree showed in WhatsApp at one moment."""
    front: str = ""
    role: str = ""             # the selected element's role: AXTextArea / AXTextField for a text box
    desc: str = ""
    hint: str = ""             # its placeholder ("Search", "Type a message")
    hits: int = 0              # texts starting with the name on the right side, where the chat's header is
    value: str = ""            # what's in the selected box

    @property
    def box_selected(self) -> bool:
        """The message box has the cursor: a text box that isn't the search box."""
        return (self.role in ("AXTextArea", "AXTextField")
                and "search" not in f"{self.desc} {self.hint}".lower())

    @property
    def name_shown(self) -> bool:
        return self.hits > 0

    def holds(self, text: str) -> bool:
        return " ".join(text.split()).lower() in " ".join(self.value.split()).lower()

    def seen(self) -> str:
        """For the log and the terminal: what Jarvis saw, so a failed check can be fixed from the log alone."""
        box = f"{self.role or 'nothing'}" + (f" '{self.desc or self.hint}'" if (self.desc or self.hint) else "")
        return f"front={self.front or '?'}, selected={box}, name on the right={self.hits}"


def _chat_state(who: str) -> ChatState:
    try:
        out = macos.osascript(_WA_STATE, who, timeout=15)
    except Exception as e:
        log.warning("whatsapp state check failed: %s", e)
        return ChatState()
    facts = {}
    lines = out.split("\n")
    for i, line in enumerate(lines):
        key, _, val = line.partition("=")
        if key == "value":                       # the message can have line breaks: the rest is all value
            facts["value"] = "\n".join([val] + lines[i + 1:])
            break
        facts[key] = val
    try:
        hits = int(facts.get("hits", "0") or 0)
    except ValueError:
        hits = 0
    return ChatState(facts.get("front", ""), facts.get("role", ""), facts.get("desc", ""), facts.get("hint", ""),
                     hits, facts.get("value", ""))


def _check_line(text: str) -> None:
    """One line in the terminal (and the log) for each check, so his pasted log shows where it stopped."""
    log.info("whatsapp: %s", text)
    print(f"    WhatsApp: {text}", flush=True)


CLICK_WAY = "Click the result"


def _open_chat(to: str):
    """Search for `to`, open the chat and check it's open on `to` with the message box selected.
    (None, how it opened) when it is, else (Result saying what failed, "")."""
    if (no := _accessibility()) is not None:
        return no, ""
    if _run(["open", "-a", "WhatsApp"]).returncode != 0:
        return Result(False, "WhatsApp isn't installed on this Mac."), ""
    pointer.point_at("WhatsApp", f"Finding {to} in WhatsApp", aim="center", settle=0)
    try:
        if macos.osascript(_WA_SEARCH, to, timeout=30) == "not-front":
            return Result(False, "WhatsApp didn't come to the front, so I stopped before typing anything."), ""
    except Exception as e:
        log.warning("whatsapp search failed: %s", e)
        return Result(False, f"WhatsApp's search didn't work, so nothing was sent to {to}."), ""
    _check_line(f"searched for {to!r}")

    # Open the top result, and check the chat really opened on this name with the message box selected: clicking
    # the result first, then the keys.
    state, tried = ChatState(), []
    for way in [CLICK_WAY, *WA_OPEN_WAYS]:
        try:
            if way == CLICK_WAY:
                out = macos.osascript(_WA_CLICK, to, timeout=20)
                if out == "none":
                    _check_line(f"no search result starting with {to!r} on the left to click")
                    tried.append("found no result to click")
                    continue
                if out.startswith("clicked"):
                    _check_line(f"clicked the top result ({out.split()[-1]} matched {to!r})")
            else:
                out = macos.osascript(_WA_OPEN.replace("{keys}", WA_OPEN_WAYS[way]), timeout=15)
            if out == "not-front":
                return Result(False, "WhatsApp went to the back, so I stopped before typing anything."), ""
        except Exception as e:
            log.warning("whatsapp open (%s) failed: %s", way, e)
            _check_line(f"{way} failed: {str(e)[:120]}")
            tried.append(f"{way.lower()} failed")
            continue
        state = _chat_state(to)
        _check_line(f"after {way}: {state.seen()}")
        if state.box_selected and state.name_shown:
            _check_line(f"chat open on {to} ({way}), message box selected")
            return None, way
        tried.append(f"{way.lower()} didn't open it")
    if state.front and state.front != "WhatsApp":
        why = "WhatsApp went to the back"
    elif not state.box_selected:
        why = f"{to}'s chat didn't open (the message box never got the cursor)"
    else:
        why = f"a chat opened, but I couldn't see {to}'s name on it"
    return Result(False, f"{why}, so I didn't type anything. Nothing was sent."), ""


def whatsapp(to: str, text: str = "") -> Result:
    """Find `to` with WhatsApp's own search, open the chat, check it's open on `to` with the message box selected,
    type the message and check it's in the box. With no message, only opens the chat. Enter is left to you unless
    WHATSAPP_AUTO_SEND=1: the top match of a search can be someone else (two Ramyas, a group called Ramya's
    birthday). Never says sent or typed unless the screen showed it."""
    failed, _how = _open_chat(to)
    if failed is not None:
        return failed
    remember("WhatsApp")
    try:                                         # its header showed the name: a real chat, so a name to expect
        from . import contacts
        contacts.remember(to)
    except Exception:
        log.exception("couldn't remember %r", to)
    if not text:
        return Result(True, f"Opened {to}'s chat in WhatsApp.")

    # 3: type, then check the box holds the message.
    try:
        if macos.osascript(_WA_TYPE, text, timeout=30) == "not-front":
            return Result(False, "WhatsApp went to the back before I typed, so nothing was typed or sent.")
    except Exception as e:
        log.warning("whatsapp typing failed: %s", e)
        return Result(False, f"Typing in {to}'s chat failed, so nothing was sent.")
    after = _chat_state(to)
    if not after.holds(text):
        _check_line(f"after typing: {after.seen()}, box holds {after.value[:60]!r}")
        return Result(False, f"I typed the message, but it isn't in {to}'s message box, so nothing is ready to send.")
    _check_line("message is in the box")

    # 4: Enter, only when asked for in .env, and only now that the message is checked.
    if config.WHATSAPP_AUTO_SEND:
        pointer.point_at("WhatsApp", f"Sending to {to}", aim="bottom", press=True)
        try:
            macos.osascript(_WA_ENTER)
        except Exception:
            return Result(False, f"I typed the message to {to} but couldn't press Enter, so it isn't sent.")
        if _chat_state(to).holds(text):
            return Result(False, f"I pressed Enter, but the message is still in {to}'s box, so it isn't sent.")
        return Result(True, f"Sent the WhatsApp message to {to}.")
    pointer.point_at("WhatsApp", "Check it's the right chat, then press Enter", aim="bottom", settle=0)
    return Result(True, f"The message is typed in {to}'s chat in WhatsApp. Check it's the right person, then press "
                        f"Enter to send it.")
