"""Screen control with Gemini, named clicks, and Live mode: no network, no Mac, no microphone."""
import base64
import json

import pytest

from assistant import actions, config, gate, gemini, live, screen
from assistant.actions import Result
from assistant.brain import Brain
from assistant.commands import Command, parse_all, parse_line
from assistant.screen_brain import ScreenBrain


# ---------------------------------------------------------------- command lines

def test_mouse_lines_only_in_screen_mode():
    assert parse_all("click 500 300") == []                       # the blind brain can't write coordinates
    [c] = parse_all('click 500 300 "Play button"', screen=True)
    assert c.args == {"x": 500.0, "y": 300.0, "button": "left", "count": 1, "label": "Play button"}


def test_mouse_line_shapes():
    assert parse_line("double 10 20", screen=True).args["count"] == 2
    c = parse_line("click 1 2 right x2", screen=True)
    assert (c.args["button"], c.args["count"]) == ("right", 2)
    assert parse_line("scroll 500 500 0 400", screen=True).args == {"x": 500.0, "y": 500.0, "dx": 0, "dy": 400}
    d = parse_line('drag 1 2 3 4 "slider"', screen=True)
    assert (d.verb, d.args["x2"], d.args["label"]) == ("drag", 3.0, "slider")
    assert parse_line("move 5 6", screen=True).args == {"x": 5.0, "y": 6.0}


def test_mouse_lines_off_the_grid_are_rejected():
    assert parse_line("click 1500 3", screen=True).reason == "points are on the 0-1000 grid"
    assert "needs 4" in parse_line("drag 1 2", screen=True).reason
    assert parse_line("scroll 1 1 0 99999", screen=True).args["dy"] == 5000


def test_named_click_and_screen_job_for_any_brain():
    assert parse_line('click "Sign in"').args == {"name": "Sign in"}
    assert parse_line('screen "solve the sudoku"').args == {"task": "solve the sudoku"}


# ---------------------------------------------------------------- the gate

def test_click_on_send_asks_first():
    v = gate.check(Command("click", {"x": 1, "y": 1, "label": "Send button"}, ""), "send hi to Ramya")
    assert v.action == "confirm" and "Send button" in v.question


def test_click_checks_what_is_really_under_it():
    cmd = Command("click", {"px": 10, "py": 10, "label": "blue icon"}, "")
    assert gate.check(cmd, "x", under=lambda c: "Delete Message").action == "confirm"
    assert gate.check(cmd, "x", under=lambda c: "Play").action == "allow"


def test_named_click_is_checked_too():
    assert gate.check(Command("click", {"name": "Buy now"}, ""), "buy it").action == "confirm"
    assert gate.check(Command("click", {"name": "Sign in"}, ""), "sign in").action == "allow"


def test_cmd_return_asks_anywhere():
    v = gate.check(Command("press", {"keys": ["cmd", "return"]}, ""), "x", front_app=lambda: "Notes")
    assert v.action == "confirm"


def test_a_no_stops_the_click():
    asked = []
    why = gate.run_checked(Command("click", {"label": "Pay"}, ""), "pay", lambda q: asked.append(q) or False)
    assert asked and why.startswith("You said no")


# ---------------------------------------------------------------- Gemini

class FakeResponse:
    def __init__(self, status=200, events=(), text=""):
        self.status_code, self._events, self.text = status, events, text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return self.text

    def iter_lines(self):
        for ev in self._events:
            yield "data: " + json.dumps(ev)


def ev(*texts, thought=False):
    return {"candidates": [{"content": {"parts": [{"text": t, "thought": thought} for t in texts]}}]}


@pytest.fixture
def key(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "test-key")
    gemini._PAUSED["until"] = 0.0
    yield
    gemini._PAUSED["until"] = 0.0


def test_payload_puts_the_picture_before_the_words():
    body = gemini.payload("sys", [{"role": "user", "text": "hi", "jpeg": b"\xff\xd8"}], "gemini-3.5-flash-lite")
    parts = body["contents"][0]["parts"]
    assert parts[0]["inline_data"]["mime_type"] == "image/jpeg"
    assert parts[1] == {"text": "hi"}
    assert body["generationConfig"]["thinkingConfig"] == {"thinkingLevel": "minimal"}
    assert body["systemInstruction"]["parts"][0]["text"] == "sys"


def test_thinking_follows_the_model():
    assert gemini.thinking("gemini-2.5-flash") == {"thinkingBudget": 0}
    assert gemini.thinking("gemini-4-argon") == {"thinkingLevel": "low"}


def test_stream_skips_thoughts(key):
    out = list(gemini.stream("s", [], post=lambda body: FakeResponse(events=[ev("plan", thought=True),
                                                                              ev("click 1 2\n", "done")])))
    assert "".join(out) == "click 1 2\ndone"


def test_quota_is_its_own_error_and_pauses(key):
    with pytest.raises(gemini.QuotaUsed):
        list(gemini.stream("s", [], post=lambda body: FakeResponse(429, text='{"retryDelay": "30s"}')))
    assert 20 < gemini.paused() <= 30
    with pytest.raises(gemini.QuotaUsed):                           # no second call while paused
        list(gemini.stream("s", [], post=lambda body: pytest.fail("asked again")))


