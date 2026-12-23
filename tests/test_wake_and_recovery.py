"""Hands-free "hey Jarvis", talking over Jarvis, and crash recovery (Dec 23)."""
import importlib.util
import threading

import numpy as np
import pytest

from assistant import config, hearing, main, supervisor, wake


def _tone(seconds, level):
    t = np.arange(int(16000 * seconds)) / 16000
    return (np.sin(2 * np.pi * 220 * t) * level).astype("float32")


# ---------------------------------------------------------------- the end of a hands-free request

def _blocks(audio, size=800):
    return [audio[i:i + size] for i in range(0, len(audio), size)]


def test_a_request_ends_after_a_pause():
    ep = wake.Endpointer()
    audio = np.concatenate([_tone(0.3, 0.001), _tone(1.5, 0.1), _tone(2.0, 0.001)])
    results = [ep.feed(b) for b in _blocks(audio)]
    assert "done" in results
    at = results.index("done") * 0.05
    assert 1.8 + config.WAKE_SILENCE - 0.15 <= at <= 1.8 + config.WAKE_SILENCE + 0.15


def test_nothing_said_after_the_wake_word():
    ep = wake.Endpointer()
    results = [ep.feed(b) for b in _blocks(_tone(config.WAKE_START_SECONDS + 1, 0.001))]
    assert "nothing" in results and "done" not in results


def test_a_long_request_is_cut_at_the_most_seconds(monkeypatch):
    monkeypatch.setattr(config, "WAKE_MAX_SECONDS", 3)
    ep = wake.Endpointer()
    results = [ep.feed(b) for b in _blocks(_tone(5, 0.1))]
    assert results.index("done") * 0.05 == pytest.approx(2.95, abs=0.06)


# ---------------------------------------------------------------- the wake word

class _Score:
    def __init__(self, scores):
        self.scores = list(scores)
        self.frames = 0

    def __call__(self, frame):
        assert frame.dtype == np.int16 and len(frame) == wake.FRAME
        self.frames += 1
        return self.scores.pop(0) if self.scores else 0.0


class _Clock:
    t = 0.0

    def __call__(self):
        return self.t


def test_wakes_on_a_high_score_once_then_waits():
    woke, clock = [], _Clock()
    w = wake.WakeWord(lambda: woke.append(1), score=_Score([0.1, 0.9, 0.95, 0.9]), clock=clock)
    assert w.start()
    for _ in range(8):
        w.feed(np.zeros(800, dtype="float32"))            # 6400 samples = 5 frames
    assert len(woke) == 1                                  # the cooldown holds back the next frames


def test_while_jarvis_talks_the_bar_is_higher():
    woke = []
    w = wake.WakeWord(lambda: woke.append(1), score=_Score([0.6, 0.6, 0.8]), talking=lambda: True)
    w.start()
    for _ in range(5):
        w.feed(np.zeros(800, dtype="float32"))
    assert woke == [1] and w._last > -1e9


def test_paused_while_a_request_is_recorded():
    woke = []
    w = wake.WakeWord(lambda: woke.append(1), score=_Score([0.9] * 10))
    w.start()
    w.paused = True
    for _ in range(5):
        w.feed(np.zeros(800, dtype="float32"))
    assert woke == []


def test_without_openwakeword_it_says_how_to_get_it(monkeypatch):
    def missing():
        raise ImportError("no openwakeword")
    monkeypatch.setattr(wake, "load_model", missing)
    w = wake.WakeWord(lambda: None)
    assert not w.start() and "pip install openwakeword" in w.error


@pytest.mark.skipif(importlib.util.find_spec("openwakeword") is None, reason="openwakeword not installed")
def test_the_real_model_loads_and_silence_is_not_the_wake_word():
    try:
        score = wake.load_model()
    except Exception as e:                                 # a model download blocked here is not a failure
        pytest.skip(f"model unavailable: {e}")
    assert max(score(np.zeros(wake.FRAME, dtype=np.int16)) for _ in range(10)) < 0.2


# ---------------------------------------------------------------- Inputs: hey Jarvis, barge-in, hands-free answers

class _Speaker:
    def __init__(self):
        self.stopped, self.said = 0, []

    def stop(self):
        self.stopped += 1

    def say(self, text, show=True):
        self.said.append(text)

    def wait(self, timeout=0):
        pass

    def speaking(self):
        return False


class _Rec:
    """Plays `audio` to the listeners as soon as recording starts."""

    def __init__(self, audio):
        self.audio, self.listeners, self._rec, self.prerolls = audio, [], False, []
        self.warm, self.error = True, ""

    def start(self, preroll=None):
        self.prerolls.append(preroll)
        self._rec = True

        def play():
            import time
            time.sleep(0.05)
            for b in _blocks(self.audio):
                for fn in list(self.listeners):
                    fn(b)
        threading.Thread(target=play, daemon=True).start()
        return True

    def recording(self):
        return self._rec

    def stop(self, tail=0.25):
        self._rec = False
        return self.audio

    def why_empty(self, audio):
        return "", False


