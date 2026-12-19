"""Voice layer, all local: wake word -> record -> Whisper speech-to-text; Piper (or macOS `say`) for speech out.
You can interrupt it: start talking while it speaks and it stops and listens."""
import difflib
import logging
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import threading
import time
import wave
from concurrent.futures import ThreadPoolExecutor

from datetime import datetime

from . import config, guard, macos, store
from .micdiag import speech_level


log = logging.getLogger("voice")


# Words Whisper should expect. Given as its "initial prompt", they make it far likelier to write "WhatsApp" rather than
# "what's up", "careers" rather than "carriers", and your contacts' names as you spell them. Add your own (names,
# companies, places) with WHISPER_HINTS in .env, comma separated; names you message are added as you go.
_BASE_HINTS = ("Open Chrome and search for jobs and careers. Send a WhatsApp message to Ramya. Open Spotify, YouTube, "
               "Gmail, LinkedIn, Safari, Finder. Set a timer. What's the weather? Yes, go ahead.")
_learned_hints: list = []


def add_hint(word: str):
    w = " ".join((word or "").split())[:40]
    if w and w.lower() not in (x.lower() for x in _learned_hints) and w.lower() not in _BASE_HINTS.lower():
        _learned_hints.append(w)
        del _learned_hints[:-20]


def hints_prompt() -> str:
    extra = [h.strip() for h in (config.WHISPER_HINTS or "").split(",") if h.strip()] + _learned_hints
    return (_BASE_HINTS + (" " + ", ".join(extra[:30]) + "." if extra else ""))[:600]


def _norm_words(text: str) -> str:
    return re.sub(r"[^a-z0-9 ]+", "", (text or "").lower()).strip()


def looks_repeated(text: str, min_times: int = 2) -> bool:
    """Whisper's tell-tale on noise: one phrase over and over ("i'm getting my mouth wet. i'm getting my mouth wet.",
    "no. no. no. no. no. no."). A phrase of 3+ words said twice, or any phrase min_times+ times (a short "no no" or
    "okay okay okay" is how people really talk, so short ones need 4 by default)."""
    parts = [p for p in (_norm_words(x) for x in re.split(r"[.!?,]+", text or "")) if p]
    if len(parts) < 2 or len(set(parts)) != 1:
        return False
    return len(parts) >= max(min_times, 4) or (len(parts[0].split()) >= 3 and len(parts) >= min_times)

# "Hey Jarvis" said on its own, and how Whisper writes it on a quiet or Bluetooth mic.
_WAKE_ONLY = re.compile(r"^\W*(?:(?:hey|hi|hay|a|ok|okay|yo)\W+)?(?:jarvis|jervis|jarvas|jarvi|javis|travis|service|"
                        r"as always|always|harvest|garvis|nervous)\W*$", re.I)

# Lines Whisper makes up from silence or faint noise (it learned them from video subtitles).
_MADE_UP = re.compile(r"^\W*(?:(?:thanks|thank you) (?:so much )?for watching|please subscribe|(?:like and )?subscribe(?: to my channel)?|"
                      r"see you (?:in the )?next (?:video|time)|subtitles by .*)\W*$", re.I)


def collapse_repeats(text: str) -> str:
    """One copy of a phrase Whisper wrote out several times ("Open Chrome. Open Chrome. Open Chrome." -> "Open
    Chrome."), for push to talk, where holding the shortcut already says someone was talking. Anything else as is."""
    parts = [p.strip() for p in re.split(r"(?<=[.!?,])\s+", (text or "").strip()) if p.strip()]
    if len(parts) < 2 or len({_norm_words(p) for p in parts}) != 1 or not _norm_words(parts[0]):
        return text
    first = parts[0].rstrip(",")
    return first if first[-1:] in ".!?" else first + "."


