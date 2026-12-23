"""From a push-to-talk recording to the words said, the way Freefall does it (src/freefall/audio/utterance.py and
stt.py, https://github.com/walidboulanouar/freefall, MIT License, Copyright (c) 2026 Freefall contributors):

  heard_speech(audio)      False for silence: nothing is transcribed or sent anywhere for a recording without one
                           moment loud enough to be speech
  transcribe(audio)        Groq's Whisper large v3 turbo when there's a Groq key (accurate, quick, free on Groq's
                           plan), else Whisper on this Mac
  clean_transcript(text)   the spoken words only: noise tags ("[BLANK_AUDIO]", "(coughing)"), Whisper's stock lines
                           for a quiet clip ("Thanks for watching!"), a phrase it wrote out over and over, and a
                           leading "hey Jarvis" taken out
  is_stop(text)            the whole utterance is "stop", "cancel", "never mind"...

Push to talk means you were talking to Jarvis while you held the key, so there's no wake word to catch and no
guessing whether a sentence was meant for it: the old wake-word listening is gone, and with it most mishearings.
"""
from __future__ import annotations

import io
import logging
import math
import re
import unicodedata
import wave

from . import config

log = logging.getLogger("hearing")
RATE = 16000
# Quieter than this in every 30 ms: near silence. Freefall uses -55 dBFS; on Dec 19 his Mac's input volume was 27 out of
# 100, where a normal voice peaks around -50, so the bar is lower here. Noise that gets past it is left to Whisper.
SILENCE_DBFS = -65.0
last_why = {"text": ""}       # why the last recording gave no words, to say so in a line


class HearingError(RuntimeError):
    """Speech was heard but couldn't be turned into words (not the same as silence)."""


def _dbfs(chunk) -> float:
    import numpy as np
    if len(chunk) == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(chunk, dtype="float64"))))
    return 20 * math.log10(rms) if rms > 0 else -120.0


def loudest_dbfs(audio, rate: int = RATE) -> float:
    step = max(1, int(rate * 0.03))
    return max((_dbfs(audio[i:i + step]) for i in range(0, len(audio), step)), default=-120.0)


def heard_speech(audio, rate: int = RATE) -> bool:
    step = max(1, int(rate * 0.03))
    return any(_dbfs(audio[i:i + step]) > SILENCE_DBFS for i in range(0, len(audio), step))


def level_up(audio, most: float = 40.0):
    """A quiet mic turned up (at most `most` times), so the speech model gets a healthy signal."""
    import numpy as np
    peak = float(np.abs(audio).max()) if len(audio) else 0.0
    if 0 < peak < 0.5:
        return np.clip(audio * min(0.7 / peak, most), -1.0, 1.0).astype("float32")
    return audio


def wav_bytes(audio, rate: int = RATE) -> bytes:
    import numpy as np
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2").tobytes()
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(pcm)
    return buf.getvalue()


# ---------------------------------------------------------------- speech to text

def _vocabulary() -> str:
    """Words to expect, so names come out right ("Ramya", "TTD"): Whisper's prompt."""
    words = ["Jarvis", "WhatsApp", "Chrome", "YouTube", "Google"] + ([config.USER_NAME] if config.USER_NAME else [])
    try:                                    # the people he messages, newest first (Dec 22: "Manvita" heard as "Manitha")
        from . import contacts
        words += contacts.names(25)
    except Exception:
        pass
    words += [w.strip() for w in config.STT_HINTS.split(",") if w.strip()]
    words.append("chat")                    # Dec 22: "open Afzal chat" came out as "chart" (last, so the cut keeps names)
    joined = ", ".join(dict.fromkeys(words))
    return joined if len(joined) <= 400 else joined[:400 - len(", chat")].rsplit(",", 1)[0] + ", chat"


def _groq(audio) -> tuple:
    import httpx
    r = httpx.post(f"{config.GROQ_URL}/audio/transcriptions",
                   headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
                   files={"file": ("speech.wav", wav_bytes(audio), "audio/wav")},
                   data={"model": config.GROQ_STT_MODEL, "language": config.STT_LANGUAGE, "temperature": "0",
                         "response_format": "verbose_json", "prompt": _vocabulary()},
                   timeout=30)
    if r.status_code != 200:
        raise HearingError(f"Groq speech to text answered {r.status_code}: {' '.join((r.text or '').split())[:160]}")
    data = r.json()
    if data.get("segments") is None:
        return str(data.get("text") or ""), 0.0
    segments = [s for s in data["segments"] if not _noise(float(s.get("no_speech_prob") or 0), float(s.get("avg_logprob") or 0))]
    if not segments and data["segments"]:
        heard = " ".join(str(s.get("text") or "").strip() for s in data["segments"])[:60]
        last_why["text"] = f"Whisper rated what it heard ({heard!r}) as noise, not speech"
    text = " ".join(str(s.get("text") or "").strip() for s in segments)
    return text, min((float(s.get("avg_logprob") or 0) for s in segments), default=0.0)


