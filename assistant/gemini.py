"""Gemini, for the one thing Jarvis needs it for: seeing the screen. Streamed, the way Freefall's Gemini provider
does it (src/freefall/providers/gemini.py, https://github.com/walidboulanouar/freefall, MIT License, Copyright (c)
2026 Freefall contributors): `streamGenerateContent?alt=sse`, the key in the x-goog-api-key header, the screenshot
as an inline JPEG part before the text, thinking kept low, and one retry without thinking settings when the model
won't take them.

The key is limited (free tier), so a refusal for quota or rate is its own error, QuotaUsed, which Jarvis says in
one line instead of retrying."""
from __future__ import annotations

import base64
import json
import re
import time
from typing import Iterator, Optional

from . import config

GRID_NOTE = ("coordinates are on a 0-1000 grid over the attached screenshot: 0 0 is top-left, 1000 1000 "
             "bottom-right")


class GeminiError(RuntimeError):
    pass


class QuotaUsed(GeminiError):
    """Gemini said no for quota or rate (HTTP 429 / RESOURCE_EXHAUSTED)."""


_PAUSED = {"until": 0.0}


def available() -> bool:
    return bool(config.GEMINI_API_KEY)


def paused() -> float:
    """Seconds left before Jarvis asks Gemini again after a quota refusal (0 when it may ask)."""
    return max(0.0, _PAUSED["until"] - time.time())


def thinking(model: str) -> Optional[dict]:
    """Freefall's rule: keep thinking minimal on flash models so the screen answer comes fast and cheap."""
    m = re.search(r"gemini-(\d+)(?:\.(\d+))?", model)
    if not m:
        return None
    major = int(m.group(1))
    if major <= 2:
        return {"thinkingBudget": 0}
    if major == 3:
        return {"thinkingLevel": "minimal"}
    return {"thinkingLevel": "low"}


def payload(system: str, turns: list, model: str, max_tokens: int = 600, think: bool = True) -> dict:
    """turns: [{"role": "user"|"model", "text": str, "jpeg": bytes|None}]."""
    contents = []
    for t in turns:
        parts = []
        if t.get("jpeg"):
            parts.append({"inline_data": {"mime_type": "image/jpeg", "data": base64.b64encode(t["jpeg"]).decode()}})
        if t.get("text"):
            parts.append({"text": t["text"]})
        contents.append({"role": t.get("role", "user"), "parts": parts})
    gen = {"maxOutputTokens": max_tokens, "temperature": 0.2}
    tc = thinking(model) if think else None
    if tc:
        gen["thinkingConfig"] = tc
    return {"contents": contents, "systemInstruction": {"parts": [{"text": system}]}, "generationConfig": gen}


def _quota(status: int, text: str) -> bool:
    return status == 429 or "RESOURCE_EXHAUSTED" in text or "quota" in text.lower()


def _retry_after(text: str) -> float:
    m = re.search(r'"retryDelay"\s*:\s*"(\d+(?:\.\d+)?)s"', text)
    return float(m.group(1)) if m else 60.0


def stream(system: str, turns: list, model: str = None, max_tokens: int = 600, post=None) -> Iterator[str]:
    """Gemini's answer, piece by piece. Raises QuotaUsed or GeminiError."""
    import httpx
    if not config.GEMINI_API_KEY:
        raise GeminiError("no Gemini key: add GEMINI_API_KEY=your-key to the .env file")
    if paused():
        raise QuotaUsed(f"Gemini's limit was reached; trying again in {int(paused())} seconds")
    model = (model or config.GEMINI_MODEL).removeprefix("models/")
    url = f"{config.GEMINI_URL.rstrip('/')}/models/{model}:streamGenerateContent?alt=sse"
    headers = {"x-goog-api-key": config.GEMINI_API_KEY, "content-type": "application/json"}
    opener = post or (lambda body: httpx.stream("POST", url, json=body, headers=headers,
                                               timeout=httpx.Timeout(60, connect=10)))
    for think in (True, False):
        body = payload(system, turns, model, max_tokens, think)
        try:
            with opener(body) as r:
                if r.status_code != 200:
                    r.read()
                    text = r.text or ""
                    if _quota(r.status_code, text):
                        _PAUSED["until"] = time.time() + min(_retry_after(text), 600)
                        raise QuotaUsed("Gemini's free limit is used up for now")
                    if r.status_code == 400 and think and thinking(model):
                        continue                         # this model won't take thinking settings: once without
                    raise GeminiError(f"Gemini said {r.status_code}: {' '.join(text.split())[:200]}")
                for line in r.iter_lines():
                    if not line.startswith("data:"):
                        continue
                    try:
                        ev = json.loads(line[5:].strip())
                    except ValueError:
                        continue
                    if ev.get("error"):
                        msg = json.dumps(ev["error"])
                        if _quota(0, msg):
                            raise QuotaUsed("Gemini's free limit is used up for now")
                        raise GeminiError(msg[:200])
                    for cand in ev.get("candidates") or []:
                        for part in (cand.get("content") or {}).get("parts") or []:
                            if part.get("thought"):
                                continue
                            if part.get("text"):
                                yield part["text"]
            return
        except httpx.HTTPError as e:
            raise GeminiError(f"couldn't reach Gemini ({type(e).__name__})") from e


