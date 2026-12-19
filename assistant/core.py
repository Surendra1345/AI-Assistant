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
import time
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
# "yes" said or typed just after an approval question that heard nothing clear (Dec 19: his "yes" came a moment late).
LATE_YES = re.compile(r"^\W*(?:y|yes|yeah|yep|yup|yes please|yes,? (?:do it|send it|go ahead|please)|go ahead|do it|send it)"
                      r"\W*$", re.I)
QUICK_APPROVAL = re.compile(r"^\W*(approve|deny)\s+#?(\d+)\W*$", re.I)

# How people actually talk: "uh, open Spotify", "okay okay set a timer", "Jarvis, can you open Chrome please",
# "wait wait". Whisper writes all of that down, and the quick checks below (quit, stop, the fast routes) only
# know the clean form, so "uh shut down" went to the AI and "uh open Spotify" cost an AI call.
_LEAD = re.compile(r"^(?:\W*\b(?:uh+|um+|umm+|mm+|hmm+|er+|ah+|so|okay|ok|alright|hey|hi|hello|yeah|yes|actually|again|well|"
                   r"listen|just|please|kindly|can you|could you|would you|will you|can u|" + _NAME + r")\b)+\W*", re.I)
_TAIL = re.compile(r"(?:\W+\b(?:please|na|yaar|man|bro|now|for me|" + _NAME + r")\b)+\W*$", re.I)
_REPEAT = re.compile(r"\b([A-Za-z]+(?:'[a-z]+)?)(?:\W+\1\b)+", re.I)


# What Whisper writes for what you said: "what's up" for WhatsApp, "mrs." for "message". Fixed only where the rest of
# the sentence makes it plain ("open what's up", "what's up and send hi to Ramya"), so "what's up?" is still a hello.
_HEARD_AS = [
    (re.compile(r"\b(?:what'?s|whats)\s*up\b(?=\W+(?:and\s+)?(?:then\s+)?(?:send|message|text|msg|tell|call)\b)", re.I), "WhatsApp"),
    (re.compile(r"\b(open|on|in|via|using|through|launch|to)\s+(?:what'?s|whats)\s*up\b", re.I), r"\1 WhatsApp"),
    (re.compile(r"\b(?:what'?s|whats)\s*up\s+(?=message\b)", re.I), "WhatsApp "),
    (re.compile(r"\b(hi|hello|hey|good morning|good night)\s+(?:mrs|mr|miss|messes|massage)\b\.?(?=\s+to\b)", re.I), r"\1 message"),
]


# Words that make a request DO something, so a misheard one is worth checking before acting on it.
_ACTION = re.compile(r"\b(open|launch|start|close|quit|send|message|text|whatsapp|call|search|google|look\s+up|play|pause|"
                     r"delete|remove|move|email|mail|book|buy|pay|order|set|turn|mute|type|post|share|schedule|cancel)\b", re.I)


def heard_as(text: str) -> str:
    for pat, repl in _HEARD_AS:
        text = pat.sub(repl, text)
    return text


