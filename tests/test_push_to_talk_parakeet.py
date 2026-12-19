"""Push to talk (hold PTT_KEY, Control+Space by default) and Parakeet as a second speech model, Dec 17.
Ideas from Freefall (github.com/walidboulanouar/freefall, MIT): its mic is only open while you hold the shortcut, and it
hears with Parakeet on the CPU."""
import hashlib
import sys
import threading
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

from assistant import config, hearing, hotkey, macos, parakeet
from assistant.voice import Voice


# ------------------------------------------------------------------ the shortcut

@pytest.mark.parametrize("combo,code,mods,shown", [
    ("ctrl+space", 49, 0x1000, "Control+Space"),
    ("Option + Space", 49, 0x0800, "Option+Space"),
    ("alt+space", 49, 0x0800, "Option+Space"),
    ("cmd+shift+j", 38, 0x0300, "Shift+Command+J"),
    ("f5", 96, 0, "F5"),
])
def test_shortcuts_people_write_are_understood(combo, code, mods, shown):
    s = hotkey.parse(combo)
    assert (s.key_code, s.modifiers, s.display) == (code, mods, shown)


@pytest.mark.parametrize("combo,says", [
    ("ctrl+banana", "isn't a key I know"),
    ("ctrl+shift", "no main key"),
    ("ctrl+a+b", "two main keys"),
    ("j", "take the 'j' key away"),
])
def test_a_shortcut_that_cant_work_says_why(combo, says):
    with pytest.raises(ValueError, match=says):
        hotkey.parse(combo)


def test_the_helper_is_only_built_on_a_mac(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", False)
    path, why = hotkey.build()
    assert path is None and "only works on a Mac" in why


def _helper(lines_then_wait: list, wait: bool = True) -> list:
    """A stand-in for jarvis-hotkey: prints these lines (with a pause between), then waits for stdin to close."""
    script = ("import sys,time\n"
              f"for line in {lines_then_wait!r}:\n"
              "    time.sleep(0.05); print(line, flush=True)\n"
              + ("sys.stdin.read()\n" if wait else ""))
    return [sys.executable, "-c", script]


def test_pressing_and_letting_go_reach_jarvis():
    events = []
    hk = hotkey.Hotkey("ctrl+space", lambda: events.append("down"), lambda: events.append("up"),
                       command=_helper(["READY", "DOWN", "UP", "DOWN", "UP"]))
    assert hk.start() == ""
    deadline = time.time() + 5
    while len(events) < 4 and time.time() < deadline:
        time.sleep(0.02)
    assert events == ["down", "up", "down", "up"]
    assert hk.alive()
    hk.stop()
    assert not hk.alive()


def test_a_shortcut_another_app_owns_is_reported():
    hk = hotkey.Hotkey("ctrl+space", lambda: None, lambda: None,
                       command=_helper(["ERROR another app already uses that shortcut (code -9878)"], wait=False))
    assert "another app already uses that shortcut" in hk.start()


def test_a_helper_that_dies_with_the_key_down_doesnt_record_forever():
    events = []
    hk = hotkey.Hotkey("ctrl+space", lambda: events.append("down"), lambda: events.append("up"),
                       command=_helper(["READY", "DOWN"], wait=False))
    assert hk.start() == ""
    deadline = time.time() + 5
    while events != ["down", "up"] and time.time() < deadline:
        time.sleep(0.02)
    assert events == ["down", "up"]


# ------------------------------------------------------------------ push to talk in Voice

class _FakeHotkey:
    def __init__(self, combo, down, up, why=""):
        self.down, self.up, self.why = down, up, why
        self.shortcut = hotkey.parse(combo) if not why else None
        self.error, self.stopped = why, False

    def start(self):
        return self.why

    def alive(self):
        return not self.stopped

    def stop(self):
        self.stopped = True


def _ptt_voice(monkeypatch, mode="on", stream=None):
    monkeypatch.setattr(config, "PUSH_TO_TALK", mode)
    monkeypatch.setattr(config, "PTT_KEY", "ctrl+space")
    v = Voice()
    assert v.start_push_to_talk(lambda c, d, u: _FakeHotkey(c, d, u)) != ""
    monkeypatch.setattr(v, "input_device", lambda: None)
    if stream is not None:
        monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **kw: stream(v, kw)))
    return v


