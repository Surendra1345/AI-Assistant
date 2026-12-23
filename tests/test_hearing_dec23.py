"""Hearing work after the Dec 22 run: the warm microphone (no more 0.0-0.2 s recordings) and contacts (no more
"Manitha" for Manvita)."""
import numpy as np
import pytest

from assistant import brain as brain_mod, config, contacts, hearing, mic
from assistant.brain import Brain
from assistant.actions import Result
from assistant.gate import Correction


# ---------------------------------------------------------------- the microphone

class _Clock:
    def __init__(self):
        self.t = 100.0

    def __call__(self):
        return self.t


class _Stream:
    def __init__(self, callback, **kw):
        self.callback, self.started, self.closed = callback, False, False

    def start(self):
        self.started = True

    def stop(self):
        pass

    def close(self):
        self.closed = True


class _SD:
    def __init__(self, fail=False):
        self.streams, self.fail, self.inits = [], fail, 0

    def InputStream(self, **kw):
        if self.fail:
            raise OSError("no input device")
        s = _Stream(**kw)
        self.streams.append(s)
        return s

    def _terminate(self):
        pass

    def _initialize(self):
        self.inits += 1


def _block(level=0.05):
    return (np.ones((mic.BLOCK, 1)) * level).astype("float32")


def _feed(rec, clock, seconds, level=0.05):
    for _ in range(int(seconds / 0.05)):
        clock.t += 0.05
        rec._on_audio(_block(level), mic.BLOCK, None, None)


@pytest.fixture
def warm(monkeypatch):
    monkeypatch.setattr(mic.time, "sleep", lambda s: None)
    clock, sd = _Clock(), _SD()
    rec = mic.Recorder(sd=sd, warm=True, clock=clock)
    assert rec.open()
    return rec, clock, sd


def test_warm_mic_opens_once_and_keeps_the_moment_before_the_press(warm):
    rec, clock, sd = warm
    _feed(rec, clock, 2.0)                                # sound between presses: only the pre-roll is kept
    assert rec._pre_len <= int(mic.RATE * config.MIC_PREROLL) + mic.BLOCK
    assert rec.start()
    _feed(rec, clock, 1.0)
    audio = rec.stop()
    assert len(sd.streams) == 1 and not sd.streams[0].closed      # the stream stays open after the press
    assert 1.25 <= len(audio) / mic.RATE <= 1.4                   # 1 s held + about 0.3 s from before it
    assert rec.last["held"] == pytest.approx(1.0) and rec.last["first_ms"] == pytest.approx(50)
    assert rec.why_empty(audio) == ("", False)


def test_a_second_press_needs_no_new_stream(warm):
    rec, clock, sd = warm
    for _ in range(5):
        rec.start()
        _feed(rec, clock, 0.6)
        rec.stop()
        _feed(rec, clock, 0.5)
    assert len(sd.streams) == 1


def test_a_stream_that_went_silent_is_opened_again_on_the_next_press(warm):
    rec, clock, sd = warm
    clock.t += 5                                          # no sound for 5 s: AirPods connected, a device unplugged
    assert rec.start()
    assert len(sd.streams) == 2 and sd.streams[0].closed and sd.inits == 1
    assert rec.last["reopened"]


def test_a_tap_is_not_sent_to_speech_to_text(warm):
    rec, clock, _ = warm
    rec.start()
    _feed(rec, clock, 0.1)
    audio = rec.stop()
    why, skip = rec.why_empty(audio)
    assert skip and "quick tap" in why


def test_no_sound_during_the_press_reopens_the_mic(warm):
    rec, clock, sd = warm
    rec.start()
    clock.t += 1.0                                        # held 1 s, but no block came
    audio = rec.stop()
    why, skip = rec.why_empty(audio)
    assert skip and "no sound" in why and len(sd.streams) == 2


def test_digital_silence_reopens_the_mic(warm):
    rec, clock, sd = warm
    rec.start()
    _feed(rec, clock, 1.0, level=0.0)
    rec._pre.clear()
    audio = rec.stop()
    why, skip = rec.why_empty(audio)
    assert skip and "digital silence" in why


def test_cold_mic_still_works_and_says_when_it_was_late(monkeypatch):
    monkeypatch.setattr(mic.time, "sleep", lambda s: None)
    clock, sd = _Clock(), _SD()
    rec = mic.Recorder(sd=sd, warm=False, clock=clock)
    assert rec.start()
    clock.t += 0.9                                        # the stream took 0.9 s to deliver sound
    _feed(rec, clock, 0.3)
    audio = rec.stop()
    assert sd.streams[0].closed                           # MIC_WARM=0: closed after each press
    why, skip = rec.why_empty(audio)
    assert not skip and "started late" in why


