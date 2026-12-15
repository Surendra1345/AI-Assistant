"""Round two of the voice fixes: a WhatsApp message by voice reaches the WhatsApp tool (and still asks first),
"shut down" really ends Jarvis, talking over it works on the laptop speakers without it stopping for its own
voice, and replies never claim or say things that didn't happen."""
import json
import os
import tempfile
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from assistant import apps, brain, config, core, main, store, tools  # noqa: E402
from assistant.brain import Agent  # noqa: E402
from assistant.core import Jarvis, Request  # noqa: E402
from assistant.safety import Approvals  # noqa: E402
from assistant.voice import Voice  # noqa: E402


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    for t in ("todos", "memories", "meta"):
        store.execute(f"DELETE FROM {t}")
    asked = []
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: asked.append(d) or True
    tools.SERVICES.approvals = ap
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")
    brain._COOLDOWN.clear()
    yield asked


def msg(content=None, calls=None):
    m = {"content": content}
    if calls:
        m["tool_calls"] = calls
    return {"choices": [{"message": m}]}


def call(name, args, id="c1"):
    return {"id": id, "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}


class _R:
    def __init__(s, code, body=None, text=""):
        s.status_code, s._b, s.headers, s.text = code, body or {}, {}, text or json.dumps(body or {})
    def json(s): return s._b


# ------------------------------------------------------------ the AI is offered every tool it may need

def test_every_tool_can_reach_groq_and_ollama():
    """PR 31's WhatsApp, Chrome and scheduler tools were in no group, so Groq was never sent them and refused
    the call ("whatsapp_send which was not in request.tools")."""
    offered = set(brain._CORE_TOOLS).union(*(names for _, names in brain._TOOL_GROUPS))
    missing = {t["name"] for t in tools.schemas()} - offered
    assert not missing, f"never offered to Groq/Ollama: {sorted(missing)}"


@pytest.mark.parametrize("said,tool", [
    ("Ramya and messages hi", "whatsapp_send"),            # what Whisper actually heard
    ("send hi to Ramya", "whatsapp_send"),
    ("text Ravi I'm running late", "whatsapp_send"),
    ("whatsapp amma good night", "whatsapp_send"),
    ("tell Priya I'll call her", "whatsapp_send"),
    ("open chrome and look up flights to Goa", "browser_search"),
    ("search lofi on youtube", "browser_search"),
    ("every morning at 8 tell me the news", "schedule_message"),
    ("at 6 pm check if Ravi replied", "schedule_message"),
    ("what have I scheduled", "list_scheduled"),
])
def test_requests_bring_in_the_right_tool(said, tool):
    assert tool in {t["name"] for t in Agent(None)._tools_for(said)}


def test_a_tool_groq_wasnt_sent_is_added_and_the_call_goes_through(monkeypatch, clean):
    """If the keywords still miss, Groq's own error names the tool it wanted: offer it and ask again."""
    import httpx
    sent_lists, done = [], []

    def post(url, json, **kw):
        names = {t["function"]["name"] for t in json["tools"]}
        sent_lists.append(names)
        if json["messages"][-1]["role"] == "tool":
            return _R(200, msg("Sent."))
        if "whatsapp_send" not in names:
            return _R(400, text='{"error":{"message":"tool call validation failed: attempted to call tool '
                                "'whatsapp_send' which was not in request.tools\",\"code\":\"tool_use_failed\"}}")
        return _R(200, msg(calls=[call("whatsapp_send", {"contact": "Ramya", "message": "hi"})]))

    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(brain, "_TOOL_GROUPS", [])            # as if no keyword matched at all
    monkeypatch.setattr(apps, "resolve_recipient", lambda who: ("Ramya", "919876543210"))
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(apps, "_frontmost_app", lambda: "WhatsApp")
    monkeypatch.setattr(apps.macos, "osascript", lambda *a, **k: done.append("Return") or "")
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    out = Agent(None).run("Ramya and messages hi")
    assert "whatsapp_send" not in sent_lists[0] and "whatsapp_send" in sent_lists[1]
    assert clean and "Ramya (+919876543210)" in clean[0] and '"hi"' in clean[0]   # it still asked first, naming who and what
    assert done == ["Return"] and out == "Sent."             # pressed send in WhatsApp, after the yes


def test_whatsapp_is_never_sent_without_a_yes(monkeypatch, clean):
    tools.SERVICES.approvals.interactive_confirm = lambda d: clean.append(d) and False
    monkeypatch.setattr(apps, "resolve_recipient", lambda who: ("Ramya", "919876543210"))
    opened = []
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: opened.append(a) or NS(returncode=0))
    out = tools.execute_tool("whatsapp_send", {"contact": "Ramya", "message": "hi"})
    assert "did not approve" in out and opened == [] and clean


