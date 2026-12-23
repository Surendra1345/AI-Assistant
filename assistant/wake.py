"""Hands-free: say "hey Jarvis" instead of holding the key (WAKE_WORD=1).

The wake word is caught on this Mac by openWakeWord's "hey Jarvis" model (open source, Apache 2.0, runs on the CPU;
`pip install openwakeword`). Nothing is sent anywhere to listen for it: the microphone's sound goes to the model in
memory and is dropped. Only after the wake word is the next thing you say recorded, until you pause, and sent to speech
to text like a key press.

Talking over Jarvis (barge-in): saying "hey Jarvis" while Jarvis talks, or while a job runs, stops it at once, the
same as pressing the key, and it listens. Without headphones the bar is raised while Jarvis talks (WAKE_THRESHOLD_TALKING)
so its own voice doesn't trigger it.

    Endpointer   decides when a hands-free request is over: speech, then WAKE_SILENCE seconds of quiet (or
                 WAKE_MAX_SECONDS in all, or nothing said within WAKE_START_SECONDS)
    WakeWord     feeds the mic's blocks to the model in 80 ms frames and calls on_wake() when it's heard
"""
from __future__ import annotations

import logging
import math
import subprocess
import time
from typing import Callable, Optional

from . import config, macos

log = logging.getLogger("wake")
RATE = 16000
FRAME = 1280                         # 80 ms: what openWakeWord takes at a time


def _dbfs(block) -> float:
    import numpy as np
    if len(block) == 0:
        return -120.0
    rms = float(np.sqrt(np.mean(np.square(block, dtype="float64"))))
    return 20 * math.log10(rms) if rms > 0 else -120.0


class Endpointer:
    """Feed it the blocks recorded after the wake word; it says when the request is over.

    Speech is a block well above the room's own noise (measured from the quietest recent blocks) and above
    WAKE_SPEECH_DBFS. The request ends after WAKE_SILENCE seconds of quiet once speech started."""

    def __init__(self, rate: int = RATE):
        self.rate = rate
        self.heard = 0.0              # seconds of speech
        self.quiet = 0.0              # seconds of quiet since the last speech
        self.total = 0.0
        self._levels: list = []

    def floor(self) -> float:
        if not self._levels:
            return -70.0
        quiet = sorted(self._levels)[: max(1, len(self._levels) // 5)]
        return sum(quiet) / len(quiet)

    def feed(self, block) -> Optional[str]:
        """None while listening; "done" when the request is over; "nothing" when nothing was said."""
        secs = len(block) / self.rate
        level = _dbfs(block)
        self._levels = (self._levels + [level])[-100:]
        self.total += secs
        # The room's noise, from the quietest recent blocks; a loud room counts as at most -50 dBFS, so steady
        # talking (which fills the recent blocks) is never taken for the room itself.
        speech = level > max(config.WAKE_SPEECH_DBFS, min(self.floor(), -50.0) + 10)
        if speech:
            self.heard += secs
            self.quiet = 0.0
        elif self.heard:
            self.quiet += secs
        if self.heard >= 0.2 and self.quiet >= config.WAKE_SILENCE:
            return "done"
        if self.total >= config.WAKE_MAX_SECONDS:
            return "done" if self.heard >= 0.2 else "nothing"
        if not self.heard and self.total >= config.WAKE_START_SECONDS:
            return "nothing"
        return None


def load_model():
    """openWakeWord's "hey Jarvis" model, from whichever version is installed. Returns a function frame -> score."""
    import openwakeword
    from openwakeword.model import Model
    model = None
    try:                                                  # 0.5 and later: models are downloaded once
        from openwakeword.utils import download_models
        download_models(model_names=[config.WAKE_MODEL])
        model = Model(wakeword_models=[config.WAKE_MODEL], inference_framework="onnx")
    except ImportError:                                   # 0.4: the models come with the package
        paths = [p for p in openwakeword.get_pretrained_model_paths() if config.WAKE_MODEL in p]
        if not paths:
            raise RuntimeError(f"openWakeWord has no {config.WAKE_MODEL!r} model")
        model = Model(wakeword_model_paths=paths)

    def score(frame) -> float:
        out = model.predict(frame)
        return max((v for k, v in out.items() if "jarvis" in k or config.WAKE_MODEL in k), default=0.0)
    return score


def chime():
    """A short sound so he knows Jarvis is listening (the Mac's own Tink)."""
    if macos.IS_MAC and config.WAKE_CHIME:
        try:
            subprocess.Popen(["afplay", "/System/Library/Sounds/Tink.aiff"], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
        except Exception:
            pass


class WakeWord:
    """Listens to the mic's blocks for "hey Jarvis". score: frame (int16, 1280 samples) -> 0..1, for tests;
    talking: tells whether Jarvis is talking now (the bar is higher then)."""

    def __init__(self, on_wake: Callable[[], None], score: Callable = None, talking: Callable[[], bool] = None,
                 clock=time.monotonic):
        self.on_wake = on_wake
        self.score = score
        self.talking = talking or (lambda: False)
        self.clock = clock
        self.paused = False           # while a request is being recorded, the wake word isn't listened for
        self._buf = None
        self._last = -1e9
        self.error = ""

    def start(self) -> bool:
        if self.score is None:
            try:
                self.score = load_model()
            except ImportError:
                self.error = "the wake word needs openWakeWord: run  pip install openwakeword  in the Jarvis folder"
                return False
            except Exception as e:
                self.error = f"the wake word model didn't load ({type(e).__name__}: {str(e)[:120]})"
                return False
        return True

    def feed(self, block):
        """One mic block (float32). Called from the mic's thread."""
        import numpy as np
        if self.score is None:
            return
        pcm = (np.clip(block, -1.0, 1.0) * 32767).astype(np.int16)
        self._buf = pcm if self._buf is None else np.concatenate([self._buf, pcm])
        while self._buf is not None and len(self._buf) >= FRAME:
            frame, self._buf = self._buf[:FRAME], self._buf[FRAME:]
            s = self.score(frame)
            if self.paused:
                continue
            bar = config.WAKE_THRESHOLD_TALKING if self.talking() else config.WAKE_THRESHOLD
            if s >= bar and self.clock() - self._last >= config.WAKE_COOLDOWN:
                self._last = self.clock()
                log.info("wake word heard (%.2f)", s)
                self.on_wake()