def _noise(no_speech_prob: float, avg_logprob: float) -> bool:
    """Whisper's own rule for a stretch with no speech: likely silence AND it isn't sure of the words. (Dropping on
    no_speech_prob alone threw away quiet real speech on Dec 19.)"""
    return no_speech_prob > 0.6 and avg_logprob < -1.0


_local = {"model": None}


def _whisper_here(audio) -> tuple:
    if _local["model"] is None:
        from faster_whisper import WhisperModel
        _local["model"] = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
    segments, _ = _local["model"].transcribe(audio, language=config.STT_LANGUAGE or None, beam_size=5,
                                             condition_on_previous_text=False, vad_filter=False,
                                             initial_prompt=_vocabulary())
    kept = [s for s in segments if not _noise(s.no_speech_prob, s.avg_logprob)]
    return " ".join(s.text.strip() for s in kept), min((s.avg_logprob for s in kept), default=0.0)


def hear(audio) -> tuple:
    """(words, sureness) for `audio` (16 kHz mono float32). Sureness is Whisper's average log probability for its
    least sure part, 0 (certain) and down. ("", 0.0) for silence or noise."""
    last_why["text"] = ""
    if len(audio) < RATE * 0.3:
        last_why["text"] = f"the recording was only {len(audio) / RATE:.1f} s: hold the key a moment before you start talking"
        return "", 0.0
    if not heard_speech(audio):
        last_why["text"] = (f"it was too quiet to be speech (loudest {loudest_dbfs(audio):.0f} dBFS; a normal voice is "
                            "about -30). Raise the Mac's microphone level, or speak closer")
        return "", 0.0
    audio = level_up(audio)
    if config.STT == "groq" and config.GROQ_API_KEY:
        try:
            text, sure = _groq(audio)
            return _cleaned(text), sure
        except Exception as e:                       # offline, rate limited: this Mac's Whisper still hears you
            log.warning("Groq speech to text failed, using Whisper here: %s", e)
            print(f"  (Groq couldn't transcribe that: {str(e)[:120]}. Using Whisper on this Mac.)")
    try:
        text, sure = _whisper_here(audio)
    except ImportError as e:
        raise HearingError("Whisper isn't installed here (pip install faster-whisper), and there's no Groq key") from e
    return _cleaned(text), sure


def _cleaned(text: str) -> str:
    words = _not_prompt(clean_transcript(text))
    if text.strip() and not words and not last_why["text"]:
        last_why["text"] = f"Whisper wrote {text.strip()[:60]!r}, which is what it writes for noise or a lone 'hey Jarvis'"
    elif not text.strip() and not last_why["text"]:
        last_why["text"] = "Whisper heard no words in it"
    return words


def _not_prompt(text: str) -> str:
    """"" when the words are only the expected-words prompt read back (Whisper does that on a breath)."""
    return "" if text and _norm(text) and _norm(text) in _norm(_vocabulary()) and len(_norm(text).split()) > 1 else text


def transcribe(audio) -> str:
    return hear(audio)[0]


# ---------------------------------------------------------------- cleaning what came back

_TAGS = re.compile(r"\[[^\]]*\]|\([^)]*\)|\*[^*]*\*|[♪♫]+")
# Lines Whisper makes up from silence or faint noise (learned from video subtitles).
_MADE_UP = re.compile(r"^\W*(?:(?:thanks|thank you) (?:so much )?for watching|please subscribe|(?:like and )?subscribe"
                      r"(?: to my channel)?|see you (?:in the )?next (?:video|time)|subtitles by .*|you)\W*$", re.I)
# "Hey Jarvis" and how speech to text writes it ("As always." on Dec 19).
_WAKE = r"(?:(?:hey|hi|hay|ok|okay|a|yo)[\s,.!]+)?(?:jarvis|jervis|jarvas|javis|travis|service|as always|garvis)"
_WAKE_ONLY = re.compile(rf"^\W*{_WAKE}\W*$", re.I)
_WAKE_LEAD = re.compile(rf"^\W*{_WAKE}[\s,.!:]+", re.I)


def _norm(text: str) -> str:
    s = unicodedata.normalize("NFD", (text or "").replace("’", "'").lower())
    s = "".join(" " if unicodedata.category(ch)[0] == "P" and ch not in "'-" else ch
                for ch in s if unicodedata.category(ch) != "Mn")
    return " ".join(s.split()).strip(" '-")