def test_a_second_garbled_call_gets_the_whole_tool_list(monkeypatch):
    lists = []

    def fake(name, payload):
        lists.append(len(payload["tools"]))
        if len(lists) < 3:
            raise brain._ToolFormat()
        return msg("Done it.")
    a = Agent(None)
    a._chat_openai = fake
    a.run("hello there")
    assert lists[0] < lists[2] == len(a.tool_schemas)


def test_a_request_too_big_for_groq_is_sent_again_smaller(monkeypatch):
    a = Agent(None)
    a.history = [{"role": "user" if i % 2 == 0 else "assistant", "content": f"old {i}"} for i in range(30)]
    sizes = []

    def fake(name, payload):
        sizes.append(len(payload["messages"]))
        if len(sizes) == 1:
            raise brain._TooLarge()
        return msg("Here you go.")
    a._chat_openai = fake
    assert a.run("what's the news") == "Here you go." and sizes[1] < sizes[0]


def test_other_model_errors_are_not_read_out_raw(monkeypatch):
    a = Agent(None)
    a._chat_openai = lambda n, p: (_ for _ in ()).throw(RuntimeError("groq error 400: {'error': 'bad request blah'}"))
    out = a.run("hi")
    assert "blah" not in out and "{" not in out and "try again" in out


# ------------------------------------------------------------ "shut down" ends Jarvis

@pytest.mark.parametrize("said", ["Shut down.", "shutdown", "Jarvis, shut down now.", "Hey Jarvis shut down", "Shut yourself down.",
                                  "Turn off.", "Please quit.", "exit", "Stop listening.", "Quit Jarvis.", "Power off please"])
def test_shut_down_ends_the_program(said):
    r = Jarvis(NS(run=lambda *a: "Shutting down now."), Approvals(lambda *a: None)).handle(Request(said))
    assert r.quit and r.route == "quit" and r.text            # said out loud, then the loop ends


@pytest.mark.parametrize("said", ["goodbye", "shut down my mac", "quit spotify", "turn off the lights", "don't quit",
                                  "how do I exit vim"])
def test_other_requests_dont_shut_it_down(said):
    assert not core.QUIT.fullmatch(said)


def test_shut_down_from_the_phone_is_ignored():
    r = Jarvis(NS(run=lambda *a: "ok"), Approvals(lambda *a: None)).handle(Request("shut down", "phone", respond=lambda m: None))
    assert not r.quit


def test_shut_up_just_stops_talking():
    r = Jarvis(NS(run=lambda *a: "no"), Approvals(lambda *a: None)).handle(Request("Shut up."))
    assert r.route == "stop" and not r.quit and r.text == ""


def test_saying_shut_down_ends_main_and_says_so(monkeypatch):
    spoken = []

    class V:
        def listen(self): return "Shut down."
        def using_speakers(self): return True
        def speak(self, t, barge=True): spoken.append(t)
        def confirm(self, d): return True
    import assistant.voice as voicemod
    monkeypatch.setattr(voicemod, "Voice", V)
    monkeypatch.setattr(main, "build", lambda voice=None, shutdown=None: (NS(run=lambda *a, **k: "Shutting down now."),
                                                                         Approvals(lambda *a: None)))
    monkeypatch.setattr(main, "greet", lambda v=None: None)
    monkeypatch.setattr(main, "HealthCheck", lambda: NS(check_all=lambda **kw: True, report=lambda: None))
    monkeypatch.setattr(main.lifecycle, "stop_previous", lambda: "")
    monkeypatch.setattr(main.lifecycle, "write_pid", lambda: None)
    monkeypatch.setattr(config, "SHOW_VISUALIZER", False)
    monkeypatch.setattr("sys.argv", ["assistant"])
    with pytest.raises(SystemExit) as e:
        main.main()
    assert e.value.code == 0 and spoken == ["Shutting down. Goodbye."]


# ------------------------------------------------------------ talking over it, on the laptop speakers

class _Proc:
    pid = 4242
    def __init__(s, n=80): s.n, s.dead = n, False
    def poll(s): return 0 if s.dead or s.n <= 0 else None
    def terminate(s): s.dead = True
    def wait(s, timeout=None): pass


class _Stream:
    def __init__(s, proc, blocks): s.p, s.b = proc, list(blocks)
    def read(s, n):
        s.p.n -= 1
        return (s.b.pop(0) if s.b else np.zeros((n, 1), "float32")), False


def _blk(a): return (np.random.RandomState(int(a * 1000)).randn(1600, 1) * a).astype("float32")


@pytest.fixture
def signals(monkeypatch):
    sent = []
    monkeypatch.setattr("assistant.voice.os.kill", lambda pid, sig: sent.append(sig))
    return sent


def _speakers_st():
    return {"buf": [], "t": 0.0, "base": 0.0, "hot": 0, "k": 0, "gains": [], "boost": 1.5, "need": 4}


