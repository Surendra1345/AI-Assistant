"""The microphone, open only while the push-to-talk key is held (and a quarter second after, for the last word)."""
from __future__ import annotations

import threading
import time

from . import config

RATE = 16000


class Recorder:
    def __init__(self, sd=None):
        self._sd = sd
        self._stream = None
        self._blocks: list = []
        self._lock = threading.Lock()
        self.error = ""

    def _device(self):
        d = config.MIC_DEVICE.strip()
        return int(d) if d.isdigit() else (d or None)

    def start(self) -> bool:
        """Start recording. False (with self.error) when the microphone can't be opened."""
        import numpy as np
        sd = self._sd
        if sd is None:
            import sounddevice as sd
            self._sd = sd
        with self._lock:
            if self._stream is not None:
                return True
            self._blocks = []

            def on_audio(indata, frames, when, status):
                self._blocks.append(np.copy(indata[:, 0]))
            try:
                self._stream = sd.InputStream(samplerate=RATE, channels=1, dtype="float32", blocksize=800,
                                              device=self._device(), callback=on_audio)
                self._stream.start()
            except Exception as e:
                self._stream = None
                self.error = f"{type(e).__name__}: {str(e)[:160]}"
                return False
        return True

    def stop(self, tail: float = 0.25):
        """Stop and return what was recorded (16 kHz mono float32)."""
        import numpy as np
        time.sleep(tail)
        with self._lock:
            stream, self._stream = self._stream, None
            blocks, self._blocks = self._blocks, []
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        return np.concatenate(blocks).astype("float32") if blocks else np.zeros(0, dtype="float32")
