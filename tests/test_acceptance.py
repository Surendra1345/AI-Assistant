"""Surendra's acceptance list: the things he says to Jarvis every day, and how it should behave (his own examples
since Dec 15, with Alexa, Gemini Live and a Claude voice call as the bar). docs/ACCEPTANCE.md lists every item, which
test checks it, and the ones only his Mac can check. Run this file after every change:

    python -m pytest -q tests/test_acceptance.py

"No AI call" below means the request never reaches Groq or Ollama: it is answered on the Mac in well under a second,
the way Alexa answers "what time is it", and Groq's per-minute limit can't make it wait."""
import os
import tempfile
import time
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())

import pytest  # noqa: E402

from assistant import brain, config, core, router, tools  # noqa: E402
from assistant.core import Jarvis, Request  # noqa: E402
from assistant.safety import Approvals  # noqa: E402
from assistant.voice import Voice, looks_repeated, hints_prompt  # noqa: E402

INSTALLED = {"whatsapp": "WhatsApp", "google chrome": "Google Chrome", "spotify": "Spotify", "safari": "Safari",
             "notes": "Notes", "mail": "Mail"}
ANSWERS = {"browser_search": "Opened the Google results in Chrome.", "open_url": "Opened it in Chrome.",
           "whatsapp_send": "Sent to Ramya on WhatsApp: \"hi\"", "set_timer": "Timer set for 5 minutes.",
           "system_control": "Done.", "music_control": "Paused."}


class Mac:
    """A faked Mac: records every action, and every request that went to the AI brain."""
    def __init__(self):
        self.ran, self.brain = [], []


@pytest.fixture
def mac(monkeypatch):
    m = Mac()

    def execute_tool(name, args, task_id=None):
        m.ran.append((name, dict(args)))
        out = ANSWERS.get(name, "Done.")
        tools._after(name, args, out)
        return out

    def open_app(name):
        app = INSTALLED.get(name.strip().lower())
        if not app:
            raise RuntimeError(f"I couldn't find an app called {name}.")
        m.ran.append(("open_app", {"name": app}))
        return f"Opened {app}."

    monkeypatch.setattr(tools, "execute_tool", execute_tool)
    monkeypatch.setattr(tools, "open_app", open_app)
    monkeypatch.setattr(tools, "set_volume", lambda n: m.ran.append(("set_volume", {"level": n})) or f"Volume set to {n}%.")
    monkeypatch.setattr(tools, "get_time", lambda: "It's 3:26 PM on Wednesday.")
    monkeypatch.setattr(tools, "music_control", lambda a, app=None: m.ran.append(("music_control", {"action": a})) or "Paused.")
    monkeypatch.setattr(tools, "open_file", lambda *a, **k: m.ran.append(("open_file", {})) or "Opened it.")
    m.agent = NS(history=[], run=lambda text, conf=1.0: m.brain.append(text) or "Here's what I found.")
    m.jarvis = Jarvis(m.agent, Approvals(lambda *a: None))

    def say(text, conf=-0.3):
        t0 = time.time()
        reply = m.jarvis.handle(Request(text, "voice", conf))
        m.last_seconds = time.time() - t0
        return reply
    m.say = say
    return m


def actions(m, name):
    return [a for n, a in m.ran if n == name]


# ------------------------------------------------------------------ 1. His Dec 17 run, turn by turn

def test_replay_open_virtual_asks_instead_of_searching_files(mac):
    r = mac.say("Open virtual")
    assert "couldn't find an app called virtual" in r.text.lower() and "search the web" in r.text.lower()
    assert not mac.brain and not actions(mac, "open_file")
    r = mac.say("yes")                                      # his answer to "Should I search the web for it?"
    assert actions(mac, "browser_search") == [{"query": "virtual", "site": "google"}] and not mac.brain


def test_replay_whats_up_is_a_quick_status_not_an_ai_call(mac, monkeypatch):
    monkeypatch.setattr(tools, "get_briefing_text", lambda: "All clear.")
    assert mac.say("Well, what's up?").route == "fast" and not mac.brain


def test_replay_open_whatsapp_then_send_hi_to_ramya(mac):
    assert mac.say("Open whatsapp").route == "fast"
    r = mac.say("what's up and send hi mrs. to ramya")      # exactly what Whisper wrote for "WhatsApp, send hi message to Ramya"
    assert actions(mac, "whatsapp_send") == [{"contact": "ramya", "message": "hi"}], (r, mac.ran)
    assert not mac.brain