class _HeldStream:
    """The mic while the key is held: lets go of the key after `release_after` reads (100 ms each)."""
    def __init__(self, v, kw, level=0.001, release_after=10, record_only=True):
        self.v, self.kw, self.level, self.release_after, self.n = v, kw, level, release_after, 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        self.n += 1
        if self.n == self.release_after:
            self.v._ptt_up()
        t = np.arange(n) / 16000
        return (np.sin(2 * np.pi * 220 * t) * self.level).astype("float32").reshape(-1, 1), False


def test_the_start_line_says_how_to_use_it(monkeypatch):
    monkeypatch.setattr(config, "PUSH_TO_TALK", "on")
    v = Voice()
    line = v.start_push_to_talk(lambda c, d, u: _FakeHotkey(c, d, u))
    assert "hold Control+Space" in line and "hey jarvis" in line
    monkeypatch.setattr(config, "PUSH_TO_TALK", "only")
    v = Voice()
    assert "microphone is off the rest of the time" in v.start_push_to_talk(lambda c, d, u: _FakeHotkey(c, d, u))


def test_when_the_shortcut_cant_be_watched_the_wake_word_still_works(monkeypatch):
    monkeypatch.setattr(config, "PUSH_TO_TALK", "only")
    v = Voice()
    line = v.start_push_to_talk(lambda c, d, u: _FakeHotkey(c, d, u, why="Apple's Swift compiler isn't installed"))
    assert "Swift compiler" in line and "wake word instead" in line
    assert v.ptt_mode == "off" and not v.ptt_waiting()


def test_off_by_default_changes_nothing(monkeypatch):
    monkeypatch.setattr(config, "PUSH_TO_TALK", "off")
    v = Voice()
    assert v.start_push_to_talk(lambda *a: pytest.fail("no helper when it's off")) == ""
    v._ptt_down()
    assert not v.ptt_waiting()


def test_a_whisper_quiet_voice_is_kept_whole_while_the_key_is_held(monkeypatch):
    """His mic reads 0.001 to 0.0023: below any 'you started talking' bar. Held, all of it is recorded anyway."""
    v = _ptt_voice(monkeypatch, stream=lambda v, kw: _HeldStream(v, kw, level=0.0012, release_after=15))
    v._ptt_down()
    audio = v.record_held(tail=0.2)
    assert 1.5 <= len(audio) / 16000 <= 1.9           # 15 blocks held + the short tail after letting go
    assert np.abs(audio).max() > 0.001


def test_holding_the_key_gives_the_request_without_a_wake_word(monkeypatch):
    v = _ptt_voice(monkeypatch, mode="only", stream=lambda v, kw: _HeldStream(v, kw, release_after=12))
    heard = []
    monkeypatch.setattr(v, "transcribe", lambda audio, prompt=None, fast=False, held=False: (heard.append(len(audio)) or ("Hey Jarvis, what's the time", -0.3)))
    threading.Timer(0.1, v._ptt_down).start()
    assert v.listen() == "what's the time"
    assert heard and v.last_active > 0
    assert not v.ptt_waiting()                        # that press has been used


def test_a_quick_tap_says_to_hold_it(monkeypatch, capsys):
    v = _ptt_voice(monkeypatch, stream=lambda v, kw: _HeldStream(v, kw, release_after=1))
    monkeypatch.setattr(v, "transcribe", lambda *a, **k: pytest.fail("nothing to transcribe"))
    v._ptt_down()
    v._ptt_up()
    assert v.listen() == ""
    assert "hold Control+Space for as long as you're talking" in capsys.readouterr().out


