import json
from types import SimpleNamespace as NS

import numpy as np
import pytest

from assistant import config, hearing


def _voice(seconds=1.5, level=0.05):
    t = np.arange(int(16000 * seconds)) / 16000
    return (np.sin(2 * np.pi * 220 * t) * level).astype("float32")


@pytest.mark.parametrize("heard, words", [
    ("Open Chrome.", "Open Chrome."),
    ("[BLANK_AUDIO]", ""),
    ("(coughing) Open Notes", "Open Notes"),
    ("Thanks for watching!", ""),
    ("Thank you for watching.", ""),
    ("As always.", ""),                                       # "hey Jarvis" on its own (Dec 19)
    ("Hey Jarvis.", ""),
    ("Hey Jarvis, open Chrome.", "open Chrome."),
    ("Open Chrome. Open Chrome. Open Chrome.", "Open Chrome."),
    ("I don't know. I don't know. I don't know.", "I don't know."),
    ("♪♪", ""),
])
def test_clean_transcript(heard, words):
    assert hearing.clean_transcript(heard) == words


@pytest.mark.parametrize("said", ["stop", "Stop.", "cancel", "never mind", "Jarvis stop", "stop please"])
def test_stop_words(said):
    assert hearing.is_stop(said)


def test_stop_inside_a_request_is_a_request():
    assert not hearing.is_stop("stop the music")


@pytest.mark.parametrize("said, answer", [
    ("Yes.", True), ("yes", True), ("Yes. Yes.", True), ("y", True), ("Yeah, send it.", True), ("go ahead", True),
    ("No.", False), ("n", False), ("don't", False), ("no, wait", False), ("yes, no wait", False),
    ("maybe", None), ("", None), ("open chrome", None),
])
def test_yes_or_no(said, answer):
    assert hearing.yes_or_no(said) is answer


def test_silence_is_never_transcribed(monkeypatch):
    monkeypatch.setattr(hearing, "_groq", lambda a: pytest.fail("silence was sent"))
    monkeypatch.setattr(hearing, "_whisper_here", lambda a: pytest.fail("silence was transcribed"))
    assert hearing.hear(np.zeros(32000, dtype="float32")) == ("", 0.0)
    assert hearing.hear(_voice(0.2)) == ("", 0.0)                # too short to be a request


class _R:
    def __init__(self, body, status=200):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


def test_groq_hears_with_sureness_and_the_names_to_expect(monkeypatch):
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk")
    monkeypatch.setattr(config, "STT", "groq")
    monkeypatch.setattr(config, "STT_HINTS", "Ramya, TTD")
    sent = {}

    def post(url, **kw):
        sent.update(url=url, **kw)
        return _R({"text": "x", "segments": [
            {"text": " Send hi to Ramya.", "avg_logprob": -0.2, "no_speech_prob": 0.01},
            {"text": " On WhatsApp.", "avg_logprob": -0.5, "no_speech_prob": 0.02},
            {"text": " Thank you.", "avg_logprob": -1.3, "no_speech_prob": 0.95}]})
    monkeypatch.setattr(httpx, "post", post)
    words, sure = hearing.hear(_voice(level=0.004))               # a quiet mic is turned up before it's sent
    assert words == "Send hi to Ramya. On WhatsApp." and sure == -0.5
    assert sent["url"].endswith("/audio/transcriptions") and sent["data"]["model"] == config.GROQ_STT_MODEL
    assert "Ramya" in sent["data"]["prompt"] and "TTD" in sent["data"]["prompt"]


def test_quiet_real_speech_whisper_was_doubtful_about_is_kept(monkeypatch):
    """Dec 19: at input volume 27 most clips came back empty; a high no-speech score alone no longer drops words."""
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk")
    monkeypatch.setattr(config, "STT", "groq")
    monkeypatch.setattr(httpx, "post", lambda url, **kw: _R({"segments": [
        {"text": " Check the stock market.", "avg_logprob": -0.3, "no_speech_prob": 0.7}]}))
    assert hearing.hear(_voice(level=0.002))[0] == "Check the stock market."


@pytest.mark.parametrize("audio, why", [
    (np.zeros(3000, dtype="float32"), "only 0.2 s"),
    (np.zeros(32000, dtype="float32"), "too quiet to be speech"),
])
def test_it_says_why_a_recording_gave_no_words(audio, why):
    assert hearing.hear(audio) == ("", 0.0) and why in hearing.last_why["text"]


def test_it_says_when_whisper_heard_only_noise(monkeypatch):
    monkeypatch.setattr(config, "STT", "local")
    monkeypatch.setattr(hearing, "_whisper_here", lambda a: ("Thanks for watching!", -0.4))
    assert hearing.hear(_voice())[0] == "" and "Thanks for watching" in hearing.last_why["text"]
    monkeypatch.setattr(hearing, "_whisper_here", lambda a: ("", 0.0))
    assert hearing.hear(_voice())[0] == "" and hearing.last_why["text"] == "Whisper heard no words in it"


def test_a_voice_at_input_volume_27_counts_as_speech():
    assert hearing.heard_speech(_voice(level=0.002))                # about -57 dBFS: under Freefall's -55 bar


def test_when_groq_cant_hear_this_macs_whisper_does(monkeypatch, capsys):
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk")
    monkeypatch.setattr(config, "STT", "groq")
    monkeypatch.setattr(hearing, "_groq", lambda a: (_ for _ in ()).throw(hearing.HearingError("429")))
    monkeypatch.setattr(hearing, "_whisper_here", lambda a: ("open notes", -0.3))
    assert hearing.hear(_voice()) == ("open notes", -0.3)
    assert "Using Whisper on this Mac" in capsys.readouterr().out


def test_the_prompt_read_back_is_nothing(monkeypatch):
    monkeypatch.setattr(config, "STT", "local")
    monkeypatch.setattr(hearing, "_whisper_here", lambda a: ("Jarvis, WhatsApp, Chrome.", -0.4))
    assert hearing.hear(_voice())[0] == ""


def test_a_quiet_recording_is_turned_up():
    loud = hearing.level_up(_voice(level=0.01))
    assert 0.3 < float(np.abs(loud).max()) <= 0.71


def test_wav_bytes_are_16_khz_mono():
    import io
    import wave
    with wave.open(io.BytesIO(hearing.wav_bytes(_voice(1.0)))) as w:
        assert (w.getframerate(), w.getnchannels(), w.getnframes()) == (16000, 1, 16000)
