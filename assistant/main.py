"""Entry point.  python -m assistant          (voice)
                python -m assistant --text   (type instead of talk; good for testing)"""
import argparse
import re
import signal
import sys
import threading
import time

from datetime import datetime, timedelta

from . import config, everyday, finance, lifecycle, logging_config, macos, router, scheduler, store, tools  # noqa: F401 (finance registers its tools)
from .brain import Agent
from .core import DISMISS, QUICK_APPROVAL, QUIT, STOP_WORDS, Jarvis, Request, run_scheduled  # noqa: F401 (re-exported)
from .health import HealthCheck
from .safety import Approvals
from .tasks import ProactiveMonitor, ReminderScheduler, TaskManager


def build(voice=None, shutdown=None):
    store.query("SELECT 1")  # creates the database
    client = None
    if config.API_KEY:
        import anthropic
        client = anthropic.Anthropic(api_key=config.API_KEY)
    else:
        if config.GROQ_API_KEY:
            print(f"No ANTHROPIC_API_KEY: using Groq ({config.GROQ_MODEL}) as the brain.")
        else:
            print("No ANTHROPIC_API_KEY or GROQ_API_KEY set: using local Ollama as the brain.")

    def notify(title: str, message: str):
        macos.notification(title, message)
        if voice:
            voice.speak(f"{title}. {message}")
        else:
            print(f"\n[{title}] {message}")
        if everyday.phone_alerts_on():          # opt-in: NTFY_TOPIC in .env sends the same alert to the phone
            try:
                everyday.push_to_phone(title, message)
            except Exception as e:
                print(f"(phone alert failed: {e})")

    tools.SERVICES.notify = notify
    approvals = Approvals(notify)
    tools.SERVICES.approvals = approvals
    tools.SERVICES.tasks = TaskManager(lambda tid, cancel: Agent(client, tid, cancel), notify)
    ReminderScheduler(notify).start()
    # Scheduled messages ("every morning at 8, tell me the news"): run through the central brain as
    # background tasks, so anything risky they try is parked for "approve N", never done on its own.
    scheduler.ensure_morning_brief(config.MORNING_BRIEF_AT)
    jobs = scheduler.JobScheduler(lambda job: run_scheduled(job, tools.SERVICES.tasks, notify))
    jobs.start()
    if shutdown is not None:
        shutdown.add(jobs.stop, "scheduler")
        shutdown.add(tools.SERVICES.tasks.shutdown, "background tasks")
    if config.PROACTIVE:
        ProactiveMonitor(notify).start()
    return Agent(client, persist=True), approvals


def text_confirm(description: str) -> bool:
    return input(f"\n  APPROVE? {description}\n  [y/N] ").strip().lower() in ("y", "yes")


# Said just before slow work starts, so the assistant never goes silent while it thinks.
ACKS = {"web_search": "Searching now.", "news_search": "Checking the latest news.", "fetch_page": "Reading that page.",
        "market_movers": "Scanning the markets.", "stock_quote": "Pulling the prices.", "investment_scenario": "Running the numbers.",
        "find_files": "Looking for it.", "read_file": "Reading it now.", "organize_plan": "Taking a look at the folder.",
        "start_background_task": "On it.", "check_mail": "Checking your mail.", "read_email": "Opening that email.",
        "market_analysis": "Analysing the market.", "get_weather": "Checking the weather.",
        "calendar_events": "Checking your calendar.", "search_mail": "Searching your mail.",
        "_rate_wait": "One moment, Groq's free plan wants me to slow down."}


def code_version() -> str:
    """Which code is running ("Code: dev, 5d017f0 from Dec 19 06:09"), so a log shows at once whether a fix is in.
    On Dec 19 the pointer error after a merge came from a copy that hadn't been pulled."""
    import subprocess
    from pathlib import Path
    root = str(Path(__file__).resolve().parent.parent)
    try:
        def git(*args):
            return subprocess.run(["git", "-C", root, *args], capture_output=True, text=True, timeout=5).stdout.strip()
        branch = git("rev-parse", "--abbrev-ref", "HEAD")
        head = git("log", "-1", "--format=%h from %cd", "--date=format:%b %d %H:%M")
    except Exception:
        return ""
    return f"Code: {branch}, {head}" if branch and head else ""


