"""Break everything Jarvis depends on, one thing at a time, and check it always answers.

Every tool is run through the same path the AI uses (tools.execute_tool) while the internet is down, macOS refuses
permission, a command is missing, a command hangs, or a website sends back rubbish. Groq is made to fail every way it
really fails (401, 413, 429 per minute and per day, 500, timeouts, no connection, unreadable answers), with Ollama down
too. Contacts, WhatsApp, Yahoo Finance, Whisper and the microphone are broken in turn. Then long sessions, rapid
requests from voice and phone at once, and interrupts.

The rule for every case: no exception escapes, Jarvis says a short, clear sentence (never silence, never raw JSON),
the real error is printed in the terminal, and the next request still works."""
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import types
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import httpx  # noqa: E402
import pytest  # noqa: E402

from assistant import apps, brain, config, core, everyday, finance, health, macos, router, store, tools  # noqa: E402
from assistant.brain import Agent  # noqa: E402
from assistant.core import Jarvis, Request  # noqa: E402
from assistant.safety import Approvals  # noqa: E402

RESULTS: dict = {}          # area -> [passed, total], printed by test_print_fault_report


def _count(area: str, ok: bool):
    p, n = RESULTS.get(area, (0, 0))
    RESULTS[area] = (p + ok, n + 1)


# ---------------------------------------------------------------- every tool, under every kind of failure

def _sample(prop: dict, key: str):
    """A plausible argument for a tool, from its schema."""
    if "enum" in prop:
        return prop["enum"][0]
    t = prop.get("type")
    if t == "integer":
        return 1
    if t == "number":
        return 5
    if t == "array":
        return ["Rent", "Food"] if key == "labels" else []
    if t == "object":
        return {"Spent": [10, 20]} if key == "series" else {}
    if t == "boolean":
        return False
    return {"url": "https://example.com", "start": "2026-12-16 15:00", "contact": "Ramya", "symbols": "Reliance",
            "company": "Tata Motors", "from_unit": "km", "to_unit": "miles", "expression": "2+2", "language": "python",
            "at": "7am", "path": "notes.txt", "source": "notes.txt", "destination": "Documents"}.get(key, "test")


def _args(name: str) -> dict:
    schema = next(s for s in tools.schemas() if s["name"] == name)["input_schema"]
    return {k: _sample(v, k) for k, v in schema["properties"].items() if k in schema.get("required", [])}


PERMISSION = "execution error: Not authorized to send Apple events to System Events. (-1743)"


class _Garbage:
    status_code, headers, text = 200, {}, "<html>Service Unavailable</html>"
    request = None
    def json(self): raise ValueError("Expecting value: line 1 column 1 (char 0)")
    def raise_for_status(self): pass
    def iter_lines(self): return iter(["<html>"])


def _fault(monkeypatch, kind: str):
    """Install one kind of failure everywhere it can happen."""
    ok = NS(returncode=0, stdout="", stderr="")

    def raise_(exc):
        def f(*a, **k):
            raise exc
        return f
    if kind == "no internet":
        net = raise_(httpx.ConnectError("[Errno 8] nodename nor servname provided, or not known"))
        run, osa = (lambda *a, **k: ok), (lambda *a, **k: "")
    elif kind == "macOS permission denied":
        net = lambda *a, **k: _Garbage()                                  # noqa: E731
        run = lambda *a, **k: NS(returncode=1, stdout="", stderr=PERMISSION)  # noqa: E731
        osa = raise_(RuntimeError(PERMISSION))
    elif kind == "command missing":
        net = raise_(httpx.ConnectError("offline"))
        run = raise_(FileNotFoundError(2, "No such file or directory", "osascript"))
        osa = raise_(FileNotFoundError(2, "No such file or directory", "osascript"))
    elif kind == "command hangs":
        net = raise_(httpx.ReadTimeout("The read operation timed out"))
        run = raise_(subprocess.TimeoutExpired("osascript", 15))
        osa = raise_(subprocess.TimeoutExpired("osascript", 15))
    elif kind == "website sends rubbish":
        net = lambda *a, **k: _Garbage()                                  # noqa: E731
        run, osa = (lambda *a, **k: ok), (lambda *a, **k: "")
    for m in ("get", "post", "stream", "request"):
        monkeypatch.setattr(httpx, m, net, raising=False)
    monkeypatch.setattr(tools.time, "sleep", lambda s: None)         # http retries back off; don't wait in tests
    for name in ("run", "Popen", "check_output", "check_call", "call"):
        monkeypatch.setattr(subprocess, name, run)
    monkeypatch.setattr(macos, "osascript", osa)
    monkeypatch.setattr(macos, "notification", lambda *a, **k: None)
    monkeypatch.setattr(macos, "IS_MAC", True)
    fake_ddgs = types.ModuleType("ddgs")
    fake_ddgs.DDGS = raise_(ConnectionError("DuckDuckGo unreachable")) if kind != "website sends rubbish" else (
        lambda: NS(text=lambda *a, **k: [], news=lambda *a, **k: []))
    monkeypatch.setitem(sys.modules, "ddgs", fake_ddgs)


