"""What Ira's Dec 16 run showed, each case as it happened:

- "send high message to Ramya": Ramya isn't in the Mac's Contacts, so Jarvis kept asking for a number. It now looks
  her up in WhatsApp's own search, hears "high" as "hi", and asks once (the fast route skips the model's own question).
- market_analysis: Yahoo answered 429 Too Many Requests. A burst of ~26 symbols, each retried on both hosts, caused
  it. Answers are now reused, requests paced, a 429 on every host pauses asking, and US symbols fall back to Stooq.
- "I'm unable to fetch live market data at the moment.Apologies, I couldn't retrieve...": said twice. Now once.
- A Jarvis started by launchd: the doctor now says what starts it (LaunchAgent, Login Item, Jarvis.app) and how to stop it.
"""
import os
import plistlib
import tempfile
import time
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import pytest  # noqa: E402

from assistant import apps, brain, config, core, doctor, finance, lifecycle, macos, router, tools  # noqa: E402
from assistant.safety import Approvals  # noqa: E402

NOW = int(time.time())


# ------------------------------------------------------------ WhatsApp

@pytest.fixture
def approvals(monkeypatch):
    asked = []
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: asked.append(d) or True
    monkeypatch.setattr(tools.SERVICES, "approvals", ap)
    monkeypatch.setattr(macos, "IS_MAC", True)
    return asked


@pytest.mark.parametrize("said,who,msg", [
    ("Okay, send high message to Ramya", "Ramya", "high"),
    ("Send high message to Ramya in WhatsApp.", "Ramya", "high"),
    ("send a good morning message to Amma on whatsapp", "Amma", "good morning"),
    ("send hi message to Ramya", "Ramya", "hi"),
])
def test_send_a_greeting_message_goes_straight_to_whatsapp(said, who, msg):
    assert router._whatsapp(core.tidy(said)) == (who, msg)


@pytest.mark.parametrize("said", ["send the report message to Ravi", "send message", "what's the message from Ramya"])
def test_other_send_requests_are_left_to_the_brain(said):
    assert router._whatsapp(core.tidy(said)) is None


@pytest.mark.parametrize("heard,meant", [("high", "Hi"), ("Hai", "Hi"), ("hii", "Hi"), ("good morning", "good morning"),
                                         ("high five later", "high five later")])
def test_a_one_word_greeting_misheard_is_fixed(heard, meant):
    assert apps._fix_greeting(heard) == meant


def test_the_log_conversation_asks_once_and_searches_whatsapp(approvals, monkeypatch):
    """The exact turn from the log: not in Contacts, said 'high'. One question, then WhatsApp's own search."""
    typed = []
    monkeypatch.setattr(apps, "lookup_contacts", lambda w: [])
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    monkeypatch.setattr(macos, "osascript", lambda script, *args, **k: typed.append(args) or "typed")
    out = router.route(core.tidy("Okay, send high message to Ramya"))
    assert len(approvals) == 1 and "search WhatsApp for Ramya" in approvals[0] and '"Hi"' in approvals[0]
    assert [a for a in typed if a] == [("Ramya", "Hi")]     # (the Accessibility check passes no arguments)
    assert "number" not in out.split("add Ramya")[0]          # no asking for a number first
    assert "press Enter" in out


def test_whatsapp_search_stops_if_whatsapp_isnt_in_front(approvals, monkeypatch):
    monkeypatch.setattr(apps, "lookup_contacts", lambda w: [])
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "not-front")
    out = tools.execute_tool("whatsapp_send", {"contact": "Ramya", "message": "hi"})
    assert "stopped before typing anything" in out


def test_the_search_never_presses_send_by_itself():
    assert "key code 36\n      delay 1.2" in apps._SEARCH_SCRIPT                 # Return only opens the chat
    assert apps._SEARCH_SCRIPT.rstrip().endswith('return "typed"\nend run')
    after_typing = apps._SEARCH_SCRIPT.split("keystroke msg", 1)[1]
    assert "key code 36" not in after_typing and "key code 76" not in after_typing


def test_a_number_not_in_contacts_still_asks_instead_of_searching(approvals, monkeypatch):
    monkeypatch.setattr(apps, "lookup_contacts", lambda w: [])
    out = tools.execute_tool("whatsapp_send", {"contact": "98765", "message": "hi"})
    assert isinstance(out, tools.Question) and not approvals


