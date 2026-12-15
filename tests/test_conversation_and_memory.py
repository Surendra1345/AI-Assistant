"""Conversation mode (no wake word mid-conversation), the mic hand-over for spoken approvals,
yes/no parsing, phone approvals in main.py, and conversation memory across restarts."""
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from assistant import chatlog, config, main, store  # noqa: E402
from assistant.brain import Agent  # noqa: E402
from assistant.safety import Approvals  # noqa: E402
from assistant.voice import Voice  # noqa: E402


@pytest.fixture(autouse=True)
def clean_db():
    for t in ("chat_history", "chat_summaries", "memories"):
        store.execute(f"DELETE FROM {t}")
    yield


# ------------------------------------------------------------ yes/no parsing

@pytest.mark.parametrize("heard", ["yes, why not", "why not", "sure, no problem", "no problem", "of course",
                                   "yes no worries", "absolutely", "definitely, go ahead"])
def test_yes_idioms_count_as_yes(heard):
    assert Voice.parse_confirm(heard) is True


@pytest.mark.parametrize("heard", ["no", "no, don't do it", "not sure", "of course not", "absolutely not",
                                   "no, no problem", "wait", "definitely not", "why not wait"])
def test_refusals_still_win(heard):
    assert Voice.parse_confirm(heard) is False


@pytest.mark.parametrize("heard", ["", "maybe", "what?", "hmm let me think"])
def test_unclear_is_neither(heard):
    assert Voice.parse_confirm(heard) is None


# ------------------------------------------------------------ mic hand-over for spoken approvals

class _SilentStream:
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def read(self, n): return np.zeros((n, 1), "int16" if n == 1280 else "float32"), False


def _voice_with_fake_mic(monkeypatch):
    v = Voice()
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **kw: _SilentStream()))
    monkeypatch.setattr(v, "input_device", lambda: None)
    monkeypatch.setattr(v, "_load_wake", lambda: NS(predict=lambda x: {"hey_jarvis": 0.0}))
    return v


def test_wake_word_loop_gives_up_the_mic_when_an_approval_needs_it(monkeypatch):
    """Phone mode: a background thread sits in wait_for_wake() holding the mic. confirm() on the main
    thread used to wait for that lock forever. Now the wake loop lets go as soon as confirm() asks."""
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    v = _voice_with_fake_mic(monkeypatch)
    result = {}
    t = threading.Thread(target=lambda: result.setdefault("woke", v.wait_for_wake()), daemon=True)
    t.start()
    time.sleep(0.1)
    assert v._mic_lock.locked()                    # the wake loop owns the mic
    v._listen_paused.set()
    t.join(timeout=2)
    assert not t.is_alive() and result["woke"] is False and not v._mic_lock.locked()


def test_confirm_hears_its_answer_while_the_wake_loop_is_running(monkeypatch):
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    v = _voice_with_fake_mic(monkeypatch)
    v.speak = lambda *a, **k: None
    heard_with_mic = []

    def listen_now():
        with v._mic_lock:                          # the real listen_now() records, which takes the mic
            heard_with_mic.append(True)
        return "yes"
    v.listen_now = listen_now
    feeder = threading.Thread(target=v.wait_for_wake, daemon=True)
    feeder.start()
    time.sleep(0.1)
    done = {}
    t = threading.Thread(target=lambda: done.setdefault("ok", v.confirm("send an email")), daemon=True)
    t.start()
    t.join(timeout=3)
    assert done.get("ok") is True and heard_with_mic == [True]
    assert not v._listen_paused.is_set()           # listening resumes afterwards


def test_waiting_recording_gives_up_but_the_approval_recording_does_not(monkeypatch):
    v = _voice_with_fake_mic(monkeypatch)
    v._listen_paused.set()
    t0 = time.time()
    assert len(v.record(first_word_timeout=5)) == 0 and time.time() - t0 < 1
    t0 = time.time()
    v.record(first_word_timeout=0.3, interruptible=False)   # waits its full timeout: it IS the approval
    assert time.time() - t0 >= 0.3


# ------------------------------------------------------------ conversation mode

def test_after_a_reply_it_keeps_listening_without_the_wake_word(monkeypatch):
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    monkeypatch.setattr(config, "FOLLOWUP_SECONDS", -1)
    v = Voice()
    v.last_active = time.time() - 30               # Jarvis answered 30 s ago (and didn't ask a question)
    monkeypatch.setattr(v, "record", lambda **k: np.zeros(16000, "float32"))
    monkeypatch.setattr(v, "transcribe", lambda a, prompt=None: ("and what about tomorrow", -0.2))
    monkeypatch.setattr(v, "wait_for_wake", lambda: pytest.fail("should not need the wake word"))
    assert v.listen() == "and what about tomorrow"


def test_noise_does_not_end_the_conversation(monkeypatch):
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    v = Voice()
    v.last_active = time.time()
    said = iter([("", -9.0), ("um", -0.3), ("set a timer for ten minutes", -0.2)])
    monkeypatch.setattr(v, "record", lambda **k: np.zeros(16000, "float32"))
    monkeypatch.setattr(v, "transcribe", lambda a, prompt=None: next(said))
    monkeypatch.setattr(v, "wait_for_wake", lambda: pytest.fail("should not need the wake word"))
    assert v.listen() == "set a timer for ten minutes"


