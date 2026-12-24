"""The microphone.

Dec 22: 4 of about 10 key presses recorded 0.0 to 0.2 s and gave no words. The old recorder opened a new microphone
stream on every press, and on a Mac that can take longer than a quick press (longer still with AirPods, which switch
mode when a mic opens), so the words were said before the stream was listening.

Now the stream is opened once, when Jarvis starts, and stays open (MIC_WARM=1, the default). Between presses only the
last MIC_PREROLL seconds are kept in memory and thrown away as new sound comes in; nothing is saved or sent. When the
key goes down, that short stretch from just before the press is kept too, so the first word isn't clipped. macOS shows
its orange microphone dot while Jarvis runs because of this; MIC_WARM=0 goes back to opening the mic per press.

A stream that stops delivering sound (a device unplugged, AirPods connected) is opened again on the next press.
Every press is measured (`Recorder.last`): how long the key was held, how much sound came back and how long the first
sound took, so a log shows at once whether a press was too short or the mic was late.
"""
from __future__ import annotations

import collections
import logging
import threading
import time

from . import config

log = logging.getLogger("mic")
RATE = 16000
BLOCK = 800                      # 50 ms


class Recorder:
    def __init__(self, sd=None, warm: bool = None, clock=time.monotonic):
        self._sd = sd
        self._stream = None
        self._lock = threading.Lock()
        self._recording = False
        self._blocks: list = []
        self._pre: collections.deque = collections.deque()
        self._pre_len = 0
        self._last_audio = 0.0
        self._down_at = 0.0
        self._first_at = 0.0
        self._clock = clock
        self.warm = config.MIC_WARM if warm is None else warm
        self.listeners: list = []                 # fn(block) for every block, held or not (the wake word, later)
        self.error = ""
        self.last: dict = {}                      # the last press: held, recorded, first_ms, reopened

    # ------------------------------------------------------------ the stream

    def _device(self):
        d = config.MIC_DEVICE.strip()
        return int(d) if d.isdigit() else (d or None)

    def _module(self):
        if self._sd is None:
            import sounddevice as sd
            self._sd = sd
        return self._sd

    def _on_audio(self, indata, frames, when, status):
        import numpy as np
        block = np.copy(indata[:, 0])
        now = self._clock()
        self._last_audio = now
        if self._recording:
            if not self._first_at:
                self._first_at = now
            self._blocks.append(block)
        else:
            self._pre.append(block)
            self._pre_len += len(block)
            keep = int(RATE * max(0.0, config.MIC_PREROLL, config.WAKE_PREROLL if self.listeners else 0.0))
            while self._pre and self._pre_len - len(self._pre[0]) >= keep:
                self._pre_len -= len(self._pre.popleft())
        for fn in list(self.listeners):
            try:
                fn(block)
            except Exception:
                log.exception("mic listener failed")

    def _open(self) -> bool:
        sd = self._module()
        try:
            stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=BLOCK,
                                    device=self._device(), callback=self._on_audio)
            stream.start()
        except Exception as e:
            self.error = f"{type(e).__name__}: {str(e)[:160]}"
            log.warning("mic didn't open: %s", self.error)
            return False
        self._stream = stream
        self._last_audio = self._clock()
        self.error = ""
        return True

    def _close(self):
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass

    def healthy(self) -> bool:
        """The stream is open and sound arrived within the last second."""
        return self._stream is not None and self._clock() - self._last_audio < 1.0

    def reopen(self) -> bool:
        """Close and open the stream again, after refreshing the list of devices (a new default mic is only seen
        after a refresh)."""
        with self._lock:
            self._close()
            sd = self._module()
            try:
                sd._terminate()
                sd._initialize()
            except Exception:
                pass
            return self._open()

    def open(self) -> bool:
        """Open the stream now (warm mode does this at start). False with self.error when it can't."""
        with self._lock:
            return True if self._stream is not None else self._open()

    def close(self):
        with self._lock:
            self._close()

    # ------------------------------------------------------------ a press

    def start(self, preroll: float = None) -> bool:
        """Start recording, with the last `preroll` seconds from before (MIC_PREROLL unless given). False (with
        self.error) when the microphone can't be opened."""
        reopened = False
        if self.warm and self._stream is not None and not self.healthy():
            log.info("mic stream gave no sound for %.1f s: opening it again", self._clock() - self._last_audio)
            reopened = self.reopen()
            if not reopened:
                return False
        with self._lock:
            if self._recording:
                return True
            if self._stream is None and not self._open():
                return False
            self._down_at = self._clock()
            self._first_at = 0.0
            self._blocks = self._before(config.MIC_PREROLL if preroll is None else preroll) if self.warm else []
            self._pre.clear()
            self._pre_len = 0
            self._recording = True
        self.last = {"reopened": reopened}
        return True

    def _before(self, seconds: float) -> list:
        want, got, out = int(RATE * max(0.0, seconds)), 0, []
        for block in reversed(self._pre):
            if got >= want:
                break
            out.append(block)
            got += len(block)
        return out[::-1]

    def recording(self) -> bool:
        return self._recording

    def now(self) -> float:
        """This recorder's clock, for marking when the key came up."""
        return self._clock()

    def stop(self, tail: float = 0.25, up_at: float = None):
        """Stop and return what was recorded (16 kHz mono float32). up_at: when the key came up (now unless given),
        so "held" is the real press even when the press is handled later."""
        import numpy as np
        up_at = self._clock() if up_at is None else up_at
        time.sleep(tail)
        with self._lock:
            self._recording = False
            blocks, self._blocks = self._blocks, []
            if not self.warm:
                self._close()
        audio = np.concatenate(blocks).astype("float32") if blocks else np.zeros(0, dtype="float32")
        self.last.update(held=max(0.0, up_at - self._down_at), recorded=len(audio) / RATE,
                         first_ms=(self._first_at - self._down_at) * 1000 if self._first_at else None)
        log.info("press: held %.2f s, recorded %.2f s, first sound after %s ms%s", self.last["held"],
                 self.last["recorded"], "never" if self.last["first_ms"] is None else f"{self.last['first_ms']:.0f}",
                 " (mic reopened)" if self.last.get("reopened") else "")
        return audio

    def why_empty(self, audio) -> tuple:
        """(why, skip) for this press, from how it was recorded. skip: don't send it to speech to text at all (a tap,
        or no sound came). why without skip: the recording is short of the press, said if no words come back.
        ("", False) when the recording looks fine (then the words are up to speech to text)."""
        import numpy as np
        held, got = self.last.get("held", 0.0), self.last.get("recorded", 0.0)
        if held < config.MIN_PRESS:
            return f"a quick tap ({held:.1f} s), not a request: hold the key the whole time you talk", True
        if self.last.get("first_ms") is None:
            self.reopen()
            return (f"the microphone sent no sound while you held the key {held:.1f} s, so I opened it again. "
                    "Try once more"), True
        if len(audio) and not np.any(audio):
            self.reopen()
            return ("the microphone sent only digital silence (often a device switch), so I opened it again. "
                    "Try once more"), True
        if got + 0.3 < held:
            return (f"the microphone started late: {got:.1f} s of sound for {held:.1f} s held. Next time start a moment "
                    "after pressing"), False
        return "", False
