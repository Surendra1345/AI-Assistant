"""The central brain. Every request goes through Jarvis.handle(), wherever it came from:

    voice (the mic)  |  text (typed in --text mode)  |  phone (the /chat page)
                              |
                       Jarvis.handle(Request)
                              |
    decide() picks ONE route, in this order:
      approval  "approve 3" / "deny 3" for a background task's question (never from the phone)
      quit      "quit", "exit", "shut down", "stop listening" (only from the Mac itself)
      stop      "stop", "never mind": say nothing
      dismiss   "thanks", "goodbye": short reply, and the conversation ends (back to the wake word)
      fast      a simple command the router can do instantly with no AI call (open an app, volume,
                "open chrome and search X", "send a WhatsApp to Ravi saying ...")
      agent     everything else: the AI brain plans and uses tools

Scheduled messages come in through run_scheduled() instead: they run as a background task with
their own short conversation, so they never mix into what you're saying right then.

One rule holds on every route: anything that sends something to another person goes through the
approval gate (tools.execute_tool -> safety.Approvals). A phone request gets its yes/no on the phone;
a scheduled or background job never sends on its own, it parks the question for "approve N".
"""
import logging
import random
import re
import threading
from dataclasses import dataclass, field
from typing import Callable, Optional

from . import config, router

log = logging.getLogger("core")

STOP_WORDS = re.compile(r"^\W*(stop|quiet|enough|cancel|never ?mind|okay|ok|shh+|wait|shut up|be quiet|stop talking|silence|"
                        r"stop it|that'?s enough)\W*$", re.I)
DISMISS = re.compile(r"^\W*(?:ok(?:ay)?\s+|alright\s+)?(thanks|thank you|cheers|good ?bye|bye|see you|good night|that'?s all|that will be all|that'?ll be all|go to sleep|dismissed|"
                     r"i'?m good|nothing else|that'?s it)(?:\s+(?:so much|a lot|very much))?(?:\s+\w+)?\W*$", re.I)
# Ends the program. "Goodbye" is NOT here: it just ends the conversation (see DISMISS),
# so Jarvis goes back to waiting for the wake word instead of shutting down.
# Spoken versions come in many shapes ("Shut down.", "Jarvis, shut down now", "turn yourself off"), and one that
# isn't caught here goes to the AI, which used to answer "Shutting down now." and carry on listening.
_NAME = "|".join(sorted({"jarvis", config.ASSISTANT_NAME.lower(), config.WAKE_WORD.split("_")[-1].lower()} - {""}))
_QUIT_WORDS = (r"quit|exit|stop listening|shut ?down|shut (?:yourself |it |everything )?(?:down|off)|"
               r"turn (?:yourself |it )?off|power (?:down|off)|switch (?:yourself |it )?off|go offline|close (?:down|yourself)|"
               r"(?:exit|quit|close|stop) (?:the )?(?:program|app|assistant|" + _NAME + r")")
QUIT = re.compile(r"\W*(?:(?:hey\W+)?(?:" + _NAME + r")\W+)?(?:(?:please|okay|ok|now|alright|right|you can)\W+)*(?:" + _QUIT_WORDS +
                  r")(?:\W+(?:" + _NAME + r"|now|please|completely|for (?:now|today)|then))*\W*", re.I)
QUICK_APPROVAL = re.compile(r"^\W*(approve|deny)\s+#?(\d+)\W*$", re.I)

SOURCES = ("voice", "text", "phone")
LOCAL = ("voice", "text")


@dataclass
class Request:
    text: str
    source: str = "voice"          # voice | text | phone
    confidence: float = 1.0
    respond: Optional[Callable] = field(default=None, repr=False)   # phone: sends the reply; .ask(description) -> bool


@dataclass
class Reply:
    text: str
    route: str                     # approval | quit | stop | dismiss | fast | agent | empty
    end_conversation: bool = False
    quit: bool = False


class Jarvis:
    def __init__(self, agent, approvals):
        self.agent = agent
        self.approvals = approvals
        # One request at a time: the conversation history and the approval prompt are shared, so a
        # phone message must not run in the middle of a spoken one (or swap whose yes/no is asked).
        self._lock = threading.RLock()

    # ------------------------------------------------------------ deciding

    def decide(self, text: str, source: str = "voice") -> str:
        """Which route a request takes (cheap checks only; 'fast' vs 'agent' is settled in handle())."""
        if not text or not text.strip():
            return "empty"
        if QUICK_APPROVAL.match(text):
            return "approval"
        if source in LOCAL and QUIT.fullmatch(text):
            return "quit"
        if STOP_WORDS.match(text):
            return "stop"
        if DISMISS.match(text):
            return "dismiss"
        return "fast_or_agent"

    # ------------------------------------------------------------ handling

    def handle(self, req: Request) -> Reply:
        with self._lock:
            route = self.decide(req.text, req.source)
            if route == "empty":
                return Reply("", "empty")
            if route == "approval":
                return Reply(self._approval(req), "approval")
            if route == "quit":
                return Reply("Shutting down. Goodbye.", "quit", quit=True)
            if route == "stop":
                return Reply("", "stop")
            if route == "dismiss":
                return Reply(random.choice(["Anytime.", "Of course.", "At your service.", "Standing by."]), "dismiss",
                             end_conversation=True)
            ask = getattr(req.respond, "ask", None) if req.source == "phone" else None
            previous = self.approvals.interactive_confirm
            if ask is not None:
                # This request's own yes/no goes back to the phone, not out loud on the Mac where
                # nobody may be listening (otherwise the phone just waits and times out).
                self.approvals.interactive_confirm = ask
            try:
                fast = router.route(req.text)
                if fast is not None:
                    log.info("route=fast source=%s", req.source)
                    return Reply(fast, "fast")
                log.info("route=agent source=%s", req.source)
                return Reply(self.agent.run(req.text, req.confidence), "agent")
            finally:
                self.approvals.interactive_confirm = previous

    def _approval(self, req: Request) -> str:
        if req.source == "phone":
            # Approvals for background tasks are voice/local-input only: a phone on the same Wi-Fi (even
            # with a valid token) must not be able to approve a parked risky action by typing "approve 3".
            return "Approvals can only be given by voice or by typing directly on the Mac, not over the phone connection."
        m = QUICK_APPROVAL.match(req.text)
        ok = self.approvals.resolve(int(m.group(2)), m.group(1).lower() == "approve")
        return "Done." if ok else "There's no pending approval with that number."

    # ------------------------------------------------------------ scheduled messages

    def run_scheduled(self, job: dict, tasks, notify) -> int:
        return run_scheduled(job, tasks, notify)


def scheduled_prompt(job: dict) -> str:
    return (f"Scheduled message '{job['title']}' that the user set up earlier. Do it now, then give the result as a short "
            "spoken message to the user (they didn't just ask, so open with what it's about). Never send anything to another "
            "person without approval; the approval system will ask the user.\n\n"
            f"Request: {job['prompt']}")


def run_scheduled(job: dict, tasks, notify) -> int:
    """Start a scheduled job as a background task and speak/notify its answer under the job's own title."""
    title = job.get("title") or "Scheduled message"
    log.info("running scheduled job #%s: %s", job.get("id"), title)
    return tasks.start(f"[scheduled #{job.get('id')}] {title}",
                       announce=lambda result: notify(title, result),
                       prompt=scheduled_prompt(job))
