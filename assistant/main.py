"""Jarvis, rebuilt Freefall's way: hold Control+Space and talk (or type), let go, and it acts.

    you hold the key -> the mic records -> speech to text -> instant command or the brain
    the brain writes command lines -> each runs through the safety gate as soon as it's written -> `say` lines are
    spoken while the rest is still being written

Holding the key, or saying "hey Jarvis" (wake.py), is how Jarvis knows you're talking to it.
"""
from __future__ import annotations

import logging
import os
import queue
import re
import subprocess
import sys
import threading
import time
from pathlib import Path

from . import actions, away, config, gate, gemini, hearing, hotkey, instant, macos, pointer
from .brain import Brain
from .screen_brain import ScreenBrain
from .commands import Command
from .mic import Recorder
from .speech import Speaker

log = logging.getLogger("main")


SCREEN = {"brain": None}      # screen control, set up in main()


def execute(cmd: Command) -> actions.Result:
    a = cmd.args
    if cmd.verb == "click":
        res = actions.click(a)
        if (not res.ok and "name" in a and "can find" in res.text and SCREEN["brain"] is not None
                and gemini.available() and not gemini.paused()):
            # Not in the Accessibility tree (a web page or a game often isn't): only now spend a look with Gemini.
            return SCREEN["brain"].run(f'click "{a["name"]}"', a.get("request") or a["name"])
        return res
    if cmd.verb == "screen":
        if SCREEN["brain"] is None:
            return actions.Result(False, "Screen control isn't set up.")
        return SCREEN["brain"].run(a["task"], a.get("request") or a["task"])
    if cmd.verb == "open":
        return actions.open_target(a["target"], a.get("browser"))
    if cmd.verb == "search":
        return actions.search(a["query"], a.get("site", "google"), a.get("browser"))
    if cmd.verb == "read":
        return actions.read(a["target"])
    if cmd.verb == "whatsapp":
        return actions.whatsapp(a["to"], a["text"])
    if cmd.verb == "type":
        return actions.type_text(a["text"])
    if cmd.verb == "press":
        return actions.press(a["keys"])
    return actions.Result(False, f"Nothing runs {cmd.verb}.")


