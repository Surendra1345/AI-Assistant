"""End to end, the way people really talk to Jarvis: Indian English, "uh" and "okay okay", words said twice, names
Whisper spells oddly, vague asks ("can you open?"), follow-ups with no wake word, changing their mind, two things at
once, "yeah" and "no no". Each spoken line goes through the same path as on the Mac after Whisper: core.Jarvis.handle
(quit / stop / dismiss / the fast routes / the AI brain), the tool list Groq is sent, the tools themselves, the
approval gate, and the words that would be spoken. Only the Mac and the internet are faked; the AI is a stand-in that
calls the tool a sensible model would call, and fails the way Groq does when that tool wasn't sent.

Run with -s to see every turn, the route, the tools, and the tokens each request would cost on Groq's free plan."""
import json
import os
import tempfile
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import pytest  # noqa: E402

from assistant import analysis, apps, brain, config, core, everyday, finance, macos, scheduler, store, tools  # noqa: E402
from assistant.brain import Agent  # noqa: E402
from assistant.core import Jarvis, Request  # noqa: E402
from assistant.safety import Approvals  # noqa: E402

# Tools that run for real (they only touch Jarvis's own database, clock and timers); everything that would touch the
# Mac, the internet or other people answers with what it plausibly would.
REAL = {"set_timer", "list_timers", "cancel_timer", "calculate", "convert", "add_todo", "list_todos", "complete_todo",
        "remember", "get_time", "make_chart", "schedule_message", "list_scheduled", "system_control"}
FAKE = {
    "get_weather": "Hyderabad now: 24°C (feels 25°C), partly cloudy. Today: 17-29°C, rain chance 10%. Tomorrow: 16-28°C, light rain, rain chance 60%.",
    "calendar_events": "Tue 16 Dec 10:00 AM: Standup (Work)\nTue 16 Dec 3:00 PM: Call with Ravi (Work)",
    "add_calendar_event": "Added 'Meeting with Ravi' on Tue 16 Dec at 3:00 PM to Home.",
    "market_analysis": "Nifty 50: +9.8% over 1y, uptrend. Risers: Bharti Airtel +38%, M&M +31%. Dropped: Asian Paints -18%. Chart page on screen.",
    "stock_quote": "Reliance Industries (RELIANCE.NS): ₹1,284.50, +0.8% today (live).",
    "market_movers": "Nifty 50 +0.6% today. Up: Bharti Airtel +2.1%. Down: Asian Paints -1.4%.",
    "investment_scenario": "₹50,000 in Tata Motors a year ago would be ₹43,900 now (-12.2%). Biggest drop on the way: -31%.",
    "whatsapp_send": "Sent to Ramya on WhatsApp: \"hi\"",
    "web_search": "1. EV prices in India 2026 - autocar.in - Tata Nexon EV from ₹12.5 lakh...",
    "news_search": "1. (2 hours ago) RBI holds the repo rate at 5.5% - The Hindu\n2. (5 hours ago) India beat Australia - ESPNcricinfo",
    "fetch_page": "Article text...", "check_mail": "2 new: Priya (Re: Interview on Thursday), Amazon (Your order shipped)",
    "search_mail": "3 matches in 7 days: Infosys HR (Interview scheduled), TCS (Application received), Priya (Re: Interview)",
    "read_email": "From Infosys HR: Your interview is on Thursday at 11 AM.",
    "find_files": "~/Downloads/Surendra_Resume_2026.pdf (newest)\n~/Documents/old/resume.docx",
    "open_file": "Opened Surendra_Resume_2026.pdf.", "read_file": "Surendra Reddy, Python developer...",
    "move_file": "Moved Surendra_Resume_2026.pdf to ~/Documents.", "organize_plan": "Plan 7: 42 files into 5 folders.",
    "take_screenshot": "Screenshot saved to your Desktop: Screenshot 2026-12-15 at 16.40.00.png",
    "clipboard_read": "https://github.com/Surendra1345/AI-Assistant", "clipboard_write": "Copied. You can paste it with Command-V.",
    "type_text": "Typed it into Notes.", "directions": "Opened driving directions to Hitech City in Maps.",
    "notify_phone": "Sent to your phone.", "system_status": "Battery 64%, discharging, 3:10 remaining\nWi-Fi: Home-5G\nDisk: 120 GB free of 494 GB",
    "open_app": "Opened Spotify.", "quit_app": "Closed Spotify.", "music_control": "Playing.", "set_volume": "Volume set to 40%.",
    "browser_search": "Opened YouTube results for lofi songs in Chrome.", "open_url": "Opened github.com.",
    "get_briefing_text": "Good evening. 2 new emails, 1 to-do, Nifty up 0.6%.", "list_windows": "Chrome, Terminal, Spotify",
    "active_window": "Chrome", "save_note": "Saved note 'ev-prices'.", "draft_email": "Draft ready in Mail.",
}