def test_pressing_it_while_waiting_for_a_follow_up_switches_to_push_to_talk(monkeypatch):
    class _Quiet(_HeldStream):
        def read(self, n):
            if self.kw.get("blocksize") == 1600 and self.v.ptt_held.is_set():
                return super().read(n)                  # recording while held: let go after a few reads
            time.sleep(0.01)
            return np.zeros((n, 1), dtype="float32"), False

    v = _ptt_voice(monkeypatch, stream=lambda v, kw: _Quiet(v, kw, release_after=8))
    v.last_active = time.time()                          # mid-conversation: it's listening without the wake word
    monkeypatch.setattr(v, "transcribe", lambda *a, **k: ("open spotify", -0.2))
    threading.Timer(0.3, v._ptt_down).start()
    t0 = time.time()
    assert v.listen() == "open spotify"
    assert time.time() - t0 < 5                           # it didn't sit out the 10 s follow-up wait


def test_pressing_it_while_waiting_for_the_wake_word_listens_at_once(monkeypatch):
    class _Room(_HeldStream):
        def read(self, n):
            if self.kw.get("dtype") == "float32" and self.v.ptt_held.is_set():
                return super().read(n)
            time.sleep(0.01)
            return np.zeros((n, 1), dtype="int16" if self.kw.get("dtype") == "int16" else "float32") + 3, False

    v = _ptt_voice(monkeypatch, stream=lambda v, kw: _Room(v, kw, release_after=8))
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    monkeypatch.setattr(v, "_load_wake", lambda: NS(predict=lambda x: {"hey_jarvis": 0.0}, reset=lambda: None))
    monkeypatch.setattr(v, "transcribe", lambda *a, **k: ("send hi to Ramya", -0.2))
    threading.Timer(0.3, v._ptt_down).start()
    assert v.listen() == "send hi to Ramya"


def test_pressing_it_while_jarvis_talks_stops_the_reply(monkeypatch):
    v = _ptt_voice(monkeypatch)
    v.speaking = True
    v._ptt_down()
    assert v.stop_requested and v.ptt_waiting()


def test_the_start_of_what_you_said_before_the_mic_reopened_is_kept(monkeypatch):
    v = _ptt_voice(monkeypatch, stream=lambda v, kw: _HeldStream(v, kw, release_after=3))
    before = np.full(1600, 0.5, dtype="float32")
    v._ptt_down()
    v._remember(before, v._ptt_pressed_at - 0.05)        # heard just before the press, while the wake loop had the mic
    v._remember(np.full(1600, 0.9, dtype="float32"), v._ptt_pressed_at - 5)   # long before: not part of it
    audio = v.record_held(tail=0.0)
    assert audio[0] == pytest.approx(0.5) and np.abs(audio).max() < 0.9


def test_closing_jarvis_stops_the_helper(monkeypatch):
    v = _ptt_voice(monkeypatch)
    hk = v._hotkey
    v.close()
    assert hk.stopped


# ------------------------------------------------------------------ Parakeet

def test_parakeet_writes_it_down_when_chosen(monkeypatch):
    monkeypatch.setattr(config, "STT_ENGINE", "parakeet")
    v = Voice()
    got = []
    monkeypatch.setattr(parakeet, "transcribe", lambda audio: (got.append(float(np.abs(audio).max())) or ("open chrome and search airbus careers", -0.15)))
    v._stt = NS(transcribe=lambda *a, **k: pytest.fail("Whisper isn't used while Parakeet works"))
    quiet = (np.sin(np.arange(32000) / 16000 * 2 * np.pi * 220) * 0.002).astype("float32")
    text, conf = v.transcribe(quiet)
    assert text == "open chrome and search airbus careers" and conf == -0.15
    assert got[0] > 0.02                                   # a quiet mic is turned up for Parakeet too


def test_when_parakeet_cant_run_whisper_takes_over_and_says_so_once(monkeypatch, capsys):
    monkeypatch.setattr(config, "STT_ENGINE", "parakeet")
    v = Voice()

    def unavailable(audio):
        raise parakeet.Unavailable("the Parakeet model isn't downloaded yet (about 670 MB). Run: python -m assistant --get-parakeet")
    monkeypatch.setattr(parakeet, "transcribe", unavailable)
    seg = NS(text="what's the weather", avg_logprob=-0.3, no_speech_prob=0.1, compression_ratio=1.1)
    v._stt, v._stt_dev = NS(transcribe=lambda audio, **kw: ([seg], None)), "cpu"
    audio = (np.sin(np.arange(32000) / 16000 * 2 * np.pi * 220) * 0.1).astype("float32")
    assert v.transcribe(audio)[0] == "what's the weather"
    assert v.transcribe(audio)[0] == "what's the weather"
    out = capsys.readouterr().out
    assert out.count("Parakeet can't hear you right now") == 1 and "--get-parakeet" in out
    assert v.stt_engine == "whisper"


