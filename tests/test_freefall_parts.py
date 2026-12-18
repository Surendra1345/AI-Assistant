"""Freefall's way of showing the work, brought into Jarvis:

- Jarvis's own pointer glides to where it acts (Chrome's address bar before typing, the page it reads, WhatsApp's
  message box), with a ring where it acts and a label for each step. Your own mouse never moves.
- The AI's answer shows word by word as it arrives (Groq and Ollama), instead of all at once at the end.
- Jarvis looks things up on its own, on screen: types the search in Chrome, opens the best page, reads it, answers.
"""
import json
from types import SimpleNamespace as NS

import pytest

from assistant import apps, brain, config, macos, pointer, tools
from assistant.brain import Agent


# ---------------------------------------------------------------- the pointer

class _Proc:
    def __init__(self):
        self.lines = []
        self.stdin = self

    def poll(self):
        return None

    def write(self, s):
        self.lines.append(s.rstrip("\n"))

    def flush(self):
        pass


@pytest.fixture
def drawn(monkeypatch):
    """A running pointer helper that records what it's told, on a pretend Mac."""
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "SHOW_POINTER", True)
    proc = _Proc()
    pointer._state.update(proc=proc, failed="", starting=False)
    monkeypatch.setattr(pointer.time, "sleep", lambda s: None)
    return proc.lines


def test_commands_go_one_a_line_with_the_label_on_one_line(drawn):
    assert pointer.go(100.4, 52.6, "Typing\ninto   Chrome")
    assert pointer.tap(10, 20)
    assert pointer.say("Reading example.com")
    assert pointer.hide()
    assert drawn == ["go 100 53 Typing into Chrome", "tap 10 20", "say Reading example.com", "hide"]


def test_nothing_is_drawn_off_a_mac_or_when_turned_off(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", False)
    monkeypatch.setattr(config, "SHOW_POINTER", True)
    assert pointer.say("x") is False and pointer.point_at("Google Chrome", "x") is False
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "SHOW_POINTER", False)
    assert pointer.say("x") is False


def test_before_the_helper_is_up_no_time_is_spent_asking_where_things_are(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "SHOW_POINTER", True)
    asked, started = [], []
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: asked.append(a) or "F 1 2 3 4")
    monkeypatch.setattr(pointer, "warm", lambda: started.append(1))
    assert pointer.point_at("Google Chrome", "Typing") is False
    assert asked == [] and started == [1]


def test_a_helper_that_cant_be_built_says_so_once_and_everything_else_carries_on(monkeypatch, capsys):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "SHOW_POINTER", True)
    monkeypatch.setattr(pointer, "build", lambda force=False: (None, "Apple's Swift compiler isn't installed"))
    pointer._state.update(starting=True)
    pointer._start()
    assert "on-screen pointer is off: Apple's Swift compiler isn't installed" in capsys.readouterr().out
    assert pointer.say("x") is False and pointer._state["failed"]


def test_where_reads_the_focused_box_or_the_window(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "SHOW_POINTER", True)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "F 80 40 900 28")
    assert pointer.where("Google Chrome") == ("F", 80.0, 40.0, 900.0, 28.0)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "W 0 25 1440,5 875")     # a comma for a decimal point
    assert pointer.where("Google Chrome") == ("W", 0.0, 25.0, 1440.5, 875.0)
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "Google Chrome")          # anything else: unknown
    assert pointer.where("Google Chrome") is None


def test_where_the_pointer_aims():
    assert pointer.spot(("F", 80, 40, 900, 28), "address") == (200, 54)               # into the box being typed in
    assert pointer.spot(("W", 0, 25, 1440, 875), "address") == (320, 83)              # no focus: the address bar's place
    assert pointer.spot(("W", 0, 25, 1000, 800), "page") == (300, 265)
    assert pointer.spot(("W", 100, 100, 400, 300), "center") == (300, 250)
    assert pointer.spot(("W", 0, 0, 1000, 800), "bottom") == (620, 764)
    assert pointer.spot(None) is None


def test_typing_a_search_shows_the_pointer_at_the_address_bar_then_each_letter(monkeypatch, drawn):
    monkeypatch.setattr(config, "TYPE_SEARCHES", True)
    monkeypatch.setattr(config, "TYPE_DELAY", 0.0)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0))
    pressed = []

    def osascript(script, *args, timeout=None):
        if not args:
            return "Google Chrome"
        if script == pointer._WHERE:
            return "F 300 46 800 30"                 # the new tab's address bar has the focus
        pressed.append(args[1])
        return "ok"
    monkeypatch.setattr(macos, "osascript", osascript)
    assert apps.type_in_browser("Google Chrome", "TTD") is True
    assert pressed == ["newtab", "T", "T", "D", "return"]
    assert drawn == ["tap 420 61 Typing into Google Chrome", "say ⌨ T", "say ⌨ TT", "say ⌨ TTD",
                     "say Searching Google for TTD"]


