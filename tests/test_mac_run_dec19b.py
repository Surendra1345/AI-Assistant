"""Surendra's second run on Dec 19, after pulling, each as a test:

- At the WhatsApp approval his "Yes." was dropped twice as "a Whisper glitch": the approval's own hint
  ("Yes, go ahead. No, don't. ...") contains "yes", so a plain yes was taken for the hint echoed back.
- "hey Jarvis" came out as "As always.", and the AI offered to send Ramya a WhatsApp from a conversation saved in an
  earlier run; then "You have to send it, right?" (which he didn't say) became the approval question.
- "Thanks for watching!" was taken as a request; "high messages" was sent as the message.
- Typing "yes" right after the approval gave up did nothing.
- The pointer error came from a copy that hadn't been pulled: startup now says which code is running.
"""
import json
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

from assistant import apps, brain, config, core, main, router, store, tools
from assistant.brain import Agent
from assistant.core import Jarvis, Request
from assistant.safety import Approvals
from assistant.voice import Voice


class _Says:
    def __init__(self, text, no_speech=0.1):
        self.text, self.no_speech = text, no_speech

    def transcribe(self, audio, **kw):
        return [NS(text=self.text, avg_logprob=-0.3, no_speech_prob=self.no_speech, compression_ratio=1.0)], None


def _voice(model):
    v = Voice()
    v.stt_engine = "whisper"
    v._stt, v._stt_dev = model, "cpu"
    v.last_rms, v.last_noise = 0.02, 0.001
    return v


def _clip():
    t = np.arange(16000 * 2) / 16000
    return (np.sin(2 * np.pi * 220 * t) * 0.05).astype("float32")


# ------------------------------------------------------------ his yes at the approval

def test_a_plain_yes_at_the_approval_is_heard_with_push_to_talk():
    v = _voice(_Says("Yes."))
    assert v.transcribe(_clip(), prompt=Voice.YES_NO_PROMPT, held=True)[0] == "Yes."


def test_a_plain_yes_at_the_approval_is_heard_on_the_open_mic_when_whisper_is_sure():
    assert _voice(_Says("Yes.", 0.1)).transcribe(_clip(), prompt=Voice.YES_NO_PROMPT)[0] == "Yes."
    assert _voice(_Says("Yes.", 0.6)).transcribe(_clip(), prompt=Voice.YES_NO_PROMPT)[0] == ""   # maybe a breath


def test_the_wake_word_hint_echoed_back_is_still_nothing():
    v = _voice(_Says("Jarvis."))
    assert v.transcribe(_clip(), prompt="Hey Jarvis. Jarvis, what time is it?")[0] == ""


# ------------------------------------------------------------ what push to talk passes on

def _ptt(monkeypatch, heard):
    v = Voice()
    monkeypatch.setattr(v, "record_held", lambda: np.zeros(32000, dtype="float32"))
    monkeypatch.setattr(v, "transcribe", lambda audio, prompt=None, fast=False, held=False: (heard, -0.3))
    return v


@pytest.mark.parametrize("heard", ["As always.", "Hey Jarvis.", "hey service", "Jarvis"])
def test_just_hey_jarvis_is_not_a_request(monkeypatch, capsys, heard):
    v = _ptt(monkeypatch, heard)
    assert v._listen_ptt() == ""
    assert "just 'hey jarvis'" in capsys.readouterr().out and time.time() - v.last_active < 2


def test_hey_jarvis_with_a_request_keeps_the_request(monkeypatch):
    assert _ptt(monkeypatch, "Hey Jarvis, open Chrome.")._listen_ptt().lower() == "open chrome"


@pytest.mark.parametrize("heard", ["Thanks for watching!", "Thank you for watching.", "Please subscribe."])
def test_whispers_stock_lines_are_not_requests(monkeypatch, heard):
    assert _ptt(monkeypatch, heard)._listen_ptt() == ""


def test_a_typed_line_is_the_next_request(monkeypatch):
    v = _ptt(monkeypatch, "should not be recorded")
    monkeypatch.setattr(v, "record_held", lambda: pytest.fail("typed: nothing to record"))
    v._typed_request = "yes"
    assert v.ptt_waiting()                               # every listening loop stops for it
    assert v._listen_ptt() == "yes" and v._typed_request is None and not v.ptt_waiting()


def test_high_messages_is_the_greeting_hi():
    assert apps._fix_greeting("high messages") == "Hi"
    assert apps._fix_greeting("hi message") == "hi"
    assert apps._fix_greeting("high five") == "high five"


# ------------------------------------------------------------ a yes just after the question went unanswered

class _Asker:
    """voice.confirm stand-in: hears nothing clear (like Dec 19), unless told the answer."""

    def __init__(self, answers):
        self.answers, self.asked, self.last_unclear = list(answers), [], False

    def confirm(self, description):
        self.asked.append(description)
        answer = self.answers.pop(0)
        self.last_unclear = answer is None
        return bool(answer)


@pytest.fixture
def whatsapp(monkeypatch):
    for t in ("todos", "memories", "meta"):
        store.execute(f"DELETE FROM {t}")
    sent = []
    monkeypatch.setattr(apps, "resolve_recipient", lambda who: ("Ramya", "919876543210"))
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(apps, "_frontmost_app", lambda: "WhatsApp")
    monkeypatch.setattr(apps.macos, "osascript", lambda *a, **k: sent.append("Return") or "")
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", True)
    return sent


def _jarvis(asker):
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = asker.confirm
    tools.SERVICES.approvals = ap
    agent = NS(run=lambda *a, **k: "Yes to what?", _record_turn=lambda *a: None,
               note_said=lambda t: None)
    return Jarvis(agent, ap), ap


