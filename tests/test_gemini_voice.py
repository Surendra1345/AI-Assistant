"""Dec 24: Jarvis's replies in a Gemini voice, with the Mac voice when Gemini can't."""
import base64
import threading
import time

import pytest

from assistant import config, gemini, macos, speech
from assistant.speech import Speaker


class _Resp:
    def __init__(self, status, body=None, text=""):
        self.status_code, self._body, self.text = status, body, text

    def json(self):
        return self._body


def _audio(pcm=b"\x01\x00" * 100):
    return {"candidates": [{"content": {"parts": [{"inlineData": {"mimeType": "audio/L16", "data":
                                                                   base64.b64encode(pcm).decode()}}]}}]}


@pytest.fixture(autouse=True)
def _key(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "k")
    gemini._TTS_PAUSED["until"] = 0.0


def test_the_request_asks_for_audio_in_the_chosen_voice():
    sent = []
    wav = gemini.speak("Good morning", voice="Sulafat", post=lambda b: sent.append(b) or _Resp(200, _audio()))
    gc = sent[0]["generationConfig"]
    assert gc["responseModalities"] == ["AUDIO"]
    assert gc["speechConfig"]["voiceConfig"]["prebuiltVoiceConfig"]["voiceName"] == "Sulafat"
    assert sent[0]["contents"][0]["parts"][0]["text"] == "Good morning"
    assert wav[:4] == b"RIFF" and wav[8:12] == b"WAVE" and wav.endswith(b"\x01\x00" * 100)


def test_a_wav_from_gemini_is_kept_as_it_is():
    wav = gemini.wav_from_pcm(b"\x00\x00" * 10)
    assert gemini.speak("hi", post=lambda b: _Resp(200, _audio(wav))) == wav


def test_a_used_up_limit_pauses_the_voice_and_says_so():
    with pytest.raises(gemini.QuotaUsed):
        gemini.speak("hi", post=lambda b: _Resp(429, text='{"retryDelay": "30s"}'))
    assert 25 < gemini.speech_paused() <= 30
    with pytest.raises(gemini.QuotaUsed):            # not asked again while paused
        gemini.speak("hi", post=lambda b: pytest.fail("asked during the pause"))


def test_a_model_that_takes_no_style_is_asked_again_without_it():
    sent = []

    def post(b):
        sent.append(b)
        if len(sent) == 1:
            return _Resp(400, text="Unknown name speech_metadata")
        return _Resp(200, _audio())
    gemini.speak("hi", post=post)
    assert "speech_metadata" not in sent[1]["contents"][0]["parts"][0]


def test_the_mac_voice_speaks_when_gemini_cant(monkeypatch, capsys):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(gemini, "speak", lambda text: (_ for _ in ()).throw(gemini.GeminiError("offline")))
    used = []
    sp = Speaker(enabled=False)
    monkeypatch.setattr(sp, "_say_process", lambda text: used.append(text) or None)
    sp._gemini_process("Hello.")
    sp._gemini_process("Again.")
    assert used == ["Hello.", "Again."]
    assert capsys.readouterr().out.count("using the Mac voice") == 1     # said once, not every sentence


def test_a_reply_fetched_while_he_stopped_it_is_not_played():
    started = threading.Event()

    class _Proc:
        def __init__(self):
            self.terminated = False

        def terminate(self):
            self.terminated = True

        def poll(self):
            return 0

        def wait(self):
            pass
    made = []

    def slow(text):                                   # the Gemini voice arriving after a stop
        started.set()
        time.sleep(0.2)
        made.append(_Proc())
        return made[-1]
    sp = Speaker(enabled=True, run=slow)
    sp.say("A long answer.", show=False)
    started.wait(1)
    sp.stop()
    sp.wait(2)
    assert made and made[0].terminated


def test_the_engine_is_chosen_in_env(monkeypatch):
    monkeypatch.setattr(config, "TTS_ENGINE", "mac")
    assert Speaker(enabled=False)._run.__name__ == "_say_process"
    monkeypatch.setattr(config, "TTS_ENGINE", "gemini")
    assert Speaker(enabled=False)._run.__name__ == "_gemini_process"