def test_a_contact_with_a_number_still_sends_directly(approvals, monkeypatch):
    monkeypatch.setattr(apps, "lookup_contacts", lambda w: [{"name": "Ramya", "label": "mobile", "number": "+91 98765 43210"}])
    opened = []
    monkeypatch.setattr(apps.subprocess, "run", lambda a, **k: opened.append(a) or NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", False)
    out = tools.execute_tool("whatsapp_send", {"contact": "Ramya", "message": "high"})
    assert "+919876543210" in approvals[0] and '"Hi"' in approvals[0]
    assert opened and "phone=919876543210" in opened[0][1] and "Press Enter" in out


def test_the_brain_is_told_not_to_ask_twice():
    p = brain._system_prompt({"whatsapp_send"}, "send hi to ramya")
    assert "call the tool straight away" in p and "never ask for a phone number first" in p


# ------------------------------------------------------------ said twice

@pytest.mark.parametrize("raw,spoken", [
    ("I’m unable to fetch live market data at the moment.Apologies, I couldn’t retrieve the latest market information right now.",
     "I’m unable to fetch live market data at the moment."),
    ("I’m unable to retrieve live market data right now.I’m unable to fetch the latest market data at the moment.",
     "I’m unable to retrieve live market data right now."),
    ("Nifty is up 1.2% today. Nifty is up 1.5% this week.", "Nifty is up 1.2% today. Nifty is up 1.5% this week."),
    ("Sent it to Ravi. The meeting moved to 3 PM.", "Sent it to Ravi. The meeting moved to 3 PM."),
    ("Done. Done.", "Done."),
    ("1. Apple\n2. Apple", "1. Apple\n2. Apple"),
])
def test_a_reply_says_each_thing_once(raw, spoken):
    assert brain.clean_reply(raw) == spoken


# ------------------------------------------------------------ Yahoo's 429

def _chart(sym, n=30):
    closes = [100.0 + i for i in range(n)]
    stamps = [NOW - 86400 * (n - i) for i in range(n)]
    return {"chart": {"result": [{"meta": {"symbol": sym, "shortName": sym, "currency": "USD",
                                           "regularMarketPrice": closes[-1], "regularMarketTime": NOW - 60},
                                  "timestamp": stamps, "indicators": {"quote": [{"close": closes}]}}]}}


class _TooMany(Exception):
    pass


@pytest.fixture
def yahoo(monkeypatch):
    finance.reset_market_cache()
    monkeypatch.setattr(finance, "_GAP", 0.0)
    calls = []
    state = {"mode": "ok"}

    def get(url, params=None, **k):
        calls.append(url)
        if "stooq" in url:
            if state.get("stooq") == "ok":
                rows = "\n".join(f"{time.strftime('%Y-%m-%d', time.gmtime(NOW - 86400 * (30 - i)))},1,1,1,{200 + i},5"
                                 for i in range(30))
                return NS(text="Date,Open,High,Low,Close,Volume\n" + rows)
            return NS(text="Exceeded the daily hits limit")
        if state["mode"] == "429":
            raise _TooMany("Client error '429 Too Many Requests' for url " + url)
        return NS(json=lambda: _chart(url.rsplit("/", 1)[-1]))
    monkeypatch.setattr(finance, "http_get_with_retry", get)
    yield NS(calls=calls, state=state)
    finance.reset_market_cache()


def test_the_same_question_twice_asks_yahoo_once(yahoo):
    a = finance._history("AAPL", "1y")
    b = finance._history("AAPL", "1y")
    assert a["price"] == b["price"] and len(yahoo.calls) == 1


def test_a_429_burst_stops_asking_instead_of_hammering(yahoo):
    """The log: market_analysis asked about 26 symbols at once and every one got 429. Now the first refusal on both
    hosts pauses asking, so the rest don't go out at all."""
    yahoo.state["mode"] = "429"
    out = tools.execute_tool("market_analysis", {"market": "india"})
    assert out.startswith("ERROR:") and "429 Too Many Requests" in out
    yahoo_calls = [c for c in yahoo.calls if "yahoo" in c]
    assert len(yahoo_calls) <= 8, len(yahoo_calls)           # was up to 26 symbols x 2 hosts x 3 tries
    before = len(yahoo.calls)
    with pytest.raises(finance.RateLimited, match="not asking again"):
        finance._get_json("https://query1.finance.yahoo.com/v8/finance/chart/TCS.NS", {"range": "1y"})
    assert len(yahoo.calls) == before                         # paused: nothing sent


def test_while_paused_a_saved_answer_is_used(yahoo, monkeypatch):
    finance._history("TCS.NS", "1y")
    key = next(iter(finance._CACHE))
    t, j = finance._CACHE[key]
    finance._CACHE[key] = (t - finance._FRESH - 1, j)          # older than 5 minutes: would normally ask again
    yahoo.state["mode"] = "429"
    h = finance._history("TCS.NS", "1y")
    assert h["symbol"] == "TCS.NS"


def test_us_stocks_fall_back_to_stooq_when_yahoo_refuses(yahoo):
    yahoo.state.update(mode="429", stooq="ok")
    h = finance._history("AAPL", "3mo")
    assert h["price"] == 229 and "Stooq" in h["source"] and any("stooq" in c for c in yahoo.calls)


def test_indian_stocks_say_why_when_yahoo_refuses(yahoo):
    yahoo.state.update(mode="429", stooq="ok")
    with pytest.raises(finance.RateLimited, match="429"):
        finance._history("TCS.NS", "3mo")
    assert not any("stooq" in c for c in yahoo.calls)


def test_a_stooq_refusal_keeps_the_yahoo_reason(yahoo):
    yahoo.state.update(mode="429", stooq="limit")
    with pytest.raises(finance.RateLimited):
        finance._history("AAPL", "3mo")


def test_yahoo_answers_again_after_the_pause(yahoo, monkeypatch):
    yahoo.state["mode"] = "429"
    with pytest.raises(finance.RateLimited):
        finance._get_json("https://query1.finance.yahoo.com/v8/finance/chart/MSFT")
    finance._state["cool_until"] = 0.0
    yahoo.state["mode"] = "ok"
    assert finance._get_json("https://query1.finance.yahoo.com/v8/finance/chart/MSFT")["chart"]


# ------------------------------------------------------------ what starts Jarvis by itself

def test_a_launch_agent_for_jarvis_is_found_with_the_command_to_turn_it_off(monkeypatch, tmp_path):
    agents = tmp_path / "Library" / "LaunchAgents"
    agents.mkdir(parents=True)
    with open(agents / "com.surendra.jarvis.plist", "wb") as f:
        plistlib.dump({"Label": "com.surendra.jarvis", "KeepAlive": True,
                       "ProgramArguments": ["/Users/s/mac-assistant/.venv/bin/python", "-m", "assistant"]}, f)
    with open(agents / "com.other.thing.plist", "wb") as f:
        plistlib.dump({"Label": "com.other.thing", "ProgramArguments": ["/usr/bin/true"]}, f)
    monkeypatch.setattr(lifecycle.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(lifecycle.subprocess, "run", lambda *a, **k: NS(stdout="Jarvis, Dropbox", returncode=0))
    found = lifecycle.auto_starts()
    whats = [w for w, _ in found]
    assert any("com.surendra.jarvis.plist" in w for w in whats) and not any("com.other" in w for w in whats)
    off = dict(found)
    agent = next(v for k, v in off.items() if "LaunchAgent" in k)
    assert agent.startswith("launchctl bootout gui/$(id -u)") and 'rm "' in agent
    login = next(v for k, v in off.items() if "Login Item" in k)
    assert "Login Items" in login and 'delete login item "Jarvis"' in login


def test_other_running_copies_are_listed(monkeypatch):
    ps = (f"  101 /usr/bin/python -m assistant\n  102 /Applications/Jarvis.app/Contents/MacOS/Jarvis\n"
          f"  103 /bin/zsh\n {os.getpid()} python -m assistant\n  104 python -m assistant --doctor\n")
    monkeypatch.setattr(lifecycle.subprocess, "run", lambda *a, **k: NS(stdout=ps, returncode=0))
    monkeypatch.setattr(lifecycle, "started_by", lambda pid: "launchd")
    assert [p for p, _, _ in lifecycle.running_copies()] == [101, 102]


def test_doctor_reports_auto_start_and_the_fix(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(lifecycle, "auto_starts", lambda: [("LaunchAgent ~/Library/LaunchAgents/x.plist", "launchctl bootout gui/501 x")])
    monkeypatch.setattr(lifecycle, "running_copies", lambda: [(4095, lifecycle._LAUNCHD, "python -m assistant")])
    lines = []
    d = doctor.Doctor(quick=True, out=lines.append)
    d.auto_start()
    text = "\n".join(lines)
    assert "starts Jarvis by itself" in text and "launchctl bootout" in text and "kill 4095" in text


def test_doctor_is_quiet_when_nothing_starts_jarvis(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(lifecycle, "auto_starts", lambda: [])
    monkeypatch.setattr(lifecycle, "running_copies", lambda: [])
    lines = []
    doctor.Doctor(quick=True, out=lines.append).auto_start()
    assert lines[0].startswith(doctor.OK)


def test_stopping_a_launchd_copy_points_to_the_doctor(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "SINGLE_INSTANCE", True)
    lifecycle.pid_file().write_text("4095")
    alive = {4095: True}
    monkeypatch.setattr(lifecycle, "_alive", lambda pid: alive.get(pid, False))
    monkeypatch.setattr(lifecycle, "_looks_like_jarvis", lambda pid: True)
    monkeypatch.setattr(lifecycle, "started_by", lambda pid: lifecycle._LAUNCHD)
    monkeypatch.setattr(lifecycle, "age_seconds", lambda pid: 3600.0)
    monkeypatch.setattr(lifecycle.os, "kill", lambda pid, sig: alive.update({pid: False}))
    note = lifecycle.stop_previous(interactive=True)
    assert "python -m assistant --doctor" in note