FAULTS = ["no internet", "macOS permission denied", "command missing", "command hangs", "website sends rubbish"]


@pytest.fixture
def sandbox(monkeypatch, tmp_path):
    """A pretend home folder and working folder, so nothing touches real files, and yes to every approval."""
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.chdir(tmp_path)
    (tmp_path / "Documents").mkdir()
    (tmp_path / "notes.txt").write_text("hello")
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: True
    monkeypatch.setattr(tools.SERVICES, "approvals", ap)
    monkeypatch.setattr(config, "OPEN_CHARTS", "0")
    monkeypatch.setattr(config, "NTFY_TOPIC", "jarvis-test")
    monkeypatch.setattr(config, "HOME_CITY", "Hyderabad")
    yield tmp_path
    everyday.cancel_timer(0)


@pytest.mark.parametrize("kind", FAULTS)
@pytest.mark.parametrize("name", sorted(tools.TOOLS))
def test_every_tool_survives(sandbox, monkeypatch, capsys, name, kind):
    _fault(monkeypatch, kind)
    try:
        out = tools.execute_tool(name, _args(name))
    except BaseException as e:                       # the one thing that must never happen
        _count("tools under faults", False)
        raise AssertionError(f"{name} under '{kind}' raised {type(e).__name__}: {e}")
    printed = capsys.readouterr().out
    problems = []
    if not isinstance(out, str) or not out.strip():
        problems.append(f"returned {out!r}")
    elif "Traceback" in out:
        problems.append("a traceback in the answer")
    if isinstance(out, str) and out.startswith("ERROR"):
        if f"tool {name} failed" not in printed:
            problems.append("the error wasn't printed in the terminal")
        spoken = router.spoken_error(out)
        if len(spoken) > 220 or "{" in spoken:
            problems.append(f"the spoken version isn't short and clean: {spoken!r}")
        if kind == "macOS permission denied" and "-1743" in out and "System Settings" not in out:
            problems.append("macOS said no, but the answer doesn't say where to allow it")
    _count("tools under faults", not problems)
    assert not problems, f"{name} under '{kind}': " + "; ".join(problems) + f" | {out[:200]!r}"


def test_every_tool_is_in_the_sweep():
    assert len(tools.TOOLS) >= 68


# ---------------------------------------------------------------- Groq failing every way it really fails

class _R:
    def __init__(self, code=200, body=None, text=None, headers=None):
        self.status_code, self._b = code, body
        self.text = text if text is not None else json.dumps(body or {})
        self.headers = headers or {}
    def json(self):
        if self._b is None:
            raise ValueError("Expecting value")
        return self._b