def tidy(text: str) -> str:
    """The request without spoken padding: leading fillers and wake words, words said twice, a trailing please.
    Returns the original if nothing would be left ("okay", "yeah"), so short answers keep their meaning."""
    t = re.sub(r"\s*\b(?:uh+|um+|umm+|er+)\b,?", "", heard_as((text or "").strip()), flags=re.I)     # "a timer for uh 10 minutes"
    t = _REPEAT.sub(r"\1", t)
    t = _TAIL.sub("", _LEAD.sub("", t)).strip()
    return t if re.search(r"[A-Za-z0-9]", t) else (text or "").strip()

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
        self._unsure = ("", 0.0)       # "Did you say ...?": the words it wasn't sure of, and when it asked
        self._last_request = None      # the last request that went to the router or the AI, for a late yes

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
        """Never raises: whatever breaks, the user hears a short sentence about it and Jarvis keeps running, and the
        real error is printed in the terminal and written, with its traceback, to ~/Assistant/assistant.log."""
        try:
            return self._handle(req)
        except Exception as e:
            detail = " ".join(f"{type(e).__name__}: {e}".split())[:300]
            print(f"  (handling {req.text[:60]!r} failed: {detail})")
            log.error("handling %r failed", req.text[:200], exc_info=True)
            return Reply(f"Sorry, that broke on my side: {detail[:120]}. I'm still here, so try again.", "error")

    def _handle(self, req: Request) -> Reply:
        with self._lock:
            clean = tidy(req.text)
            if req.source in LOCAL and getattr(self.approvals, "unanswered", None) and not LATE_YES.match(clean):
                self.approvals.unanswered = None         # something else came first: a later "yes" isn't for that question
            if req.source in LOCAL and self._last_request is not None and LATE_YES.match(clean) and \
                    getattr(self.approvals, "unanswered", None):
                asked = self.approvals.take_unanswered()
                if asked:
                    # Run the same request again; its approval question gets this yes instead of being asked again.
                    self.approvals.late_yes = (asked, time.time())
                    print("  (taking that as your yes to what I just asked)")
                    req = self._last_request
                    clean = tidy(req.text)
            route = self.decide(clean, req.source)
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
            if req.source in LOCAL:
                self._last_request = req
            note = getattr(self.agent, "note_said", None)
            if callable(note):
                note(clean)                              # what was asked in this run (quick commands included)
            ask = getattr(req.respond, "ask", None) if req.source == "phone" else None
            previous = self.approvals.interactive_confirm
            if ask is not None:
                # This request's own yes/no goes back to the phone, not out loud on the Mac where
                # nobody may be listening (otherwise the phone just waits and times out).
                self.approvals.interactive_confirm = ask
            try:
                if req.source == "voice":
                    asked = self._check_unsure(req, clean)
                    if isinstance(asked, Reply):
                        return asked
                    if asked is not None:                        # "yes" to "Did you say ...?": do what was said
                        req, clean = asked, tidy(asked.text)
                fast = router.route(clean)
                if fast == router.DECLINED_SPOKEN and getattr(self.approvals, "unanswered", None):
                    fast = ""                            # "say or type yes now" was just said: nothing to add
                if fast is not None:
                    log.info("route=fast source=%s", req.source)
                    self._remember_fast(clean, fast)
                    return Reply(fast, "fast")
                if req.source in LOCAL and (vague := self._one_word(clean)):
                    return Reply(vague, "clarify")
                log.info("route=agent source=%s", req.source)
                return Reply(self.agent.run(heard_as(req.text), req.confidence), "agent")
            finally:
                self.approvals.interactive_confirm = previous

    def _remember_fast(self, said: str, reply: str):
        """Put a quick command and its answer in the AI brain's conversation too. Quick commands skip the brain, so it
        used to know nothing about them: after "search Chrome for the TTD March release", "what time does it come
        out?" had no topic, and "yes, send it" after a WhatsApp question had no "it". Freefall gives its planner the
        last few tasks and how they ended for the same reason."""
        record = getattr(self.agent, "_record_turn", None)
        if not callable(record) or not reply:
            return
        try:
            record(said, reply)
        except Exception as e:
            log.info("couldn't add a quick command to the conversation: %s", e)

    # ------------------------------------------------------------ not sure what was said

    _YES = re.compile(r"^\W*(?:yes|yeah|yep|yup|ya|correct|right|that'?s right|exactly|sure|ok(?:ay)?|i did)\b", re.I)
    _NO = re.compile(r"^\W*(?:no|nope|nah|wrong|not really|i didn'?t)\b", re.I)
    UNSURE_SECONDS = 30

    def _check_unsure(self, req: Request, clean: str):
        """Whisper wasn't sure of the words: ask "Did you say ...?" instead of acting on a guess (it once searched
        for "8 bus carriers"). A yes runs what it heard; a no asks you to say it again; anything else is a new request.
        Returns a Reply to say, a Request to run instead, or None to carry on as usual."""
        said, at = self._unsure
        self._unsure = ("", 0.0)
        if said and time.time() - at < self.UNSURE_SECONDS:
            if self._YES.match(clean):
                return Request(said, req.source, 1.0, req.respond)
            if self._NO.match(clean):
                return Reply("Sorry about that. Please say it again.", "clarify")
        if (req.confidence <= config.ASK_BELOW_CONFIDENCE and len(clean.split()) >= 2 and not router.is_answer(clean)
                and _ACTION.search(clean)):
            # Only for something that would DO something (open, send, search...): acting on a misheard command is the
            # costly mistake. Chat and Whisper's noise ("Thanks for watching") go on as before.
            self._unsure = (clean, time.time())
            log.info("unsure (confidence %.2f): %r", req.confidence, clean[:200])
            return Reply(f'I\'m not sure I heard that right. Did you say "{clean}"?', "clarify")
        return None

    # One word on its own ("Videos", "virtual") is usually half a request or a mishearing. Guessing at it once ran a
    # file search that hit a macOS permission; asking costs one short answer. Words that are whole requests by
    # themselves, and answers to a question Jarvis just asked, go through as usual.
    _WHOLE = re.compile(r"^(?:hi+|hello|hey|thanks|help|weather|news|joke|time|date|today|tomorrow|yes|no|yeah|nope|sure|"
                        r"okay|ok|maybe|why|what|how|who|where|when|again|repeat|continue|more|status|briefing|music)$", re.I)

    _NOT_A_THING = re.compile(r"^(?:uh+|um+|hmm+|mm+|ah+|oh+|er+|huh|you|the|a|an|and|but|so|then|na|yaar|bro|man|"
                              r"please|jarvis|well|right|fine|cool|nice|great|good|wow|oops|sorry)$", re.I)

    def _one_word(self, clean: str) -> str:
        word = clean.strip(" .!?,")
        if (not re.fullmatch(r"[A-Za-z][A-Za-z'-]{2,30}", word) or self._WHOLE.match(word) or self._NOT_A_THING.match(word)
                or _ACTION.fullmatch(word)):
            return ""                       # a filler, a greeting, or a verb on its own ("open"): the AI asks "open what?"
        history = getattr(self.agent, "history", None) or []
        last = next((h.get("content") for h in reversed(history) if isinstance(h, dict) and h.get("role") == "assistant"), "")
        if isinstance(last, str) and last.rstrip().endswith("?"):
            return ""                                    # an answer to the question just asked
        return f"{word.capitalize()}? Tell me a bit more, like \"open {word.lower()}\" or \"search for {word.lower()}\"."

    def _approval(self, req: Request) -> str:
        if req.source == "phone":
            # Approvals for background tasks are voice/local-input only: a phone on the same Wi-Fi (even
            # with a valid token) must not be able to approve a parked risky action by typing "approve 3".
            return "Approvals can only be given by voice or by typing directly on the Mac, not over the phone connection."
        m = QUICK_APPROVAL.match(tidy(req.text))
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
