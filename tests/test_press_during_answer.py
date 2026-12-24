"""Dec 24: a key press while Jarvis was already listening hands-free for an answer became a second, empty press,
handled only after the reply: "the microphone started late: 0.0 s of sound for 11.4 s held"."""
import numpy as np

from assistant import config, main, mic


class _Stream:
    def __init__(self, **kw):
        pass

    def start(self):
        pass

    def stop(self):
        pass

    def close(self):
        pass


class _SD:
    def InputStream(self, **kw):
        return _Stream(**kw)


class _Clock:
    t = 100.0

    def __call__(self):
        return self.t


class _Speaker:
    def stop(self):
        pass


def _feed(rec, clock, seconds, level=0.05):
    for _ in range(int(seconds / 0.05)):
        clock.t += 0.05
        rec._on_audio((np.ones((mic.BLOCK, 1)) * level).astype("float32"), mic.BLOCK, None, None)


def _setup(monkeypatch):
    monkeypatch.setattr(main.actions, "front_app", lambda: "")
    monkeypatch.setattr(main.actions, "remember", lambda app: None)
    clock = _Clock()
    rec = mic.Recorder(sd=_SD(), warm=True, clock=clock)
    rec.open()
    return main.Inputs(_Speaker(), rec), rec, clock


def test_a_press_during_a_hands_free_answer_joins_it_and_leaves_no_empty_press(monkeypatch):
    inp, rec, clock = _setup(monkeypatch)
    assert rec.start(preroll=0.0)                  # listening hands-free for the answer
    _feed(rec, clock, 0.5)
    inp.down()                                     # he presses the key to answer, as the question says
    _feed(rec, clock, 1.0)
    audio = rec.stop(tail=0)                       # the hands-free answer ends at his pause
    inp.up()
    assert len(audio) / mic.RATE >= 1.4            # his words went with the answer
    assert inp.events.empty()                      # no press left over to be handled after the reply


def test_held_is_the_real_press_even_when_handled_later(monkeypatch):
    inp, rec, clock = _setup(monkeypatch)
    inp.down()
    _feed(rec, clock, 1.0)
    inp.up()
    clock.t += 10                                  # the reply is spoken before this press is looked at
    assert inp.events.get() == ("down", None)
    kind, up_at = inp.events.get()
    rec.stop(tail=0, up_at=up_at)
    assert abs(rec.last["held"] - 1.0) < 0.06 and rec.why_empty(np.ones(16000, dtype="float32"))[0] == ""


def test_a_press_whose_recording_was_taken_is_skipped_quietly(monkeypatch, capsys):
    inp, rec, clock = _setup(monkeypatch)
    inp.events.put(("down", None))
    inp.events.put(("up", clock.t))
    inp.events.put(("typed", "hello"))
    assert inp.next(timeout=1) == ("typed", "hello", 0.0)
    assert "didn't catch" not in capsys.readouterr().out