@pytest.mark.parametrize("heard,meaning", [
    ("that's all right.", True), ("okay. okay. okay.", True), ("send it", True), ("yes please", True),
    ("go ahead", True), ("sure, do it", True), ("alright", True), ("fine", True),
    ("no", False), ("no, don't send it", False), ("not now", False), ("cancel", False),
    ("no. no. no. no. no. no.", None), ("i'm getting my mouth wet. i'm getting my mouth wet.", None), ("", None),
])
def test_replay_approval_answers(heard, meaning):
    assert Voice.parse_confirm(heard) is meaning


def test_replay_approval_is_asked_briefly_the_second_time():
    v = Voice.__new__(Voice)
    said, answers = [], iter(["i'm getting my mouth wet. i'm getting my mouth wet.", "okay"])
    v.speak = lambda text, **k: said.append(text)
    v.listen_now = lambda: next(answers)
    v._last_confirm = ("", 0.0)
    import threading
    v._listen_paused = threading.Event()
    desc = "search WhatsApp for Ramya, open the top match and type: \"hi\""
    assert v.confirm(desc) is True
    assert said[0].startswith("I need your approval") and said[1] == "Sorry, I didn't catch that. Yes or no?"
    answers = iter(["yes"])
    said.clear()
    assert v.confirm(desc) is True                          # "send it" right after: same thing, asked in a few words
    assert said == ["Same as before, so just yes or no?"]


def test_replay_again_open_chrome_then_search(mac):
    mac.say("Again open Chrome")
    assert actions(mac, "open_app") == [{"name": "Google Chrome"}]
    mac.say("and search for 8 bus carriers")
    assert actions(mac, "browser_search") == [{"query": "8 bus carriers", "site": "google", "browser": "Google Chrome"}]
    assert not mac.brain


def test_replay_one_word_videos_asks_what_he_meant(mac):
    r = mac.say("Videos")
    assert r.route == "clarify" and "tell me a bit more" in r.text.lower()
    assert not mac.brain and not actions(mac, "open_file")


def test_replay_correction_searches_again_with_the_right_word(mac):
    mac.say("Open Chrome and search for 8 bus carriers")
    r = mac.say("Oh no, it's not 8 bus, it's 8 bus.")       # Whisper heard the same thing twice
    assert "spell it out" in r.text and len(actions(mac, "browser_search")) == 1
    mac.say("No, I said A I R B U S careers")                # spelled out letter by letter
    assert actions(mac, "browser_search")[-1]["query"] == "AIRBUS careers"
    mac.say("search for 8 bus carriers in chrome")
    mac.say("No, it's not 8 bus, it's Airbus")
    assert actions(mac, "browser_search")[-1]["query"] == "Airbus carriers"
    mac.say("no, not carriers, careers")
    assert actions(mac, "browser_search")[-1]["query"] == "Airbus careers"
    assert not mac.brain and not actions(mac, "save_note")


def test_replay_open_google_careers_needs_no_ai(mac):
    mac.say("Open Google Careers.")
    assert actions(mac, "browser_search") == [{"query": "Google Careers", "site": "google"}] and not mac.brain


# ------------------------------------------------------------------ 2. The Alexa / Gemini Live bar

@pytest.mark.parametrize("said,tool", [
    ("open spotify", "open_app"), ("what's the time", None), ("set volume to 40", "set_volume"),
    ("pause the music", "music_control"), ("set a timer for 5 minutes", "set_timer"),
    ("open chrome and search for cricket score", "browser_search"), ("search lofi music on youtube", "browser_search"),
    ("open youtube", "open_url"), ("open linkedin", "open_url"), ("open github.com", "open_url"),
    ("send hi message to Ramya on WhatsApp", "whatsapp_send"), ("mute", "system_control"),
])
def test_simple_commands_answer_instantly_without_the_ai(mac, said, tool):
    r = mac.say(said)
    assert r.route == "fast" and not mac.brain, (said, r)
    assert tool is None or actions(mac, tool), (said, mac.ran)
    assert mac.last_seconds < 0.5


@pytest.mark.parametrize("said", ["oh no it's not cricket it's football", "no, I meant football", "no, not cricket, football"])
def test_corrections_redo_the_last_search(mac, said):
    mac.say("search for cricket score in chrome")
    mac.say(said)
    assert actions(mac, "browser_search")[-1]["query"] in ("football score", "football")
    assert not mac.brain