def test_parakeet_hearing_nothing_says_so(monkeypatch):
    monkeypatch.setattr(config, "STT_ENGINE", "parakeet")
    v = Voice()
    monkeypatch.setattr(parakeet, "transcribe", lambda audio: ("", -9.0))
    text, conf = v.transcribe(np.full(32000, 0.1, dtype="float32"))
    assert text == "" and v.last_drop == "Parakeet found no words in it"


def test_parakeet_confidence_is_the_average_word_certainty():
    m = parakeet.Model.__new__(parakeet.Model)
    m.scored = True
    m.asr = NS(recognize=lambda wave, sample_rate: NS(text=" open spotify ", logprobs=[-0.1, -0.3, -0.2]))
    text, conf = m.transcribe(np.zeros(16000, dtype="float32"))
    assert text == "open spotify" and conf == pytest.approx(-0.2)
    m.asr = NS(recognize=lambda wave, sample_rate: NS(text="", logprobs=[]))
    assert m.transcribe(np.zeros(16000, dtype="float32")) == ("", -9.0)


def _small_model(monkeypatch, tmp_path, files: dict):
    monkeypatch.setenv("PARAKEET_DIR", str(tmp_path / "parakeet"))
    monkeypatch.setattr(parakeet, "FILES", {n: (len(b), hashlib.sha256(b).hexdigest()) for n, b in files.items()})


def test_missing_model_says_how_to_get_it(monkeypatch, tmp_path):
    _small_model(monkeypatch, tmp_path, {"config.json": b"{}"})
    monkeypatch.setattr(parakeet, "runtime_problem", lambda: None)
    assert "--get-parakeet" in parakeet.problem()
    with pytest.raises(parakeet.Unavailable, match="get-parakeet"):
        parakeet.load()


def test_missing_package_says_how_to_install_it(monkeypatch):
    real = parakeet.importlib.util.find_spec
    monkeypatch.setattr(parakeet.importlib.util, "find_spec", lambda m: None if m == "onnx_asr" else real(m))
    assert "pip install -r requirements.txt" in parakeet.runtime_problem()


def test_download_keeps_only_files_whose_checksum_matches(monkeypatch, tmp_path):
    import httpx
    good = {"config.json": b'{"model": "x"}', "vocab.txt": b"a\nb\n"}
    _small_model(monkeypatch, tmp_path, good)
    served = dict(good)

    def handler(request):
        name = request.url.path.rsplit("/", 1)[-1]
        assert parakeet.REVISION in request.url.path      # always the pinned revision
        return httpx.Response(200, content=served[name])
    client = httpx.Client(transport=httpx.MockTransport(handler))
    seen = []
    parakeet.install(seen.append, http=client)
    assert parakeet.installed() and seen[-1] == pytest.approx(1.0)

    (tmp_path / "parakeet" / "vocab.txt").unlink()
    served["vocab.txt"] = b"x\ny\n"                       # same size, different bytes: someone else's file
    with pytest.raises(parakeet.Unavailable, match="checksum"):
        parakeet.install(http=client)
    assert not (tmp_path / "parakeet" / "vocab.txt").exists() and not parakeet.installed()
    assert not list((tmp_path / "parakeet").glob("*.part"))


# ------------------------------------------------------------------ hearing test

def test_hearing_test_compares_parakeet_when_it_can_run():
    assert hearing.order("small.en", True) == ["small.en", "distil-large-v3", "medium.en", "parakeet"]
    assert hearing.order("parakeet", True)[0] == "parakeet"
    assert "parakeet" not in hearing.order("small.en", False)