def test_400_retries_once_without_thinking(key):
    bodies = []

    def post(body):
        bodies.append(body)
        return FakeResponse(400, text="bad") if len(bodies) == 1 else FakeResponse(events=[ev("done")])
    assert "".join(gemini.stream("s", [], model="gemini-3.5-flash-lite", post=post)) == "done"
    assert "thinkingConfig" in bodies[0]["generationConfig"]
    assert "thinkingConfig" not in bodies[1]["generationConfig"]


def test_no_key_says_where_it_goes(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    with pytest.raises(gemini.GeminiError, match="GEMINI_API_KEY"):
        list(gemini.stream("s", []))


def test_grid_to_points():
    assert screen.grid_to_points(500, 250, (1440, 900)) == (720, 225)
    assert screen.grid_to_points(1200, -5, (1440, 900)) == (1440, 0)


# ---------------------------------------------------------------- screen control

class Voice:
    def __init__(self):
        self.lines = []

    def say(self, text, show=True):
        self.lines.append(text)


def shots():
    n = {"i": 0}

    def capture():
        n["i"] += 1
        return screen.Shot(f"picture {n['i']}".encode(), 1280, 800)
    return capture


def chat_of(*turns):
    turns, seen = list(turns), []

    def chat(system, contents):
        seen.append([dict(c) for c in contents])
        text = turns.pop(0)
        for i in range(0, len(text), 5):
            yield text[i:i + 5]
    chat.seen = seen
    return chat


@pytest.fixture
def sb(monkeypatch):
    done = []
    monkeypatch.setattr(ScreenBrain, "_ready", lambda self: None)
    monkeypatch.setattr(actions, "click", lambda a: done.append(("click", a)) or Result(True, "Clicked."))
    monkeypatch.setattr(actions, "mouse_step", lambda v, a: done.append((v, a)) or Result(True, f"{v}."))
    monkeypatch.setattr(actions, "under", lambda cmd: "")

    def make(chat, ask=lambda q: True, execute=None):
        b = ScreenBrain(execute or (lambda c: done.append((c.verb, c.args)) or Result(True, "ok")), ask, Voice(),
                        show=lambda line: None, capture=shots(), chat=chat, size=lambda: (1440, 900),
                        front=lambda: "Safari | Sudoku")
        b.done = done
        return b
    return make


def test_screen_job_clicks_in_points_and_finishes(sb):
    b = sb(chat_of('click 500 500 "cell"\ntype "5"\n', 'done "Filled the cell"'))
    r = b.run("put 5 in the middle cell", "put 5 in the middle cell")
    assert r.ok and r.text == "Filled the cell"
    kind, a = b.done[0]
    assert kind == "click" and (a["px"], a["py"]) == (720, 450)
    assert b.done[1] == ("type", {"text": "5"})


def test_only_the_newest_screenshot_is_sent(sb):
    chat = chat_of('click 1 1 "a"\n', 'done')
    sb(chat).run("job", "job")
    second = chat.seen[1]
    assert sum(1 for c in second if c.get("jpeg")) == 1 and second[-1]["jpeg"] == b"picture 2"
    assert "Job: job" in second[0]["text"] and "Safari | Sudoku" in second[0]["text"]


def test_a_no_on_a_risky_click_ends_the_job(sb, monkeypatch):
    asked = []
    b = sb(chat_of('click 900 900 "Send button"\nclick 1 1 "other"\n'), ask=lambda q: asked.append(q) or False)
    r = b.run("send it", "send it")
    assert asked and not [d for d in b.done if d[0] == "click"]
    assert b.speaker.lines == ["Okay, I haven't done it."]
    assert r.ok is True


def test_the_browser_stays_closed_unless_asked(sb):
    b = sb(chat_of('open "https://news.example.com"\ndone'))
    b.run("check the score", "check the score")
    assert not b.done


def test_quota_stops_with_one_plain_line(sb):
    def chat(system, contents):
        raise gemini.QuotaUsed("limit")
        yield
    r = sb(chat).run("job", "job")
    assert not r.ok and "free limit is used up" in r.text


def test_stops_after_the_most_screenshots(sb, monkeypatch):
    monkeypatch.setattr(config, "SCREEN_MAX_TURNS", 2)
    r = sb(chat_of('click 1 1 "a"\n', 'click 2 2 "b"\n')).run("job", "job")
    assert not r.ok and "2 screenshots" in r.text


def test_not_ready_says_why(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    r = ScreenBrain(lambda c: None, lambda q: True, Voice()).run("job", "job")
    assert not r.ok and "GEMINI_API_KEY" in r.text


def test_brain_hands_a_screen_job_over_with_his_words():
    got = []

    def execute(c):
        got.append(c)
        return Result(True, "Solved it.")
    b = Brain(execute, lambda q: True, Voice(), chat=lambda m: iter(['screen "solve the sudoku"\ndone\n']),
              show=lambda line: None)
    b.run("solve the sudoku on my screen")
    assert got[0].verb == "screen" and got[0].args["request"] == "solve the sudoku on my screen"


def test_gate_goes_by_what_he_said_not_the_model():
    got = []
    b = Brain(lambda c: got.append(c) or Result(True, "typed"), lambda q: True, Voice(),
              chat=lambda m: iter(['whatsapp "Ramya" "Hi"\ndone\n']), show=lambda line: None)
    b.run("send hi to Ramya on WhatsApp", heard="what's the time")
    assert not got                                                  # Ramya wasn't in his own words


# ---------------------------------------------------------------- Live mode

def test_setup_message():
    s = live.setup_message("be brief", model="gemini-3.8-live", handle="h1", barge_in=False)["setup"]
    assert s["model"] == "models/gemini-3.8-live"
    assert s["generationConfig"]["responseModalities"] == ["AUDIO"]
    assert [t["name"] for t in s["tools"][0]["functionDeclarations"]] == ["act", "look"]
    assert s["realtimeInputConfig"]["activityHandling"] == "NO_INTERRUPTION"
    assert s["sessionResumption"] == {"handle": "h1"} and "inputAudioTranscription" in s


def test_ws_url():
    assert live.ws_url("https://generativelanguage.googleapis.com/v1beta") == (
        "wss://generativelanguage.googleapis.com/ws/google.ai.generativelanguage.v1beta.GenerativeService."
        "BidiGenerateContent")


def test_voice_gate_sends_only_while_talking():
    levels = iter([-90, -90, -90, -90, -20, -20] + [-90] * 12)
    g = live.VoiceGate(level=lambda pcm: next(levels))
    sent, ends = [], 0
    for i in range(18):
        out, ended = g.feed(bytes([i]))
        sent.extend(out)
        ends += ended
    assert sent[0] == bytes([1])                                   # three chunks from just before the voice
    assert ends == 1 and len(sent) == 3 + 2 + 11


def test_live_messages(capsys):
    lv = live.Live(lambda r, h: "", Voice())
    pcm = base64.b64encode(b"\x01\x02").decode()
    assert lv.handle({"serverContent": {"inputTranscription": {"text": "open "}}}) == []
    lv.handle({"serverContent": {"inputTranscription": {"text": "spotify"}}})
    out = lv.handle({"toolCall": {"functionCalls": [{"id": "c1", "name": "act", "args": {"request": "open Spotify"}}]}})
    assert out == [("tool", "c1", "act", {"request": "open Spotify"})]
    assert lv.heard_text() == "open spotify"
    out = lv.handle({"serverContent": {"modelTurn": {"parts": [{"inlineData": {"data": pcm}}, {"thought": True}]},
                                       "outputTranscription": {"text": "Opening it."}, "turnComplete": True}})
    assert out == [("audio", b"\x01\x02")]
    assert lv.handle({"sessionResumptionUpdate": {"newHandle": "abc", "resumable": True}}) == [("handle", "abc")]
    assert lv.resume_handle == "abc"
    printed = capsys.readouterr().out
    assert "You: open spotify" in printed and "Opening it." in printed


def test_act_gets_his_own_words():
    calls = []
    lv = live.Live(lambda r, h: calls.append((r, h)) or "Opened Spotify.", Voice())
    lv.handle({"serverContent": {"inputTranscription": {"text": "play some music"}}})
    assert lv.run_tool("act", {"request": "Open Spotify and play"}) == {"result": "Opened Spotify."}
    assert calls == [("Open Spotify and play", "play some music")]


def test_live_yes_no_can_be_typed(monkeypatch):
    lv = live.Live(lambda r, h: "", Voice())
    lv.speaker.wait = lambda t=0: None
    lv.typed.put("yes")
    assert lv.ask("Send it?") is True
    lv.typed.put("no")
    assert lv.ask("Send it?") is False


def test_named_click_looks_with_gemini_only_when_not_found(monkeypatch, key):
    from assistant import main
    monkeypatch.setattr(actions, "click", lambda a: Result(False, 'There\'s no "Start" I can find in the app in front.'))
    jobs = []

    class FakeScreen:
        def run(self, job, request):
            jobs.append((job, request))
            return Result(True, "Clicked Start.")
    monkeypatch.setitem(main.SCREEN, "brain", FakeScreen())
    r = main.execute(Command("click", {"name": "Start", "request": "click start"}, 'click "Start"'))
    assert r.ok and jobs == [('click "Start"', "click start")]
    monkeypatch.setattr(actions, "click", lambda a: Result(True, "Clicked."))
    main.execute(Command("click", {"name": "Start"}, ""))
    assert len(jobs) == 1


def test_setup_message_sets_live_voice(monkeypatch):
    monkeypatch.setattr(live.config, "LIVE_VOICE", "Sulafat")
    s = live.setup_message("be brief", model="gemini-3.8-live")["setup"]
    assert s["generationConfig"]["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Sulafat"
    monkeypatch.setattr(live.config, "LIVE_VOICE", "")
    assert "speechConfig" not in live.setup_message("be brief", model="gemini-3.8-live")["setup"]["generationConfig"]