class Inputs:
    """Push-to-talk presses and typed lines, in the order they happened. Everything you say or type goes through here,
    a request and a yes or no alike."""

    def __init__(self, speaker: Speaker, recorder: Recorder):
        self.events: "queue.Queue[tuple]" = queue.Queue()
        self.speaker, self.recorder = speaker, recorder
        self.held = threading.Event()
        self.display = "Control+Space"
        self.busy = threading.Event()            # a request is being worked on
        self.cancel = threading.Event()          # stop it between steps (the key pressed, or "stop" typed)
        self.asking = False                      # a yes/no question is open: the key answers it, doesn't stop
        self.wake = None                         # wake.WakeWord when "hey Jarvis" is on

    # hotkey callbacks (the helper's thread)
    def down(self):
        if self.wake is not None:
            self.wake.paused = True              # holding the key: no wake word inside the request
        self.speaker.stop()                      # pressing the key while it talks stops it, so you can talk
        # The app in front when he starts talking is where "type ..." goes (Dec 22: it went into Terminal). Read in
        # the background so the recording isn't held up.
        threading.Thread(target=lambda: actions.remember(actions.front_app()), daemon=True).start()
        if self.busy.is_set() and not self.asking:
            self.cancel.set()                    # and stops a job on the screen between steps
            print("  (stopping after this step)", flush=True)
        self.held.set()
        if self.recorder.recording():
            # Already recording hands-free (the answer to a question, or after "hey Jarvis"): this press joins that
            # recording. Dec 24: a press during the answer became a second, empty press, handled only after the
            # reply was spoken ("0.0 s of sound for 11.4 s held").
            self._joined = True
            log.info("key pressed while already recording hands-free: joined that recording")
            return
        if not self.recorder.start():
            print(f"  (the microphone didn't open: {self.recorder.error})", flush=True)
        self.events.put(("down", None))

    def up(self):
        self.held.clear()
        if getattr(self, "_joined", False):
            self._joined = False
            return
        self.events.put(("up", self.recorder.now()))  # when the key really came up, not when the press is handled

    # the wake word (the mic's thread)
    def woke(self):
        """"Hey Jarvis": like pressing the key. It stops Jarvis talking at once (talking over it) and stops a job
        between steps, then the next thing said is recorded until a pause."""
        if self.held.is_set() or self.recorder.recording():
            return
        self.speaker.stop()
        if self.busy.is_set() and not self.asking:
            self.cancel.set()
            print("  (stopping after this step)", flush=True)
        threading.Thread(target=lambda: actions.remember(actions.front_app()), daemon=True).start()
        self.events.put(("wake", "hey Jarvis"))

    def listen_for_answer(self):
        """After a yes/no question: listen for the answer with no wake word or key (ANSWER_HANDS_FREE)."""
        self.events.put(("wake", "answer"))

    def _hands_free(self, why: str):
        """Record from now until he pauses. (words, sureness), or None when nothing was said."""
        from . import wake
        if self.wake is not None:
            self.wake.paused = True
        try:
            if why == "hey Jarvis":
                wake.chime()
            print("  ● listening" + (" (heard hey Jarvis)" if why == "hey Jarvis" else " for your answer")
                  + ", pause when you're done", flush=True)
            ep, done, result = wake.Endpointer(), threading.Event(), {}

            def listen(block):
                if not done.is_set() and (r := ep.feed(block)):
                    result["r"] = r
                    done.set()
            if not self.recorder.start(preroll=config.WAKE_PREROLL if why == "hey Jarvis" else 0.0):
                print(f"  (the microphone didn't open: {self.recorder.error})", flush=True)
                return None
            self.recorder.listeners.append(listen)
            try:
                done.wait(config.WAKE_MAX_SECONDS + 2)
            finally:
                self.recorder.listeners.remove(listen)
            audio = self.recorder.stop(tail=0.1)
        finally:
            if self.wake is not None:
                self.wake.paused = False
        if result.get("r") != "done":
            print("  (heard nothing after that)" if why == "hey Jarvis" else "  (no answer heard)", flush=True)
            return None
        try:
            words, sure = hearing.hear(audio)
        except hearing.HearingError as e:
            print(f"  (couldn't turn that into words: {e})", flush=True)
            return None
        if not words:
            print(f"  (didn't catch any words: {hearing.last_why['text'] or 'no words in it'})", flush=True)
            return None
        return words, sure

    def start_typing(self):
        if not sys.stdin or not sys.stdin.isatty():
            return

        def loop():
            while True:
                line = sys.stdin.readline()
                if not line:
                    return
                if line.strip():
                    if self.busy.is_set() and not self.asking and hearing.is_stop(line.strip()):
                        self.cancel.set()
                        print("  (stopping after this step)", flush=True)
                        continue
                    self.events.put(("typed", line.strip()))
        threading.Thread(target=loop, daemon=True, name="typing").start()

    def next(self, timeout: float = None):
        """("said", words, sureness) or ("typed", words, 0.0) for the next thing you said or typed; None on timeout."""
        end = None if timeout is None else time.time() + timeout
        while True:
            left = None if end is None else max(0.0, end - time.time())
            try:
                kind, value = self.events.get(timeout=left)
            except queue.Empty:
                return None
            if kind == "typed":
                return ("typed", value, 0.0)
            if kind == "wake":
                got = self._hands_free(value)
                if got is None:
                    continue
                return ("said", got[0], got[1])
            if kind == "down":
                print("  ● listening, let go when you're done", flush=True)
                later, up_at = [], None
                while True:                          # wait for the release (typed lines meanwhile come after)
                    k, v = self.events.get()
                    if k == "up":
                        up_at = v
                        break
                    if k == "typed":
                        later.append((k, v))
                for item in later:
                    self.events.put(item)
                if not self.recorder.recording():
                    # Its recording was already taken (by a hands-free answer that ended first): nothing to hear.
                    log.info("a press whose recording was already taken: skipped")
                    continue
                audio = self.recorder.stop(up_at=up_at)
                if self.wake is not None:
                    self.wake.paused = False
                short, skip = self.recorder.why_empty(audio)
                if skip:                             # a tap, or the mic sent nothing: not worth sending anywhere
                    print(f"  (didn't catch any words: {short})", flush=True)
                    continue
                try:
                    words, sure = hearing.hear(audio)
                except hearing.HearingError as e:
                    print(f"  (couldn't turn that into words: {e})", flush=True)
                    continue
                if not words:
                    why = short or hearing.last_why["text"] or "no words in it"
                    print(f"  (didn't catch any words: {why})", flush=True)
                    continue
                return ("said", words, sure)