def test_hearing_test_gives_the_env_line_to_switch(monkeypatch):
    monkeypatch.setattr(config, "STT_ENGINE", "whisper")
    assert "STT_ENGINE=parakeet" in hearing.advice("parakeet", "small.en")
    assert hearing.advice("small.en", "small.en").startswith("Keep small.en")
    monkeypatch.setattr(config, "STT_ENGINE", "parakeet")
    back = hearing.advice("distil-large-v3", "parakeet")
    assert "STT_ENGINE=whisper" in back and "WHISPER_MODEL=distil-large-v3" in back


def test_hearing_test_downloads_parakeet_only_on_a_yes(monkeypatch, tmp_path):
    _small_model(monkeypatch, tmp_path, {"config.json": b"{}"})
    monkeypatch.setattr(parakeet, "runtime_problem", lambda: None)
    monkeypatch.setattr(parakeet, "install", lambda *a, **k: pytest.fail("no download without a yes"))
    assert hearing._parakeet_ready(parakeet, ask=lambda q: "n") is False
    calls = []
    monkeypatch.setattr(parakeet, "install", lambda *a, **k: calls.append(1))
    assert hearing._parakeet_ready(parakeet, ask=lambda q: "yes") is True and calls == [1]


def test_push_to_talk_is_on_by_default_like_freefall(tmp_path):
    import os
    import subprocess
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    if os.path.exists(os.path.join(root, ".env")):
        pytest.skip("a .env file sets your own values")
    env = {k: v for k, v in os.environ.items() if k not in ("PUSH_TO_TALK", "PTT_KEY", "STT_ENGINE")}
    env["PYTHONPATH"] = root
    out = subprocess.run([sys.executable, "-c", "from assistant import config as c; "
                          "print(c.PUSH_TO_TALK, repr(c.PTT_KEY), c.STT_ENGINE)"],
                         capture_output=True, text=True, env=env, cwd=str(tmp_path))
    assert out.stdout.split() == ["on", "''", "whisper"], out.stderr


# ---------------------------------------------------------------- which shortcut (Dec 18: Control+Space did nothing)

def _prefs(sources: int, symbolic=None):
    enabled = [{"InputSourceKind": "Keyboard Layout"}] * sources + [{"InputSourceKind": "Non Keyboard Input Method"}]
    return lambda domain: ({"AppleSymbolicHotKeys": symbolic} if domain == "com.apple.symbolichotkeys"
                           else {"AppleEnabledInputSources": enabled})


def test_one_keyboard_language_keeps_control_space(monkeypatch):
    monkeypatch.setattr(config, "PTT_KEY", "")
    assert hotkey.combo(read=_prefs(1)) == "ctrl+space"


def test_two_keyboard_languages_move_it_to_control_shift_space(monkeypatch):
    monkeypatch.setattr(config, "PTT_KEY", "")
    assert hotkey.combo(read=_prefs(2)) == "ctrl+shift+space"


def test_switching_language_turned_off_keeps_control_space(monkeypatch):
    monkeypatch.setattr(config, "PTT_KEY", "")
    off = {"60": {"enabled": False}, "61": {"enabled": False}}
    assert hotkey.combo(read=_prefs(3, off)) == "ctrl+space"


def test_a_moved_language_shortcut_frees_control_space(monkeypatch):
    monkeypatch.setattr(config, "PTT_KEY", "")
    moved = {"60": {"enabled": True, "value": {"parameters": [32, 49, 0x100000]}},     # Command+Space
             "61": {"enabled": False}}
    assert hotkey.combo(read=_prefs(2, moved)) == "ctrl+space"


def test_a_chosen_shortcut_is_kept(monkeypatch):
    monkeypatch.setattr(config, "PTT_KEY", "option+space")
    assert hotkey.combo(read=_prefs(2)) == "option+space"


def test_the_helper_is_an_accessory_app_like_freefalls():
    src = hotkey.SOURCE.read_text()
    assert "setActivationPolicy(.accessory)" in src and "setActivationPolicy(.prohibited)" not in src


# ------------------------------------------------------------------ doctor

