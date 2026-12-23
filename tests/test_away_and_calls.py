"""Away mode, the call watcher, urgent alerts and the call agent's wall (Dec 23 design, phase 6)."""
import time
from datetime import datetime

import pytest

from assistant import alerts, away, callagent, callwatch, config, contacts


@pytest.fixture(autouse=True)
def _name(monkeypatch):
    monkeypatch.setattr(config, "USER_NAME", "Surendra")


class _Say:
    def __init__(self):
        self.said = []

    def __call__(self, text):
        self.said.append(text)


NOW = datetime(2026, 12, 23, 8, 30)


@pytest.mark.parametrize("words, until", [
    ("I'm going for breakfast, back in an hour", "09:30"),
    ("I'm stepping out for 20 minutes", "08:50"),
    ("I'm heading out, back in half an hour", "09:00"),
    ("set away mode, back at 9:45", "09:45"),
    ("I'm going to the gym until 2", "14:00"),
    ("I'm off, back at 7 pm", "19:00"),
    ("I'm away", None),
])
def test_when_hes_back(words, until):
    got = away.parse_until(words, NOW)
    assert (got.strftime("%H:%M") if got else None) == until


@pytest.mark.parametrize("words", ["I'm going to send hi to Ramya", "I'm going to check the Nifty",
                                   "I'm out of ideas", "open WhatsApp"])
def test_ordinary_requests_dont_start_away_mode(words):
    say = _Say()
    assert not away.handle(words, lambda q: False, say) and not away.active()


def test_away_on_reads_back_the_only_line_callers_hear_and_keeps_the_note_private(monkeypatch):
    say = _Say()
    assert away.handle("I'm going to my cousin's house in Kukatpally, back in an hour", lambda q: False, say)
    note = away.current()
    assert "Kukatpally" in note["private_note"]
    assert "Kukatpally" not in note["caller_line"] and "cousin" not in note["caller_line"]
    assert note["caller_line"].startswith("Surendra is away until about")
    assert f'"{note["caller_line"]}"' in say.said[0] and "Unknown numbers" in say.said[0]
    assert away.line_for(known=False) == "Surendra can't take your call right now."


def test_im_back_tells_who_called():
    say = _Say()
    away.handle("away mode on", lambda q: False, say)
    c = away.log_ring("Ramya", True)
    away.update_call(c, summary="She'll call after lunch", answered_by="call_agent")
    away.log_ring("", False)
    assert away.handle("I'm back", lambda q: False, say)
    assert "Ramya called at" in say.said[-1] and "She'll call after lunch" in say.said[-1]
    assert "An unknown number called at" in say.said[-1] and not away.active()
    assert away.summary() == "Nobody called on WhatsApp."          # told once


def test_any_request_while_away_means_hes_back():
    say = _Say()
    away.handle("I'm away", lambda q: False, say)
    assert not away.handle("open Notes", lambda q: False, say)    # the request still goes on to be done
    assert not away.active() and say.said[-1].startswith("Welcome back.")


# ---------------------------------------------------------------- the watcher

RINGING = "window=WhatsApp\nwindow=Incoming voice call\ntext=Ramya\ntext=Incoming voice call\nbutton=Decline\nbutton=Accept\n"


def test_a_ringing_call_is_read_from_whatsapp_as_text():
    ring = callwatch.parse(RINGING)
    assert (ring.caller, ring.accept) == ("Ramya", "Accept")
    assert callwatch.parse("window=WhatsApp\nbutton=New chat\n") is None
    assert callwatch.parse("none") is None


class _Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t


def _watch(screens, answer=None, alert_result="alert sent"):
    clock, pressed, alerted = _Clock(), [], []
    screens = list(screens)
    w = callwatch.Watcher(read_fn=lambda: screens.pop(0) if screens else "none",
                          press_fn=lambda label: pressed.append(label) or True,
                          answer_fn=answer, clock=clock,
                          alert_fn=lambda who, at, cid: alerted.append(who) or alert_result)
    return w, clock, pressed, alerted


def test_a_missed_call_is_logged_and_not_answered_by_default():
    away.start("I'm away")
    w, clock, pressed, alerted = _watch([RINGING, RINGING, "none"])
    for _ in range(3):
        w.tick()
        clock.t += 20
    calls = away.untold()
    assert [(c["caller_name"], c["answered_by"]) for c in calls] == [("Ramya", "nobody")]
    assert pressed == [] and alerted == []


def test_calling_twice_within_five_minutes_is_urgent_and_rings_his_phone():
    away.start("I'm away")
    w, clock, pressed, alerted = _watch([RINGING, "none", RINGING])
    for _ in range(3):
        w.tick()
        clock.t += 60
    calls = away.untold()
    assert alerted == ["Ramya"] and calls[-1]["urgent"] == 1 and calls[-1]["alerted_at"]