def make_ask(inputs: Inputs, speaker: Speaker):
    """Ask a yes or no question. Answer by holding the key and saying it, or by typing y or n. No answer within
    CONFIRM_TIMEOUT seconds, or anything that isn't a plain yes, is a no. An answer with other words in it ("no,
    Manvita") is a correction: a no that also says what to do instead (gate.Correction)."""
    def ask(question: str) -> bool:
        inputs.asking = True
        try:
            return _ask(question)
        finally:
            inputs.asking = False

    def _ask(question: str) -> bool:
        print(f"\n  ASKING: {question}\n  (hold {inputs.display} and say yes or no, or type y or n and press Enter)",
              flush=True)
        speaker.say(question, show=False)
        speaker.wait(20)
        if inputs.wake is not None and config.ANSWER_HANDS_FREE:
            inputs.listen_for_answer()               # say yes or no with no key or wake word
        for attempt in range(2):
            got = inputs.next(timeout=config.CONFIRM_TIMEOUT)
            if got is None:
                print("  (no answer, so no)", flush=True)
                return False
            print(f"  You: {got[1]}", flush=True)
            how, fix = hearing.read_answer(got[1])
            if how == "fix":
                # Never "Yes or no?" after a correction: a yes to that went to the misheard name on Dec 22.
                print(f"  (that's a correction, so I won't do it as asked: {fix})", flush=True)
                return gate.Correction(fix)
            if how != "unclear":
                return how == "yes"
            if attempt == 0:
                speaker.say("Yes or no?")
                if inputs.wake is not None and config.ANSWER_HANDS_FREE:
                    speaker.wait(10)
                    inputs.listen_for_answer()
        return False
    return ask


def code_version() -> str:
    """Which code is running ("Code: dev, 5d017f0 from Dec 19 06:09"), so a log shows at once whether a fix is in."""
    root = str(Path(__file__).resolve().parent.parent)
    try:
        def git(*args):
            return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=5).stdout.strip()
        branch = git("rev-parse", "--abbrev-ref", "HEAD")
        head = git("log", "-1", "--format=%h from %cd", "--date=format:%b %d %H:%M")
    except Exception:
        return ""
    return f"Code: {branch}, {head}" if branch and head else ""


def startup_lines() -> list:
    lines = []
    if config.GROQ_API_KEY:
        lines.append(f"✓ Brain: Groq ({config.GROQ_MODEL}), then Ollama ({config.OLLAMA_MODEL}) if Groq is busy")
    else:
        lines.append(f"! No GROQ_API_KEY in .env: using Ollama ({config.OLLAMA_MODEL}) on this Mac")
    if config.STT == "groq" and config.GROQ_API_KEY:
        lines.append(f"✓ Hearing: Groq {config.GROQ_STT_MODEL} (your recording goes to Groq while you hold the key)")
    else:
        lines.append(f"✓ Hearing: Whisper {config.WHISPER_MODEL} on this Mac")
    if config.TTS_ENGINE == "gemini" and config.GEMINI_API_KEY:
        lines.append(f"✓ Voice: Gemini {config.GEMINI_TTS_VOICE or config.LIVE_VOICE} (each reply's text goes to Google to be "
                     "spoken; the Mac voice if Gemini can't). TTS_ENGINE=mac in .env for the Mac voice only")
    if config.GEMINI_API_KEY:
        lines.append(f"✓ Screen control: Gemini ({config.GEMINI_MODEL}), only for jobs that need to see the screen "
                     "(a screenshot goes to Google each step)")
    else:
        lines.append("- Screen control is off: add GEMINI_API_KEY to .env to let me see the screen and click around")
    if macos.IS_MAC and not macos.accessibility_ok(max_age=0):
        lines.append(f"! Typing, keys and WhatsApp need Accessibility: {macos.ACCESSIBILITY_HOW}")
    return lines


MIC_UP = re.compile(r"^\W*(?:please\s+)?(?:turn|raise|put|set|bring)\s+(?:up\s+)?(?:the\s+|my\s+)?(?:mic|microphone)"
                    r"(?:\s+(?:volume|level|input))?(?:\s+up)?(?:\s+to\s+\d+(?:\s*(?:percent|%))?)?\W*$", re.I)
GOOD_MIC_LEVEL = 85


def raise_mic(level: int = GOOD_MIC_LEVEL) -> bool:
    try:
        macos.osascript(f"set volume input volume {int(level)}")
        return True
    except Exception as e:
        log.warning("couldn't set the input volume: %s", e)
        return False