class _R:
    def __init__(s, code, body=None, text=""):
        s.status_code, s._b, s.headers = code, body or {}, {}
        s.text = text or json.dumps(body or {})
    def json(s): return s._b


def _call(name, args, i):
    return {"id": f"c{i}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class World:
    """The faked Mac, internet and AI, plus a record of what happened on each turn."""
    def __init__(self):
        self.plan, self.final, self.ran, self.asked, self.missed, self.calls = [], "", [], [], [], []


@pytest.fixture
def world(monkeypatch):
    for t in ("todos", "memories", "meta"):
        store.execute(f"DELETE FROM {t}")
    w = World()
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")
    monkeypatch.setattr(config, "OPEN_CHARTS", "0")
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "40")
    monkeypatch.setattr(macos, "notification", lambda *a, **k: None)
    for mod in (tools, everyday, apps):
        monkeypatch.setattr(mod.subprocess, "run", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    brain._COOLDOWN.clear()
    brain._BUDGET.clear()
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: w.asked.append(d) or True
    tools.SERVICES.approvals = ap

    def recorder(name, fn):
        def run(*a, **k):
            w.ran.append(name)
            return fn(*a, **k)
        return run
    for name, spec in list(tools.TOOLS.items()):
        fn = spec["fn"] if name in REAL else (lambda *a, _n=name, **k: FAKE.get(_n, f"(done: {_n})"))
        rec = recorder(name, fn)
        monkeypatch.setitem(spec, "fn", rec)
        for mod in (tools, everyday, finance, analysis, apps, scheduler):
            if hasattr(mod, name):
                monkeypatch.setattr(mod, name, rec)
    book = [{"name": "Ramya", "number": "+91 98765 43210", "label": "mobile"},
            {"name": "Amma", "number": "98480 12345", "label": "mobile"},
            {"name": "Ravi", "number": "+91 90000 11111", "label": "mobile"}]
    monkeypatch.setattr(apps, "lookup_contacts", lambda who: [r for r in book if who.lower() in r["name"].lower()])
    monkeypatch.setattr(tools, "get_briefing_text", recorder("get_briefing_text", lambda: FAKE["get_briefing_text"]))
    monkeypatch.setattr(everyday, "http_get_with_retry", lambda url, params=None, **k:
                        NS(json=lambda: {"date": "2026-12-15", "rates": {params["to"]: round(85.12 * params["amount"], 2)}}))

    import httpx

    def groq(url, json, **kw):
        offered = {t["function"]["name"] for t in json["tools"]}
        w.calls.append(round(len(globals()["json"].dumps(json, ensure_ascii=False)) / 4))
        msgs = json["messages"]
        last_user = max(i for i, m in enumerate(msgs) if m["role"] == "user")
        done = sum(1 for m in msgs[last_user:] if m["role"] == "tool")
        if done < len(w.plan):
            name, args = w.plan[done]
            if name not in offered:            # exactly what Groq answers when the model wants a tool it wasn't sent
                w.missed.append(name)
                return _R(400, text='{"error":{"message":"tool call validation failed: attempted to call tool '
                                    f"'{name}' which was not in request.tools\",\"code\":\"tool_use_failed\"}}}}")
            return _R(200, {"choices": [{"message": {"content": None, "tool_calls": [_call(name, args, done)]}}]})
        return _R(200, {"choices": [{"message": {"content": w.final}}]})
    monkeypatch.setattr(httpx, "post", groq)
    yield w
    everyday.cancel_timer(0)


# Each turn: what Whisper wrote down (after the wake word is taken off, so mostly lower case with no punctuation
# when "hey jarvis" was said, and Whisper's own punctuation on follow-ups), the route it must take, the tools that
# must run (for the AI route: the calls a sensible model makes, in order), and what the AI says at the end.
A = "agent"
CONVERSATIONS = {
    "morning": [
        ("uh what's the time now", "fast", ["get_time"]),
        ("Uh, what's the weather like today in Hyderabad?", A, [("get_weather", {"place": "Hyderabad"})], "24 degrees and partly cloudy."),
        ("Will it rain tomorrow?", A, [("get_weather", {"place": "Hyderabad"})], "Light rain likely tomorrow, 60 percent."),
        ("okay okay set a timer for uh 10 minutes", "fast", ["set_timer"]),
        ("How much time is left?", A, [("list_timers", {})], "About ten minutes left."),
        ("Cancel it.", A, [("cancel_timer", {"number": 0})], "Cancelled."),
        ("wake me up at 6 30 tomorrow", "fast", ["set_timer"]),
        ("what's on my calendar today", A, [("calendar_events", {"days": 1})], "Standup at 10 and a call with Ravi at 3."),
        ("Am I free tomorrow evening?", A, [("calendar_events", {"days": 2})], "Yes, nothing after 3."),
        ("put uh meeting with Ravi tomorrow at 3 on my calendar", A,
         [("add_calendar_event", {"title": "Meeting with Ravi", "start": "2026-12-16 15:00"})], "It's on your calendar for 3."),
        ("Yeah.", A, [], "Anything else?"),
        ("uh thanks", "dismiss", []),
    ],
    "whatsapp, the way it was misheard": [
        ("Ramya and messages hi", A, [("whatsapp_send", {"contact": "Ramya", "message": "hi"})], "Sent."),
        ("send a whatsapp to ramya saying i'll call you in 10 minutes", "fast", ["whatsapp_send"]),
        ("Tell Amma I'm on the way.", A, [("whatsapp_send", {"contact": "Amma", "message": "I'm on the way"})], "Sent."),
        ("No no, not Amma, send it to Ramya.", A, [("whatsapp_send", {"contact": "Ramya", "message": "I'm on the way"})], "Sent to Ramya."),
        ("whats app ramya good night", A, [("whatsapp_send", {"contact": "Ramya", "message": "good night"})], "Sent."),
        ("Ravi ki message send cheyyi hi", A, [("whatsapp_send", {"contact": "Ravi", "message": "hi"})], "Sent."),
        ("message ravi on whatsapp saying meeting is postponed", "fast", ["whatsapp_send"]),
    ],
    "stocks": [
        ("how is the stock market today", A, [("market_analysis", {})], "The Nifty is up about 10 percent this year."),
        ("So uh, which one I need to invest?", A, [("market_analysis", {"focus": "invest"})], "Bharti Airtel and M&M look strongest."),
        ("Show me the graph, how the companies are growing.", A, [("market_analysis", {})], "The chart is on screen."),
        ("What about Reliance share price?", A, [("stock_quote", {"symbol": "Reliance"})], "Reliance is at 1,284."),
        ("if i put 50000 in tata motors last year how much i will get now", A,
         [("investment_scenario", {"symbol": "Tata Motors", "amount": 50000})], "About 43,900, down 12 percent."),
        ("Nifty is going up or down?", A, [("market_movers", {})], "Up 0.6 percent today."),
    ],
    "apps, files and music": [
        ("can you open", A, [], "Open what? An app, a file or a website?"),
        ("uh open spotify", "fast", ["open_app"]),
        ("play some songs", "fast", ["music_control"]),
        ("Next song.", "fast", ["music_control"]),
        ("volume 40", "fast", ["set_volume"]),
        ("find my resume in downloads", A, [("find_files", {"query": "resume", "folder": "Downloads"})], "Found it."),
        ("Open it.", A, [("open_file", {"path": "~/Downloads/Surendra_Resume_2026.pdf"})], "It's open."),
        ("Move it to documents folder.", A,
         [("move_file", {"source": "~/Downloads/Surendra_Resume_2026.pdf", "destination": "~/Documents"})], "Moved."),
        ("organise my downloads", A, [("organize_plan", {"folder": "Downloads"})], "42 files into 5 folders. Shall I?"),
        ("take a screenshot", "fast", ["take_screenshot"]),
        ("What did I copy just now?", A, [("clipboard_read", {})], "A GitHub link."),
        ("open youtube and search lofi songs", "fast", ["browser_search"]),
        ("close spotify", "fast", ["quit_app"]),
    ],
    "questions and everyday things": [
        ("what is the capital of australia", A, [], "Canberra."),
        ("tell me a joke", A, [], "I'd tell you a UDP joke, but you might not get it."),
        ("What's the latest news in India?", A, [("news_search", {"query": "India", "recent": "day"})], "The RBI held rates."),
        ("search about electric cars price in india", A, [("web_search", {"query": "electric car prices India"})], "Nexon EV from 12.5 lakh."),
        ("remind me to call amma at 6 pm", A, [("add_todo", {"title": "Call Amma", "due": "2026-12-15T18:00"})], "Reminder set for 6."),
        ("what's on my list", "fast", ["list_todos"]),
        ("every morning at 8 tell me the news", A,
         [("schedule_message", {"prompt": "Tell me the news", "time": "08:00", "repeat": "daily"})], "Every morning at 8, then."),
        ("Remember, my sister name is Ramya.", A, [("remember", {"fact": "The user's sister is Ramya"})], "Noted."),
        ("convert 50 dollars to rupees", A, [("convert", {"amount": 50, "from_unit": "USD", "to_unit": "INR"})], "About 4,256 rupees."),
        ("how many kilometres is 5 miles", A, [("convert", {"amount": 5, "from_unit": "miles", "to_unit": "km"})], "About 8 kilometres."),
        ("what's 15 percent of 3400", A, [("calculate", {"expression": "0.15*3400"})], "510."),
        ("make a chart of my expenses rent 12000 food 6000 travel 3000", A,
         [("make_chart", {"title": "Expenses", "labels": ["Rent", "Food", "Travel"], "series": {"Spent": [12000, 6000, 3000]}})],
         "Rent is most of it. The chart is on screen."),
        ("how do i get to hitech city", A, [("directions", {"destination": "Hitech City"})], "Directions are open in Maps."),
        ("battery percentage", "fast", ["system_status"]),
        ("mute", "fast", ["system_control"]),
        ("Make it dark mode.", A, [("system_control", {"action": "dark_mode_on"})], "Dark mode on."),
        ("check my mail", "fast", ["check_mail"]),
        ("Did anyone reply about my job application this week?", A,
         [("search_mail", {"query": "application interview", "days": 7})], "Infosys scheduled an interview."),
        ("Send this to my phone.", A, [("notify_phone", {"message": "Infosys interview Thursday 11 AM"})], "Sent to your phone."),
        ("type i'll be there in 5 minutes", A, [("type_text", {"text": "I'll be there in 5 minutes"})], "Typed it."),
        ("what's up", "fast", ["get_briefing_text"]),
        ("book me an uber to the airport", A, [], "I can't book a cab, but I can open directions to the airport in Maps."),
        ("set a timer for 5 no no 10 minutes", A, [("set_timer", {"minutes": 10})], "Ten minutes, then."),
        ("set a timer for 10 minutes and tell me the weather", A,
         [("set_timer", {"minutes": 10}), ("get_weather", {})], "Timer's on, and it's 24 and partly cloudy."),
    ],
    "stopping and shutting down": [
        ("wait wait", "stop", []),
        ("Stop.", "stop", []),
        ("uh shut down", "quit", []),
        ("jarvis shut down now", "quit", []),
        ("Okay, thank you so much.", "dismiss", []),
    ],
}

RISKY_EXPECTED = {"whatsapp_send", "add_calendar_event", "move_file", "type_text"}
REPORT: list = []


def _turns():
    for convo, turns in CONVERSATIONS.items():
        for t in turns:
            yield pytest.param(convo, t, id=f"{convo}: {t[0][:40]}")


@pytest.mark.parametrize("convo,turn", list(_turns()))
def test_realistic_turn(world, convo, turn):
    said, route, plan = turn[0], turn[1], turn[2]
    world.plan = plan if route == A else []
    world.final = turn[3] if len(turn) > 3 else ""
    agent = Agent(None)
    for earlier in CONVERSATIONS[convo]:              # the conversation so far, so follow-ups have their context
        if earlier is turn:
            break
        agent.history += [{"role": "user", "content": earlier[0]}, {"role": "assistant", "content": earlier[3] if len(earlier) > 3 else "Done."}]
    reply = Jarvis(agent, tools.SERVICES.approvals).handle(Request(said, "voice"))
    want = [p[0] for p in plan] if route == A else plan
    REPORT.append((convo, said, reply.route, world.ran[:], world.calls[:], reply.text))
    problems = []
    if reply.route != route:
        problems.append(f"went the {reply.route} way, not {route}")
    if world.missed:
        problems.append(f"Groq wasn't sent {world.missed} (costs a second request)")
    if world.ran != want:
        problems.append(f"ran {world.ran}, expected {want}")
    if set(want) & RISKY_EXPECTED and not world.asked:
        problems.append("did something risky without asking")
    if route not in ("stop",) and not reply.text.strip():
        problems.append("said nothing")
    if reply.text.startswith(("ERROR", "Something went wrong", "I can't reach", "Sorry, I had trouble")):
        problems.append(f"failed out loud: {reply.text!r}")
    if any(c > 6000 for c in world.calls):
        problems.append(f"a request of ~{max(world.calls)} tokens (Groq's free plan allows 8,000 a minute)")
    assert not problems, f"{said!r}: " + "; ".join(problems) + f" | said {reply.text!r}"


def test_print_report(capsys):
    """With -s: every turn, how it went, and its cost in Groq tokens."""
    if not REPORT:
        pytest.skip("run with the turns")
    lines, total, calls = [], 0, 0
    for convo, said, route, ran, cost, text in REPORT:
        total += sum(cost)
        calls += len(cost)
        lines.append(f"[{route:7}] {said[:55]:55} -> {','.join(ran) or '-':32} {sum(cost):5} tok  {text[:60]!r}")
    lines.append(f"{len(REPORT)} turns, {calls} AI calls, {total} tokens; AI turns average "
                 f"{total // max(1, sum(1 for r in REPORT if r[4])):,} tokens")
    with capsys.disabled():
        print("\n" + "\n".join(lines))


# ---------------------------------------------------------------- hundreds of messier versions of the same turns
# Every turn above, said eleven more ways: the padding people put round a request, a word said twice, Whisper's own
# punctuation, the lower-case no-punctuation text after the wake word is taken off, the name said mid-conversation.
# The route and the tools must not change; only the words around the request do.
VARIANTS = {
    "uh": lambda s: "uh " + s,
    "okay okay": lambda s: "okay okay " + s,
    "um so": lambda s: "um so " + s,
    "jarvis first": lambda s: "Jarvis, " + s,
    "hey jarvis": lambda s: "hey jarvis " + s,
    "please": lambda s: s.rstrip(".?!") + " please",
    "yaar": lambda s: s.rstrip(".?!") + " yaar",
    "na": lambda s: s.rstrip(".?!") + " na?",
    "word twice": lambda s: (s.split()[0] + " " + s) if s.split() else s,
    "after wake word": lambda s: " ".join(__import__("re").findall(r"[a-z0-9']+", s.lower())),
    "whisper style": lambda s: s[:1].upper() + s[1:].rstrip(".?!") + ".",
}
# A few of these change what the words mean, not just how they sound, so they are left out for those turns.
_SKIP = {("Yeah.", "word twice"), ("can you open", "word twice"), ("wait wait", "word twice"),
         ("Stop.", "word twice")}
VARIANT_REPORT: list = []


def _variant_turns():
    for convo, turns in CONVERSATIONS.items():
        for t in turns:
            for vname, fn in VARIANTS.items():
                if (t[0], vname) in _SKIP:
                    continue
                yield pytest.param(convo, t, vname, fn(t[0]), id=f"{vname}: {fn(t[0])[:45]}")


@pytest.mark.parametrize("convo,turn,vname,said", list(_variant_turns()))
def test_messy_variant(world, convo, turn, vname, said):
    route, plan = turn[1], turn[2]
    world.plan = plan if route == A else []
    world.final = turn[3] if len(turn) > 3 else ""
    agent = Agent(None)
    for earlier in CONVERSATIONS[convo]:
        if earlier is turn:
            break
        agent.history += [{"role": "user", "content": earlier[0]}, {"role": "assistant", "content": earlier[3] if len(earlier) > 3 else "Done."}]
    try:
        reply = Jarvis(agent, tools.SERVICES.approvals).handle(Request(said, "voice"))
    except Exception as e:                       # never acceptable: Jarvis must answer every turn
        VARIANT_REPORT.append((vname, False))
        raise AssertionError(f"{said!r} crashed: {type(e).__name__}: {e}")
    want = [p[0] for p in plan] if route == A else plan
    problems = []
    if reply.route != route:
        problems.append(f"went the {reply.route} way, not {route}")
    if world.missed:
        problems.append(f"Groq wasn't sent {world.missed}")
    if world.ran != want:
        problems.append(f"ran {world.ran}, expected {want}")
    if set(want) & RISKY_EXPECTED and not world.asked:
        problems.append("did something risky without asking")
    if route != "stop" and not reply.text.strip():
        problems.append("said nothing")
    VARIANT_REPORT.append((vname, not problems))
    assert not problems, f"{said!r} ({vname}): " + "; ".join(problems) + f" | said {reply.text!r}"


def test_print_variant_report(capsys):
    if not VARIANT_REPORT:
        pytest.skip("run with the variants")
    by = {}
    for v, ok in VARIANT_REPORT:
        p, n = by.get(v, (0, 0))
        by[v] = (p + ok, n + 1)
    with capsys.disabled():
        print("\n" + "\n".join(f"{v:16} {p}/{n}" for v, (p, n) in by.items())
              + f"\nall variants: {sum(p for p, _ in by.values())}/{sum(n for _, n in by.values())}")