def _inputs(audio, monkeypatch, words="open notes"):
    monkeypatch.setattr(main.actions, "front_app", lambda: "")
    monkeypatch.setattr(hearing, "hear", lambda a: (words, -0.1))
    sp = _Speaker()
    inp = main.Inputs(sp, _Rec(audio))
    inp.wake = wake.WakeWord(inp.woke, score=_Score([]))
    return inp, sp


SPEECH = np.concatenate([_tone(1.0, 0.1), _tone(1.5, 0.001)])


def test_hey_jarvis_records_until_a_pause_and_hears_it(monkeypatch):
    inp, sp = _inputs(SPEECH, monkeypatch)
    inp.woke()
    assert inp.next(timeout=5) == ("said", "open notes", -0.1)
    assert inp.recorder.prerolls == [config.WAKE_PREROLL] and not inp.wake.paused


def test_hey_jarvis_while_it_talks_stops_it_and_a_job_between_steps(monkeypatch):
    inp, sp = _inputs(SPEECH, monkeypatch)
    inp.busy.set()
    inp.woke()
    assert sp.stopped == 1 and inp.cancel.is_set()


def test_hey_jarvis_during_a_question_doesnt_cancel(monkeypatch):
    inp, sp = _inputs(SPEECH, monkeypatch)
    inp.busy.set()
    inp.asking = True
    inp.woke()
    assert not inp.cancel.is_set()


def test_nothing_said_after_hey_jarvis_is_not_a_request(monkeypatch):
    monkeypatch.setattr(config, "WAKE_START_SECONDS", 0.5)
    inp, sp = _inputs(_tone(1.0, 0.001), monkeypatch)
    inp.woke()
    inp.events.put(("typed", "hello"))
    assert inp.next(timeout=5) == ("typed", "hello", 0.0)


def test_a_yes_no_question_listens_for_the_answer_without_the_key(monkeypatch):
    monkeypatch.setattr(config, "ANSWER_HANDS_FREE", True)
    inp, sp = _inputs(SPEECH, monkeypatch, words="yes")
    assert main.make_ask(inp, sp)("Send it?") is True
    assert inp.recorder.prerolls == [0.0]                  # an answer keeps nothing from before the question ended


def test_without_the_wake_word_a_question_waits_for_the_key(monkeypatch):
    monkeypatch.setattr(config, "ANSWER_HANDS_FREE", True)
    monkeypatch.setattr(config, "CONFIRM_TIMEOUT", 0.1)
    inp, sp = _inputs(SPEECH, monkeypatch, words="yes")
    inp.wake = None
    assert main.make_ask(inp, sp)("Send it?") is False


# ---------------------------------------------------------------- crash recovery

def test_quitting_ends_the_supervisor():
    calls = []
    assert supervisor.run([], spawn=lambda cmd, env: calls.append(env) or 0, sleep=lambda s: None) == 0
    assert len(calls) == 1 and calls[0]["JARVIS_CHILD"] == "1"


def test_a_crash_restarts_jarvis_and_it_says_so():
    codes, envs = [1, -11, 0], []

    def spawn(cmd, env):
        envs.append(env)
        return codes.pop(0)
    assert supervisor.run(["--type"], spawn=spawn, sleep=lambda s: None) == 0
    assert len(envs) == 3 and "JARVIS_RESTARTED" not in envs[0] and envs[2]["JARVIS_RESTARTED"] == "2"
    assert "crash 2" in (config.HOME / "crashes.log").read_text()


def test_it_gives_up_after_too_many_crashes(monkeypatch, capsys):
    monkeypatch.setattr(config, "RESTART_LIMIT", 2)
    waits = []
    assert supervisor.run([], spawn=lambda cmd, env: 1, sleep=waits.append) == 1
    assert waits == [1, 2] and "stopped restarting" in capsys.readouterr().out


def test_one_off_commands_and_the_child_are_not_supervised(monkeypatch):
    monkeypatch.setattr(config, "KEEP_ALIVE", True)
    monkeypatch.delenv("JARVIS_CHILD", raising=False)
    assert supervisor.wanted([]) and supervisor.wanted(["--live"])
    assert not supervisor.wanted(["--ptt-test"]) and not supervisor.wanted(["--no-keep-alive"])
    monkeypatch.setenv("JARVIS_CHILD", "1")
    assert not supervisor.wanted([])


def test_the_watchdog_starts_a_dead_push_to_talk_helper_again(monkeypatch):
    started = []

    class _HK:
        combo, error = "ctrl+space", "gone"

        def alive(self):
            return False

        def stop(self):
            pass

    class _New:
        def __init__(self, combo, down, up):
            started.append(combo)

        def start(self):
            return ""
    monkeypatch.setattr(main.hotkey, "Hotkey", _New)
    inp = main.Inputs(_Speaker(), _Rec(SPEECH))
    box, stop = {"hk": _HK()}, threading.Event()
    t = threading.Thread(target=main.watchdog, args=(inp, inp.recorder, box, stop, 0.01))
    inp.recorder._stream = None
    t.start()
    import time
    time.sleep(0.05)
    stop.set()
    t.join(1)
    assert started and isinstance(box["hk"], _New)