OK = _R(200, {"choices": [{"message": {"content": "Hello Ira, all fine."}}]})
GROQ_FAILURES = {
    "bad key (401)": ([_R(401, text='{"error":{"message":"Invalid API Key","code":"invalid_api_key"}}')], "refused my API key"),
    "no access (403)": ([_R(403, text='{"error":{"message":"Forbidden"}}')], "refused my API key"),
    "too big twice (413)": ([_R(413, text='{"error":{"message":"Request too large: tokens per minute (TPM) limit 8000"}}')] * 2,
                            "too much for me to take in"),
    "per-minute limit (429)": ([_R(429, text='{"error":{"message":"Rate limit reached ... tokens per minute (TPM): '
                                              'Limit 8000, Used 7900. Please try again in 41.5s."}}',
                                   headers={"retry-after": "42"})] * 4, "free usage limit"),
    "per-day limit (429)": ([_R(429, text='{"error":{"message":"Rate limit reached ... tokens per day (TPD): Limit 200000. '
                                           'Please try again in 2h11m."}}')] * 4, "today's free Groq allowance"),
    "server error (500)": ([_R(500, text="Internal Server Error")], "trouble on its side"),
    "overloaded (503)": ([_R(503, text="Service Unavailable")], "trouble on its side"),
    "timeout": ([httpx.ReadTimeout("timed out")], "took too long"),
    "no connection": ([httpx.ConnectError("[Errno 51] Network is unreachable")], "check your internet"),
    "unreadable answer": ([_R(200, None, text="<html>502 Bad Gateway</html>")], "couldn't read"),
    "empty answer": ([_R(200, {"choices": []})], "couldn't read"),
    "unexpected 400": ([_R(400, text='{"error":{"message":"bad request"}}')], "something went wrong talking to groq"),
    "garbled tool calls": ([_R(400, text='{"error":{"message":"Failed to call a function","code":"tool_use_failed"}}')] * 4,
                           "trouble with that one"),
}


@pytest.fixture
def groq(monkeypatch):
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test")
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq"])
    monkeypatch.setattr(brain.time, "sleep", lambda s: None)
    brain._COOLDOWN.clear()
    brain._BUDGET.clear()
    brain._LIMIT.clear()
    queue: list = []

    def post(url, **kw):
        nxt = queue.pop(0) if queue else OK
        if isinstance(nxt, Exception):
            raise nxt
        return nxt
    monkeypatch.setattr(httpx, "post", post)
    yield queue
    brain._COOLDOWN.clear()


@pytest.mark.parametrize("case", list(GROQ_FAILURES))
def test_groq_failure_is_said_plainly_and_jarvis_carries_on(groq, capsys, case):
    responses, expect = GROQ_FAILURES[case]
    groq[:] = list(responses)
    agent = Agent(None)
    reply = Jarvis(agent, Approvals(lambda *a: None)).handle(Request("what can you do", "voice"))
    printed = capsys.readouterr().out
    problems = []
    if not reply.text or len(reply.text) > 260:
        problems.append(f"answer is empty or too long: {reply.text!r}")
    if "{" in reply.text or "Traceback" in reply.text:
        problems.append(f"raw error read out: {reply.text!r}")
    if expect.lower() not in reply.text.lower():
        problems.append(f"expected it to say '{expect}', said {reply.text!r}")
    if case not in ("too big twice (413)", "garbled tool calls") and not any(
            w in printed for w in ("failed", "rate limited")):
        problems.append("the real error wasn't printed in the terminal")
    brain._COOLDOWN.clear()
    groq[:] = []
    again = Jarvis(agent, Approvals(lambda *a: None)).handle(Request("hello", "voice"))
    if again.text != "Hello Ira, all fine.":
        problems.append(f"the next request didn't work: {again.text!r}")
    _count("Groq failures", not problems)
    assert not problems, f"{case}: " + "; ".join(problems)


def test_groq_and_ollama_both_down(groq, monkeypatch, capsys):
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq", "ollama"])
    groq[:] = [httpx.ConnectError("Network is unreachable"), httpx.ConnectError("[Errno 61] Connection refused")]
    reply = Agent(None).run("hi")
    printed = capsys.readouterr().out
    ok = "internet" in reply and "groq failed" in printed and "ollama failed" in printed
    _count("Groq failures", ok)
    assert ok, (reply, printed)


