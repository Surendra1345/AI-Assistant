"""Surendra's first run after pull request 41 (Dec 17, 16:10): his voice reached the MacBook Air mic at 0.001 to 0.0023,
about a tenth of a normal voice, so Whisper found no words in one recording, a quiet-voice hint told him to RAISE the
bar to 0.003, and a closed browser tab printed a ConnectionResetError traceback at startup."""
import io
import sys
from types import SimpleNamespace as NS

import numpy as np

from assistant import config, health, macos, webserver
from assistant.voice import Voice

from tests.test_mac_run_dec17 import _Stream, _voice


class _Loop(_Stream):
    """Plays the levels over and over (the room, then a soft word, then the room again)."""
    def read(self, n):
        self.i %= len(self.levels)
        return super().read(n)


def test_the_quiet_hint_never_suggests_a_higher_bar(monkeypatch, capsys):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    monkeypatch.setattr(macos, "input_volume", lambda: 25)
    v = _voice(monkeypatch, [])
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **kw: _Loop([0.0007] * 8 + [0.0012] * 2)))
    v.quiet_floor = 0.0017                                          # already lowered once, as in his log
    assert len(v.record(first_word_timeout=1.0, min_threshold=0.006)) == 0
    v._hint_if_too_quiet()
    out = capsys.readouterr().out
    assert "too quiet to count as speech" in out
    assert "MIC_THRESHOLD" not in out and "Input volume" in out
    if macos.IS_MAC:
        assert "25 out of 100" in out


def test_a_faint_voice_that_still_got_through_is_explained_once(monkeypatch, capsys):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = Voice()
    v.last_level = 0.0018
    v.note_faint()
    v.note_faint()
    out = capsys.readouterr().out
    assert out.count("very faintly") == 1 and "Input volume" in out
    v2 = Voice()
    v2.last_level = 0.02                                          # a normal voice: nothing to say
    v2.note_faint()
    assert "faintly" not in capsys.readouterr().out


def test_no_words_from_a_faint_recording_points_at_the_input_volume(monkeypatch, capsys):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = Voice()
    v.last_level, v.last_drop = 0.0015, "Whisper found no words in it"
    v._no_words(np.zeros(30400, dtype="float32"))
    out = capsys.readouterr().out
    assert "1.9s of sound" in out and "Input volume" in out


class _Model:
    def __init__(self):
        self.calls = []

    def transcribe(self, audio, **kw):
        self.calls.append((float(np.abs(audio).max()), kw["vad_filter"]))
        if kw["vad_filter"]:
            return [], None                                       # the speech detector threw the soft voice away
        seg = NS(text="open google careers", avg_logprob=-0.4, no_speech_prob=0.1, compression_ratio=1.2)
        return [seg], None


def test_a_soft_voice_the_speech_detector_drops_is_still_transcribed(monkeypatch):
    v = Voice()
    v._stt, v._stt_dev = _Model(), "cpu"
    v.last_rms, v.last_noise = 0.0023, 0.0007                     # clearly above the room, just very quiet
    t = np.arange(16000 * 2) / 16000
    audio = (np.sin(2 * np.pi * 220 * t) * 0.01).astype("float32")
    text, conf = v.transcribe(audio)
    assert text == "open google careers"
    (first_peak, vad1), (_, vad2) = v._stt.calls
    assert vad1 is True and vad2 is False
    assert first_peak > 0.25                                      # boosted up to 30x, not stuck at 8x (0.08)


def test_plain_silence_is_not_sent_through_twice(monkeypatch):
    v = Voice()
    v._stt, v._stt_dev = _Model(), "cpu"
    v.last_rms, v.last_noise = 0.0008, 0.0007                     # nothing above the room
    text, _ = v.transcribe(np.full(32000, 0.0005, dtype="float32"))
    assert text == "" and len(v._stt.calls) == 1


def test_startup_says_when_the_macs_input_volume_is_low(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "input_volume", lambda: 30)
    h = health.HealthCheck()
    h._check_input_volume()
    assert h.ok and len(h.issues) == 1
    assert "30 out of 100" in h.issues[0] and "Sound > Input > Input volume" in h.issues[0]
    monkeypatch.setattr(macos, "input_volume", lambda: 80)
    h2 = health.HealthCheck()
    h2._check_input_volume()
    assert h2.issues == []


def test_a_browser_tab_closing_mid_request_prints_no_traceback(monkeypatch):
    srv = webserver.VisualizerHTTPServer.__new__(webserver.VisualizerHTTPServer)
    err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", err)
    try:
        raise ConnectionResetError(54, "Connection reset by peer")
    except ConnectionResetError:
        srv.handle_error(None, ("127.0.0.1", 51183))
    assert err.getvalue() == ""
    try:
        raise ValueError("a real bug")
    except ValueError:
        srv.handle_error(None, ("127.0.0.1", 51183))
    assert "ValueError" in err.getvalue()                          # real errors still show
