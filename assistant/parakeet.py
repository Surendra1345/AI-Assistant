"""Parakeet: NVIDIA's open speech model, run on this Mac's CPU. A second way to hear you, beside Whisper.

    STT_ENGINE=parakeet              use it (Whisper stays as the fallback if Parakeet can't run)
    python -m assistant --get-parakeet    download it once (about 670 MB), checked file by file
    python -m assistant --hearing-test    compare it with the Whisper models on your own voice

Parakeet TDT 0.6B v3 (int8) is faster than Whisper small on a CPU and doesn't invent words on silence the way
Whisper can. It needs the onnx-asr package (Python 3.11 or newer; it's in requirements.txt) and the model files.
Audio never leaves the Mac: only the model files are downloaded, from Hugging Face, pinned to one revision and
checked against the SHA-256 hashes below, so a broken or altered download is never used.

The model choice, the pinned revision and hashes, and the download-and-verify approach come from Freefall's
src/freefall/audio/local_speech.py, https://github.com/walidboulanouar/freefall:

    MIT License, Copyright (c) 2026 Freefall contributors. Permission is hereby granted, free of charge, to any
    person obtaining a copy of this software and associated documentation files (the "Software"), to deal in the
    Software without restriction, including without limitation the rights to use, copy, modify, merge, publish,
    distribute, sublicense, and/or sell copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions: The above copyright notice and this permission
    notice shall be included in all copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED
    "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED.
"""
from __future__ import annotations

import hashlib
import importlib.util
import logging
import os
import sys
import tempfile
import threading
from pathlib import Path

from . import config

log = logging.getLogger("parakeet")

RATE = 16_000
THREADS = 4          # Freefall measured more threads as slower for Parakeet
CHUNK = 1 << 20

NAME = "parakeet-tdt-0.6b-v3 (int8)"
FOLDER = "parakeet-tdt-0.6b-v3-int8"
REPO = "istupakov/parakeet-tdt-0.6b-v3-onnx"
REVISION = "36f28a2de19134f6ff12d6fe9da639041b92ae7f"
KIND = "nemo-conformer-tdt"          # onnx-asr's model type
VARIANT = "int8"
FILES = {   # saved name: (bytes, sha256)
    "config.json": (131, "7bca5613d27a6afbd685bc7fed04a216e75370c5e62db1d14dbd97bbdc8b29cd"),
    "vocab.txt": (93939, "d58544679ea4bc6ac563d1f545eb7d474bd6cfa467f0a6e2c1dc1c7d37e3c35d"),
    "decoder_joint-model.int8.onnx": (18202004, "eea7483ee3d1a30375daedc8ed83e3960c91b098812127a0d99d1c8977667a70"),
    "encoder-model.int8.onnx": (652183999, "6139d2fa7e1b086097b277c7149725edbab89cc7c7ae64b23c741be4055aff09"),
}
SIZE_MB = round(sum(size for size, _ in FILES.values()) / 1e6)


class Unavailable(RuntimeError):
    """Parakeet can't run here. The message says why and what to do (for the user)."""


def model_dir() -> Path:
    return Path(os.environ.get("PARAKEET_DIR", str(config.HOME / "models" / FOLDER))).expanduser()


def runtime_problem() -> str | None:
    if sys.version_info < (3, 11):
        return (f"Parakeet needs Python 3.11 or newer and Jarvis runs on {sys.version_info[0]}.{sys.version_info[1]}. "
                "Install Python 3.12 (brew install python@3.12), delete the .venv folder, and run ./setup.sh again")
    missing = [m for m in ("onnx_asr", "onnxruntime", "numpy") if importlib.util.find_spec(m) is None]
    if missing:
        return ("the onnx-asr package isn't installed. In the Jarvis folder run: "
                "source .venv/bin/activate && pip install -r requirements.txt")
    return None


def installed() -> bool:
    """Sizes only: the hashes were checked when the files were written (a file only gets its name once it matched)."""
    folder = model_dir()
    return all((folder / n).is_file() and (folder / n).stat().st_size == size for n, (size, _) in FILES.items())


def problem() -> str | None:
    """Why Parakeet can't run right now and what to do about it, or None."""
    why = runtime_problem()
    if why:
        return why
    if not installed():
        return f"the Parakeet model isn't downloaded yet (about {SIZE_MB} MB). Run: python -m assistant --get-parakeet"
    return None