def test_after_two_quiet_minutes_it_waits_for_the_wake_word_again(monkeypatch):
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    monkeypatch.setattr(config, "FOLLOWUP_SECONDS", -1)
    v = Voice()
    v.last_active = time.time() - 121
    monkeypatch.setattr(v, "record", lambda **k: pytest.fail("no recording outside a conversation") if not k.get("max_seconds") else np.zeros(0, "float32"))
    woke = []
    monkeypatch.setattr(v, "wait_for_wake", lambda: woke.append(1) or True)
    monkeypatch.setattr(v, "record", lambda **k: np.zeros(0, "float32"))
    monkeypatch.setattr(v, "transcribe", lambda a, prompt=None: ("", -9.0))
    v.listen()
    assert woke == [1]


def test_followup_seconds_zero_switches_conversation_mode_off(monkeypatch):
    monkeypatch.setattr(config, "FOLLOWUP_SECONDS", 0)
    v = Voice()
    v.last_active = time.time()
    assert not v.in_conversation()


def test_goodbye_ends_the_conversation_but_doesnt_quit():
    assert main.DISMISS.match("goodbye") and main.DISMISS.match("okay bye") and main.DISMISS.match("thanks")
    assert not main.QUIT.fullmatch("goodbye")
    assert main.QUIT.fullmatch("quit") and main.QUIT.fullmatch("exit") and main.QUIT.fullmatch("stop listening")


# ------------------------------------------------------------ phone requests ask on the phone

def test_phone_request_asks_the_phone_and_restores_the_voice_prompt(monkeypatch):
    ap = Approvals(lambda *a: None)
    voice_confirm = lambda d: pytest.fail("the Mac's voice prompt must not be used for a phone request")
    ap.interactive_confirm = voice_confirm
    asked = []

    class Phone:
        def __call__(self, reply): pass
        def ask(self, description):
            asked.append(description)
            return False

    class FakeAgent:
        def run(self, text, conf):
            return "approved" if ap.request("send_email", "send an email to Priya") else "not approved"

    monkeypatch.setattr(main.router, "route", lambda text: None)
    assert main.handle_phone(FakeAgent(), ap, "email Priya", 1.0, Phone()) == "not approved"
    assert asked == ["send an email to Priya"] and ap.interactive_confirm is voice_confirm


def test_phone_still_cannot_approve_background_tasks():
    ap = Approvals(lambda *a: None)
    reply = main.handle_phone(NS(run=lambda *a: "x"), ap, "approve 3", 1.0, NS(ask=lambda d: True))
    assert "only be given by voice" in reply


# ------------------------------------------------------------ conversation memory

class _Claude:
    def __init__(self, reply="Noted."):
        self.messages = self
        self.reply = reply
        self.seen = []

    def create(self, **kw):
        self.seen.append(kw["messages"])
        return NS(stop_reason="end_turn", content=[NS(type="text", text=self.reply)])


def test_conversation_survives_a_restart():
    a = Agent(_Claude("Your flight is at 9."), persist=True)
    a.run("when is my flight")
    fresh = _Claude("At 9, as I said.")
    b = Agent(fresh, persist=True)                 # "restart": a brand-new agent
    b.run("remind me when it was")
    sent = fresh.seen[0]
    assert sent[0] == {"role": "user", "content": "when is my flight"}
    assert sent[1] == {"role": "assistant", "content": "Your flight is at 9."}


def test_background_and_test_agents_do_not_save():
    Agent(_Claude(), persist=False).run("hello")
    Agent(_Claude(), task_id=7, persist=True).run("research this")
    assert store.query("SELECT * FROM chat_history") == []


def test_secrets_and_model_hints_are_not_saved():
    chatlog.save_turn("my password is hunter2\n\n[The user sounds frustrated - drop the wit]", "Okay.")
    saved = store.query("SELECT content FROM chat_history WHERE role='user'")[0]["content"]
    assert "hunter2" not in saved and "frustrated" not in saved


def test_old_days_become_one_line_summaries(monkeypatch):
    yesterday = (datetime.now() - timedelta(days=1)).strftime("%Y-%m-%d")
    for text in ("what's the weather", "email Priya about Friday", "what's the weather"):
        store.execute("INSERT INTO chat_history (role, content, created) VALUES ('user', ?, ?)",
                      (text, f"{yesterday}T10:00:00"))
    chatlog.update_summaries()
    block = chatlog.summary_block()
    assert block == f"- {yesterday}: You asked about: what's the weather; email Priya about Friday"
    assert chatlog.load_recent(hours=12) == []     # yesterday's raw messages aren't loaded back...
    from assistant import brain
    assert "email Priya about Friday" in brain._system_prompt()   # ...but the summary reaches the model


def test_very_old_messages_are_pruned_once_summarised():
    old = (datetime.now() - timedelta(days=40)).strftime("%Y-%m-%d")
    store.execute("INSERT INTO chat_history (role, content, created) VALUES ('user', 'old chat', ?)", (f"{old}T09:00:00",))
    chatlog.update_summaries()
    assert store.query("SELECT * FROM chat_history") == []
    assert store.query("SELECT summary FROM chat_summaries WHERE day=?", (old,))[0]["summary"] == "You asked about: old chat"