def show_as_it_comes():
    """on_text for the agent: prints "Assistant: " and then each piece of the answer as it arrives, on one line."""
    state = {"open": False}

    def on_text(piece):
        if piece is None:
            if state["open"]:
                print("", flush=True)
                state["open"] = False
            return
        if not state["open"]:
            print("Assistant: ", end="", flush=True)
            state["open"] = True
        print(piece, end="", flush=True)
    return on_text


def make_ack(voice):
    def ack(tool_name: str):
        phrase = ACKS.get(tool_name)
        if phrase and voice and config.ACK_SPOKEN:
            voice.speak(phrase, barge=False, settle=False)
    return ack


def handle(agent: Agent, approvals: Approvals, text: str, confidence: float = 1.0, from_phone: bool = False) -> str:
    """One request through the central brain (core.Jarvis). Kept for callers that only want the reply text."""
    return Jarvis(agent, approvals).handle(Request(text, "phone" if from_phone else "voice", confidence)).text


def handle_phone(agent: Agent, approvals: Approvals, text: str, confidence: float, respond) -> str:
    """A request typed on the phone: any yes/no it needs goes back to the phone (respond.ask)."""
    return Jarvis(agent, approvals).handle(Request(text, "phone", confidence, respond)).text


def _self_diagnosis() -> str:
    """Read its own error log back, once, for whatever happened since last checked - rather than
    errors only ever existing silently in a file nobody looks at."""
    last = store.query("SELECT value FROM meta WHERE key='last_log_check'")
    since = datetime.fromisoformat(last[0]["value"]) if last else datetime.now() - timedelta(days=1)
    store.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('last_log_check', ?)",
                  (datetime.now().isoformat(timespec="seconds"),))
    errors = logging_config.recent_errors(since)
    if not errors:
        return ""
    n = len(errors)
    return f" By the way, I ran into {n} error{'s' if n != 1 else ''} while running - most recently: {errors[-1][:160]}."


def misheard_name() -> str:
    """A remembered "my name is ..." that isn't USER_NAME: speech recognition once saved "Turam" for "Surendra" and the AI
    greeted him with it. That memory is removed (it's a mishearing: the name comes from the Mac's own account or
    USER_NAME in .env), and the line returned says what was removed and how to put it back, or ""."""
    if not config.USER_NAME:
        return ""
    try:
        rows = store.query("SELECT id, fact FROM memories ORDER BY id")
    except Exception:
        return ""
    for r in rows:
        m = re.search(r"\b(?:name\s+is|called|call\s+(?:me|him|them|the\s+user))\s+([A-Z][\w'-]+)", r["fact"])
        if m and "user" in r["fact"].lower() + " user" and m.group(1).lower() != config.USER_NAME.lower() and \
                re.search(r"\b(?:my|user'?s?|the user|their|his|her)\b", r["fact"], re.I):
            try:
                store.execute("DELETE FROM memories WHERE id=?", (r["id"],))
            except Exception:
                return (f"(I have memory #{r['id']} saying \"{r['fact'][:80]}\", but your name is {config.USER_NAME}. "
                        f"I'll call you {config.USER_NAME}; say \"forget memory {r['id']}\" to remove it.)")
            return (f"(Removed memory #{r['id']} \"{r['fact'][:80]}\": your name is {config.USER_NAME}, so it was misheard. "
                    f"If it was right, say \"remember {r['fact'][:60]}\".)")
    return ""


