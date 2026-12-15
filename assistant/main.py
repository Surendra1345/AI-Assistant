"""Entry point.  python -m assistant          (voice)
                python -m assistant --text   (type instead of talk; good for testing)"""
import argparse
import random
import re
import sys
import threading
import time

from datetime import datetime, timedelta

from . import config, finance, logging_config, macos, router, store, tools  # noqa: F401 (finance registers its tools)
from .brain import Agent
from .health import HealthCheck
from .safety import Approvals
from .tasks import ProactiveMonitor, ReminderScheduler, TaskManager


def build(voice=None):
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

    approvals = Approvals(notify)
    tools.SERVICES.approvals = approvals
    tools.SERVICES.tasks = TaskManager(lambda tid, cancel: Agent(client, tid, cancel), notify)
    ReminderScheduler(notify).start()
    if config.PROACTIVE:
        ProactiveMonitor(notify).start()
    return Agent(client, persist=True), approvals


def text_confirm(description: str) -> bool:
    return input(f"\n  APPROVE? {description}\n  [y/N] ").strip().lower() in ("y", "yes")


STOP_WORDS = re.compile(r"^\W*(stop|quiet|enough|cancel|never ?mind|okay|ok|shh+|wait)\W*$", re.I)
DISMISS = re.compile(r"^\W*(?:ok(?:ay)?\s+|alright\s+)?(thanks|thank you|cheers|good ?bye|bye|see you|good night|that'?s all|that will be all|that'?ll be all|go to sleep|dismissed|"
                     r"i'?m good|nothing else|that'?s it)(?:\s+(?:so much|a lot|very much))?(?:\s+\w+)?\W*$", re.I)
# Said just before slow work starts, so the assistant never goes silent while it thinks.
ACKS = {"web_search": "Searching now.", "news_search": "Checking the latest news.", "fetch_page": "Reading that page.",
        "market_movers": "Scanning the markets.", "stock_quote": "Pulling the prices.", "investment_scenario": "Running the numbers.",
        "find_files": "Looking for it.", "read_file": "Reading it now.", "organize_plan": "Taking a look at the folder.",
        "start_background_task": "On it.", "check_mail": "Checking your mail.", "read_email": "Opening that email."}


def make_ack(voice):
    def ack(tool_name: str):
        phrase = ACKS.get(tool_name)
        if phrase and voice and config.ACK_SPOKEN:
            voice.speak(phrase, barge=False, settle=False)
    return ack


# Ends the program. "Goodbye" is NOT here any more: it just ends the conversation (see DISMISS),
# so Jarvis goes back to waiting for the wake word instead of shutting down.
QUIT = re.compile(r"\W*(quit|exit|stop listening)\W*", re.I)
QUICK_APPROVAL = re.compile(r"^\W*(approve|deny)\s+#?(\d+)\W*$", re.I)


def handle(agent: Agent, approvals: Approvals, text: str, confidence: float = 1.0, from_phone: bool = False) -> str:
    m = QUICK_APPROVAL.match(text)  # fast path so approvals never wait on the model
    if m:
        if from_phone:
            # Approvals are voice/local-input only: a phone on the same Wi-Fi (even with a valid
            # token) must not be able to approve a risky action by typing "approve 3".
            return "Approvals can only be given by voice or by typing directly on the Mac, not over the phone connection."
        ok = approvals.resolve(int(m.group(2)), m.group(1).lower() == "approve")
        return "Done." if ok else "There's no pending approval with that number."
    if STOP_WORDS.match(text):  # "stop", "never mind"...: just stay quiet
        return ""
    if DISMISS.match(text):     # "thanks", "that's all": close the conversation
        return random.choice(["Anytime.", "Of course.", "At your service.", "Standing by."])
    fast = router.route(text)  # simple commands skip the model entirely
    if fast is not None:
        return fast
    return agent.run(text, confidence)