def collapse_repeats(text: str) -> str:
    """One copy of a phrase written out several times ("Open Chrome. Open Chrome. Open Chrome.")."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?,])\s+", (text or "").strip()) if p.strip()]
    if len(parts) < 2 or len({_norm(p) for p in parts}) != 1 or not _norm(parts[0]):
        return text
    first = parts[0].rstrip(",")
    return first if first[-1:] in ".!?" else first + "."


def clean_transcript(text: str) -> str:
    words = " ".join(_TAGS.sub(" ", text or "").split())
    if not any(unicodedata.category(ch)[0] in "LN" for ch in words):
        return ""
    words = collapse_repeats(words)
    if _MADE_UP.match(words) or _WAKE_ONLY.match(words):
        return ""
    return _WAKE_LEAD.sub("", words).strip()


_STOP_WORDS = {"stop", "stop it", "stop now", "stop that", "stop stop", "cancel", "cancel that", "cancel it", "abort",
               "halt", "never mind", "nevermind", "freeze", "be quiet", "quiet", "shut up", "enough", "ruko", "bas"}
_POLITE = re.compile(r"^(?:(?:hey|ok|okay|please|jarvis)\s+)+|(?:\s+(?:please|jarvis))+$")


def is_stop(text: str) -> bool:
    s = _POLITE.sub("", _norm(text)).strip()
    return s in _STOP_WORDS


_YES = re.compile(r"^(?:y|yes|yeah|yep|yup|yes please|sure|ok|okay|go ahead|do it|send it|confirm|haan|ha|ji haan|"
                  r"yes (?:do it|send it|go ahead|please)|yeah (?:do it|send it|go ahead|sure))$")
_NO = re.compile(r"^(?:n|no|nope|nah|don't|do not|no thanks|cancel|stop|wait|nahi|na|no don't|don't send it|"
                 r"don't do it|never mind)$")


def yes_or_no(text: str):
    """True, False, or None when the answer isn't a plain yes or no. A no word anywhere wins."""
    s = _POLITE.sub("", _norm(collapse_repeats(text))).strip()
    if not s:
        return None
    if _NO.match(s) or re.search(r"\b(?:no|not|don't|dont|cancel|stop|wait)\b", s):
        return False
    return True if _YES.match(s) else None


# ---------------------------------------------------------------- an answer that corrects the question
# Dec 22: Jarvis heard "Manvita" as "Manitha" and asked 'Type "Ok" to Manitha in WhatsApp?'. He said the right name,
# Jarvis took that as "not a yes or no", asked "Yes or no?", and his yes then went to Manitha. Now anything with real
# words in it that isn't a plain yes or no is a correction: the step is not done, and the words go back to the
# request (and it is asked about again before anything is typed or sent).

_FILLER = {"uh", "um", "umm", "hmm", "hm", "er", "erm", "ah", "eh", "huh", "what", "sorry", "pardon", "maybe",
           "repeat", "again", "come", "say", "hello", "hey", "jarvis", "please", "ok", "okay", "so", "the", "a",
           "wait", "i", "don't", "dont", "know", "not", "sure", "well", "hmmm", "huh?", "one", "sec", "second"}
_YES_WORDS = {"y", "yes", "yeah", "yep", "yup", "sure", "ok", "okay", "please", "haan", "ha", "ji", "jarvis"}
_NEGATION = re.compile(r"\b(?:no|not|don'?t|dont|cancel|stop|never|nahi|na)\b", re.I)
_NO_LEAD = re.compile(r"^\W*(?:no+|nope|nah|wrong|that'?s\s+wrong|that\s+is\s+wrong|wait|nahi|sorry)\b[\s,.!;:-]*",
                      re.I)
_YES_LEAD = re.compile(r"^\W*(?:yes|yeah|yep|ok|okay|sure)\b[\s,.!;:-]*(?:but\s+)?", re.I)
_NOT_X = re.compile(r"^not\s+[^,.;]+[,.;]+\s*", re.I)                # "not Manitha, Manvita"
_X_NOT = re.compile(r"[,;.]?\s+not\s+[^,.;]+[.!]?$", re.I)          # "Manvita, not Manitha"
_FIX_LEAD = re.compile(r"^(?:i\s+said|i\s+meant|i\s+mean|it'?s|it\s+is|its|the\s+name\s+is|name\s+is|"
                       r"(?:send|type|give)\s+it\s+to|send\s+to|to|actually|rather|instead|i\s+want)\s+", re.I)


def read_answer(text: str) -> tuple:
    """How an answer to a yes or no question reads: ("yes", ""), ("no", ""), ("fix", what to do instead, in the
    words as said) or ("unclear", "") for a sound or a filler word, which is worth asking again."""
    yn = yes_or_no(text)
    if yn is True or (yn is None and _norm(text) and set(_norm(text).split()) <= _YES_WORDS):
        return ("yes", "")                              # "yes", "yes yes", "okay sure"
    raw = " ".join(collapse_repeats(text or "").split()).strip(" \"'")
    rest, prev = raw, None
    while rest != prev:                                 # peel "no, wait, not Manitha, I said ..." off the front
        prev = rest
        rest = _NO_LEAD.sub("", rest)
        rest = _YES_LEAD.sub("", rest) if yn is None else rest
        rest = _NOT_X.sub("", rest)
        rest = _FIX_LEAD.sub("", rest)
    rest = _X_NOT.sub("", rest).strip(" ,.!?;:\"'")
    content = [w for w in _norm(rest).split() if w not in _FILLER]
    if yn is False and (not content or _NEGATION.search(rest)):
        return ("no", "")                               # "no", "no, wait", "don't send it"
    if not content:
        return ("no", "") if yn is False else ("unclear", "")
    return ("fix", rest)
