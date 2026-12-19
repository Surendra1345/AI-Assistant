"""What Surendra's Mac run on Dec 19 showed, each as a test:

- The on-screen pointer didn't build: "JarvisPointer.swift:290:21: error: call to main actor-isolated initializer
  'init()' in a synchronous nonisolated context".
- Push to talk kept throwing clips away as "a Whisper glitch (the same words repeated); its guess was 'Open Chrome.'",
  so "open chrome" never ran, and "I don't know. I don't know. I don't know. I don't know." went through whole.
- The Mac's input volume was 27 out of 100, the main reason his voice reached Jarvis faintly.
"""
from types import SimpleNamespace as NS

import numpy as np
import pytest

from assistant import health, macos, pointer, router, tools
from assistant.voice import Voice, collapse_repeats


def test_the_pointer_source_has_no_main_actor_mark_that_broke_the_build():
    src = pointer.SOURCE.read_text()
    assert "@MainActor" not in src                  # it made the top-level Overlay() a compile error on his Mac
    assert "guard let overlay = Overlay() else" in src


@pytest.mark.parametrize("heard, kept", [
    ("Open Chrome. Open Chrome. Open Chrome.", "Open Chrome."),
    ("I don't know. I don't know. I don't know. I don't know.", "I don't know."),
    ("Chrome. Chrome", "Chrome."),
    ("Open Chrome and search TTD.", "Open Chrome and search TTD."),
    ("Open Chrome. Search TTD.", "Open Chrome. Search TTD."),
    ("", ""),
])
def test_a_phrase_written_out_over_and_over_is_kept_once(heard, kept):
    assert collapse_repeats(heard) == kept


class _Looping:
    """Whisper on a quiet push-to-talk clip: one phrase over and over, which its compression check calls a glitch."""

    def __init__(self, text="Open Chrome. Open Chrome. Open Chrome. Open Chrome."):
        self.text, self.peaks = text, []

    def transcribe(self, audio, **kw):
        self.peaks.append(float(np.abs(audio).max()))
        return [NS(text=self.text, avg_logprob=-0.5, no_speech_prob=0.2, compression_ratio=3.1)], None


def _voice(model):
    v = Voice()
    v.stt_engine = "whisper"
    v._stt, v._stt_dev = model, "cpu"
    v.last_rms, v.last_noise = 0.003, 0.001
    return v


def _quiet():
    t = np.arange(16000 * 2) / 16000
    return (np.sin(2 * np.pi * 220 * t) * 0.004).astype("float32")      # input volume 27: a voice peaking at 0.004


def test_push_to_talk_keeps_the_phrase_whisper_looped_on():
    v = _voice(_Looping())
    text, _ = v.transcribe(_quiet(), held=True)
    assert text == "Open Chrome." and not v.last_doubtful


def test_without_push_to_talk_a_loop_is_still_treated_as_a_glitch():
    v = _voice(_Looping())
    text, _ = v.transcribe(_quiet())
    assert text == "" and "Whisper glitch" in v.last_drop


def test_push_to_talk_turns_a_quiet_clip_up_further():
    model = _Looping()
    _voice(model).transcribe(_quiet(), held=True)
    assert model.peaks[0] > 0.3                    # 0.004 x 80; at most 30x (0.12) before
    model2 = _Looping()
    _voice(model2).transcribe(_quiet())
    assert model2.peaks[0] == pytest.approx(0.12, abs=0.01)


def test_a_noisy_clip_is_still_dropped_with_push_to_talk():
    model = _Looping()
    model.transcribe = lambda audio, **kw: ([NS(text="Thank you.", avg_logprob=-1.8, no_speech_prob=0.9,
                                                compression_ratio=1.0)], None)
    text, _ = _voice(model).transcribe(_quiet(), held=True)
    assert text == ""


def test_push_to_talk_listening_asks_for_the_held_treatment(monkeypatch):
    v = Voice()
    monkeypatch.setattr(v, "record_held", lambda: np.zeros(32000, dtype="float32"))
    seen = {}
    monkeypatch.setattr(v, "transcribe", lambda audio, prompt=None, fast=False, held=False:
                        (seen.update(held=held) or ("open chrome", -0.3)))
    assert v._listen_ptt() == "open chrome" and seen["held"] is True


@pytest.mark.parametrize("said", ["turn up my mic", "raise the microphone volume", "turn my mic up",
                                  "set my mic to 90", "Raise the mic level to 90 percent."])
def test_turn_up_my_mic_sets_the_input_volume_to_90(monkeypatch, said):
    monkeypatch.setattr(macos, "IS_MAC", True)
    ran = []
    monkeypatch.setattr(macos, "osascript", lambda script, *a, **k: ran.append(script) or "")
    out = router.route(said)
    assert ran == ["set volume input volume 90"]
    assert "90 out of 100" in str(out)


def test_turning_up_the_speakers_is_not_the_mic():
    assert not any(p.match("turn up the volume") and a == "mic_up" for p, a in router._SYS)
    assert "mic_up" in tools.TOOLS["system_control"]["schema"]["input_schema"]["properties"]["action"]["enum"]


def test_startup_offers_to_turn_the_mic_up(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "input_volume", lambda: 27)
    h = health.HealthCheck()
    h._check_input_volume()
    assert "27 out of 100" in h.issues[0] and '"turn up my mic"' in h.issues[0]