def test_doctor_says_when_parakeet_isnt_ready(monkeypatch, tmp_path):
    from assistant import doctor
    monkeypatch.setattr(config, "STT_ENGINE", "parakeet")
    _small_model(monkeypatch, tmp_path, {"config.json": b"{}"})
    monkeypatch.setattr(parakeet, "runtime_problem", lambda: None)
    d = doctor.Doctor(quick=True, out=lambda *a: None)
    d.parakeet()
    status, name, detail, fix = d.results[-1]
    assert status == doctor.WARN and "--get-parakeet" in detail and "Whisper" in fix


def test_doctor_checks_the_push_to_talk_shortcut(monkeypatch):
    from assistant import doctor
    monkeypatch.setattr(config, "PUSH_TO_TALK", "on")
    monkeypatch.setattr(config, "PTT_KEY", "ctrl+nonsense")
    d = doctor.Doctor(quick=True, out=lambda *a: None)
    d.push_to_talk()
    assert d.results[-1][0] == doctor.BAD and "PTT_KEY" in d.results[-1][3]
    monkeypatch.setattr(config, "PTT_KEY", "ctrl+space")
    monkeypatch.setattr(hotkey, "build", lambda: ("/Users/s/Assistant/bin/jarvis-hotkey", ""))
    d.push_to_talk()
    assert d.results[-1][0] == doctor.OK and "Control+Space" in d.results[-1][2]


# ---------------------------------------------------------------- mic level advice (Dec 17, input volume at 82)

def _tip(monkeypatch, volume, ptt="off"):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "input_volume", lambda: volume)
    v = Voice()
    v.ptt_mode, v.ptt_display = ptt, "Control+Space"
    return v._raise_input_tip()


def test_a_high_input_volume_is_not_told_to_go_up(monkeypatch):
    tip = _tip(monkeypatch, 82)
    assert "already 82 out of 100" in tip and "three quarters" not in tip
    assert "closer" in tip and "PUSH_TO_TALK=on" in tip and "micdiag" in tip


def test_a_high_input_volume_with_push_to_talk_names_the_shortcut(monkeypatch):
    assert "hold Control+Space" in _tip(monkeypatch, 90, ptt="on")


def test_a_low_input_volume_is_told_to_go_up(monkeypatch):
    tip = _tip(monkeypatch, 40)
    assert "it's at 40 out of 100" in tip and "set it to 90" in tip


def test_the_listening_line_names_the_shortcut_when_push_to_talk_is_on(monkeypatch):
    import inspect
    src = inspect.getsource(Voice)
    assert 'f"Or hold {self.ptt_display} and talk."' in src


def test_speech_level_ignores_the_pauses_between_words():
    from assistant import micdiag
    quiet = np.zeros(1600 * 3, dtype="float32")
    word = np.full(1600 * 2, 0.02, dtype="float32")
    a = np.concatenate([quiet, word, quiet, word, quiet])       # more pause than speech, like real talk
    assert micdiag.speech_level(a) == pytest.approx(0.02, rel=0.05)
    assert micdiag.speech_level(np.zeros(100)) == 0.0


def test_mic_check_says_when_voice_processing_turns_the_mic_down():
    from assistant import micdiag
    lines = " ".join(micdiag.verdict(0.006, idle=0.002, processed=0.01, volume=82))
    assert "3.0 times quieter" in lines and "ECHO_CANCEL=0" in lines


def test_mic_check_clears_voice_processing_when_it_changes_nothing():
    from assistant import micdiag
    lines = " ".join(micdiag.verdict(0.003, idle=0.003, volume=82))
    assert "didn't turn your microphone down" in lines and "ECHO_CANCEL=0" not in lines
    assert "already 82 out of 100" in lines and "push to talk" in lines


def test_mic_check_at_low_volume_says_raise_it():
    from assistant import micdiag
    assert "about 90" in " ".join(micdiag.verdict(0.002, volume=40))


def test_mic_check_spots_a_blocked_mic():
    from assistant import micdiag
    assert "blocking the mic" in micdiag.verdict(0.0)[0]