def test_groq_fails_part_way_through_a_task(groq, monkeypatch):
    """A tool already ran, then Groq went down: say some steps may be done, and don't switch brains and repeat them."""
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq", "ollama"])
    call = {"id": "c1", "type": "function", "function": {"name": "add_todo", "arguments": '{"title": "buy milk"}'}}
    groq[:] = [_R(200, {"choices": [{"message": {"content": None, "tool_calls": [call]}}]}),
               _R(500, text="Internal Server Error")]
    store.execute("DELETE FROM todos")
    reply = Agent(None).run("add buy milk to my list and then tell me what else is on it")
    ok = "part-way" in reply and len(store.query("SELECT * FROM todos")) == 1
    _count("Groq failures", ok)
    assert ok, reply


def test_no_ai_set_up_at_all(monkeypatch):
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq"])
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    reply = Agent(None).run("hi")
    ok = "GROQ_API_KEY" in reply
    _count("Groq failures", ok)
    assert ok, reply


def test_claude_errors_are_printed_and_said(monkeypatch, capsys):
    class AuthenticationError(Exception):
        pass
    client = NS(messages=NS(create=lambda **k: (_ for _ in ()).throw(AuthenticationError("invalid x-api-key"))))
    monkeypatch.setattr(config, "BRAIN_ORDER", ["claude"])
    reply = Agent(client).run("hi")
    ok = "API key" in reply and "invalid x-api-key" in capsys.readouterr().out
    _count("Groq failures", ok)
    assert ok, reply


# ---------------------------------------------------------------- the services the tools use

def test_yahoo_down(monkeypatch):
    monkeypatch.setattr(httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("Yahoo unreachable")))
    monkeypatch.setattr(tools.time, "sleep", lambda s: None)
    outs = [tools.execute_tool(n, a) for n, a in (("stock_quote", {"symbols": "Reliance"}), ("market_movers", {}),
                                                   ("market_analysis", {}),
                                                   ("investment_scenario", {"amount": 50000, "company": "Tata Motors"}))]
    ok = all(isinstance(o, str) and o.strip() and "Traceback" not in o for o in outs)
    _count("market data down or empty", ok)
    assert ok, outs


def test_yahoo_answers_empty(monkeypatch):
    empty = NS(status_code=200, headers={}, text="{}", json=lambda: {"chart": {"result": None, "error": None},
                                                                      "quotes": [], "finance": {"result": []}},
               raise_for_status=lambda: None)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: empty)
    outs = [tools.execute_tool("stock_quote", {"symbols": "Reliance"}), tools.execute_tool("market_movers", {}),
            tools.execute_tool("market_analysis", {}),
            tools.execute_tool("investment_scenario", {"amount": 50000, "company": "Tata Motors"})]
    ok = all(isinstance(o, str) and o.strip() and "Traceback" not in o for o in outs)
    _count("market data down or empty", ok)
    assert ok, outs


@pytest.fixture
def yes(monkeypatch):
    asked = []
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: asked.append(d) or True
    monkeypatch.setattr(tools.SERVICES, "approvals", ap)
    monkeypatch.setattr(macos, "IS_MAC", True)
    return asked


@pytest.mark.parametrize("book,expect", [
    ([{"name": "Ramya Reddy", "label": "mobile", "number": "+91 98765 43210"},
      {"name": "Ramya K", "label": "mobile", "number": "+91 90000 22222"}], "more than one"),
    ([{"name": "Ramya", "label": "home", "number": "040 2345 6789"},
      {"name": "Ramya", "label": "work", "number": "+91 90000 22222"}], "numbers"),
    ([{"name": "Ramya", "label": "mobile", "number": "123"}], "doesn't look complete"),
])
def test_contacts_problems_ask_instead_of_guessing(yes, monkeypatch, book, expect):
    def lookup(who):
        if book == "denied":
            raise RuntimeError("execution error: Not authorized to send Apple events to Contacts. (-1743)")
        return book
    monkeypatch.setattr(apps, "lookup_contacts", lookup)
    out = tools.execute_tool("whatsapp_send", {"contact": "Ramya", "message": "hi"})
    ok = expect in out and not yes and isinstance(out, tools.Question)     # a question back; nothing asked, nothing sent
    _count("Contacts and WhatsApp", ok)
    assert ok, out