@pytest.mark.parametrize("late", ["yes", "Yes, send it.", "y"])
def test_a_yes_right_after_an_unanswered_question_does_it_without_asking_again(whatsapp, late):
    asker = _Asker([None])
    j, ap = _jarvis(asker)
    first = j.handle(Request("send a whatsapp to Ramya saying hi", "voice"))
    assert first.text == "" and whatsapp == []               # "say or type yes now" was already said
    second = j.handle(Request(late, "text"))
    assert len(asker.asked) == 1 and whatsapp == ["Return"]
    assert "Ramya" in second.text


def test_a_late_yes_after_a_clear_no_does_nothing(whatsapp):
    asker = _Asker([False])
    j, _ = _jarvis(asker)
    j.handle(Request("send a whatsapp to Ramya saying hi", "voice"))
    j.handle(Request("yes", "text"))
    assert whatsapp == [] and len(asker.asked) == 1


def test_a_late_yes_after_a_minute_does_nothing(whatsapp, monkeypatch):
    asker = _Asker([None])
    j, ap = _jarvis(asker)
    j.handle(Request("send a whatsapp to Ramya saying hi", "voice"))
    ap.unanswered = (ap.unanswered[0], time.time() - 120)
    j.handle(Request("yes", "text"))
    assert whatsapp == [] and len(asker.asked) == 1


def test_a_yes_after_another_request_is_not_for_the_old_question(whatsapp):
    asker = _Asker([None])
    j, _ = _jarvis(asker)
    j.handle(Request("send a whatsapp to Ramya saying hi", "voice"))
    j.handle(Request("what's the weather", "voice"))
    assert j.handle(Request("yes", "text")).text == "Yes to what?" and whatsapp == []


def test_the_saved_yes_is_only_for_the_same_question():
    ap = Approvals(lambda *a: None)
    asked = []
    ap.interactive_confirm = lambda d: asked.append(d) or False
    ap.late_yes = ("send hi to Ramya", time.time())
    assert ap.request("whatsapp_send", "send hi to Priya") is False and asked == ["send hi to Priya"]
    assert ap.late_yes is None                               # used up either way


# ------------------------------------------------------------ no sends from an earlier run

def _msg(content=None, calls=None):
    m = {"content": content}
    if calls:
        m["tool_calls"] = calls
    return {"choices": [{"message": m}]}


class _R:
    def __init__(s, body):
        s.status_code, s._b, s.headers, s.text = 200, body, {}, json.dumps(body)

    def json(s):
        return s._b


@pytest.fixture
def groq_wants_to_message_ramya(monkeypatch, whatsapp):
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq"])
    brain._COOLDOWN.clear()
    asked = []
    ap = Approvals(lambda *a: None)
    ap.interactive_confirm = lambda d: asked.append(d) or True
    tools.SERVICES.approvals = ap
    replies = []

    def post(url, json, **kw):
        if json["messages"][-1]["role"] == "tool":
            replies.append(json["messages"][-1]["content"])
            return _R(_msg("Who should I message, and what should it say?"))
        return _R(_msg(calls=[{"id": "c1", "type": "function", "function": {
            "name": "whatsapp_send", "arguments": '{"contact": "Ramya", "message": "hi"}'}}]))
    monkeypatch.setattr(httpx, "post", post)
    return asked, replies


@pytest.mark.parametrize("heard", ["As always.", "You have to send it, right?"])
def test_a_send_only_an_earlier_run_asked_for_is_not_even_asked(groq_wants_to_message_ramya, whatsapp, heard):
    asked, replies = groq_wants_to_message_ramya
    agent = Agent(None)
    agent.history = [{"role": "user", "content": "send hi to Ramya"},          # loaded from yesterday's run
                     {"role": "assistant", "content": "I pressed send in WhatsApp for your message to Ramya."}]
    out = agent.run(heard)
    assert asked == [] and whatsapp == []
    assert "hasn't asked to message this person" in replies[0] and "Who should I message" in out


def test_a_send_asked_for_in_this_run_still_goes_to_the_approval(groq_wants_to_message_ramya, whatsapp):
    asked, _ = groq_wants_to_message_ramya
    Agent(None).run("message Ramya hi")
    assert len(asked) == 1 and "Ramya" in asked[0]


def test_a_quick_command_earlier_in_this_run_counts(groq_wants_to_message_ramya, whatsapp):
    asked, _ = groq_wants_to_message_ramya
    agent = Agent(None)
    agent.note_said("open WhatsApp and message Ramya")       # what core notes for every request in this run
    agent.run("yes send it")
    assert len(asked) == 1


def test_the_prompt_says_earlier_conversations_are_background_only():
    assert "Earlier conversations (from before this run) are background only" in brain._system_prompt()


# ------------------------------------------------------------ which code is running

def test_startup_says_which_code_is_running():
    line = main.code_version()
    assert line.startswith("Code: ") and " from " in line


def test_a_misheard_name_memory_is_removed(monkeypatch):
    monkeypatch.setattr(config, "USER_NAME", "Surendra")
    store.execute("DELETE FROM memories")
    store.execute("INSERT INTO memories (fact, created) VALUES (?, ?)", ("The user's name is Turam.", "2026-12-18"))
    store.execute("INSERT INTO memories (fact, created) VALUES (?, ?)", ("Ramya is a friend.", "2026-12-18"))
    note = main.misheard_name()
    assert "Removed memory" in note and "Turam" in note
    assert [r["fact"] for r in store.query("SELECT fact FROM memories")] == ["Ramya is a friend."]
    assert main.misheard_name() == ""