class Voice:
    def __init__(self):
        self._stt = None
        self._wake = None
        self._speak_lock = threading.Lock()
        # Only one thing may actually have the microphone open at a time. With REMOTE_ACCESS on,
        # a background thread keeps calling record()/wait_for_wake() independently of the main
        # thread's speak() (whose barge-in detection also opens an input stream) - without this,
        # both could open a stream on the same device at once. record()/wait_for_wake() wait for
        # it (they must capture what you said); speak()'s barge-in listening skips itself for that
        # utterance rather than block your assistant's own reply on someone else's recording.
        self._mic_lock = threading.Lock()
        # Set while confirm() asks for a yes/no. Anything else that is waiting on the mic (the
        # wake-word loop, or a recording nobody has started speaking into yet) gives the mic up at
        # once, so the yes/no is heard instead of both sides waiting on each other forever.
        self._listen_paused = threading.Event()
        self._sd = None
        self.last_rms = 0.0
        self.last_active = 0.0   # when we last spoke/heard a command: follow-ups need no wake word
        self._piper = None
        self._piper_failed = False
        self.barged = False      # True when the user talked over the assistant
        self.barge_audio = None  # the start of what they said
        self.barge_text = None   # what they said while we were paused (already transcribed)
        self.speaking = False     # True while we are talking
        self.stop_requested = False  # Enter pressed while talking: stop at once
        self.ptt_until = 0.0     # pressing Enter = 'I'm talking to you now': no wake word needed for a few seconds
        self._ptt_thread = None
        # While confirm() asks for a yes/no, a line typed in the terminal ("y", "yes", "n") is the answer, as in
        # Freefall's [y/N] prompt. Only lines typed after the question count.
        self._typed_wanted = threading.Event()
        self._typed_answer = None
        self._typed_request = None   # words typed in the terminal outside an approval: the next request
        self.last_unclear = False    # the last approval question heard nothing clear (not a no)
        self.last_spoken = ""    # what we last said out loud (to recognise our own voice coming back through the mic)
        self.spoke_end = 0.0
        self.speaking_text = ""  # what we are saying right now (to recognise our own voice in the mic)
        self.follow_until = 0.0  # after a question from us: accept the answer without the wake word until then
        self.last_conf = 0.0     # Whisper's confidence in the last transcript (avg log-prob)
        self.visualizer = None   # optional Visualizer: fed mic/speech levels so the crystal ring reacts
        # What the last record()/transcribe() saw, so a recording that was heard but thrown away can say why
        # instead of the loop silently printing "still listening" again.
        self.last_noise = 0.0        # room noise level measured before you spoke
        self.last_threshold = 0.0    # level a sound had to pass to count as you starting to talk
        self.last_miss = 0.0         # loudest sound in a recording that timed out with nobody speaking
        self.last_drop = ""          # why transcribe() returned no words for audio that had sound in it
        self.last_doubtful = False   # the last transcript looked like Whisper repeating itself ("okay. okay. okay. okay.")
        self._last_confirm = ("", 0.0)   # the last approval asked out loud, and when
        self._quiet_hint_at = 0.0
        self._faint_told = False     # said once this run that your voice reaches the mic very faintly
        self.quiet_floor = 0.0       # learned this session: you speak more quietly than the usual bar (0 = not yet)
        self._lowered = None         # (how loud you were, the old bar, the new bar) to say once
        self._last_prompt = None     # the listening line last printed (printed again only when it changes)
        self.last_level = 0.0        # typical level of the last recording (to suggest a MIC_THRESHOLD for a noisy room)
        self._noise_at, self._noise_count = 0.0, 0
        self._playing = None         # the afplay/say process speaking right now (stopped on shutdown)
        self._echo = None            # macOS echo cancellation (macaudio.EchoFree), started on first speak()
        # Push to talk (hotkey.py): hold PTT_KEY and talk. ptt_mode is "off", "on" (as well as the wake word) or
        # "only" (the mic is open only while it's held); it drops back to "off" if the shortcut can't be watched.
        self.ptt_mode = config.PUSH_TO_TALK if config.PUSH_TO_TALK in ("on", "only") else "off"
        self.ptt_held = threading.Event()   # the shortcut is down right now
        self._ptt_pressed_at = 0.0          # when it was last pressed (a quick press still counts once)
        self._ptt_used_at = 0.0             # when a press was last turned into a recording
        self._hotkey = None
        self.ptt_display = config.PTT_KEY or "Control+Space"
        from collections import deque
        self._recent = deque(maxlen=8)      # (time, float32 block) the mic heard last: the start of a push-to-talk request
        # Which model writes down what you said: "whisper" or "parakeet" (falls back to whisper if Parakeet can't run).
        self.stt_engine = "parakeet" if config.STT_ENGINE == "parakeet" else "whisper"
        self.echo_free = False       # True while a reply is played through it (the mic then hears you, not us)
        if macos.IS_MAC and config.ECHO_CANCEL not in ("0", "false", "off"):
            self._echo_helper()      # start building/starting it now, so it's ready by the first real answer

    # ---- lazy loading keeps startup fast and memory low
    def _audio(self):
        if self._sd is None:
            import sounddevice as sd
            self._sd = sd
        return self._sd

    def input_device(self):
        """Pick the mic: explicit INPUT_DEVICE, else the built-in MacBook mic, else the system default."""
        sd = self._audio()
        try:  # PortAudio caches the device list; refresh so headphones connected later are noticed
            sd._terminate()
            sd._initialize()
        except Exception:
            pass
        want = config.INPUT_DEVICE.strip()
        devs = [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
        if want.isdigit():
            return int(want)
        if want and want.lower() != "auto":
            for i, n in devs:
                if want.lower() in n.lower():
                    return i
        for i, n in devs:
            if "macbook" in n.lower() or "built-in" in n.lower():
                return i
        return None

    def using_speakers(self) -> bool:
        """True when sound comes out of the laptop's own speakers (the mic then hears everything we say)."""
        try:
            name = str(self._audio().query_devices(kind="output")["name"]).lower()
        except Exception:
            return True
        return any(k in name for k in ("speaker", "macbook", "built-in", "imac", "display"))

    def barge_enabled(self) -> bool:
        """Talking over it stops it. On by default with the laptop speakers too: when the mic hears something
        that isn't the expected echo of our own voice, playback is PAUSED (so the speakers go quiet) and only
        what's heard during the pause is transcribed. If that turns out to be our own words, or nothing, the
        sentence carries on where it was; only real words from you stop it. BARGE_IN=0 turns it off."""
        return config.BARGE_IN not in ("0", "false", "off")

    def followup_seconds(self) -> int:
        if config.FOLLOWUP_SECONDS >= 0:
            return config.FOLLOWUP_SECONDS
        return 120   # a conversation stays open until 2 minutes of quiet; "thanks" or "goodbye" closes it

    def _load_stt(self):
        if self._stt is None:
            from faster_whisper import WhisperModel
            try:   # CTranslate2 prints a "try device=mps" tip on every start: it's opt-in here (see below)
                import ctranslate2
                ctranslate2.set_log_level(logging.ERROR)
            except Exception:
                pass
            self._stt = None
            # Only on request: CTranslate2's Apple GPU backend is experimental, and when it misbehaves it
            # gives back no words at all, which looked exactly like "it's listening but not hearing me".
            if config.WHISPER_DEVICE == "mps":
                try:
                    self._stt = WhisperModel(config.WHISPER_MODEL, device="mps", compute_type="float16")
                    self._stt_dev = "mps"
                except Exception:
                    self._stt = None                      # older build: use the CPU (transcribe() also falls back if the GPU errors)
            if self._stt is None:
                self._stt = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
                self._stt_dev = "cpu"
        return self._stt

    def _load_wake(self):
        if self._wake is None:
            from openwakeword.model import Model
            self._wake = Model(wakeword_models=[config.WAKE_WORD], inference_framework="onnx")
        return self._wake

    # ---- listening
    @staticmethod
    def _boost(x, recent_peak: float):
        """Lift a quiet mic toward a healthy level (max 20x) with noise floor subtraction."""
        import numpy as np
        if recent_peak <= 0 or recent_peak > 8000:
            return x
        gain = min(10000 / recent_peak, 20.0)   # more conservative: 20x not 40x
        x_float = x.astype("float32") * gain
        x_float = np.clip(x_float, -32768, 32767)
        return x_float.astype("int16")

    def wait_for_wake(self) -> bool:
        """Block until the wake word is heard (True), or until confirm() needs the mic (False).
        Never gives up on the mic: if it errors, goes silent or the Mac slept, the stream is opened again."""
        if config.WAKE_MODE == "enter":
            input("\n[Press Enter, then speak] ")
            return True
        model = self._load_wake()
        sd = self._audio()
        print(f"Listening for '{config.WAKE_WORD.replace('_', ' ')}'...")
        failures = 0
        while True:
            if self._listen_paused.is_set() or self.ptt_waiting():
                return False
            try:
                heard = self._wake_loop(model, sd)
            except Exception as e:                      # PortAudio error: the mic went away (unplugged, the Mac slept)
                failures += 1
                pause = min(2 * failures, 10)
                print(f"(the microphone stopped working: {type(e).__name__}: {str(e)[:100]}. Reconnecting in {pause}s...)")
                log.warning("wake word mic failed (%s: %s); reconnecting in %ss", type(e).__name__, e, pause)
                time.sleep(pause)
                continue
            if heard is None:                           # the stream went quiet or the Mac slept: open it again
                failures = 0
                if hasattr(model, "reset"):
                    model.reset()
                continue
            return heard

    # Reconnect when no sample arrived for this long (the Mac slept), or every sample was exactly zero for this long
    # (a stream that died under us: real rooms are never digitally silent).
    STALL_SECONDS = 3.0
    DEAD_SECONDS = 5.0

    def _mic_trouble(self, why: str):
        if time.time() - getattr(self, "_trouble_at", 0.0) > 60:
            print(f"({why}: reconnecting the microphone...)")
        self._trouble_at = time.time()
        log.warning("%s: reopening the mic", why)

    def _wake_loop(self, model, sd):
        """One open mic stream: True when the wake word fires, False if confirm() needs the mic, None to reopen it."""
        import numpy as np
        with self._mic_lock, sd.InputStream(samplerate=16000, channels=1, dtype="int16", blocksize=1280, device=self.input_device()) as stream:
            peaks, last_hint = [], 0.0
            last_read, silent_since = time.time(), None
            while True:
                if self._listen_paused.is_set() or self.ptt_waiting():
                    return False
                data, _ = stream.read(1280)
                now = time.time()
                if now - last_read > self.STALL_SECONDS:
                    self._mic_trouble("the Mac was asleep or the mic stalled")
                    return None
                last_read = now
                x = np.squeeze(data)
                self._remember(x.astype("float32") / 32768.0, now)
                if not np.any(x):
                    silent_since = silent_since or now
                    if now - silent_since > self.DEAD_SECONDS:
                        self._mic_trouble("the microphone went completely silent")
                        return None
                else:
                    silent_since = None
                peaks = (peaks + [int(np.abs(x).max())])[-30:]       # ~2.4 s of history
                scores = model.predict(self._boost(x, max(peaks)))
                top = max(scores.values()) if scores else 0.0
                if 0.12 < top <= config.WAKE_THRESHOLD and time.time() - last_hint > 3:
                    last_hint = time.time()  # near miss: tell the user so they can tune WAKE_THRESHOLD
                    print(f"  (almost: wake score {top:.2f}, needs {config.WAKE_THRESHOLD})")
                if top > config.WAKE_THRESHOLD:
                    if hasattr(model, "reset"):
                        model.reset()
                    return True

    def record(self, max_seconds: float = None, silence_seconds: float = None, first_word_timeout: float = 6,
               min_threshold: float = 0.003, interruptible: bool = True):
        """Record until you stop talking. Returns float32 mono audio at 16 kHz (empty if nothing was said).
        Keeps a 0.5 s pre-roll so the first syllable isn't clipped; max_seconds counts from when you start talking.
        interruptible: give up (empty audio) if confirm() needs the mic before anyone starts talking."""
        import numpy as np
        from collections import deque
        max_seconds = config.MAX_REQUEST_SECONDS if max_seconds is None else max_seconds
        silence_seconds = config.PAUSE_SECONDS if silence_seconds is None else silence_seconds
        sd = self._audio()
        block = 1600  # 100 ms
        self.last_rms, self.last_miss = 0.0, 0.0
        preroll, chunks, levels, levels_spoken, peak = deque(maxlen=5), [], [], [], 0.0
        started, quiet, t0, t_start, n = False, 0.0, time.time(), 0.0, 0
        if self.quiet_floor:                        # you've been heard just under the bar before: use the lower one
            min_threshold = min(min_threshold, self.quiet_floor)
        threshold = self.speech_threshold(0.0, min_threshold)
        while interruptible and self.speaking:      # another thread is talking: don't record our own voice
            time.sleep(0.05)
        if interruptible and (self.barged or self.ptt_waiting()):   # what they said is already waiting / they're holding the key
            return np.zeros(0, dtype="float32")
        with self._mic_lock, sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=block, device=self.input_device()) as stream:
            last_read = time.time()
            while True:
                data, _ = stream.read(block)
                now = time.time()
                if not started and now - last_read > self.STALL_SECONDS:
                    self._mic_trouble("the Mac was asleep or the mic stalled")   # the next record() reopens it
                    return np.zeros(0, dtype="float32")
                last_read = now
                data = np.squeeze(data).copy()
                rms = float(np.sqrt(np.mean(data ** 2)))
                n += 1
                self.last_rms = max(self.last_rms, rms)
                if self.visualizer is not None:
                    self.visualizer.set_level(min(1.0, rms * 12))   # mic RMS is tiny; scale up for the ring
                if not started:
                    self._remember(data, now)
                    if interruptible and (self._listen_paused.is_set() or self.speaking or self.ptt_waiting()):
                        # confirm() needs the mic, or we've started talking (its barge-in listener needs it)
                        return np.zeros(0, dtype="float32")
                    if not interruptible and (self.ptt_waiting() or getattr(self, "_typed_answer", None) is not None):
                        # a yes/no is being given with the push-to-talk shortcut or typed: listen_now() takes it
                        return np.zeros(0, dtype="float32")
                    preroll.append(data)
                    if n == 1:                           # the first block after opening the mic can carry a click
                        continue
                    # Room noise = the quieter blocks of the last 3 s, kept up to date while we wait. It used to be
                    # measured once, from the first 0.3 s only: if you were already talking (or the mic clicked on)
                    # the bar was set at your own voice, and with its 0.03 ceiling - three times the level of normal
                    # speech on a MacBook mic - nothing you said after that counted, so it sat there "listening".
                    levels = (levels + [rms])[-30:]
                    if len(levels) < 3:                   # first 0.3 s: measure (the audio is still kept)
                        continue
                    self.last_noise = float(np.percentile(levels, 20))
                    threshold = self.speech_threshold(self.last_noise, min_threshold)
                    self.last_miss = max(self.last_miss, rms)
                    if rms > threshold:
                        started, t_start = True, time.time()
                        chunks = list(preroll)
                    elif time.time() - t0 > first_word_timeout:
                        self.last_threshold = threshold
                        self._learn_quiet_voice(threshold)
                        return np.zeros(0, dtype="float32")
                    continue
                chunks.append(data)
                peak = max(peak, rms)
                # Once there's clearly been speech, steady background sound well below it counts as a pause, so a
                # fan or the TV doesn't keep the recording going for 30 s after you've finished.
                end_bar = max(threshold, 0.2 * peak) if peak > 2.5 * threshold else threshold
                quiet = 0.0 if rms > end_bar else quiet + 0.1
                levels_spoken.append(rms)
                if quiet >= silence_seconds or time.time() - t_start > max_seconds:
                    break
        self.last_threshold, self.last_miss = threshold, 0.0
        self.last_level = speech_level(np.concatenate(chunks))
        return np.concatenate(chunks)

    @staticmethod
    def speech_threshold(noise: float, min_threshold: float = 0.003) -> float:
        """Level a 100 ms block must pass to count as the start of speech: a little above the room's noise,
        but never above MIC_THRESHOLD_CAP, so ordinary speech always gets through. MIC_THRESHOLD overrides."""
        if config.MIC_THRESHOLD > 0:
            return config.MIC_THRESHOLD
        if 0 < noise < 0.001:
            # A very quiet room (a MacBook mic in a still room reads 0.0001 to 0.0005): a soft voice at 0.003 is still
            # several times the room, so it should count. A fixed 0.006 left it "listening" while you talked.
            min_threshold = min(min_threshold, max(0.0025, 5.0 * noise))
        return min(max(min_threshold, 3.0 * noise), max(min_threshold, config.MIC_THRESHOLD_CAP))

    def _learn_quiet_voice(self, bar: float):
        """Nobody crossed the bar, but something clearly above the room came close: most likely you, speaking softly
        or a little far away. Lower the bar for the rest of this session instead of asking you to edit .env."""
        loud, noise = self.last_miss, self.last_noise
        if config.MIC_THRESHOLD > 0 or loud <= 0 or loud >= bar or loud < 0.4 * bar:
            return
        if loud < 4.0 * max(noise, 0.0004):          # barely above the room: a hum, not a voice
            return
        new = max(0.0015, 0.75 * loud, 2.5 * noise)
        if self.quiet_floor and new >= self.quiet_floor:
            return
        self.quiet_floor, self._lowered = new, (loud, bar, new)
        logging.getLogger("voice").info("quiet voice: loudest %.4f under bar %.4f, bar now %.4f", loud, bar, new)

    def _dropped(self, why: str):
        """Say on screen (and in the log) that something was heard but not acted on, and why."""
        print(f"  ({why})")
        logging.getLogger("voice").info("dropped: %s", why)

    def _no_words(self, audio):
        """A recording had sound but no words (a fan, music, a cough, our own voice's echo). Say so once a minute
        with what to do about it, not after every single one."""
        why = f"heard {len(audio) / 16000:.1f}s of sound but couldn't make out words: {self.last_drop}"
        now = time.time()
        if now - self._noise_at < 180:
            self._noise_count += 1
            logging.getLogger("voice").info("dropped: %s", why)
            return
        more = f"; {self._noise_count} more like it since the last note" if self._noise_count else ""
        self._noise_at, self._noise_count = now, 0
        tip = ""
        if self.last_level >= 0.01 and not config.MIC_THRESHOLD and not self.quiet_floor:
            # Only for a loud sound: a soft voice reads 0.002 to 0.006 on a MacBook mic, and raising the bar above it
            # would leave Jarvis deaf to you.
            tip = (f". If nobody was talking, background sound is loud enough to count as speech: "
                   f"MIC_THRESHOLD={min(0.05, self.last_level * 1.3):.3f} in .env raises the bar")
        elif 0 < self.last_level < config.FAINT_LEVEL and not config.MIC_THRESHOLD:
            tip = f". If that was you, {self._raise_input_tip()}"
        elif not tip:
            tip = ". If that was you, please say it again a little louder or closer"
        self._dropped(why + more + tip)

    def _hint_if_too_quiet(self):
        """A recording timed out with nobody speaking. If there WAS sound, just under the bar, say so (now and
        then, not every 10 s), so a quiet mic isn't mistaken for a deaf one."""
        if self._lowered:
            loud, bar, new = self._lowered
            self._lowered, self._quiet_hint_at = None, time.time()
            self._dropped(f"I could hear you, but more quietly than my bar (loudest {loud:.4f}, bar {bar:.4f}). "
                          f"I've lowered it to {new:.4f} for now, so please say that again")
            return
        loud, bar, noise = self.last_miss, self.last_threshold, self.last_noise
        if loud <= 0 or bar <= 0 or loud < 0.5 * bar or loud < 1.5 * noise or time.time() - self._quiet_hint_at < 20:
            return
        self._quiet_hint_at = time.time()
        # It used to suggest a MIC_THRESHOLD here, which was often higher than the bar it had just missed: that
        # would have made Jarvis deafer. A voice this faint almost always means the Mac's input volume is down.
        self._dropped(f"I can hear sound, but it's too quiet to count as speech: loudest {loud:.4f}, needs {bar:.4f}. "
                      f"If you were talking, {self._raise_input_tip()}")

    def _raise_input_tip(self) -> str:
        """What to do about a faint voice, fitted to the Mac's real input volume: telling someone at 82 out of 100
        to raise it "about three quarters of the way" would be wrong."""
        vol = macos.input_volume() if macos.IS_MAC else None
        if self.ptt_mode != "off":
            ptt = f"hold {self.ptt_display} while you talk (push to talk hears you however quietly you speak)"
        else:
            ptt = "turn on push to talk (PUSH_TO_TALK=on in .env), which hears you however quietly you speak"
        if vol is not None and vol >= config.HIGH_INPUT_VOLUME:
            return (f"your Mac's input volume is already {vol} out of 100, so raising it won't help much. Speak a little "
                    f"closer to the Mac and face it, or {ptt}. 'python -m assistant.micdiag' measures your voice and "
                    f"checks whether something is turning the microphone down")
        now = f" (it's at {vol} out of 100)" if vol is not None else ""
        return ("your Mac's microphone level is probably low: say \"turn up my mic\" and I'll set it to 90, or raise "
                f"System Settings > Sound > Input > Input volume{now} yourself, or speak a little closer, or {ptt}")

    def note_faint(self):
        """Once a run: words came through, but your voice reached the mic at a fraction of the usual level, so the
        next soft word may be missed. Say what fixes it while it's still working."""
        if self._faint_told or not self.last_level or self.last_level >= config.FAINT_LEVEL or config.MIC_THRESHOLD:
            return
        self._faint_told = True
        self._dropped(f"your voice is reaching me very faintly (level {self.last_level:.4f}; a normal voice is about "
                      f"0.01), so I may miss words. To fix it, {self._raise_input_tip()}")

    @staticmethod
    def _reduce_noise(audio):
        """Reduce background noise using spectral subtraction on quiet frames."""
        import numpy as np

        # Identify noise profile from quietest 500ms
        frame_len = 512
        hop = 160
        frames_rms = [np.sqrt(np.mean(audio[i:i+frame_len]**2)) for i in range(0, min(len(audio), 8000), hop)]
        noise_level = min(frames_rms) if frames_rms else 0.01
        threshold = noise_level * 2.5

        # Apply noise gate: suppress frames below threshold
        result = np.zeros_like(audio)
        for i in range(0, len(audio) - frame_len, hop):
            frame = audio[i:i+frame_len]
            rms = np.sqrt(np.mean(frame**2))
            if rms > threshold:
                result[i:i+frame_len] = frame
            else:
                # Smooth fade-out for quiet frames to avoid clicks
                result[i:i+frame_len] = frame * (rms / threshold)

        # Handle last frame
        if len(audio) > len(result):
            result = np.concatenate([result, audio[len(result):]])

        return result.astype("float32")

    @staticmethod
    def level_up(audio, most: float = 30.0):
        """A quiet mic, turned up (up to `most` times) so the speech model gets a healthy signal.
        8x wasn't enough with the Mac's input volume turned down: a voice peaking at 0.01 still reached Whisper at
        0.08 and its speech detector threw the whole recording away as silence."""
        import numpy as np
        peak = float(np.abs(audio).max()) if len(audio) else 0.0
        if 0 < peak < 0.5:
            return np.clip(audio * min(0.7 / peak, most), -1.0, 1.0).astype("float32")
        return audio

    def transcribe(self, audio, prompt=None, fast: bool = False, held: bool = False) -> tuple[str, float]:
        """Transcribe audio. Return (text, confidence) where confidence is -9 (silent) to 1 (perfect).
        fast: a single guess per word (checking whether you talked over it has to be quick).
        held: recorded with push to talk, so someone was talking: turned up further on a quiet mic (input volume 27
        on Dec 19), and a phrase Whisper wrote out over and over is kept once instead of thrown away as a glitch."""
        if len(audio) < 1600:
            return "", -9.0
        import numpy as np

        peak = float(np.abs(audio).max())
        audio = self.level_up(audio, most=80.0 if held else 30.0)
        if self.stt_engine == "parakeet":
            heard = self._transcribe_parakeet(audio, prompt)
            if heard is not None:
                if held and heard[0]:
                    self.last_doubtful = False
                    return collapse_repeats(heard[0]), heard[1]
                return heard
        kw = dict(language=config.WHISPER_LANGUAGE, vad_filter=True, beam_size=1 if fast else config.WHISPER_BEAM, initial_prompt=prompt,
                  condition_on_previous_text=False)
        try:
            segments = list(self._load_stt().transcribe(audio, **kw)[0])
        except Exception:
            if getattr(self, "_stt_dev", "cpu") != "mps":
                raise
            self._use_cpu("the Apple GPU backend raised an error")   # GPU hiccup: fall back to cpu for good
            segments = list(self._stt.transcribe(audio, **kw)[0])
        if not segments and not fast and (held or self.last_rms >= 1.5 * max(self.last_noise, 0.0003)):
            # The speech detector removed everything, but the recording was clearly above the room: a soft or
            # distant voice. Let Whisper itself judge it once; _keep() still drops noise and its made-up words.
            segments = list(self._stt.transcribe(audio, **dict(kw, vad_filter=False))[0])
        good = self._keep(segments)
        if not good and held:
            # Push to talk: Whisper looping on one phrase ("Open Chrome. Open Chrome. ...") is thrown out as a glitch
            # by its compression check, though the phrase is usually what was said. Keep sure, speech-like ones.
            good = [s for s in segments if s.no_speech_prob < 0.7 and s.avg_logprob > -1.4]
        if not good and getattr(self, "_stt_dev", "cpu") == "mps" and peak >= 0.02:
            # Clear sound, no words: the experimental GPU backend sometimes does this. Check on the CPU once;
            # if the CPU hears words, use the CPU from now on.
            cpu = self._cpu_model()
            cpu_segments = list(cpu.transcribe(audio, **kw)[0])
            if self._keep(cpu_segments):
                self._use_cpu("it gave no words for clear speech")
                segments, good = cpu_segments, self._keep(cpu_segments)
        self.last_conf = sum(s.avg_logprob for s in good) / len(good) if good else -9.0
        text = " ".join(s.text.strip() for s in good).strip()
        if text and prompt and _norm_words(text) and _norm_words(text) in _norm_words(prompt) and \
                not self._answer_allowed(prompt, held, good):
            # Whisper sometimes "hears" its own hint words on a breath or a click: that's nothing you said.
            good, text = [], ""
        if held and text:
            text = collapse_repeats(text)
        self.last_doubtful = bool(text) and looks_repeated(text)
        self.last_drop = "" if text else self._why_no_words(segments)
        return text, self.last_conf

    def _transcribe_parakeet(self, audio, prompt=None):
        """(text, confidence) from Parakeet, or None when it can't run (then Whisper is used from now on, said once)."""
        from . import parakeet
        try:
            text, conf = parakeet.transcribe(audio)
        except Exception as e:
            why = str(e) if isinstance(e, parakeet.Unavailable) else f"{type(e).__name__}: {str(e)[:160]}"
            self.stt_engine = "whisper"
            print(f"(Parakeet can't hear you right now: {why}. Using Whisper {config.WHISPER_MODEL} instead.)")
            log.warning("Parakeet unavailable, using Whisper: %s", why)
            return None
        text = " ".join((text or "").split())
        if text and prompt and _norm_words(text) and _norm_words(text) in _norm_words(prompt) and not held \
                and prompt != self.YES_NO_PROMPT:
            text = ""                               # the same guard as Whisper's: a hint echoed back on a breath
        self.last_conf = conf if text else -9.0
        self.last_doubtful = bool(text) and looks_repeated(text)
        self.last_drop = "" if text else "Parakeet found no words in it"
        return text, self.last_conf

    def _answer_allowed(self, prompt, held: bool, segments) -> bool:
        """Words that are also in the hint can still be what was said. For an approval the hint is the answers
        themselves ("Yes, go ahead. No, don't. ..."), so a plain "Yes." always matched it and was thrown away as an
        echo: on Dec 19 his yes was dropped twice and nothing was sent. Kept when he was holding push to talk, or
        when Whisper is sure it was speech."""
        if prompt != self.YES_NO_PROMPT:
            return False
        return held or bool(segments) and max(s.no_speech_prob for s in segments) < 0.4

    @staticmethod
    def _keep(segments) -> list:
        """Drop Whisper's classic hallucinations on silence/noise ("Thank you.", "Productivity. Productivity. ...")."""
        return [s for s in segments if s.no_speech_prob < 0.7 and s.avg_logprob > -1.4 and s.compression_ratio < 2.4]

    @staticmethod
    def _why_no_words(segments) -> str:
        if not segments:
            return "Whisper found no words in it"
        s = max(segments, key=lambda x: x.avg_logprob)
        guess = " ".join(x.text.strip() for x in segments).strip()[:60]
        if s.no_speech_prob >= 0.7:
            why = "it sounded more like noise than speech"
        elif s.avg_logprob <= -1.4:
            why = f"Whisper was too unsure (confidence {s.avg_logprob:.2f})"
        else:
            why = "it looked like a Whisper glitch (the same words repeated)"
        return f"{why}; its guess was {guess!r}" if guess else why

    def _cpu_model(self):
        if getattr(self, "_stt_cpu", None) is None:
            from faster_whisper import WhisperModel
            self._stt_cpu = WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
        return self._stt_cpu

    def _use_cpu(self, why: str):
        self._stt, self._stt_dev = self._cpu_model(), "cpu"
        print(f"(Whisper on the Apple GPU: {why}, so I've switched it to the CPU. Remove WHISPER_DEVICE=mps from .env to start on the CPU.)")

    _FILLER = re.compile(r"^\W*(oh|ah|uh|um|hmm+|wow|huh|whoa|ugh|oops|god)\b", re.I)   # remarks, not requests ("Oh, my God.")
    # Said over its reply, these mean "stop and listen to me" even when Whisper isn't sure of them (one short word
    # usually comes back with low confidence) and even though some ("no", "hello") are thrown away as noise elsewhere.
    _BARGE_WORDS = re.compile(r"\b(stop|wait|hold on|hang on|pause|enough|shut up|be quiet|quiet|cancel|listen|excuse me|"
                              r"no no|sorry|one (second|sec|minute|moment)|actually|jarvis)\b", re.I)

    # "Uh, open Spotify" / "um what's the time" start with a filler but are plainly requests: keep them.
    _ASK = re.compile(r"\b(what|what's|whats|who|where|when|why|how|which|open|play|pause|set|send|tell|show|check|search|"
                      r"find|remind|turn|make|can|could|will|give|read|take|put|move|convert|start|close|quit|add|cancel|"
                      r"mute|call|message|text|whatsapp|weather|timer|alarm|volume|next|skip)\b", re.I)

    _JUNK = re.compile(r"^\W*(thank you|thanks|thanks for watching|you|bye|okay|ok|yeah|yes|no|hmm+|uh+|um+|so|the|oh|ah|hi|hello)\W*$", re.I)

    @staticmethod
    def _echo_of(text: str, said: str, min_ratio: float = 0.7, min_words: int = 1) -> bool:
        """True if (nearly) every word in `text` also appears in `said`. Prefix-tolerant, because the mic often catches
        only the start of one of our words ("after" from "afternoon")."""
        mine = re.findall(r"[a-z0-9']+", text.lower())
        theirs = set(re.findall(r"[a-z0-9']+", said.lower()))
        if len(mine) < min_words or not theirs:
            return False
        hit = sum(1 for w in mine if w in theirs or (len(w) >= 3 and any(t.startswith(w) or w.startswith(t) for t in theirs if len(t) >= 3)))
        return hit / len(mine) >= min_ratio

    @classmethod
    def _strip_echo(cls, text: str, said: str) -> str:
        """`text` without the leading words that are just our own speech (`said`) picked up by the mic."""
        words = (text or "").split()
        i = 0
        while i < len(words) and said:
            w = re.sub(r"[^a-z0-9']", "", words[i].lower())
            if w and not cls._echo_of(w, said):
                break
            i += 1
        rest = " ".join(words[i:]).strip()
        return "" if not re.search(r"[A-Za-z0-9]", rest) or cls._echo_of(rest, said) else rest

    def _is_echo(self, text: str) -> bool:
        """True if `text` is just our own last reply coming back through the speakers into the mic."""
        age = time.time() - self.spoke_end
        if age > 30 or not self.last_spoken:
            return False
        if age < 6:                                       # right after we spoke, even one or two echoed words count
            return self._echo_of(text, self.last_spoken)
        return self._echo_of(text, self.last_spoken, 0.6, 3)

    # a short, deliberate confirmation/denial - one of the most common follow-ups there is (answering
    # "Shall I email you that summary?"), and it must never be rejected just for being one word.
    _YES_NO = re.compile(r"^\W*(yes|yeah+|yep|yup|sure|please do|go ahead|do it|correct|that'?s right|"
                         r"no|nope|nah|cancel|don'?t|stop)\W*$", re.I)

    def _followup_reject_reason(self, text: str):
        """Mid-conversation we accept speech without a wake word, so be strict: clear, real, more than a filler
        word - except a one-word answer (a company name, a number, yes/no), which is exactly what a natural
        follow-up often looks like and must not be rejected just for being short. None = accept it."""
        if self._is_echo(text):
            return "that was my own voice coming back through the speakers"
        if self.last_conf <= config.FOLLOWUP_MIN_CONFIDENCE:
            # was -0.8: ordinary short questions on a laptop mic often score -0.8 to -1.1 and were thrown away
            # without a word, so the conversation looked open but nothing you said got through.
            return (f"Whisper wasn't sure enough of it (confidence {self.last_conf:.2f}, needs "
                    f"{config.FOLLOWUP_MIN_CONFIDENCE:.2f}). Say it again, or start with 'hey jarvis'")
        if self._YES_NO.match(text):
            return None
        words = text.split()
        if not words or self._JUNK.match(text):
            return "just a filler word, not a request"
        if len(words) <= 4 and self._FILLER.match(text) and not self._ASK.search(text):
            return "sounded like a remark, not a request"
        return None

    def _plausible_followup(self, text: str) -> bool:
        return self._followup_reject_reason(text) is None

    @staticmethod
    def after_wake(text: str):
        """If `text` contains the wake word (fuzzy, so 'jarvas'/'jervis' still match) return what follows it, else None."""
        wake = config.WAKE_WORD.split("_")[-1].lower()
        words = re.findall(r"[a-z0-9']+", text.lower())
        for i, w in enumerate(words):
            # 0.75, not 0.6: at 0.6 the names "Ravi", "Arvind", "Travis" and "Davis" all counted as the wake word, so
            # "send hi to Ravi" after the conversation had closed set Jarvis listening for a request that had just ended.
            # Five letters or more for a near miss: "jars" scored 0.8 and woke it from "jars of honey".
            if w == wake or (len(w) >= 5 and difflib.SequenceMatcher(None, w, wake).ratio() >= 0.75):
                return " ".join(words[i + 1:])
        return None

    def _start_ptt(self):
        """Press Enter in the terminal any time to skip the wake word (handy when 'hey happy' isn't being picked up)."""
        if self._ptt_thread is not None or not sys.stdin or not sys.stdin.isatty():
            return

        def loop():
            import logging
            log = logging.getLogger("voice")
            while True:
                try:
                    line = sys.stdin.readline()
                except Exception:
                    return
                if self._typed_wanted.is_set():
                    # an approval is waiting: what was typed is the answer (an empty line is no answer)
                    if line.strip():
                        self._typed_answer = line.strip()
                    continue
                if line.strip():
                    # Typed words are a request, as "Say or type 'quit'" promises: picked up at once, like a press of
                    # the push-to-talk shortcut (it used to be thrown away, so a typed "yes" did nothing).
                    self._typed_request = line.strip()
                    if self.speaking:
                        self.stop_requested = True
                    continue
                self.ptt_until = time.time() + 12
                if self.speaking:
                    self.stop_requested = True               # Enter while it talks = stop talking
                print("  (listening: just talk)")
        self._ptt_thread = threading.Thread(target=loop, daemon=True)
        self._ptt_thread.start()

    # ---- push to talk (PUSH_TO_TALK=on or only; see hotkey.py)
    def start_push_to_talk(self, hotkey_factory=None) -> str:
        """Start watching the shortcut. Returns the line to print at start ("" when push to talk is off)."""
        if self.ptt_mode == "off":
            return ""
        from . import hotkey
        make = hotkey_factory or hotkey.Hotkey
        try:
            chosen = hotkey.combo()
        except ValueError as e:
            self.ptt_mode = "off"
            return f"Push to talk isn't working: {e}. The wake word still works."
        hk = make(chosen, self._ptt_down, self._ptt_up)
        why = hk.start()
        if why:
            was, self.ptt_mode = self.ptt_mode, "off"
            log.warning("push to talk unavailable: %s", why)
            return (f"Push to talk isn't working: {why}. "
                    + ("Listening for the wake word instead." if was == "only" else "The wake word still works."))
        self._hotkey = hk
        self.ptt_display = hk.shortcut.display if hk.shortcut else chosen
        if self.ptt_mode == "only":
            return (f"Push to talk: hold {self.ptt_display} while you talk and let go when you're done. "
                    f"The microphone is off the rest of the time.")
        return (f"Push to talk: hold {self.ptt_display} while you talk, or say "
                f"'{config.WAKE_WORD.replace('_', ' ')}' as before.")

    def _ptt_down(self):
        self._ptt_pressed_at = time.time()
        self.ptt_held.set()
        print("  ● listening, let go when you're done", flush=True)   # shows the press landed, as Freefall does
        if self.speaking:
            self.stop_requested = True          # pressing it while Jarvis talks stops it and listens to you
        if self.visualizer is not None:
            self.visualizer.set_mode("listening")

    def _ptt_up(self):
        self.ptt_held.clear()

    def ptt_waiting(self) -> bool:
        """True while the shortcut is held, or after a press that hasn't been listened to yet, or when a typed request
        is waiting (every listening loop already stops for a press, so typed words are picked up the same way)."""
        if getattr(self, "_typed_request", None):
            return True
        return getattr(self, "ptt_mode", "off") != "off" and (self.ptt_held.is_set() or self._ptt_pressed_at > self._ptt_used_at)

    def _remember(self, block, now: float):
        """Keep the last half second the mic heard (while it's open anyway), so a push-to-talk request keeps the start
        of what you said even though opening the recording takes a moment."""
        self._recent.append((now, block))

    def record_held(self, max_seconds: float = None, tail: float = 0.25):
        """Record while the push-to-talk shortcut is held (and `tail` seconds after you let go, so the last word
        isn't clipped). No loudness bar: everything you say while holding it counts, however quietly."""
        import numpy as np
        max_seconds = config.PTT_MAX_SECONDS if max_seconds is None else max_seconds
        pressed = self._ptt_pressed_at
        # what the open mic heard from just before the press (the wake word loop or record() had it open)
        chunks = [np.asarray(b, dtype="float32").reshape(-1) for t, b in list(self._recent) if t >= pressed - 0.15]
        self._recent.clear()
        sd = self._audio()
        block = 1600
        # Counted in audio, not on the clock: the tail and the limit are so many 100 ms blocks of sound.
        levels, after = [], 0
        tail_blocks, max_blocks = math.ceil(tail * 16000 / block), int(max_seconds * 16000 / block)
        self.last_rms = 0.0
        with self._mic_lock, sd.InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=block, device=self.input_device()) as stream:
            while True:
                data, _ = stream.read(block)
                data = np.squeeze(data).astype("float32").reshape(-1).copy()
                chunks.append(data)
                rms = float(np.sqrt(np.mean(data ** 2))) if len(data) else 0.0
                levels.append(rms)
                self.last_rms = max(self.last_rms, rms)
                if self.visualizer is not None:
                    self.visualizer.set_level(min(1.0, rms * 12))
                if not self.ptt_held.is_set():
                    after += 1
                    if after > tail_blocks:
                        break
                if len(levels) >= max_blocks:
                    print(f"(you held {self.ptt_display} for {int(max_seconds)} s, so I stopped recording there. "
                          f"PTT_MAX_SECONDS in .env sets the limit)")
                    break
        if levels:
            self.last_noise = float(np.percentile(levels, 20))
        audio = np.concatenate(chunks) if chunks else np.zeros(0, dtype="float32")
        self.last_level = speech_level(audio)
        self.last_threshold, self.last_miss = 0.0, 0.0
        return audio

    def _listen_ptt(self, prompt: str = None) -> str:
        """Record while the shortcut is held, then write down what was said. No wake word needed.
        prompt: words to expect (the yes/no answers while an approval is asked)."""
        typed = getattr(self, "_typed_request", None)
        if typed:                                    # typed in the terminal: that's the request, nothing to record
            self._typed_request = None
            self.last_conf, self.last_active = 1.0, time.time()
            return typed
        self._ptt_used_at = time.time()
        if self.visualizer is not None:
            self.visualizer.set_mode("listening")
        print(f"(listening while you hold {self.ptt_display})")
        audio = self.record_held()
        self._ptt_used_at = time.time()
        if len(audio) < int(0.6 * 16000):            # held for less than about a third of a second
            print(f"(that was too short to hear anything: hold {self.ptt_display} for as long as you're talking)")
            return ""
        text, conf = self.transcribe(audio, prompt=prompt or hints_prompt(), held=True)
        self.last_conf = conf
        if text and _WAKE_ONLY.match(text):
            # Just "hey Jarvis" (Whisper wrote it as "As always." on Dec 19, and the AI made a request up from it):
            # nothing to do yet, so listen for what comes next without the wake word.
            print(f"(heard {text!r}: sounds like just 'hey jarvis'. Go ahead, I'm listening.)")
            self.last_active = time.time()
            return ""
        if text and _MADE_UP.match(text):
            # Whisper's stock line on a quiet or empty clip ("Thanks for watching!", Dec 19): nobody said it.
            self.last_drop = f"Whisper wrote {text!r}, its usual made-up line for a quiet clip"
            text = ""
        if not text:
            self._noise_at = 0.0
            self._no_words(audio)
            return ""
        # No faint-voice tip here: push to talk has no loudness bar and turns quiet recordings up, so a soft voice that
        # was written down is fine. The tip is for the wake word, where a faint voice can miss the bar.
        rest = self.after_wake(text)             # "hey jarvis, what's the time" while holding it: drop the wake word
        self.last_active = time.time()
        return rest if rest else text

    def _wait_ptt(self) -> str:
        """PUSH_TO_TALK=only: the mic stays closed until the shortcut is held."""
        line = f"Hold {self.ptt_display} and talk; let go when you're done."
        if line != self._last_prompt:
            print(line)
            self._last_prompt = line
        if self.visualizer is not None:
            self.visualizer.set_mode("idle")
        while not self.ptt_waiting():
            if self._listen_paused.is_set():
                self._wait_while_paused()
                return ""
            if self.barged:
                return self._listen_after_barge()
            if self._hotkey is not None and not self._hotkey.alive():
                why = self._hotkey.error or "it stopped"
                self.ptt_mode, self._hotkey = "off", None
                print(f"(push to talk stopped working: {why}. Listening for the wake word instead.)")
                return ""
            time.sleep(0.02)
        return self._listen_ptt()

    def _listen_whisper(self) -> str:
        """Wake word via Whisper: far more tolerant of accents than the tiny wake-word model."""
        self._start_ptt()
        if self.visualizer is not None:
            self.visualizer.set_mode("listening")
        while True:
            if self._listen_paused.is_set():
                self._wait_while_paused()
                return ""
            wake = config.WAKE_WORD.split("_")[-1].capitalize()
            # Only bias Whisper toward the wake word when we're actually waiting for it cold.
            # Mid-conversation (follow-up window) or right after pressing Enter (push-to-talk),
            # the user is just talking naturally - biasing toward "Hey Jarvis" there measurably
            # hurts accuracy on unrelated phrases ("open wipro openings" -> "It's been a long time").
            expecting_wake = not (time.time() < self.ptt_until or time.time() < self.follow_until
                                   or time.time() - self.last_active < self.followup_seconds())
            # Say what's actually true right now, not a fixed message every time: if the follow-up
            # window is still open, the user does NOT need to repeat the wake word, and they should
            # be told so instead of seeing the same "say hey jarvis" prompt regardless of state.
            alt = (f"Or hold {self.ptt_display} and talk." if self.ptt_mode == "on"
                   else "Or press Enter, then just talk.")
            line = (f"Listening for '{config.WAKE_WORD.replace('_', ' ')}' (say it, then your request). {alt}"
                    if expecting_wake else "(still listening - just talk, no need for the wake word yet)")
            if line != self._last_prompt:                # once per change, not every 10 s while nobody talks
                print(line)
                self._last_prompt = line
            prompt = f"Hey {wake}. {wake}, what time is it?" if expecting_wake else hints_prompt()
            audio = self.record(max_seconds=config.MAX_REQUEST_SECONDS, silence_seconds=config.PAUSE_SECONDS, first_word_timeout=10, min_threshold=0.006)
            if self.barged:                       # talked over the reply while this was waiting for it to finish
                return self._listen_after_barge()
            if self.ptt_waiting():                # the push-to-talk shortcut was pressed while we listened
                return self._listen_ptt()
            if not len(audio):
                self._hint_if_too_quiet()
                continue
            text, conf = self.transcribe(audio, prompt=prompt)
            log = logging.getLogger("voice")
            log.debug(f"heard {repr(text)} (confidence {conf:.2f})")
            if config.WAKE_DEBUG:
                print(f"  [loudest {self.last_rms:.3f}, {len(audio)/16000:.1f}s recorded, recognised: {text!r}]")
            if not text:
                self._no_words(audio)
                continue
            self.note_faint()
            if self._is_echo(text):
                self._dropped(f"ignored {text!r}: that was my own voice coming back through the speakers")
                continue
            if time.time() < self.ptt_until:              # Enter was pressed: take whatever was said
                self.ptt_until = 0.0
                rest = self.after_wake(text)
                self.last_active = time.time()
                return rest if rest else text
            if time.time() < self.follow_until or time.time() - self.last_active < self.followup_seconds():   # mid-conversation: no wake word needed
                why = self._followup_reject_reason(text)
                if why is None:
                    self.last_active = time.time()
                    return text
                if self.after_wake(text) is None:
                    self._dropped(f"ignored {text!r}: {why}")
                    continue
            rest = self.after_wake(text)
            if rest is None:
                self._dropped(f"heard {text!r}, but no '{config.WAKE_WORD.replace('_', ' ')}' first")
                continue
            self.last_active = time.time()       # the conversation is open from here: no wake word for follow-ups
            if rest.strip():
                return rest                      # "hey jarvis what time is it" in one go
            print("(heard wake word, listening...)")
            subprocess.run(["afplay", "/System/Library/Sounds/Tink.aiff"]) if macos.IS_MAC else None
            time.sleep(0.25)
            audio = self.record()
            text, self.last_conf = self.transcribe(audio, prompt=hints_prompt())
            if not text:
                self._report_nothing(audio)
            return text

    def _report_nothing(self, audio):
        """After the wake word: say why nothing came through (silence, too quiet, or no words in the sound)."""
        if len(audio):
            self._noise_at = 0.0                 # right after the wake word: always say why
            self._no_words(audio)
        else:
            print(f"(didn't catch anything; loudest sound heard {self.last_rms:.4f}, needed {self.last_threshold:.4f}. "
                  f"Speak right after the Tink. If this stays near 0, run: python -m assistant.micdiag)")

    def _listen_after_barge(self) -> str:
        """The user talked over the assistant: keep recording what they were saying (no wake word needed)."""
        import numpy as np
        self.barged = False
        if self.barge_text is not None:                  # we already listened while paused
            text, self.barge_text = self.barge_text, None
            if self.after_wake(text) == "" and len(text.split()) <= 3:
                self.barge_audio = None                  # just "Jarvis" / "hey Jarvis": they're about to say what they want
            else:
                print("(interrupted)")
                self.last_active = time.time()
                return text
        print("(interrupted, listening...)")
        if self.visualizer is not None:
            self.visualizer.set_mode("listening")
        rest = self.record(first_word_timeout=5, min_threshold=0.006)
        audio = np.concatenate([self.barge_audio, rest]) if self.barge_audio is not None else rest
        self.barge_audio = None
        if not len(audio):
            return ""                                    # the conversation stays open: they can just talk
        text, self.last_conf = self.transcribe(audio)
        if text and not self._is_echo(text):
            self.last_active = time.time()
            return text
        return ""

    def _wait_while_paused(self):
        while self._listen_paused.is_set():
            time.sleep(0.05)

    def in_conversation(self) -> bool:
        """True while a conversation is open: right after it spoke or heard you, until you've been
        quiet for followup_seconds() (default 2 minutes), or after it asked you a question."""
        now = time.time()
        return now < self.follow_until or (self.last_active > 0 and now - self.last_active < self.followup_seconds())

    def _listen_in_conversation(self) -> str:
        """Mid-conversation: just talk, no wake word. Noise, echoes of its own voice and filler words
        are ignored without ending the conversation; only real silence for the whole window ends it."""
        told = False
        while self.in_conversation() and not self._listen_paused.is_set() and not self.ptt_waiting():
            if self.barged:                      # talked over the reply while this was waiting for it to finish
                return self._listen_after_barge()
            if not told:
                print("(still listening - just talk, no need for the wake word)")
                told = True
            if self.visualizer is not None:
                self.visualizer.set_mode("listening")
            left = max(self.follow_until, self.last_active + self.followup_seconds()) - time.time()
            audio = self.record(first_word_timeout=max(1.0, min(left, 10.0)), min_threshold=0.006)
            if self.barged:
                return self._listen_after_barge()
            if self.ptt_waiting():
                return self._listen_ptt()
            if not len(audio):
                self._hint_if_too_quiet()
                continue
            text, self.last_conf = self.transcribe(audio)
            if not text:
                self._no_words(audio)
                continue
            self.note_faint()
            why = self._followup_reject_reason(text)
            if why is None:
                self.last_active = time.time()
                return text
            self._dropped(f"ignored {text!r}: {why}")
        self.follow_until = 0.0
        return ""

    def listen(self) -> str:
        if self._listen_paused.is_set():         # confirm() is using the mic right now
            self._wait_while_paused()
            return ""
        if self.barged:
            return self._listen_after_barge()
        if self.ptt_waiting():                   # holding the push-to-talk shortcut: just record while it's held
            return self._listen_ptt()
        if self.ptt_mode == "only":              # the mic stays closed until the shortcut is held
            return self._wait_ptt()
        if config.WAKE_MODE == "whisper":
            return self._listen_whisper()
        text = self._listen_in_conversation()
        if text or self._listen_paused.is_set():
            return text
        if self.ptt_waiting():
            return self._listen_ptt()
        if not self.wait_for_wake():             # confirm() took the mic, or the shortcut was pressed
            if self.ptt_waiting():
                return self._listen_ptt()
            self._wait_while_paused()
            return ""
        print("(heard wake word, listening...)")
        subprocess.run(["afplay", "/System/Library/Sounds/Tink.aiff"]) if macos.IS_MAC else None
        time.sleep(0.25)  # let the chime fade so the mic doesn't hear it
        audio = self.record()
        text, conf = self.transcribe(audio)
        if text:
            self.last_active = time.time()       # conversation open: follow-ups need no wake word
        else:
            self._report_nothing(audio)
        return text

    YES_NO_PROMPT = "Yes, go ahead. No, don't. Okay, send it."
    _typed_answer = None

    def listen_now(self, wait: float = 8) -> str:
        """An answer to a yes/no question, however it comes: said out loud, said while holding the push-to-talk
        shortcut, or typed in the terminal ("y" / "n"). It used to listen by loudness only, so an answer given with
        the shortcut was heard as nothing and then ran as a brand-new request."""
        deadline = time.time() + wait
        while True:
            typed = self._take_typed()
            if typed is not None:
                return typed
            if self.ptt_waiting():
                return self._listen_ptt(prompt=self.YES_NO_PROMPT)
            left = deadline - time.time()
            if left <= 0:
                return ""
            if self.ptt_mode == "only":            # the mic stays off until the shortcut is held
                time.sleep(0.02)
                continue
            audio = self.record(max_seconds=8, first_word_timeout=left, interruptible=False)
            if len(audio):
                return self.transcribe(audio, prompt=self.YES_NO_PROMPT)[0]
            if getattr(self, "_typed_answer", None) is None and not self.ptt_waiting():
                return ""                          # nobody answered in time

    def _take_typed(self):
        answer, self._typed_answer = getattr(self, "_typed_answer", None), None
        if answer is not None:
            answer = {"y": "yes", "n": "no"}.get(answer.strip().lower(), answer)    # Freefall's [y/N]
        return answer

    # ---- speaking
    def _piper_voice(self):
        if self._piper is None and not self._piper_failed:
            try:
                from piper import PiperVoice
                self._piper = PiperVoice.load(config.PIPER_MODEL)
            except Exception:
                self._piper_failed = True   # not installed / voice file missing: use the macOS voice
        return self._piper

    _el_blocked_until = 0.0

    def _synth_elevenlabs(self, sentence: str, path: str) -> bool:
        """ElevenLabs -> wav at `path`. Any problem (no key, no credits, offline, plan doesn't allow the voice) returns
        False so the caller falls back to the offline voice; we then stay off it for a while instead of retrying every sentence."""
        if not config.ELEVENLABS_API_KEY or time.time() < self._el_blocked_until:
            return False
        month = f"el_chars_{datetime.now():%Y-%m}"
        used = int((store.query("SELECT value FROM meta WHERE key=?", (month,)) or [{"value": 0}])[0]["value"] or 0)
        text = guard.redact(sentence)                      # never send secrets to a cloud voice
        if used + len(text) > config.ELEVENLABS_MONTHLY_CHARS:
            self._el_blocked_until = time.time() + 3600
            print("(ElevenLabs monthly character budget reached: using the Mac voice.)")
            return False
        try:
            import httpx
            r = httpx.post(f"https://api.elevenlabs.io/v1/text-to-speech/{config.ELEVENLABS_VOICE_ID}",
                           params={"output_format": "pcm_16000"}, timeout=20,
                           headers={"xi-api-key": config.ELEVENLABS_API_KEY},
                           json={"text": text, "model_id": config.ELEVENLABS_MODEL})
        except Exception:
            self._el_blocked_until = time.time() + 60      # offline / timeout: try again in a minute
            return False
        if r.status_code != 200:
            why = {401: "the API key was rejected", 402: "your ElevenLabs plan doesn't include this voice via the API",
                   429: "rate limited"}.get(r.status_code, f"error {r.status_code}")
            print(f"(ElevenLabs: {why}; using the Mac voice for now.)")
            self._el_blocked_until = time.time() + (60 if r.status_code == 429 else 1800)
            return False
        with wave.open(path, "wb") as w:
            w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000)
            w.writeframes(r.content)
        store.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (month, str(used + len(text))))
        return True

    def _synth(self, sentence: str):
        """Render one sentence to a wav file (ElevenLabs, Piper, or the macOS voice via `say -o`). None = play it live."""
        path = os.path.join(tempfile.gettempdir(), f"assistant_tts_{os.getpid()}_{time.time_ns()}.wav")
        if config.TTS_ENGINE == "elevenlabs" and self._synth_elevenlabs(sentence, path):
            return path
        voice = self._piper_voice() if config.TTS_ENGINE == "piper" else None
        if voice is not None:
            try:
                with wave.open(path, "wb") as w:
                    voice.synthesize_wav(sentence, w)
                return path
            except Exception:
                self._piper_failed = True
        if macos.IS_MAC:
            aiff = path[:-4] + ".aiff"
            try:
                subprocess.run(["say", "-v", config.TTS_VOICE, "-r", str(config.TTS_RATE), "-o", aiff, "--", sentence],
                               check=True, capture_output=True, timeout=30)
                subprocess.run(["afconvert", "-f", "WAVE", "-d", "LEI16@16000", "-c", "1", aiff, path],
                               check=True, capture_output=True, timeout=30)
                return path
            except Exception:
                return None
            finally:
                try:
                    os.remove(aiff)
                except OSError:
                    pass
        return None

    @staticmethod
    def _envelope(path: str):
        """Loudness of our own speech per 100 ms, so we can tell it apart from the user talking over it."""
        import numpy as np
        try:
            with wave.open(path, "rb") as w:
                sr, n = w.getframerate(), w.getnframes()
                x = np.frombuffer(w.readframes(n), dtype=np.int16).astype("float32") / 32768
                if w.getnchannels() > 1:
                    x = x.reshape(-1, w.getnchannels()).mean(axis=1)
            hop = max(1, sr // 10)
            return np.array([float(np.sqrt(np.mean(x[i:i + hop] ** 2))) for i in range(0, len(x), hop) if len(x[i:i + hop])])
        except Exception:
            return None

    @staticmethod
    def _sentences(text: str) -> list:
        parts = [p.strip() for p in re.split(r"(?<=[.!?:;])\s+|\n+", text) if p.strip()]
        out = []
        for p in parts:                       # merge tiny fragments so playback isn't choppy
            if out and (len(out[-1]) < 10 or len(p) < 10):
                out[-1] += " " + p
            else:
                out.append(p)
        return out or [text]

    def _wake_model_for_barge(self):
        """The wake-word model, if this run uses it (WAKE_MODE=wakeword): listened to while we talk, so saying
        the wake word always stops the reply. None when it isn't loaded or can't be."""
        if config.WAKE_MODE != "wakeword" or config.BARGE_WAKE in ("0", "false", "off"):
            return None
        try:
            return self._load_wake()
        except Exception:
            return None

    def _wake_heard(self, data, st) -> bool:
        """Feed 100 ms of mic audio to the wake-word model (in its own 80 ms chunks); True when it fires."""
        import numpy as np
        model = st.get("wake")
        if model is None:
            return False
        x = np.clip(np.asarray(data, dtype="float32") * 32767, -32768, 32767).astype("int16")
        pending = np.concatenate([st.get("wake_rest", np.zeros(0, dtype="int16")), x])
        fired = False
        while len(pending) >= 1280:
            chunk, pending = pending[:1280], pending[1280:]
            st["peaks"] = (st.get("peaks", []) + [int(np.abs(chunk).max())])[-30:]
            try:
                scores = model.predict(self._boost(chunk, max(st["peaks"])))
            except Exception:
                st["wake"] = None                        # never let the wake model break playback
                return False
            if scores and max(scores.values()) > config.WAKE_THRESHOLD:
                fired = True
        st["wake_rest"] = pending
        if fired and hasattr(model, "reset"):
            model.reset()
        return fired

    @staticmethod
    def _stop_playing(proc):
        try:
            proc.terminate()
            if proc.pid is not None:
                os.kill(proc.pid, signal.SIGCONT)        # in case it was paused: let the terminate take effect
        except (OSError, TypeError, AttributeError):
            pass

    @staticmethod
    def _pause_playing(proc) -> bool:
        """Pause our speech (the echo-free player pauses itself; afplay/say get SIGSTOP). False if it can't."""
        if hasattr(proc, "pause"):
            proc.pause()
            return True
        try:
            os.kill(proc.pid, signal.SIGSTOP)
            return True
        except (OSError, TypeError):
            return False

    @staticmethod
    def _resume_playing(proc):
        if hasattr(proc, "resume"):
            proc.resume()
            return
        try:
            os.kill(proc.pid, signal.SIGCONT)
        except (OSError, TypeError):
            pass

    @staticmethod
    def _calm_down(st):
        """After a false alarm the bar goes up (boost); bring it back down over a few seconds, so one noise
        doesn't leave it deaf to you for the rest of a long answer."""
        base = st.setdefault("boost0", st.get("boost", 1.0))
        b = st.get("boost", 1.0)
        if b > base:
            st["boost"] = base + (b - base) * 0.97

    def _catch_up(self, stream, st) -> bool:
        """Between sentences the mic keeps recording while nobody reads it. Throw that backlog away, or the echo
        check would compare old sound with the new sentence (and react seconds late). If the user spoke in the
        gap, while we were silent, count it toward an interruption straight away. True if the wake word was said."""
        import numpy as np
        try:
            n = int(getattr(stream, "read_available", 0) or 0)
        except Exception:
            n = 0
        if n < 1600:
            return False
        data, _ = stream.read(n - n % 1600)
        data = np.squeeze(data).copy()
        blocks = [data[i:i + 1600] for i in range(0, len(data), 1600)]
        st["buf"] = (st["buf"] + blocks)[-6:]
        bar = st.get("floor", 0.035) * st.get("boost", 1.0)
        loud = 0
        woke = False
        for i, b in enumerate(blocks):
            woke = self._wake_heard(b, st) or woke
            if i >= 2:                                   # the first 0.2 s is our last word dying away in the room
                loud = loud + 1 if float(np.sqrt(np.mean(b ** 2))) > bar else 0
        st["hot"] = loud
        return woke

    def _wait(self, proc, stream, st, env=None) -> bool:
        """Wait for playback to end. Returns True if the user started talking over it (playback is stopped).
        With `env` (our own loudness over time) the echo of our voice is predicted block by block, so a short word
        like "stop" in a pause or over a quiet syllable is caught; without it a fixed echo level is used."""
        import numpy as np
        if stream is None:
            k = 0
            while proc.poll() is None:
                if self.stop_requested:
                    proc.terminate()
                    return True
                if self.visualizer is not None:
                    level = float(env[min(k, len(env) - 1)]) * 3 if env is not None and len(env) \
                        else 0.3 + 0.2 * math.sin(k * 0.5)
                    self.visualizer.set_level(min(1.0, level))
                time.sleep(0.05)
                k += 1
            return False
        st.setdefault("k", 0)
        st.setdefault("gains", [])
        while proc.poll() is None:
            if self.stop_requested:
                proc.terminate()
                return True
            data, _ = stream.read(1600)
            data = np.squeeze(data).copy()
            rms = float(np.sqrt(np.mean(data ** 2)))
            st["buf"] = (st["buf"] + [data])[-6:]
            st["t"] += 0.1
            st["k"] += 1
            if self._wake_heard(data, st):
                # "Hey Jarvis" over the reply: always means "stop and listen", however loud the speakers are.
                self._stop_playing(proc)
                print("(heard the wake word: stopped talking, listening...)")
                self.barge_audio, self.barge_text = None, None
                return True
            if self.visualizer is not None:
                lvl = float(env[min(st["k"], len(env) - 1)]) * 3 if env is not None and len(env) else rms * 10
                self.visualizer.set_level(min(1.0, lvl))
            if env is not None and len(env):
                k = st["k"]
                expected = float(env[max(0, k - 3):k + 2].max()) if k - 3 < len(env) else 0.0
                if st["t"] < 0.8:                        # calibrate: how much of our voice does the mic pick up?
                    if expected > 0.02:
                        st["gains"].append(rms / expected)
                    continue
                gain = sorted(st["gains"])[len(st["gains"]) // 2] if st["gains"] else 0.3
                hot = rms > (min(gain, 3.0) * expected * 2.0 + st.get("floor", 0.035)) * st.get("boost", 1.0)
                need = st.get("need", 3)                 # 0.3 s of unexpected sound (0.4 s on speakers)
                if config.WAKE_DEBUG:
                    print(f"    k={k:3d} mic={rms:.3f} expected_echo={min(gain, 3.0) * expected:.3f} (own voice {expected:.3f}, gain {gain:.2f}) {'HOT' if hot else ''}")
            else:
                if st["t"] < 0.8:
                    st["base"] = max(st["base"], rms)
                    continue
                hot = rms > max(st.get("floor", 0.03), 2.5 * st["base"]) * st.get("boost", 1.0)
                need = st.get("need", 3)
            st["hot"] = st["hot"] + 1 if hot else 0
            if not hot:
                self._calm_down(st)
            if st["hot"] >= need:
                # Something loud: PAUSE our speech and listen. If it's really the user, stop for good; if it was
                # a noise, resume exactly where we were, so we never leave a sentence half said.
                if self._heard_user(proc, stream, st):
                    return True
                st["hot"] = 0
        return False

    def _barge_word(self, heard: str, text: str) -> bool:
        """A clear "stop" / "wait" / "Jarvis" heard over our reply. Checked on what's left after our own words are
        removed, or on the whole of it when we weren't saying that word ourselves (so our own "wait" can't stop us)."""
        if text and self._BARGE_WORDS.search(text):
            return True
        said = (self.speaking_text or "").lower()
        return bool(heard) and any(m.group(0).lower() not in said for m in self._BARGE_WORDS.finditer(heard))

    def _heard_user(self, proc, stream, st) -> bool:
        import numpy as np
        if not self._pause_playing(proc):
            return False
        st.setdefault("boost0", st.get("boost", 1.0))
        st["pauses"] = st.get("pauses", 0) + 1
        # When you stop talking: a little above the room's noise, or well below how loud you were. (It used to be a
        # fixed 0.012, about the level of a normal voice on a MacBook mic, so it often stopped after one word.)
        room = min(0.012, max(0.004, 3.0 * self.last_noise))
        audio, quiet, peak = list(st["buf"]), 0.0, 0.0
        for _ in range(60):                                # up to 6 s of what the user says
            data, _ = stream.read(1600)
            data = np.squeeze(data).copy()
            audio.append(data)
            rms = float(np.sqrt(np.mean(data ** 2)))
            peak = max(peak, rms)
            quiet = 0.0 if rms > max(room, 0.3 * peak) else quiet + 0.1
            if quiet >= 0.6 and len(audio) >= 12:
                break
        heard, _ = self.transcribe(np.concatenate(audio), fast=True)
        # The first 0.6 s (from before the pause) can still hold our own last words: keep only what's new.
        text = self._strip_echo(heard, self.speaking_text)
        own_voice = bool(heard) and not text
        if own_voice:                                      # we heard ourselves: be less jumpy for a while
            st["boost"] = min(st.get("boost", 1.0) * 1.4, 3.0 * st["boost0"])
        elif not text:                                     # a noise: a little less jumpy too
            st["boost"] = min(st.get("boost", 1.0) * 1.2, 3.0 * st["boost0"])
        log.info("talking over: heard %r (kept %r, confidence %.2f)", heard, text, self.last_conf)
        # Clear speech only: a sound the echo canceller can't remove (an app's chime as it opens, a notification)
        # comes back from Whisper as a few low-confidence words ("The second ducky" right after "Opening WhatsApp").
        # Missing a real interruption costs little: you're heard as soon as the sentence ends.
        if self._barge_word(heard, text) or (text and self.last_conf > -0.8 and not self._JUNK.match(text)):
            self._stop_playing(proc)                       # (SIGCONT too, so a paused afplay can take the terminate)
            self.barge_audio, self.barge_text = None, text or heard
            return True
        self._resume_playing(proc)                         # false alarm: carry on talking
        return False

    _EMOJI = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200d\u2B50\u2B06\u2934\u3030]+")

    @classmethod
    def tts_clean(cls, text: str) -> str:
        """Text as it should be SPOKEN: no links, e-mail addresses, emoji or list markers read out letter by letter."""
        t = re.sub(r"https?://\S+", "link", text)
        t = re.sub(r"\s*<[^<>\s]*@[^<>\s]*>", "", t)                       # "Priya <priya@x.com>" -> "Priya"
        t = re.sub(r"#(\d+)\s*\[unread\]", r"Number \1, unread:", t)        # check_mail lines
        t = re.sub(r"#(\d+)", r"Number \1", t)
        t = cls._EMOJI.sub("", t)
        t = re.sub(r"[*#`_>\[\]]", "", t)
        return re.sub(r"[ \t]{2,}", " ", t).strip()

    def speak(self, text: str, barge: bool = True, settle: bool = True, shown: bool = False):
        clean = self.tts_clean(text)
        if not shown:                                   # shown: already printed word by word as the AI wrote it
            print(f"Assistant: {text}")
        self._last_prompt = None                        # after a reply, say again how to talk to it
        self._start_ptt()
        if self.visualizer is not None:
            self.visualizer.set_mode("speaking")
        with self._speak_lock:
            self.speaking, self.stop_requested = True, False
            self.speaking_text = clean
            stream = None
            mic_locked = False
            helper = None
            self.echo_free = False
            if barge and self.barge_enabled() and threading.current_thread() is threading.main_thread():
                # Non-blocking: if something else (e.g. the phone-triggered background listener)
                # currently owns the mic, just speak without barge-in for this utterance rather
                # than stall the reply waiting for it to finish.
                if self._mic_lock.acquire(timeout=0.3):     # a waiting recording gives it up within 0.1 s
                    mic_locked = True
                    helper = self._echo_helper()
                    started = helper is not None and helper.begin()
                    if helper is not None and not started:
                        # One fresh try with a new helper (a new audio engine) before falling back for this run.
                        self._echo.failed(f"macOS voice processing didn't start ({helper.error or 'no answer'})")
                        retry = getattr(self._echo, "retry", None)
                        helper = self._echo.helper if retry is not None and retry() else None
                        started = helper is not None and helper.begin()
                        if helper is not None and not started:
                            self._echo.failed(f"macOS voice processing didn't start ({helper.error or 'no answer'})")
                            self._echo.get()                    # says once, in plain words, that it's off
                        helper = helper if started else None
                    if started:
                        # macOS echo cancellation: we play through it and the mic it gives back has our voice taken out.
                        stream, self.echo_free = helper.mic(), True
                    else:
                        helper = None
                        try:
                            stream = self._audio().InputStream(samplerate=16000, channels=1, dtype="float32", blocksize=1600,
                                                               device=self.input_device())
                            stream.start()
                        except Exception:
                            stream = None
                            self._mic_lock.release()
                            mic_locked = False
            st = {"buf": [], "t": 0.0, "base": 0.0, "hot": 0, "k": 0, "gains": []}
            # Your voice has to stand out from the room by this much (it used to be a fixed 0.035 on the speakers,
            # times 1.5: more than ordinary speech reaches on a MacBook mic, so only shouting ever stopped it).
            room = min(0.035, max(0.012, 3.0 * self.last_noise))
            if stream is not None and self.echo_free:
                # Our own voice is already taken out of the mic: a normal speaking voice is enough, speakers or not.
                st["floor"], st["need"] = room, 3
            elif stream is not None and self.using_speakers():
                # The mic hears every word we say: ask for a clearer, longer sound before pausing to check.
                st["floor"], st["boost"], st["need"] = room, 1.5, 4
            elif stream is not None:
                # Earbuds or headphones: the mic hears little of us, so a normal speaking voice is enough
                # (the old fixed bar was about three times the level of ordinary speech on a MacBook mic).
                st["floor"] = room
            if stream is not None:
                st["wake"] = self._wake_model_for_barge()
                if st["wake"] is not None and hasattr(st["wake"], "reset"):
                    st["wake"].reset()
                if st["wake"] is not None and config.WAKE_WORD.split("_")[-1].lower() in clean.lower():
                    st["wake"] = None                    # we're saying the wake word ourselves: don't stop on it
            sentences = self._sentences(clean)
            pool = ThreadPoolExecutor(1)
            try:
                fut = pool.submit(self._synth, sentences[0])
                for i, sentence in enumerate(sentences):
                    wav = fut.result()
                    if i + 1 < len(sentences):
                        fut = pool.submit(self._synth, sentences[i + 1])   # prepare the next while this one plays
                    env = None
                    if stream is not None and self._catch_up(stream, st):
                        print("(heard the wake word: stopped talking, listening...)")
                        self.barge_audio, self.barge_text = None, None
                        self.barged = True
                        if wav:
                            try:
                                os.remove(wav)
                            except OSError:
                                pass
                        break
                    if wav:
                        env = self._envelope(wav)
                        proc = helper.play(wav) if helper is not None else subprocess.Popen(["afplay", wav])
                    elif macos.IS_MAC:
                        proc = subprocess.Popen(["say", "-v", config.TTS_VOICE, sentence])
                    else:
                        print(f"[say] {sentence}")
                        continue
                    st["k"] = 0                      # envelope index restarts with every sentence
                    self._playing = proc
                    try:
                        cut = self._wait(proc, stream, st, env)
                    finally:
                        self._playing = None
                    if wav:
                        try:
                            os.remove(wav)
                        except OSError:
                            pass
                    if cut:
                        self.barged = True
                        break
            finally:
                pool.shutdown(wait=False)
                if stream is not None:
                    stream.stop()
                    stream.close()
                if mic_locked:
                    self._mic_lock.release()
                if st.get("pauses") or config.WAKE_DEBUG:
                    log.info("talking over: %s, paused to check %d time(s), %s", "echo cancelled" if self.echo_free
                             else ("speakers" if self.using_speakers() else "headphones"), st.get("pauses", 0),
                             "you stopped it" if self.barged else "it finished")
                self.echo_free = False
        self.last_spoken, self.spoke_end, self.speaking_text, self.speaking = clean, time.time(), "", False
        self.follow_until = time.time() + 15 if clean.rstrip().endswith("?") and barge else 0.0   # asked something: no wake word needed to answer
        if self.visualizer is not None:
            self.visualizer.set_mode("idle")
            self.visualizer.set_level(0.0)
        if not self.barged and settle:
            time.sleep(0.8 if self.using_speakers() else 0.4)   # let the room's echo die down before listening again
        self.last_active = time.time()

    def _echo_helper(self):
        """The macOS echo cancelling helper if it's built and running (it builds in the background on first use)."""
        if self._echo is None:
            from .macaudio import EchoFree, enabled
            if not enabled():
                return None
            self._echo = EchoFree()
        return self._echo.get()

    def close(self):
        """Shutdown: stop talking now (afplay/say are separate processes and would otherwise keep going)."""
        self.stop_requested = True
        proc = self._playing
        if proc is not None and proc.poll() is None:
            try:
                proc.terminate()
                proc.wait(timeout=2)
            except Exception:
                pass
        if self._echo is not None:
            self._echo.close()
        if self._hotkey is not None:
            self._hotkey.stop()

    # Checked in this order on purpose: a refusal word anywhere in the reply wins, even if the
    # same reply also contains a word from _CONFIRM_YES ("no, don't do it" contains "do it";
    # "not sure" contains "sure"). Only a reply with NO refusal word and at least one clear
    # affirmative word counts as yes. Anything else - silence, "maybe", "what?" - is unclear and
    # is treated as no (after a retry), never as an approval.
    # Phrases that mean yes even though they contain a refusal word ("yes, why not", "no problem").
    # They're turned into "yes" before the refusal check, so "why not" is a yes, while "no, don't"
    # or "of course not" still contain a refusal word afterwards and stay a no.
    _CONFIRM_YES_IDIOMS = re.compile(r"\b(why not|no problem|not a problem|no worries|of course|absolutely|definitely)\b")
    _CONFIRM_NO = re.compile(r"\b(no|nope|nah|negative|don'?t|do\s*not|dont|cancel|deny|denied|stop|wait|not)\b")
    _CONFIRM_YES = re.compile(r"\b(yes|yeah|yea|yep|yup|ya|affirmative|approve|approved|go\s*ahead|go\s*on|do\s*it|confirmed|correct|"
                              r"sure|okay|ok|alright|all\s*right|fine|send\s*it|send|proceed|please\s*do|carry\s*on|sounds\s*good|"
                              r"right|exactly|done)\b")

    @classmethod
    def parse_confirm(cls, heard: str):
        """True for a clear yes, False for any refusal, None when it's unclear (ask again)."""
        if looks_repeated(heard or "", min_times=4):
            return None              # "no. no. no. no. no. no.": Whisper repeating itself on noise, not an answer
        heard = cls._CONFIRM_YES_IDIOMS.sub(" yes ", (heard or "").lower())
        heard = re.sub(r"\bthat'?s\s+(?:all\s*right|alright|fine|right|correct|good)\b", " yes ", heard)
        if cls._CONFIRM_NO.search(heard):
            return False
        if cls._CONFIRM_YES.search(heard):
            return True
        return None

    def confirm(self, description: str) -> bool:
        """Spoken yes/no approval. Strict: refusal words are checked first and win; only a
        clear, unambiguous affirmative counts as yes; anything else is treated as no."""
        first = description.split("\n", 1)[0]
        spoken = first if len(first) <= 140 and "\n" not in description else first[:100].rsplit(" ", 1)[0] + ", the details are on screen"
        # Always shown on screen in full (who it goes to and the exact words), even when it's also read out;
        # long text (code, an email body) is shown rather than read out.
        print(f"\n  APPROVAL NEEDED:\n  {description}\n")
        mode = getattr(self, "ptt_mode", "off")
        how = "say yes or no"
        if mode != "off":
            how = f"hold {self.ptt_display} and say yes or no" if mode == "only" else \
                  f"say yes or no (or hold {self.ptt_display} and say it)"
        if getattr(self, "_ptt_thread", None) is not None:
            how += ", or type y or n and press Enter"
        print(f"  ({how})")
        self._listen_paused.set()        # make the wake-word listener (phone mode) hand over the mic
        self._typed_answer = None        # only what's typed after the question counts
        self.last_unclear = False
        if getattr(self, "_typed_wanted", None) is None:
            self._typed_wanted = threading.Event()
        self._typed_wanted.set()
        if mode != "off":                # a press from before the question isn't the answer
            self._ptt_used_at = max(self._ptt_used_at, self._ptt_pressed_at)
        try:
            # Asked the very same thing a moment ago ("send it" after a no): don't read the whole thing out again.
            again = self._last_confirm[0] == description and time.time() - self._last_confirm[1] < 180
            self._last_confirm = (description, time.time())
            for attempt in range(2):
                if attempt:
                    ask = "Sorry, I didn't catch that. Yes or no?"
                elif again:
                    ask = "Same as before, so just yes or no?"
                else:
                    ask = f"I need your approval to {spoken}. Say yes or no."
                self.speak(ask, barge=False)
                heard = self.listen_now().lower()
                print(f"(heard: {heard!r})")
                answer = self.parse_confirm(heard)
                if answer is not None:
                    return answer
                # unclear (empty, off-topic, Whisper repeating itself) - ask once more, briefly, before defaulting to no
            self.last_unclear = True     # not a no: a yes said or typed in the next minute still counts (core.LATE_YES)
            self.speak("I didn't catch a clear yes, so I haven't done it. If you meant yes, say or type yes now.",
                       barge=False)
            return False
        finally:
            if getattr(self, "_typed_wanted", None) is not None:
                self._typed_wanted.clear()
            self._typed_answer = None
            self._listen_paused.clear()