@pytest.mark.parametrize("book,why", [([], "isn't in your Contacts"), ("denied", "Contacts is blocked")])
def test_not_in_contacts_searches_whatsapp_itself(yes, monkeypatch, book, why):
    """Ramya isn't in the Mac's Contacts (or Contacts is blocked): look her up in WhatsApp's own search instead of
    asking for a number. Asked once; the message is typed into the top match and you press Enter."""
    def lookup(who):
        if book == "denied":
            raise RuntimeError("execution error: Not authorized to send Apple events to Contacts. (-1743)")
        return book
    ran = []
    monkeypatch.setattr(apps, "lookup_contacts", lookup)
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: ran.append(a[0]) or NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    monkeypatch.setattr(macos, "osascript", lambda script, *args, **k: ran.append(args) or "typed")
    out = tools.execute_tool("whatsapp_send", {"contact": "Ramya", "message": "high"})
    ok = (len(yes) == 1 and "search WhatsApp for Ramya" in yes[0] and why in yes[0] and '"Hi"' in yes[0]
          and ("Ramya", "Hi") in ran and "press Enter" in out)
    _count("Contacts and WhatsApp", ok)
    assert ok, (yes, ran, out)


def test_whatsapp_not_installed(yes, monkeypatch):
    monkeypatch.setattr(apps, "lookup_contacts", lambda w: [{"name": "Ramya", "label": "mobile", "number": "+91 98765 43210"}])
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=1, stdout="",
                                                                   stderr="LSOpenURLsWithRole() failed with error -10814"))
    out = tools.execute_tool("whatsapp_send", {"contact": "Ramya", "message": "hi"})
    ok = "installed" in out
    _count("Contacts and WhatsApp", ok)
    assert ok, out


# ---------------------------------------------------------------- what Whisper hands over

GARBAGE = ["", "   ", ".", "...", "?", "you", "Thank you.", "Thanks for watching!", "[BLANK_AUDIO]", "(silence)",
           "♪♪♪", "Subtitles by the Amara.org community", "asdf qwer zxcv", "uh", "um um um", "hmm", "okay",
           "the the the the the the the the the the the the", "a" * 600, "ఏమి చేస్తున్నావు", "?" * 50, "\n\n"]


@pytest.mark.parametrize("heard", GARBAGE, ids=[repr(g[:20]) for g in GARBAGE])
def test_whisper_nonsense_never_crashes(heard):
    agent = NS(run=lambda text, conf=1.0: "Sorry, I didn't catch that. Could you say it again?")
    reply = Jarvis(agent, Approvals(lambda *a: None)).handle(Request(heard, "voice", -1.2))
    ok = reply.route in ("empty", "dismiss", "agent", "stop", "fast") and isinstance(reply.text, str) and reply.route != "error"
    _count("Whisper nonsense", ok)
    assert ok, (heard, reply)


WAKE_YES = ["hey jarvis what time is it", "Hey, Jarvis. What time is it?", "hey jarvas open spotify", "hey jervis mute",
            "okay jarvis stop", "hi jarvis", "Jarvis, set a timer", "hey jarvis.", "a jarvis what's up"]
WAKE_NO = ["send hi to ravi", "call arvind", "travis scott song", "davis cup score", "learn java today",
           "harvest festival", "what's the weather", "jars of honey", "service is down"]


@pytest.mark.parametrize("heard", WAKE_YES)
def test_misheard_wake_word_still_wakes(heard):
    from assistant.voice import Voice
    ok = Voice.after_wake(heard) is not None
    _count("wake word", ok)
    assert ok, heard


@pytest.mark.parametrize("heard", WAKE_NO)
def test_names_that_sound_close_dont_wake_it(heard):
    from assistant.voice import Voice
    ok = Voice.after_wake(heard) is None
    _count("wake word", ok)
    assert ok, heard


