import threading
import time

import numpy as np
import pytest

from assistant import hearing, main
from assistant.speech import Speaker


class _Proc:
    def __init__(self, said, text, seconds=0.05):
        self.done = threading.Event()
        said.append(text)
        threading.Timer(seconds, self.done.set).start()

    def wait(self):
        self.done.wait(2)

    def poll(self):
        return 0 if self.done.is_set() else None

    def terminate(self):
        self.done.set()


def test_lines_are_spoken_in_order_and_stop_cuts_them_off(capsys):
    said = []
    s = Speaker(enabled=True, run=lambda text: _Proc(said, text))
    s.say("One.")
    s.say("Two.")
    s.wait(2)
    assert said == ["One.", "Two."] and not s.speaking()
    assert "Jarvis: One." in capsys.readouterr().out
    said.clear()
    s2 = Speaker(enabled=True, run=lambda text: _Proc(said, text, seconds=1))
    for t in ("A.", "B.", "C."):
        s2.say(t)
    time.sleep(0.1)
    s2.stop()
    s2.wait(2)
    assert said == ["A."]


class _Rec:
    def __init__(self, audio=None):
        self.audio = np.zeros(32000, dtype="float32") if audio is None else audio
        self.error = ""
        self._rec = False

    def start(self):
        self._rec = True
        return True

    def recording(self):
        return self._rec

    def now(self):
        return 0.0

    def stop(self, tail=0.25, up_at=None):
        self._rec = False
        return self.audio

    def why_empty(self, audio):
        return "", False


def _inputs():
    sp = Speaker(enabled=False)
    return main.Inputs(sp, _Rec()), sp


def test_holding_the_key_records_then_hears(monkeypatch):
    inp, _ = _inputs()
    monkeypatch.setattr(hearing, "hear", lambda audio: ("open notes", -0.2))
    inp.down()
    inp.events.put(("typed", "typed while holding"))
    inp.up()
    assert inp.next(timeout=1) == ("said", "open notes", -0.2)
    assert inp.next(timeout=1) == ("typed", "typed while holding", 0.0)
    assert inp.next(timeout=0.05) is None


def test_no_words_is_not_a_request(monkeypatch, capsys):
    inp, _ = _inputs()
    monkeypatch.setattr(hearing, "hear", lambda audio: ("", 0.0))
    inp.down()
    inp.up()
    inp.events.put(("typed", "hello"))
    assert inp.next(timeout=1) == ("typed", "hello", 0.0)
    assert "didn't catch any words" in capsys.readouterr().out


@pytest.mark.parametrize("answers, result", [(["y"], True), (["no"], False), (["maybe", "yes"], True),
                                             (["maybe", "maybe"], False), ([], False)])
def test_asking(monkeypatch, answers, result):
    monkeypatch.setattr(main.config, "CONFIRM_TIMEOUT", 0.05)
    inp, sp = _inputs()
    for a in answers:
        inp.events.put(("typed", a))
    assert main.make_ask(inp, sp)("Send it?") is result


def _run_main(monkeypatch, said, unsure_answer=None):
    """main() with these things said, in order; returns the requests the brain got."""
    got = list(said)
    ran = []
    monkeypatch.setattr(main.Inputs, "next", lambda self, timeout=None: got.pop(0) if got else ("typed", "quit", 0.0))
    monkeypatch.setattr(main.Inputs, "start_typing", lambda self: None)
    monkeypatch.setattr(main.Brain, "run", lambda self, text, script=None: ran.append((text, script)) or "ok")
    monkeypatch.setattr(main, "make_ask", lambda inputs, speaker: (lambda q: ran.append(("asked", q)) or unsure_answer))
    monkeypatch.setattr(main.pointer, "warm", lambda: None)
    monkeypatch.setattr(main, "offer_mic_level", lambda ask, speaker: None)
    assert main.main(["--type"]) == 0
    return ran