def test_talking_over_it_is_on_with_the_laptop_speakers(monkeypatch):
    v = Voice()
    monkeypatch.setattr(config, "BARGE_IN", "auto")
    monkeypatch.setattr(v, "_audio", lambda: NS(query_devices=lambda kind=None: {"name": "MacBook Air Speakers"}))
    assert v.using_speakers() and v.barge_enabled()


def test_on_speakers_you_talking_stops_it_and_your_words_are_kept(signals):
    import signal
    v = Voice()
    v.speaking_text = "The weather in Hyderabad today is sunny with a high of thirty one degrees."
    v.transcribe = lambda a, **k: ("sunny with a high stop what's the time", -0.3)   # our tail, then the user
    v.last_conf = -0.3
    env = np.array([0.1] * 60)
    p = _Proc()
    mic = [_blk(0.05)] * 12 + [_blk(0.4)] * 8           # our echo, then someone much louder than it
    assert v._wait(p, _Stream(p, mic), _speakers_st(), env) is True
    assert p.dead and signals[0] == signal.SIGSTOP          # paused at once, then stopped for good
    assert v.barge_text == "stop what's the time"           # our own words aren't part of the request


def test_on_speakers_its_own_voice_only_pauses_for_a_moment(signals):
    import signal
    v = Voice()
    v.speaking_text = "The weather in Hyderabad today is sunny with a high of thirty one degrees."
    v.transcribe = lambda a, **k: ("sunny with a high of thirty", -0.3)       # only ever heard itself
    v.last_conf = -0.3
    env = np.array([0.1] * 60)
    p = _Proc()
    st = _speakers_st()
    mic = [_blk(0.05)] * 12 + [_blk(0.4)] * 8
    assert v._wait(p, _Stream(p, mic), st, env) is False
    assert not p.dead and signals[-1] == signal.SIGCONT and v.barge_text is None   # carried on talking
    assert st["boost"] > 1.5                                  # and is less jumpy for the rest of the reply


def test_echo_stripping():
    said = "Opening Safari now, sir."
    assert Voice._strip_echo("Safari now sir", said) == ""
    assert Voice._strip_echo("now sir stop", said) == "stop"
    assert Voice._strip_echo("what time is it", said) == "what time is it"
    assert Voice._strip_echo("", said) == ""


def test_recording_waits_while_another_thread_is_talking(monkeypatch):
    """With phone access on, a background thread records all the time: it must let go of the mic while
    Jarvis talks, or it records Jarvis and talking over it can't work."""
    v = Voice()
    opened = []
    v.speaking = True
    import threading
    import time as _t
    threading.Timer(0.2, lambda: setattr(v, "speaking", False)).start()

    class S:
        def __enter__(s): opened.append(_t.time()); return s
        def __exit__(s, *a): return False
        def read(s, n): return np.zeros((n, 1), "float32"), False
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **k: S()))
    monkeypatch.setattr(v, "input_device", lambda: None)
    start = _t.time()
    v.record(first_word_timeout=0.3)
    assert opened and opened[0] - start >= 0.15


# ------------------------------------------------------------ replies that say only what happened

def test_runaway_text_after_the_answer_is_cut():
    assert brain.clean_reply("I can send it. User didn't respond. Whenever you're ready, just say.") == "I can send it."
    assert brain.clean_reply("Done.<|end|>") == "Done."
    assert brain.clean_reply("Sure.\nUser: hi\nAssistant: hello") == "Sure."
    assert brain.clean_reply("Opening it. to=functions.open_app {\"name\":\"Safari\"}") == "Opening it."


def test_ill_remember_that_without_saving_is_corrected(monkeypatch):
    a = Agent(None)
    a._chat_openai = lambda n, p: msg("Got it, I'll remember that.")
    out = a.run("It's Turam here")
    assert "didn't actually save" in out and tools.list_memories().lower().count("turam") == 0
    assert a.history[-1]["content"] == out                   # the next turn sees what was really said


def test_ill_remember_that_after_saving_is_fine(monkeypatch):
    a = Agent(None)
    replies = iter([msg(calls=[call("remember", {"fact": "The user's name is Surendra"})]), msg("Got it, I'll remember that.")])
    a._chat_openai = lambda n, p: next(replies)
    assert "remember" in a.run("my name is Surendra, remember that and thank you").lower()
    assert "Surendra" in tools.list_memories()


def test_a_sent_whatsapp_is_not_called_a_false_claim():
    a = Agent(None)
    a.turn_tools = a.turn_done = {"whatsapp_send"}
    assert not a._false_claim("Sent your message to Ramya.")
    a.turn_tools = a.turn_done = set()
    assert a._false_claim("I've sent the WhatsApp to Ramya.")


def test_noise_without_words_is_reported_once_a_minute(capsys):
    v = Voice()
    v.last_drop, v.last_level = "Whisper found no words in it", 0.02
    for _ in range(5):
        v._no_words(np.zeros(32000, "float32"))
    out = capsys.readouterr().out
    assert out.count("couldn't make out words") == 1 and "MIC_THRESHOLD=0.026" in out