# ---------------------------------------------------------------- microphone missing or blocked

@pytest.mark.parametrize("problem,expect", [
    ("no devices", "no input devices"),
    ("permission", "Microphone"),
    ("portaudio", "Microphone"),
])
def test_mic_problems_say_what_to_do(monkeypatch, problem, expect):
    sd = types.ModuleType("sounddevice")
    sd._terminate = sd._initialize = lambda: None
    sd.sleep = lambda ms: None
    if problem == "no devices":
        sd.query_devices = lambda: [{"name": "MacBook Speakers", "max_input_channels": 0}]
    else:
        sd.query_devices = lambda: [{"name": "MacBook Air Microphone", "max_input_channels": 1}]

    class Stream:
        def __init__(self, *a, **k):
            if problem == "permission":
                raise RuntimeError("Error opening InputStream: Internal PortAudio error [PaErrorCode -9986]")
            raise OSError("PortAudioError: Error querying device -1")
        def __enter__(self): return self
        def __exit__(self, *a): return False
    sd.InputStream = Stream
    monkeypatch.setitem(sys.modules, "sounddevice", sd)
    hc = health.HealthCheck()
    hc._check_microphone()
    text = " ".join(hc.issues)
    ok = expect in text and not hc.ok
    _count("microphone", ok)
    assert ok, hc.issues


# ---------------------------------------------------------------- long sessions