def install(progress=lambda fraction: None, http=None) -> Path:
    """Download the model files, each checked against its SHA-256. Files already there and correct are kept.
    A file appears under its real name only after its hash matched, so a stopped download never looks installed."""
    import httpx
    folder = model_dir()
    try:
        folder.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        raise Unavailable(f"can't create the model folder {folder}: {e.strerror or e}") from e
    total = sum(size for size, _ in FILES.values())
    done = 0
    client = http or httpx.Client(follow_redirects=True, timeout=httpx.Timeout(30.0))
    try:
        for name, (size, sha) in FILES.items():
            target = folder / name
            if target.is_file() and target.stat().st_size == size and _sha256(target) == sha:
                done += size
                progress(done / total)
                continue
            url = f"https://huggingface.co/{REPO}/resolve/{REVISION}/{name}"
            try:
                with client.stream("GET", url) as resp:
                    resp.raise_for_status()
                    ok = _save(resp.iter_bytes(CHUNK), target, size, sha, lambda got, d=done: progress((d + got) / total))
            except httpx.HTTPError as e:
                raise Unavailable(f"the download failed ({type(e).__name__}). Check the internet connection and try again") from e
            if not ok:
                raise Unavailable(f"the downloaded {name} isn't the expected file (its checksum didn't match). Try again")
            done += size
    except OSError as e:
        raise Unavailable(f"can't save the model: {e.strerror or e}") from e
    finally:
        if http is None:
            client.close()
    return folder


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _save(chunks, target: Path, size: int, sha: str, progress) -> bool:
    digest, got = hashlib.sha256(), 0
    fd, tmp = tempfile.mkstemp(prefix=f"{target.name}.", suffix=".part", dir=target.parent)
    part = Path(tmp)
    try:
        with os.fdopen(fd, "wb") as f:
            for chunk in chunks:
                got += len(chunk)
                if got > size:
                    return False
                f.write(chunk)
                digest.update(chunk)
                progress(got)
        if got != size or digest.hexdigest() != sha:
            return False
        part.replace(target)
        return True
    finally:
        part.unlink(missing_ok=True)


class Model:
    def __init__(self):
        import onnx_asr
        import onnxruntime as ort
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(THREADS, os.cpu_count() or 1)
        opts.log_severity_level = 3
        asr = onnx_asr.load_model(KIND, str(model_dir()), quantization=VARIANT, sess_options=opts,
                                  providers=["CPUExecutionProvider"])
        # with_timestamps() also gives each token's log-probability: their average is the confidence, on roughly the
        # same scale as Whisper's (0 = certain, -1 = unsure), so the follow-up and "did you say" checks still work.
        try:
            self.asr, self.scored = asr.with_timestamps(), True
        except Exception:
            self.asr, self.scored = asr, False

    def transcribe(self, audio) -> tuple[str, float]:
        import numpy as np
        wave = np.asarray(audio, dtype=np.float32).reshape(-1)
        if len(wave) < RATE // 10:
            return "", -9.0
        result = self.asr.recognize(wave, sample_rate=RATE)
        if not self.scored:
            text = str(result).strip()
            return text, (-0.3 if text else -9.0)
        text = (getattr(result, "text", "") or "").strip()
        probs = [p for p in (getattr(result, "logprobs", None) or []) if p is not None]
        if not text:
            return "", -9.0
        return text, (float(sum(probs) / len(probs)) if probs else -0.3)


_model: Model | None = None
_lock = threading.Lock()      # one load, and one recording at a time


def load() -> Model:
    """The loaded model (loads it the first time, a few seconds). Raises Unavailable with the reason."""
    global _model
    with _lock:
        if _model is None:
            why = problem()
            if why:
                raise Unavailable(why)
            try:
                _model = Model()
            except Exception as e:
                raise Unavailable(f"the Parakeet model wouldn't load ({type(e).__name__}: {str(e)[:160]})") from e
        return _model


def transcribe(audio) -> tuple[str, float]:
    """(text, confidence) for 16 kHz mono float32 audio. Raises Unavailable when Parakeet can't run."""
    model = load()
    with _lock:
        return model.transcribe(audio)


def preload():
    """Load it in the background at start, so your first request doesn't wait for it."""
    if problem() is None:
        threading.Thread(target=lambda: _quiet(load), daemon=True, name="parakeet load").start()


def _quiet(fn):
    try:
        fn()
    except Exception as e:
        log.warning("Parakeet preload failed: %s", e)


def main() -> int:
    """python -m assistant --get-parakeet"""
    why = runtime_problem()
    if why:
        print(f"Parakeet can't run yet: {why}.")
        return 1
    if installed():
        print(f"Parakeet is already downloaded in {model_dir()}.")
    else:
        print(f"Downloading {NAME}, about {SIZE_MB} MB, into {model_dir()} ...")
        last = [-1]

        def show(fraction):
            pct = int(fraction * 100)
            if pct != last[0] and pct % 5 == 0:
                last[0] = pct
                print(f"  {pct}%", flush=True)
        try:
            install(show)
        except Unavailable as e:
            print(f"Couldn't download it: {e}.")
            return 1
        print("Downloaded and checked.")
    print("To use it, put this line in your .env file and restart Jarvis:\n    STT_ENGINE=parakeet\n"
          "To compare it with Whisper on your own voice first: python -m assistant --hearing-test")
    return 0