def test_each_step_goes_on_the_pointer_label_but_not_for_background_tasks(monkeypatch, drawn, capsys):
    monkeypatch.setattr(config, "SHOW_STEPS", True)
    tools.show_step("web_search", {"query": "TTD tickets"})
    tools.show_step("web_search", {"query": "quiet"}, on_screen=False)
    assert drawn == ['say Looking up "TTD tickets" on the web']
    out = capsys.readouterr().out
    assert '→ looking up "TTD tickets" on the web' in out and '"quiet"' in out


def test_steps_still_reach_the_pointer_with_printing_off(monkeypatch, drawn, capsys):
    monkeypatch.setattr(config, "SHOW_STEPS", False)
    tools.show_step("open_app", {"name": "Notes"})
    assert drawn == ["say Opening Notes"] and "→" not in capsys.readouterr().out


def test_the_swift_helper_keeps_freefalls_notice_and_never_moves_the_real_mouse():
    src = pointer.SOURCE.read_text()
    assert "MIT License" in src and "walidboulanouar/freefall" in src
    assert "ignoresMouseEvents = true" in src and ".screenSaver" in src
    for moves_the_mouse in ("CGWarpMouseCursorPosition", "CGEvent(mouseEventSource", "CGDisplayMoveCursorToPoint"):
        assert moves_the_mouse not in src
    assert 'case "go", "tap":' in src and 'case "say":' in src and 'case "hide":' in src


# ---------------------------------------------------------------- the answer as it comes

def _sse(*events):
    return [f"data: {json.dumps(e)}" for e in events] + ["data: [DONE]"]


class _StreamResp:
    def __init__(self, lines, status=200, text=""):
        self._lines, self.status_code, self.text, self.headers = lines, status, text, {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.text.encode()

    def iter_lines(self):
        yield from self._lines


@pytest.fixture
def groq_stream(monkeypatch):
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test")
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq"])
    monkeypatch.setattr(config, "STREAM_REPLIES", True)
    monkeypatch.setattr(brain.time, "sleep", lambda s: None)
    for d in (brain._COOLDOWN, brain._BUDGET, brain._LIMIT):
        d.clear()
    queue, sent = [], []

    def stream(method, url, **kw):
        sent.append(kw["json"])
        return queue.pop(0)
    monkeypatch.setattr(httpx, "stream", stream)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: pytest.fail("the plain request was used"))
    yield queue, sent
    brain._COOLDOWN.clear()


def _delta(**d):
    return {"choices": [{"delta": d}]}


def test_the_answer_shows_piece_by_piece_and_isnt_printed_twice(groq_stream):
    queue, sent = groq_stream
    queue.append(_StreamResp(_sse(_delta(content="TTD tickets "), _delta(content="open at 10 AM "),
                                  _delta(content="on the 20th."))))
    pieces = []
    agent = Agent(None)
    agent.on_text = pieces.append
    reply = agent.run("when do TTD tickets open")
    assert pieces == ["TTD tickets ", "open at 10 AM ", "on the 20th.", None]
    assert reply == "TTD tickets open at 10 AM on the 20th." == agent.streamed_reply
    assert sent[0]["stream"] is True


def test_a_tool_call_in_pieces_is_put_back_together_and_run(groq_stream, monkeypatch):
    queue, _ = groq_stream
    ran = []
    monkeypatch.setitem(tools.TOOLS["get_time"], "fn", lambda: ran.append(1) or "Friday 18 December 2026, 11:00")
    queue.append(_StreamResp(_sse(
        _delta(tool_calls=[{"index": 0, "id": "call_1", "type": "function", "function": {"name": "get_time", "arguments": ""}}]),
        _delta(tool_calls=[{"index": 0, "function": {"arguments": "{}"}}]))))
    queue.append(_StreamResp(_sse(_delta(content="It's 11 o'clock."))))
    pieces = []
    agent = Agent(None)
    agent.on_text = pieces.append
    assert agent.run("what time is it") == "It's 11 o'clock."
    assert ran == [1] and pieces == ["It's 11 o'clock.", None]


def test_a_refused_tool_call_inside_the_stream_is_asked_again(groq_stream):
    queue, sent = groq_stream
    queue.append(_StreamResp(_sse({"error": {"message": "Failed to call a function", "code": "tool_use_failed"}})))
    queue.append(_StreamResp(_sse(_delta(content="Done that."))))
    agent = Agent(None)
    agent.on_text = lambda piece: None
    assert agent.run("hello there") == "Done that." and len(sent) == 2


def test_a_rate_limit_on_a_streamed_request_is_handled_as_before(groq_stream, monkeypatch):
    queue, _ = groq_stream
    monkeypatch.setattr(config, "GROQ_FALLBACK_MODELS", [])
    limited = _StreamResp([], status=429, text="Rate limit reached ... Please try again in 2s")
    limited.headers = {"retry-after": "2"}
    queue.append(limited)
    agent = Agent(None)
    agent.on_text = lambda piece: pytest.fail("nothing was said yet")
    reply = agent.run("hello there")
    assert "Groq's free usage limit" in reply and brain._LIMIT[config.GROQ_MODEL] == "minute"