def test_main_sends_requests_to_the_brain_and_instant_ones_as_scripts(monkeypatch):
    ran = _run_main(monkeypatch, [("said", "when do TTD tickets open", -0.2), ("typed", "open notes", 0.0)])
    assert ran == [("when do TTD tickets open", None), ("open notes", 'open "notes"\ndone')]


def test_an_unsure_hearing_is_checked_before_acting(monkeypatch):
    ran = _run_main(monkeypatch, [("said", "send high messages to Ramya", -1.2)], unsure_answer=False)
    assert ran == [("asked", 'Did you say: "send high messages to Ramya"?')]
    ran = _run_main(monkeypatch, [("said", "send hi to Ramya", -1.2)], unsure_answer=True)
    assert ran[-1] == ("send hi to Ramya", None)


@pytest.mark.parametrize("said", ["Good morning.", "What's the date today?", "how are you", "tell me a joke"])
def test_small_talk_and_questions_are_never_read_back(monkeypatch, said):
    # Dec 24: "Good morning" got "Did you say: Good morning?" before an answer.
    ran = _run_main(monkeypatch, [("said", said, -1.5)], unsure_answer=False)
    assert len(ran) == 1 and ran[0][0] == said                 # answered at once, nothing asked


def test_turn_up_my_mic(monkeypatch):
    set_to = []
    monkeypatch.setattr(main.macos, "osascript", lambda s, *a, **k: set_to.append(s) or "")
    assert _run_main(monkeypatch, [("said", "turn up my mic", -0.1)]) == []
    assert set_to == ["set volume input volume 85"]


@pytest.mark.parametrize("vol, answer, changed", [(27, True, True), (27, False, False), (80, True, False), (None, True, False)])
def test_a_low_mic_level_is_offered_once_at_start(monkeypatch, vol, answer, changed):
    monkeypatch.setattr(main.macos, "input_volume", lambda: vol)
    set_to, asked = [], []
    monkeypatch.setattr(main.macos, "osascript", lambda s, *a, **k: set_to.append(s) or "")
    main.offer_mic_level(lambda q: asked.append(q) or answer, Speaker(enabled=False))
    assert bool(set_to) is changed and bool(asked) is (vol == 27)
    if asked:
        assert "27 out of 100" in asked[0]


def test_stop_is_not_a_request(monkeypatch):
    assert _run_main(monkeypatch, [("said", "stop", -0.1)]) == []


def test_pick_voice_uses_first_installed_and_falls_back_to_default():
    from assistant.speech import pick_voice
    have = {"Samantha", "Ava (Enhanced)", "Evan (Enhanced)"}
    assert pick_voice("Ava (Premium), Ava (Enhanced), Samantha", have) == "Ava (Enhanced)"
    assert pick_voice("Evan (Enhanced)", have) == "Evan (Enhanced)"
    assert pick_voice("Ava (Premium)", have) == ""       # not downloaded: the Mac's default, never silence
    assert pick_voice("", have) == ""


def test_installed_voices_reads_say_list(monkeypatch):
    from assistant import speech

    class R:
        stdout = ("Ava (Premium)       en_US    # Hello! My name is Ava.\n"
                  "Samantha            en_US    # Hello! My name is Samantha.\n"
                  "Eddy (English (UK)) en_GB    # Hello! My name is Eddy.\n")
    monkeypatch.setattr(speech, "_installed", None)
    monkeypatch.setattr(speech.subprocess, "run", lambda *a, **k: R())
    assert speech.installed_voices() == {"Ava (Premium)", "Samantha", "Eddy (English (UK))"}
    monkeypatch.setattr(speech, "_installed", None)


def test_clear_action_requests_are_not_read_back(monkeypatch):
    # Dec 24: only when it really wasn't heard well. -0.9 is ordinary for a short, clear request.
    ran = _run_main(monkeypatch, [("said", "send hi to Ramya", -0.9)], unsure_answer=False)
    assert ran == [("send hi to Ramya", None)]
    ran = _run_main(monkeypatch, [("said", "send hi to Ramya", -1.3)], unsure_answer=False)
    assert ran == [("asked", 'Did you say: "send hi to Ramya"?')]