def offer_mic_level(ask, speaker):
    """On Dec 19 the Mac's input volume was 27 out of 100 and most push-to-talk clips came back with no words. Offer
    once at start to turn it up: it's his Mac's setting, so only on his yes."""
    vol = macos.input_volume()
    if vol is None or vol >= 50:
        return
    if ask(f"Your Mac's microphone level is {vol} out of 100, so I hear you faintly and miss words. "
           f"Should I turn it up to {GOOD_MIC_LEVEL}?"):
        speaker.say(f"Done, it's at {GOOD_MIC_LEVEL}." if raise_mic() else "I couldn't change it. "
                    "It's in System Settings, Sound, Input.")
    else:
        print("  (left as it is; say 'turn up my mic' any time)")


def start_wake_word(inputs: Inputs, recorder: Recorder, speaker: Speaker) -> None:
    """ "Hey Jarvis" (wake.py), when WAKE_WORD is on: heard on this Mac, nothing is sent to listen for it."""
    if not config.WAKE_WORD:
        print("- \"Hey Jarvis\" is off: pip install openwakeword (or set WAKE_WORD=1) to talk without the key")
        return
    from . import wake
    w = wake.WakeWord(inputs.woke, talking=speaker.speaking)
    if not w.start():
        print(f"! \"Hey Jarvis\" is off: {w.error}")
        return
    inputs.wake = w
    recorder.listeners.append(w.feed)
    print("✓ Hands-free: say \"hey Jarvis\", then your request, and pause. Say it while I talk to stop me.")


def watchdog(inputs: Inputs, recorder: Recorder, hk_box: dict, stop: threading.Event, every: float = 5.0):
    """Crash recovery inside a run: the push-to-talk helper and the microphone are started again if they die, so
    Jarvis never goes deaf while it looks alive. (A crash of Jarvis itself is caught by supervisor.py.)"""
    while not stop.wait(every):
        try:
            hk = hk_box.get("hk")
            if hk is not None and not hk.alive() and not inputs.held.is_set():
                log.warning("push to talk helper stopped (%s): starting it again", hk.error or "no reason")
                print("  (push to talk stopped; starting it again)", flush=True)
                hk.stop()
                again = hotkey.Hotkey(hk.combo, inputs.down, inputs.up)
                why = again.start()
                hk_box["hk"] = None if why else again
                if why:
                    print(f"  (push to talk didn't come back: {why}. Typing still works.)", flush=True)
            if recorder.warm and recorder._stream is not None and not recorder.recording() and not recorder.healthy():
                log.warning("mic stream gave no sound: opening it again")
                recorder.reopen()
        except Exception:
            log.exception("watchdog")


def start_call_watch(inputs: Inputs):
    """Away mode's call watcher (callwatch.py). It only looks at WhatsApp while away mode is on."""
    from . import callwatch
    answer = None
    if config.CALL_ANSWER:
        from . import callagent
        answer = callagent.answer
    callwatch.Watcher(preempt=inputs.cancel.set, answer_fn=answer).start()


def crash_log():
    """Hard crashes (a crash inside the audio library) and errors in any thread go to ~/Assistant/crashes.log."""
    import faulthandler
    try:
        f = open(config.HOME / "crashes.log", "a")
        faulthandler.enable(file=f)

        def thread_died(args):
            log.error("a thread died: %s", args.exc_value, exc_info=(args.exc_type, args.exc_value, args.exc_traceback))
        threading.excepthook = thread_died

        def crashed(kind, value, tb):
            import traceback
            f.write(time.strftime("%Y-%m-%d %H:%M:%S ") + "".join(traceback.format_exception(kind, value, tb)))
            f.flush()
            sys.__excepthook__(kind, value, tb)
        sys.excepthook = crashed
    except Exception:
        pass