def greet(voice=None):
    """Proactive: once per day (and whenever something finished while away), say what needs attention."""
    today = datetime.now().strftime("%Y-%m-%d")
    last = store.query("SELECT value FROM meta WHERE key='last_greet'")
    first_today = not last or last[0]["value"] != today
    diagnosis = _self_diagnosis()
    if not first_today and not diagnosis and not store.query(
            "SELECT 1 FROM tasks WHERE status IN ('done','failed') AND id NOT IN (SELECT task_id FROM reported)"):
        return  # already greeted today, nothing new finished, and nothing went wrong
    brief = tools.briefing_text()
    store.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('last_greet', ?)", (today,))
    hour = datetime.now().hour
    hello = "Good morning" if hour < 12 else "Good afternoon" if hour < 18 else "Good evening"
    name = config.USER_TITLE or config.USER_NAME
    who = f", {name}" if name else ""
    msg = f"{hello}{who}. " + (brief + "." if brief else "Nothing urgent on the schedule.") + diagnosis
    voice.speak(msg) if voice else print(f"Assistant: {msg}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", action="store_true", help="type instead of speaking")
    ap.add_argument("--debug", action="store_true", help="verbose logging to the console (everything still goes to the log file either way)")
    ap.add_argument("--health-check", action="store_true",
                     help="run full diagnostics (mic, models, mail, phone server) and exit, instead of starting the assistant")
    ap.add_argument("--doctor", action="store_true",
                    help="check the mic, Whisper, Groq, voices and macOS permissions, say what to fix, and exit")
    ap.add_argument("--autostart", nargs="?", const="status", choices=["on", "off", "status"],
                    help="on: start Jarvis at login and again after a crash; off: stop that; status: show it")
    ap.add_argument("--hearing-test", action="store_true",
                    help="read a few lines out loud and see which Whisper model hears you best, and how fast")
    ap.add_argument("--get-parakeet", action="store_true",
                    help="download the Parakeet speech model (about 670 MB, checked file by file) so STT_ENGINE=parakeet works")
    ap.add_argument("--ptt-test", action="store_true",
                    help="check the push-to-talk shortcut (PTT_KEY): shows when it's pressed and let go")
    args = ap.parse_args()
    if args.get_parakeet:
        from . import parakeet
        sys.exit(parakeet.main())
    if args.ptt_test:
        from . import hotkey
        sys.exit(hotkey.main())
    if args.hearing_test:
        from . import hearing
        sys.exit(hearing.main())
    if args.doctor:
        from . import doctor
        sys.exit(doctor.main([]))
    if args.autostart:
        from . import autostart
        sys.exit(autostart.main(args.autostart))

    # Health checks need to know which mode we're in before they run, so --text never requires a
    # working mic/Whisper model just to start (it was unconditionally checking both beforehand).
    logger = logging_config.setup(debug=args.debug)
    if not args.text and not args.health_check:
        # Before the health check: an older copy still running holds the mic and the port.
        try:
            note = lifecycle.stop_previous()
        except lifecycle.AlreadyRunning as e:
            print(f"({e})")
            logger.warning("not starting: %s", e)
            # The copy started at login exits cleanly here, so launchd doesn't keep starting it again.
            from . import autostart
            sys.exit(0 if autostart.started_by_login() else 1)
        if note:
            print(f"({note})")
        lifecycle.write_pid()            # straight away, so a copy started right after this one sees it
    hc = HealthCheck()
    if args.health_check:
        hc.check_all(voice_mode=True)
        hc.ok = True   # report() would sys.exit(1) on a real failure; --health-check should finish and show everything
        print("\n(Running deeper checks: live model calls, phone server. This can take a few seconds.)")
        hc.check_deep()
        hc.report()
        sys.exit(0 if not hc.issues else 1)
    if not hc.check_all(voice_mode=not args.text):
        hc.report()
        return
    hc.report()

    # Clean exit on Ctrl+C, `kill` and closing the Terminal window: the visualizer's port is released, speech
    # stops and the process really ends, so starting again never needs pkill.
    shutdown = lifecycle.Shutdown()
    shutdown.install()
    voice = None
    request_queue = None
    if not args.text:
        shutdown.add(lifecycle.remove_pid, "pid file")
        from .voice import Voice
        voice = Voice()
        if hasattr(voice, "close"):
            shutdown.add(voice.close, "speech")
        ptt_note = voice.start_push_to_talk() if hasattr(voice, "start_push_to_talk") else ""
        if ptt_note:
            print(("✓ " if getattr(voice, "ptt_mode", "off") != "off" else "! ") + ptt_note)
        elif hasattr(voice, "start_push_to_talk"):
            from . import hotkey
            try:
                key = hotkey.parse(hotkey.combo()).display
            except ValueError:
                key = config.PTT_KEY
            print(f"Push to talk: off. To hold {key} and talk, set PUSH_TO_TALK=on in .env (or remove that line) and start me again.")
        if getattr(voice, "stt_engine", "whisper") == "parakeet":
            from . import parakeet
            why = parakeet.problem()
            if why:
                voice.stt_engine = "whisper"
                print(f"(STT_ENGINE=parakeet, but {why}. Using Whisper {config.WHISPER_MODEL} for now.)")
            else:
                print("Hearing: Parakeet (on this Mac). Whisper takes over if it ever can't run.")
                parakeet.preload()
        remote_token = ""
        if config.REMOTE_ACCESS:
            import queue
            import secrets
            request_queue = queue.Queue()
            # Phone access has no password otherwise: anyone on the Wi-Fi could reach /api/message.
            # Always require a token - the user's own from .env, or a fresh one printed each run.
            remote_token = config.REMOTE_ACCESS_TOKEN or secrets.token_urlsafe(16)
        if config.SHOW_VISUALIZER or config.REMOTE_ACCESS:
            from .webserver import WebVisualizer
            from . import autostart
            # The copy started at login (or again after a crash) doesn't open a browser tab by itself.
            vis = WebVisualizer(request_queue=request_queue, open_browser=config.SHOW_VISUALIZER and not autostart.started_by_login(),
                                token=remote_token)
            vis.start()
            voice.visualizer = vis
            shutdown.add(vis.stop, "visualizer")
    agent, approvals = build(voice, shutdown)
    approvals.interactive_confirm = voice.confirm if voice else text_confirm
    jarvis = Jarvis(agent, approvals)          # the central brain: every request below goes through it
    agent.on_first_tool = make_ack(voice)
    agent.on_text = show_as_it_comes()          # the answer appears word by word as the AI writes it
    from . import pointer
    pointer.warm()                              # Jarvis's on-screen pointer (built the first time, in the background)

    if voice and config.TTS_ENGINE == "elevenlabs":
        print("Voice: ElevenLabs (Vikram)." if config.ELEVENLABS_API_KEY
              else f"Voice: {config.TTS_VOICE} (add ELEVENLABS_API_KEY to .env to use the Vikram voice).")
    if voice:
        talk_over = "Talk over it to interrupt, or press Enter." if getattr(voice, "barge_enabled", lambda: False)() else "Press Enter to stop it talking."
        if getattr(voice, "ptt_mode", "off") == "only":
            print(f"Hold {voice.ptt_display} and talk; let go when you're done. {talk_over} Say 'shut down' to quit.")
        elif voice.using_speakers():
            hold = (f" Or hold {voice.ptt_display} and talk, no wake word needed."
                    if getattr(voice, "ptt_mode", "off") == "on" else "")
            print(f"Using the laptop speakers: say '{config.WAKE_WORD.replace('_', ' ')}' to start, then keep talking without it until "
                  f"you've been quiet a while or say 'thanks' or 'goodbye'.{hold} {talk_over} Say 'shut down' to quit.")
        else:
            hold = (f" Hold {voice.ptt_display} to talk any time." if getattr(voice, "ptt_mode", "off") == "on" else "")
            print(f"Headphones detected: keep chatting without the wake word.{hold} {talk_over} Say 'shut down' to quit.")
    if where := code_version():
        print(where)
    print("Ready. Say or type 'quit' to exit.")
    if note := misheard_name():
        print(note)
    greet(voice)
    failures = 0

    if request_queue is not None:
        # Remote access is on: a background thread owns the actual voice.listen() calls (with the
        # exact same retry/backoff it always had), feeding text into the same queue a phone's
        # /api/message POST also feeds into - so voice and phone both drive one shared conversation.
        def _voice_feed():
            tries = 0
            while True:
                try:
                    heard = voice.listen()
                    tries = 0
                except Exception as e:
                    tries += 1
                    delay = min(2 * tries, 15)
                    print(f"(hiccup: {type(e).__name__}: {str(e)[:120]}. Retrying in {delay}s...)")
                    time.sleep(delay)
                    continue
                if heard:
                    request_queue.put((heard, getattr(voice, "last_conf", 1.0), None))
        threading.Thread(target=_voice_feed, daemon=True).start()

    try:
        while True:
            respond = None   # reset every loop so a failure before this is (re)assigned is never mistaken for a phone request
            try:
                if request_queue is not None:
                    text, conf, respond = request_queue.get()
                elif voice:
                    text, conf, respond = voice.listen(), getattr(voice, "last_conf", 1.0), None
                else:
                    text, conf, respond = input("\nYou: ").strip(), 1.0, None
                if not text:
                    failures = 0
                    continue
                if voice:
                    print(f"You: {text}")
                source = "phone" if respond is not None else ("voice" if voice else "text")
                agent.streamed_reply = ""
                result = jarvis.handle(Request(text, source, conf, respond))
                if result.quit:
                    lifecycle.set_reason(f"you said {text!r}")
                    if voice and result.text:
                        try:
                            voice.speak(result.text, barge=False)   # say it, so silence isn't mistaken for "still listening"
                        except Exception:
                            pass
                    elif result.text:
                        print(f"Assistant: {result.text}")
                    break
                reply = result.text
                failures = 0
                if not reply:
                    if respond is not None:
                        respond("Okay.")               # the phone is waiting on an answer; never leave it hanging
                    continue
                shown = bool(reply) and reply == getattr(agent, "streamed_reply", "")   # already on screen as it came
                if respond is not None:
                    respond(reply)                     # phone request: send the HTTP reply back, don't also speak locally
                elif voice:
                    voice.speak(reply, shown=True) if shown else voice.speak(reply)
                    if result.end_conversation:        # conversation over: back to waiting for the wake word
                        voice.last_active, voice.follow_until = 0.0, 0.0
                elif not shown:
                    print(f"Assistant: {reply}")
            except (KeyboardInterrupt, EOFError):
                raise
            except Exception as e:
                # Never die: after the laptop sleeps/wakes, the mic or audio device can briefly be unavailable.
                failures += 1
                delay = min(2 * failures, 15)
                print(f"(hiccup: {type(e).__name__}: {str(e)[:120]}. Retrying in {delay}s...)")
                if voice and respond is None and failures == 1:
                    # Say it, once per run of trouble: otherwise a request that failed just looks ignored.
                    try:
                        voice.speak("Sorry, something went wrong there. Give me a moment, then say that again.", barge=False)
                    except Exception:
                        pass
                if respond is not None:
                    # A phone request was mid-flight when this broke: its HTTP call is blocked on
                    # next_item(timeout=90) in webserver.py. Without this it would just hang for
                    # the full 90s instead of getting a clear answer right away.
                    try:
                        respond(f"Jarvis hit an error handling that ({type(e).__name__}: {str(e)[:150]}). Please try again.")
                    except Exception:
                        pass   # the phone's request may have already timed out on its own; nothing more we can do
                time.sleep(delay)
    except KeyboardInterrupt:
        lifecycle.set_reason("Ctrl+C was pressed")
    except EOFError:
        lifecycle.set_reason("the terminal's input was closed (end of input)")
    try:
        signal.signal(signal.SIGINT, signal.SIG_IGN)   # a second Ctrl+C mustn't cut the cleanup short
    except (ValueError, OSError):
        pass
    shutdown.run()
    print(f"(Stopping because {lifecycle.STOP_REASON or 'of no recorded reason, which is a bug: please send me this log'}.)")
    print("Bye.")
    tasks = getattr(tools.SERVICES, "tasks", None)
    if tasks is not None and getattr(tasks, "busy", lambda: False)():
        lifecycle.exit_now(0)      # a background task is mid-request: don't let its thread keep Jarvis alive
    sys.exit(0)


if __name__ == "__main__":
    main()