def test_a_mic_that_cant_open_says_why():
    rec = mic.Recorder(sd=_SD(fail=True), warm=True)
    assert not rec.open() and "no input device" in rec.error
    assert not rec.start()


def test_listeners_hear_every_block(warm):
    rec, clock, _ = warm
    got = []
    rec.listeners.append(got.append)
    _feed(rec, clock, 0.5)
    assert len(got) == 10


# ---------------------------------------------------------------- contacts

def _write(text):
    contacts.contacts_file().parent.mkdir(parents=True, exist_ok=True)
    contacts.contacts_file().write_text(text)


def test_a_close_name_is_asked_about():
    _write("Manvita | Manu, Manvi\nRamya Reddy\nAfzal\n")
    m = contacts.match("Manitha")
    assert (m.how, m.name) == ("close", "Manvita")


@pytest.mark.parametrize("heard, how, name", [
    ("Manvita", "known", "Manvita"), ("manvita", "known", "Manvita"), ("Manu", "alias", "Manvita"),
    ("Ramya", "known", "Ramya"), ("Ramya Reddy", "known", "Ramya Reddy"), ("Abzal", "close", "Afzal"),
    ("Kalyani", "unknown", "Kalyani"), ("my notes", "unknown", "my notes"),
])
def test_matching(heard, how, name):
    _write("Manvita | Manu, Manvi\nRamya Reddy\nAfzal\n")
    m = contacts.match(heard)
    assert (m.how, m.name) == (how, name)


def test_chats_whatsapp_opened_are_remembered_newest_first():
    contacts.remember("Afzal")
    contacts.remember("my notes")
    contacts.remember("Afzal")
    assert contacts.names() == ["Afzal", "my notes"]
    assert contacts.match("Afzal").how == "known"


def test_known_names_go_to_speech_to_text(monkeypatch):
    _write("Manvita\n")
    assert "Manvita" in hearing._vocabulary()


def test_import_from_the_mac_adds_only_new_names(monkeypatch):
    from assistant import macos
    _write("Manvita | Manu\n")
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: "Manvita, Ramya Reddy, missing value, Ramya Reddy")
    assert contacts.import_from_mac() == 1
    assert [p.name for p in contacts.people()] == ["Manvita", "Ramya Reddy"]
    assert contacts.people()[0].aliases == ["Manu"]


# ---------------------------------------------------------------- the brain asks "Did you mean ...?"

class _Speaker:
    def __init__(self):
        self.said = []

    def say(self, text, show=True):
        self.said.append(text)


def _brain(answers):
    ran, asked = [], []

    def execute(cmd):
        ran.append(cmd.raw)
        return Result(True, f"did {cmd.raw}")

    def ask(q):
        asked.append(q)
        return answers.pop(0) if answers else False
    b = Brain(execute, ask, _Speaker(), show=lambda line: None)
    return b, ran, asked


def test_a_misheard_name_is_asked_about_and_yes_uses_the_known_name():
    _write("Manvita\n")
    b, ran, asked = _brain([True, True])
    b.run("send ok to Manitha on WhatsApp", script='whatsapp "Manitha" "Ok"\ndone')
    assert asked[0] == 'Did you mean Manvita? I heard "Manitha".'
    assert asked[1].startswith('Type "Ok" to Manvita')
    assert ran == ['whatsapp "Manvita" "Ok"']


def test_no_keeps_the_name_as_heard():
    _write("Manvita\n")
    b, ran, asked = _brain([False, True])
    b.run("send ok to Manitha on WhatsApp", script='whatsapp "Manitha" "Ok"\ndone')
    assert ran == ['whatsapp "Manitha" "Ok"']


def test_saying_another_name_at_the_question_uses_it():
    _write("Manvita\n")
    b, ran, asked = _brain([Correction("Manjula"), True])
    b.run("send ok to Manitha on WhatsApp", script='whatsapp "Manitha" "Ok"\ndone')
    assert ran == ['whatsapp "Manjula" "Ok"']


def test_a_nickname_becomes_the_name_without_a_question():
    _write("Manvita | Manu\n")
    b, ran, asked = _brain([True])
    b.run("send hi to Manu on WhatsApp", script='whatsapp "Manu" "Hi"\ndone')
    assert ran == ['whatsapp "Manvita" "Hi"'] and len(asked) == 1


def test_no_answer_to_the_type_question_still_sends_nothing():
    _write("Manvita\n")
    b, ran, asked = _brain([True])                        # yes to the name, then no answer to "Type ...?"
    b.run("send ok to Manitha on WhatsApp", script='whatsapp "Manitha" "Ok"\ndone')
    assert ran == []