def main(argv=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    from . import supervisor
    if supervisor.wanted(argv):
        return supervisor.run(argv)               # restarts Jarvis if it crashes (KEEP_ALIVE=0 to turn off)
    argv = [a for a in argv if a != "--no-keep-alive"]
    if "--ptt-test" in argv:
        return hotkey.main()
    if "--call-audio-test" in argv:
        from . import callagent
        return callagent.audio_test()
    if "--call-watch-test" in argv:
        from . import callwatch
        return callwatch.watch_test()
    if "--import-contacts" in argv:
        from . import contacts
        return contacts.main()
    if "--live" in argv:
        from . import live
        return live.run()
    try:
        config.HOME.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    logging.basicConfig(filename=str(config.HOME / "jarvis.log") if config.HOME.exists() else None,
                        level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    crash_log()
    speaker = Speaker()
    recorder = Recorder()
    inputs = Inputs(speaker, recorder)
    for line in startup_lines():
        print(line)
    if recorder.warm and "--type" not in argv:
        # Open the mic once now, so no press waits for it (Dec 22: presses that recorded 0.0-0.2 s).
        if recorder.open():
            print("✓ Microphone: ready before you press (MIC_WARM=1; only the last moment is kept between presses)")
        else:
            print(f"! The microphone didn't open: {recorder.error}. I'll try again when you press the key.")
        start_wake_word(inputs, recorder, speaker)
    elif config.WAKE_WORD and "--type" not in argv:
        print("- \"Hey Jarvis\" needs the mic kept open: set MIC_WARM=1 (it's 0 in .env)")
    hk = None
    if "--type" not in argv:
        hk = hotkey.Hotkey(hotkey.combo(), inputs.down, inputs.up)
        why = hk.start()
        if why:
            print(f"! Push to talk isn't working: {why}. You can still type requests here.")
            hk = None
        else:
            inputs.display = hk.shortcut.display
    hk_box, stop_watch = {"hk": hk}, threading.Event()
    threading.Thread(target=watchdog, args=(inputs, recorder, hk_box, stop_watch), daemon=True, name="watchdog").start()
    pointer.warm()
    ask = make_ask(inputs, speaker)
    brain = Brain(execute, ask, speaker)
    SCREEN["brain"] = ScreenBrain(execute, ask, speaker)
    brain.cancel = SCREEN["brain"].cancel = inputs.cancel
    boss = None
    if config.BOSS or "--boss" in argv:
        from .agents.boss import Boss
        boss = Boss(execute, ask, speaker, screen_brain=SCREEN["brain"])
        boss.cancel = inputs.cancel
        print("✓ Boss agent: each request goes to one worker (Main, Messenger, Writer, Coder, Analyst, Screen)")
        boss.recover()
    inputs.start_typing()
    start_call_watch(inputs)
    if where := code_version():
        print(where)
    offer_mic_level(ask, speaker)
    how = f"Hold {inputs.display} and talk, let go when you're done" if hk else "Type a request and press Enter"
    print(f"Ready. {how}. Or type a request. Say or type 'quit' to stop.")
    if os.environ.get("JARVIS_RESTARTED"):
        speaker.say("I'm back. I restarted after a crash.")
    try:
        while True:
            got = inputs.next()
            if got is None:
                continue
            kind, text, sure = got
            print(f"You: {text}", flush=True)
            text = instant.tidy(text)                   # "chart" next to WhatsApp is "chat" (Dec 22)
            if instant.QUIT.match(text):
                speaker.say("Goodbye.")
                speaker.wait(5)
                return 0
            if hearing.is_stop(text):
                speaker.stop()
                continue
            if away.handle(text, ask, speaker.say):     # away mode on/off, "who called", or he's back
                continue
            if MIC_UP.match(text):
                speaker.say(f"Your microphone is at {GOOD_MIC_LEVEL} now." if raise_mic() else
                            "I couldn't change it. It's in System Settings, Sound, Input.")
                continue
            if (kind == "said" and sure < config.UNSURE_BELOW and not instant.match(text)
                    and instant.worth_checking(text)):
                # Whisper wasn't sure of these words, and they ask for an action: check before acting on a
                # mishearing (accuracy over speed). Chat and questions are answered without asking (Dec 24).
                log.info("unsure (%.2f): %r", sure, text)
                print(f"  (not sure I heard that right: score {sure:.2f}, below {config.UNSURE_BELOW:.2f})", flush=True)
                answer = ask(f'Did you say: "{text}"?')
                if not answer:
                    if not getattr(answer, "fix", ""):
                        speaker.say("Okay. Hold the key and say it again, or type it.")
                        continue
                    text = instant.tidy(answer.fix)     # what he said instead is the request
                    print(f"You: {text}", flush=True)
            script = instant.match(text)
            inputs.cancel.clear()
            inputs.busy.set()
            try:
                if boss is not None:
                    boss.handle(text, script=script)
                else:
                    brain.run(text, script=script)
            except Exception as e:                          # never die on one request
                log.exception("request failed: %r", text)
                print(f"  (that broke: {type(e).__name__}: {str(e)[:200]})", flush=True)
                speaker.say("Sorry, that broke on my side. Try again.")
            finally:
                inputs.busy.clear()
    except KeyboardInterrupt:
        print("\nBye.")
        return 0
    finally:
        stop_watch.set()
        speaker.stop()
        recorder.close()
        if hk_box.get("hk") is not None:
            hk_box["hk"].stop()


if __name__ == "__main__":
    sys.exit(main())