def handle_phone(agent: Agent, approvals: Approvals, text: str, confidence: float, respond) -> str:
    """A request typed on the phone. Any yes/no it needs goes back to the phone (respond.ask), not
    out loud on the Mac where nobody may be listening - otherwise the phone just waits and times out.
    Only this request's own question goes there: "approve 3" for background tasks stays Mac-only."""
    ask = getattr(respond, "ask", None)
    previous = approvals.interactive_confirm
    if ask is not None:
        approvals.interactive_confirm = ask
    try:
        return handle(agent, approvals, text, confidence, from_phone=True)
    finally:
        approvals.interactive_confirm = previous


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
    who = f", {config.USER_TITLE}" if config.USER_TITLE else ""
    msg = f"{hello}{who}. " + (brief + "." if brief else "Nothing urgent on the schedule.") + diagnosis
    voice.speak(msg) if voice else print(f"Assistant: {msg}")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--text", action="store_true", help="type instead of speaking")
    ap.add_argument("--debug", action="store_true", help="verbose logging to the console (everything still goes to the log file either way)")
    ap.add_argument("--health-check", action="store_true",
                     help="run full diagnostics (mic, models, mail, phone server) and exit, instead of starting the assistant")
    args = ap.parse_args()

    # Health checks need to know which mode we're in before they run, so --text never requires a
    # working mic/Whisper model just to start (it was unconditionally checking both beforehand).
    logger = logging_config.setup(debug=args.debug)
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

    voice = None
    request_queue = None
    if not args.text:
        from .voice import Voice
        voice = Voice()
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
            vis = WebVisualizer(request_queue=request_queue, open_browser=config.SHOW_VISUALIZER, token=remote_token)
            vis.start()
            voice.visualizer = vis
    agent, approvals = build(voice)
    approvals.interactive_confirm = voice.confirm if voice else text_confirm
    agent.on_first_tool = make_ack(voice)

    if voice and config.TTS_ENGINE == "elevenlabs":
        print("Voice: ElevenLabs (Vikram)." if config.ELEVENLABS_API_KEY
              else f"Voice: {config.TTS_VOICE} (add ELEVENLABS_API_KEY to .env to use the Vikram voice).")
    if voice:
        if voice.using_speakers():
            print(f"Using the laptop speakers: say '{config.WAKE_WORD.replace('_', ' ')}' to start, then keep talking without it until "
                  "you've been quiet a while or say 'thanks' or 'goodbye'. Press Enter to stop it talking. "
                  "(With earbuds you can also talk over it.)")
        else:
            print("Headphones detected: you can talk over it, and keep chatting without the wake word.")
    print("Ready. Say or type 'quit' to exit.")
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
                if respond is None and QUIT.fullmatch(text):
                    break
                if respond is not None:
                    reply = handle_phone(agent, approvals, text, conf, respond)
                else:
                    reply = handle(agent, approvals, text, conf)
                failures = 0
                if not reply:
                    if respond is not None:
                        respond("Okay.")               # the phone is waiting on an answer; never leave it hanging
                    continue
                if respond is not None:
                    respond(reply)                     # phone request: send the HTTP reply back, don't also speak locally
                elif voice:
                    voice.speak(reply)
                    if DISMISS.match(text):            # conversation over: back to waiting for the wake word
                        voice.last_active, voice.follow_until = 0.0, 0.0
                else:
                    print(f"Assistant: {reply}")
            except (KeyboardInterrupt, EOFError):
                raise
            except Exception as e:
                # Never die: after the laptop sleeps/wakes, the mic or audio device can briefly be unavailable.
                failures += 1
                delay = min(2 * failures, 15)
                print(f"(hiccup: {type(e).__name__}: {str(e)[:120]}. Retrying in {delay}s...)")
                if respond is not None:
                    # A phone request was mid-flight when this broke: its HTTP call is blocked on
                    # next_item(timeout=90) in webserver.py. Without this it would just hang for
                    # the full 90s instead of getting a clear answer right away.
                    try:
                        respond(f"Jarvis hit an error handling that ({type(e).__name__}: {str(e)[:150]}). Please try again.")
                    except Exception:
                        pass   # the phone's request may have already timed out on its own; nothing more we can do
                time.sleep(delay)
    except (KeyboardInterrupt, EOFError):
        pass
    if voice and voice.visualizer:
        voice.visualizer.stop()
    print("Bye.")
    sys.exit(0)


if __name__ == "__main__":
    main()