def test_three_hundred_turns_stay_small(groq, monkeypatch):
    """A whole day of talking: the history, the memories and each request to Groq stay bounded."""
    sizes = []

    def post(url, json=None, **kw):
        sizes.append(len(globals()["json"].dumps(json, ensure_ascii=False)) // 4)
        return _R(200, {"choices": [{"message": {"content": "Sure, " + "here is a fairly long answer. " * 30}}]})
    monkeypatch.setattr(httpx, "post", post)
    store.execute("DELETE FROM memories")
    for i in range(400):
        tools.remember(f"Fact number {i}: Ira likes thing {i} on day {i % 30}")
    agent = Agent(None)
    for i in range(300):
        agent.run(f"question {i}: tell me something about topic {i} and what I said earlier")
    ok = len(agent.history) <= 60 and max(sizes) < 6000 and max(sizes[-50:]) <= max(sizes[:50]) * 1.5
    _count("long sessions", ok)
    assert ok, (len(agent.history), max(sizes), sizes[:3], sizes[-3:])


def test_many_timers_and_todos(sandbox):
    for i in range(60):
        tools.execute_tool("set_timer", {"minutes": 30 + i, "label": f"t{i}"})
        tools.execute_tool("add_todo", {"title": f"thing {i}"})
    timers, todos = tools.execute_tool("list_timers", {}), tools.execute_tool("list_todos", {})
    ok = isinstance(timers, str) and isinstance(todos, str) and len(timers) < 20000
    tools.execute_tool("cancel_timer", {"number": 0})
    ok = ok and "No timers" in tools.execute_tool("list_timers", {})
    _count("long sessions", ok)
    assert ok, timers[:300]


# ---------------------------------------------------------------- rapid requests, phone and voice at once

def test_voice_and_phone_at_once_get_their_own_answers_and_approvals(monkeypatch):
    """Twenty requests in a burst, half spoken and half from the phone, each wanting approval for a risky step.
    Each must get its own answer, and a phone request's yes/no must be asked on the phone, never out loud."""
    monkeypatch.setattr(apps, "lookup_contacts", lambda w: [{"name": w, "label": "mobile", "number": "+91 98765 43210"}])
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", False)
    spoken_asks = []
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: spoken_asks.append(d) or True
    monkeypatch.setattr(tools.SERVICES, "approvals", ap)

    class SlowAgent:
        def run(self, text, conf=1.0):
            time.sleep(0.01)
            who = text.split()[-1]
            return tools.execute_tool("whatsapp_send", {"contact": who, "message": "hi"})
    jarvis = Jarvis(SlowAgent(), ap)
    answers, phone_asks, errors = {}, [], []

    def one(i):
        try:
            if i % 2:
                respond = NS(ask=lambda d, i=i: phone_asks.append((i, d)) or True)
                r = jarvis.handle(Request(f"send hi to Phone{i}", "phone", respond=respond))
            else:
                r = jarvis.handle(Request(f"send hi to Voice{i}", "voice"))
            answers[i] = r.text
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=one, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    problems = []
    if errors or any(t.is_alive() for t in threads):
        problems.append(f"errors {errors} or a request got stuck")
    if len(answers) != 20 or not all(answers.values()):
        problems.append(f"{20 - len(answers)} requests got no answer")
    if any("Phone" in d for d in spoken_asks):
        problems.append("a phone request's yes/no was asked out loud")
    if any(f"Phone{i}" not in d for i, d in phone_asks) or len(phone_asks) != 10:
        problems.append(f"phone approvals went to the wrong request: {phone_asks}")
    if ap.interactive_confirm.__name__ != "<lambda>" or any("Voice" not in d for d in spoken_asks):
        problems.append("the spoken yes/no was left pointing at a phone")
    _count("voice and phone at once", not problems)
    assert not problems, problems


def test_interrupts_in_a_burst_never_jam(monkeypatch):
    """'stop', 'wait', 'shut up' and new requests fired rapidly while a slow request runs: nothing deadlocks."""
    agent = NS(run=lambda text, conf=1.0: time.sleep(0.05) or "Done.")
    jarvis = Jarvis(agent, Approvals(lambda *a: None))
    said = ["play some music", "stop", "wait wait", "what's the weather", "no no", "Stop.", "tell me a joke",
            "shut up", "okay okay", "never mind"] * 5
    out, errors = [], []

    def one(t):
        try:
            out.append(jarvis.handle(Request(t, "voice")).route)
        except Exception as e:
            errors.append(e)
    threads = [threading.Thread(target=one, args=(t,)) for t in said]
    start = time.time()
    [t.start() for t in threads]
    [t.join(10) for t in threads]
    ok = not errors and len(out) == len(said) and time.time() - start < 10 and "error" not in out
    _count("voice and phone at once", ok)
    assert ok, (errors, len(out))


def test_a_crash_inside_jarvis_is_said_and_it_keeps_going(capsys):
    calls = []

    def run(text, conf=1.0):
        calls.append(text)
        if len(calls) == 1:
            raise KeyError("history")
        return "All good."
    jarvis = Jarvis(NS(run=run), Approvals(lambda *a: None))
    first = jarvis.handle(Request("tell me about my day", "voice"))
    second = jarvis.handle(Request("tell me about my day", "voice"))
    printed = capsys.readouterr().out
    ok = (first.route == "error" and "broke on my side" in first.text and "KeyError" in printed
          and second.text == "All good.")
    _count("crash inside Jarvis", ok)
    assert ok, (first, second, printed)


def test_fast_route_failure_is_spoken_plainly(monkeypatch, capsys):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: (_ for _ in ()).throw(RuntimeError(PERMISSION)))
    monkeypatch.setattr(everyday.subprocess, "run", lambda *a, **k: NS(returncode=1, stdout="", stderr=PERMISSION))
    replies = [Jarvis(NS(run=lambda *a: "x"), Approvals(lambda *a: None)).handle(Request(t, "voice")).text
               for t in ("mute", "dark mode on", "lock my mac", "take a screenshot", "battery")]
    printed = capsys.readouterr().out
    ok = all(r and "{" not in r and "ERROR" not in r and len(r) < 220 for r in replies) and "failed" in printed
    _count("fast routes", ok)
    assert ok, replies


def test_print_fault_report(capsys):
    if not RESULTS:
        pytest.skip("run with the other tests")
    with capsys.disabled():
        print("\n" + "\n".join(f"{a:28} {p}/{n}" for a, (p, n) in RESULTS.items())
              + f"\nall fault cases: {sum(p for p, _ in RESULTS.values())}/{sum(n for _, n in RESULTS.values())}")