def test_with_answering_on_the_call_agent_answers_after_the_rings(monkeypatch):
    monkeypatch.setattr(config, "CALL_ANSWER", True)
    contacts.contacts_file().parent.mkdir(parents=True, exist_ok=True)
    contacts.contacts_file().write_text("Ramya\n")
    away.start("I'm going for breakfast, back in an hour")
    heard = []

    def answer(caller, line):
        heard.append((caller, line))
        s = callagent.CallState()
        s.tool("take_message", {"summary": "Wants to know about dinner", "urgent": True})
        s.tool("end_call", {})
        return s
    w, clock, pressed, alerted = _watch([RINGING] * 5, answer=answer)
    w.tick()
    clock.t += 5
    w.tick()
    assert pressed == []                                       # still within the rings
    clock.t += config.CALL_ANSWER_AFTER
    w.tick()
    assert pressed[0] == "Accept" and pressed[1] in config.CALL_END_LABELS
    assert heard == [("Ramya", away.line_for(True))] and heard[0][1].startswith("Surendra is away until about")
    c = away.untold()[-1]
    assert (c["answered_by"], c["summary"], c["urgent"]) == ("call_agent", "Wants to know about dinner", 1)
    assert alerted == ["Ramya"]
    from assistant.agents import store
    assert store.holder("audio") is None


def test_an_unknown_caller_hears_only_the_bare_line(monkeypatch):
    monkeypatch.setattr(config, "CALL_ANSWER", True)
    away.start("I'm going out, back at 9:30")
    lines = []
    w, clock, *_ = _watch([RINGING.replace("Ramya", "+91 98765 43210")] * 3,
                          answer=lambda c, line: lines.append(line) or callagent.CallState())
    w.tick()
    clock.t += config.CALL_ANSWER_AFTER + 1
    w.tick()
    assert lines == ["Surendra can't take your call right now."]


def test_nothing_is_watched_when_not_away():
    w, clock, pressed, alerted = _watch([RINGING])
    assert not away.active()
    w.stop.set()
    w._loop()                                                  # returns at once; nothing read
    assert away.untold() == []


# ---------------------------------------------------------------- the call agent's wall

def test_the_prompt_has_only_the_one_line_and_says_its_an_ai():
    away.start("I'm going to my cousin's house in Kukatpally, back in an hour")
    p = callagent.prompt("Ramya", away.line_for(True))
    assert "Kukatpally" not in p and "cousin" not in p
    assert "Surendra's AI assistant" in p and "Can I take a message?" in p
    assert "can't promise anything" in p


def test_the_call_agent_has_only_two_tools():
    assert [t["name"] for t in callagent.TOOLS] == ["take_message", "end_call"]
    s = callagent.CallState()
    assert "no tool" in s.tool("whatsapp", {"to": "Ramya"})["result"]
    assert s.tool("take_message", {"summary": "x" * 900, "urgent": False}) and len(s.summary) == 500


def test_without_a_gemini_key_it_says_so_in_the_log(monkeypatch):
    monkeypatch.setattr(config, "GEMINI_API_KEY", "")
    assert "no GEMINI_API_KEY" in callagent.answer("Ramya", "line").summary


# ---------------------------------------------------------------- alerts

class _R:
    def __init__(self, code=200):
        self.status_code, self.text = code, "{}"


def test_an_alert_names_only_who_and_when_and_is_limited(monkeypatch):
    monkeypatch.setattr(config, "NTFY_TOPIC", "jarvis-abc")
    sent = []

    def post(url, text, headers):
        sent.append((url, text, headers))
        return _R()
    at = datetime(2026, 12, 23, 8, 52).timestamp()
    assert alerts.urgent_call("Ramya", at, post=post) == "alert sent"
    assert sent[0][0] == "https://ntfy.sh/jarvis-abc" and sent[0][1] == "Urgent: Ramya called at 8:52 AM, call back."
    assert sent[0][2]["Priority"] == "urgent"
    assert "less than 10 minutes" in alerts.urgent_call("Ramya", at, post=post) and len(sent) == 1
    assert alerts.urgent_call("Afzal", at, post=post) == "alert sent"


def test_no_topic_no_alert(monkeypatch):
    monkeypatch.setattr(config, "NTFY_TOPIC", "")
    assert "NTFY_TOPIC" in alerts.urgent_call("Ramya", time.time(), post=lambda *a: pytest.fail("posted"))


def test_a_failed_alert_is_recorded_and_can_be_retried(monkeypatch):
    monkeypatch.setattr(config, "NTFY_TOPIC", "t")
    assert "didn't go" in alerts.urgent_call("Ramya", time.time(), post=lambda *a: _R(500))
    assert alerts.urgent_call("Ramya", time.time(), post=lambda *a: _R()) == "alert sent"