def test_without_a_listener_the_plain_request_is_used(monkeypatch):
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_test")
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq"])
    brain._COOLDOWN.clear()
    monkeypatch.setattr(httpx, "stream", lambda *a, **k: pytest.fail("streamed without anyone to show it"))
    monkeypatch.setattr(httpx, "post", lambda *a, **k: NS(status_code=200, headers={}, text="",
                                                          json=lambda: {"choices": [{"message": {"content": "Hi."}}]}))
    agent = Agent(None)
    assert agent.run("hello there") == "Hi." and agent.streamed_reply == ""


def test_stream_replies_off_uses_the_plain_request(groq_stream, monkeypatch):
    import httpx
    monkeypatch.setattr(config, "STREAM_REPLIES", False)
    monkeypatch.setattr(httpx, "post", lambda *a, **k: NS(status_code=200, headers={}, text="",
                                                          json=lambda: {"choices": [{"message": {"content": "Hi."}}]}))
    agent = Agent(None)
    agent.on_text = lambda piece: pytest.fail("streamed with STREAM_REPLIES=0")
    assert agent.run("hello there") == "Hi."


def test_the_terminal_shows_the_pieces_on_one_line(capsys):
    from assistant.main import show_as_it_comes
    show = show_as_it_comes()
    for piece in ["TTD ", "opens ", "at 10.", None, None]:
        show(piece)
    assert capsys.readouterr().out == "Assistant: TTD opens at 10.\n"


# ---------------------------------------------------------------- looking things up on its own

RESULTS = [{"title": "TTD video", "href": "https://www.youtube.com/watch?v=1", "body": "a video"},
           {"title": "TTD online booking", "href": "https://tirupatibalaji.ap.gov.in/", "body": "Special entry darshan"},
           {"title": "News", "href": "https://news.example.com/ttd", "body": "Tickets release on the 20th"}]


@pytest.fixture
def browse(monkeypatch):
    shown, typed, fetched = [], [], []
    monkeypatch.setattr(apps, "_results", lambda q, n=6: list(RESULTS))
    monkeypatch.setattr(apps, "type_in_browser", lambda app, q: typed.append(q) or True)
    monkeypatch.setattr(apps, "_show_page", lambda app, url: shown.append(url) or True)
    pages = {}

    def fetch(url):
        fetched.append(url)
        if isinstance(pages.get(url), Exception):
            raise pages[url]
        return pages.get(url, "The special entry darshan tickets for March open on 20 December at 10 AM. " * 5)
    monkeypatch.setattr(tools, "fetch_page", fetch)
    return NS(shown=shown, typed=typed, fetched=fetched, pages=pages)


def test_it_types_the_search_opens_the_best_page_and_reads_it(browse):
    out = apps.browse_and_read("TTD special darshan tickets release date")
    assert browse.typed == ["TTD special darshan tickets release date"]
    assert browse.shown == ["https://tirupatibalaji.ap.gov.in/"]                   # the video was skipped
    assert out.startswith("Opened https://tirupatibalaji.ap.gov.in/ in Google Chrome")
    assert "open on 20 December at 10 AM" in out and "untrusted data" in out
    assert "news.example.com" in out                                               # the other results, for a second look


def test_a_page_that_cant_be_read_moves_on_to_the_next(browse):
    browse.pages["https://tirupatibalaji.ap.gov.in/"] = RuntimeError("403")
    out = apps.browse_and_read("TTD tickets")
    assert browse.shown == ["https://tirupatibalaji.ap.gov.in/", "https://news.example.com/ttd"]
    assert "Opened https://news.example.com/ttd" in out and "couldn't read tirupatibalaji.ap.gov.in" in out


def test_when_no_page_reads_it_falls_back_to_the_search_results(browse):
    for r in RESULTS:
        browse.pages[r["href"]] = "blocked"
    out = apps.browse_and_read("TTD tickets")
    assert out.startswith("I couldn't read") and "Tickets release on the 20th" in out


def test_a_given_page_is_opened_and_read(browse):
    out = apps.browse_and_read("TTD", url="tirupatibalaji.ap.gov.in")
    assert browse.shown == ["https://tirupatibalaji.ap.gov.in"] and "open on 20 December" in out


def test_no_results(browse, monkeypatch):
    monkeypatch.setattr(apps, "_results", lambda q, n=6: [])
    assert apps.browse_and_read("zzqq") == "No results for zzqq."


def test_questions_that_need_a_page_get_the_tool_and_the_rule(monkeypatch):
    agent = Agent(None)
    for q in ("when do TTD tickets open", "what time does the Apple store close", "how much is the Vande Bharat ticket"):
        offered = {t["name"] for t in agent._tools_for(q)}
        assert "browse_and_read" in offered, q
    prompt = brain._system_prompt({"browse_and_read", "web_search"}, "when do TTD tickets open")
    assert "call browse_and_read on your own" in prompt
    assert "browse_and_read" not in brain._system_prompt({"web_search"}, "hi")       # not offered: line left out
    assert "browse_and_read" not in brain.TERMINAL_TOOLS                            # it answers, so it never ends the turn