# ---------------------------------------------------------------- speaking (Dec 24: a Gemini voice for replies)

_TTS_PAUSED = {"until": 0.0}


def speech_paused() -> float:
    """Seconds left before Gemini's voice is tried again after its limit was reached (0 when it may be)."""
    return max(0.0, _TTS_PAUSED["until"] - time.time())


def wav_from_pcm(pcm: bytes, rate: int = 24000) -> bytes:
    """A WAV file around raw 16-bit mono PCM (what Gemini sends when it doesn't send a WAV)."""
    import struct
    return (b"RIFF" + struct.pack("<I", 36 + len(pcm)) + b"WAVEfmt " +
            struct.pack("<IHHIIHH", 16, 1, 1, rate, rate * 2, 2, 16) + b"data" + struct.pack("<I", len(pcm)) + pcm)


def speech_body(text: str, voice: str, style: str = "") -> dict:
    part = {"text": text}
    if style:
        part["speech_metadata"] = {"style": style}
    return {"contents": [{"role": "user", "parts": [part]}],
            "generationConfig": {"responseModalities": ["AUDIO"],
                                 "speechConfig": {"voiceConfig": {"prebuiltVoiceConfig": {"voiceName": voice}}}}}


def speak(text: str, voice: str = None, model: str = None, post=None) -> bytes:
    """`text` spoken by a Gemini voice, as WAV bytes. Raises QuotaUsed or GeminiError (then Jarvis uses the Mac's
    voice). The text goes to Google."""
    import base64
    import httpx
    if not config.GEMINI_API_KEY:
        raise GeminiError("no Gemini key")
    if speech_paused():
        raise QuotaUsed(f"Gemini's voice limit was reached; trying again in {int(speech_paused())} seconds")
    model = (model or config.GEMINI_TTS_MODEL).removeprefix("models/")
    voice = voice or config.GEMINI_TTS_VOICE or config.LIVE_VOICE or "Sulafat"
    url = f"{config.GEMINI_URL.rstrip('/')}/models/{model}:generateContent"
    headers = {"x-goog-api-key": config.GEMINI_API_KEY, "content-type": "application/json"}
    send = post or (lambda body: httpx.post(url, json=body, headers=headers, timeout=httpx.Timeout(20, connect=5)))
    body = speech_body(text, voice, config.GEMINI_TTS_STYLE)
    try:
        r = send(body)
        if r.status_code == 400 and "speech_metadata" in (r.text or ""):
            body["contents"][0]["parts"][0].pop("speech_metadata", None)      # a model that takes no style
            r = send(body)
    except httpx.HTTPError as e:
        raise GeminiError(f"couldn't reach Gemini ({type(e).__name__})") from e
    if r.status_code != 200:
        text_ = r.text or ""
        if _quota(r.status_code, text_):
            _TTS_PAUSED["until"] = time.time() + min(_retry_after(text_), 600)
            raise QuotaUsed("Gemini's voice limit is used up for now")
        raise GeminiError(f"Gemini's voice said {r.status_code}: {' '.join(text_.split())[:200]}")
    try:
        data = r.json()["candidates"][0]["content"]["parts"][0]["inlineData"]["data"]
    except (ValueError, KeyError, IndexError, TypeError) as e:
        raise GeminiError("Gemini's voice sent no sound") from e
    audio = base64.b64decode(data)
    if not audio:
        raise GeminiError("Gemini's voice sent no sound")
    return audio if audio[:4] == b"RIFF" else wav_from_pcm(audio)