def test_a_correction_that_is_a_new_request_is_not_mistaken_for_one(mac):
    mac.say("search for cricket score in chrome")
    mac.say("No no, not Amma, send it to Ramya")
    assert len(actions(mac, "browser_search")) == 1         # not a search fix: it goes on as a request of its own


def test_unsure_words_are_checked_before_anything_is_done(mac):
    r = mac.say("open spotify", conf=-1.3)
    assert r.route == "clarify" and 'Did you say "open spotify"' in r.text and not mac.ran
    mac.say("yes")
    assert actions(mac, "open_app") == [{"name": "Spotify"}]
    r = mac.say("send hi to ramya on whatsapp", conf=-1.3)
    assert r.route == "clarify"
    assert mac.say("no").text == "Sorry about that. Please say it again." and not actions(mac, "whatsapp_send")


def test_unsure_chat_is_not_interrogated(mac):
    mac.say("tell me something funny about cats", conf=-1.2)   # nothing to do on the Mac: no "Did you say" for chat
    assert mac.brain


def test_harder_requests_still_go_to_the_ai(mac):
    mac.say("what's the weather like and should I carry an umbrella")
    mac.say("open my resume")
    assert len(mac.brain) == 2


def test_a_one_word_answer_to_a_question_goes_through(mac):
    mac.agent.history[:] = [{"role": "assistant", "content": "Which city?"}]
    mac.say("Hyderabad")
    assert mac.brain == ["Hyderabad"]


def test_whisper_expects_his_words():
    p = hints_prompt()
    for word in ("WhatsApp", "Chrome", "careers", "Ramya"):
        assert word in p


def test_whisper_repeating_itself_is_spotted():
    assert looks_repeated("i'm getting my mouth wet. i'm getting my mouth wet.")
    assert looks_repeated("no. no. no. no. no. no.")
    assert not looks_repeated("okay. okay.") and not looks_repeated("open chrome")


def test_a_long_groq_wait_goes_to_ollama_instead_of_sitting_silent(monkeypatch):
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq", "ollama"])
    brain._COOLDOWN.clear()
    brain._BUDGET.clear()
    for m in [config.GROQ_MODEL] + config.GROQ_FALLBACK_MODELS:
        brain._BUDGET[m] = (50, time.time() + 19)          # what his log showed: "waiting 19s"
    slept, hits = [], []
    monkeypatch.setattr(brain.time, "sleep", lambda s: slept.append(s))

    class R:
        status_code, headers, text = 200, {}, ""
        def json(self):
            return {"choices": [{"message": {"content": "Hello from Ollama."}}]}
    monkeypatch.setattr(httpx, "post", lambda url, **k: hits.append(url) or R(), raising=False)
    agent = brain.Agent(None)
    assert agent.run("tell me a joke") == "Hello from Ollama."
    assert not any(s > 5 for s in slept) and all("groq" not in u for u in hits)
    brain._BUDGET.clear()
    brain._COOLDOWN.clear()


def test_quick_turn_taking():
    assert 1.0 <= config.PAUSE_SECONDS <= 1.4               # ends your turn quickly without cutting you off mid-pause


def test_replies_are_spoken_short():
    assert "one to three sentences" in brain.SYSTEM.lower()


def test_whats_up_stays_a_greeting_unless_whatsapp_is_meant():
    assert core.tidy("Well, what's up?") == "what's up?"
    assert core.tidy("open what's up") == "open WhatsApp"
    assert core.tidy("what's up and send hi mrs. to ramya") == "WhatsApp and send hi message to ramya"


def test_hearing_test_scores_words_and_picks_the_best_model_that_is_fast_enough():
    from assistant import hearing
    assert hearing.accuracy("Open Chrome and search for Airbus careers", "open chrome and search for 8 bus carriers") < 0.8
    assert hearing.accuracy("Yes, go ahead and send it", "yes go ahead and send it") == 1.0
    results = {"small.en": {"accuracy": 0.7, "seconds": 0.6}, "distil-large-v3": {"accuracy": 0.95, "seconds": 1.4},
               "medium.en": {"accuracy": 0.97, "seconds": 4.0}}
    assert hearing.pick(results) == "distil-large-v3"       # medium.en hears a bit better but is too slow to feel live


def test_what_the_ai_opened_is_remembered_for_the_next_command(mac):
    tools._after("open_app", {"name": "Google Chrome"}, "Opened Google Chrome.")   # the AI opened it, not a fast route
    mac.say("search for airbus careers")
    assert actions(mac, "browser_search") == [{"query": "airbus careers", "site": "google", "browser": "Google Chrome"}]
