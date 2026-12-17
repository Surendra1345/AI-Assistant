"""The central brain (core.Jarvis), scheduled messages (scheduler.py) and app actions (apps.py:
Chrome search, WhatsApp). Nothing here touches a real Mac app: subprocess/AppleScript are faked."""
import os
import tempfile
import threading
import time
from datetime import datetime, timedelta
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import pytest  # noqa: E402

from assistant import apps, config, core, router, scheduler, store, tools  # noqa: E402
from assistant.core import Jarvis, Request  # noqa: E402
from assistant.safety import Approvals  # noqa: E402
from assistant.tasks import TaskManager  # noqa: E402


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    store.execute("DELETE FROM schedules")
    monkeypatch.setattr(config, "WHATSAPP_SEND_DELAY", 0)
    yield


class FakeAgent:
    def __init__(self, reply="agent reply"):
        self.reply, self.calls = reply, []

    def run(self, text, confidence=1.0):
        self.calls.append(text)
        return self.reply


def approvals_answering(answer, asked):
    a = Approvals(lambda *x: None)
    a.interactive_confirm = lambda d: (asked.append(d), answer)[1]
    return a


# ================================================================ central brain

@pytest.mark.parametrize("text,source,route", [
    ("approve 3", "voice", "approval"), ("deny #2", "phone", "approval"),
    ("quit", "voice", "quit"), ("exit", "text", "quit"), ("quit", "phone", "fast_or_agent"),
    ("never mind", "voice", "stop"), ("thanks", "voice", "dismiss"), ("goodbye", "phone", "dismiss"),
    ("what's on my list", "voice", "fast_or_agent"), ("", "voice", "empty"),
])
def test_decide_picks_one_route(text, source, route):
    assert Jarvis(FakeAgent(), Approvals(lambda *a: None)).decide(text, source) == route


def test_simple_commands_skip_the_ai_and_the_rest_go_to_it(monkeypatch):
    agent = FakeAgent("Here's what I found.")
    j = Jarvis(agent, Approvals(lambda *a: None))
    monkeypatch.setattr(router, "route", lambda t: "Volume set to 30." if "volume" in t else None)
    r1 = j.handle(Request("volume 30"))
    r2 = j.handle(Request("what's the news today"))
    assert (r1.route, r1.text, r2.route, r2.text) == ("fast", "Volume set to 30.", "agent", "Here's what I found.")
    assert agent.calls == ["what's the news today"]


def test_goodbye_ends_the_conversation_but_quit_ends_the_program():
    j = Jarvis(FakeAgent(), Approvals(lambda *a: None))
    bye, quit_ = j.handle(Request("goodbye")), j.handle(Request("quit"))
    assert bye.end_conversation and not bye.quit and bye.text
    assert quit_.quit and quit_.route == "quit"
    assert not j.handle(Request("quit", "phone", respond=lambda m: None)).quit   # the phone can't shut Jarvis down


def test_phone_cannot_approve_background_tasks_but_the_mac_can():
    a = Approvals(lambda *x: None)
    a._pending[1] = {"id": 1, "event": threading.Event(), "approved": None}
    j = Jarvis(FakeAgent(), a)
    assert "only be given by voice" in j.handle(Request("approve 1", "phone", respond=lambda m: None)).text
    assert a._pending[1]["approved"] is None
    assert j.handle(Request("approve 1", "voice")).text == "Done." and a._pending[1]["approved"] is True


def test_phone_requests_get_their_yes_no_on_the_phone_and_it_is_put_back(monkeypatch):
    mac_asked, phone_asked = [], []
    a = approvals_answering(True, mac_asked)
    original = a.interactive_confirm

    class Agent:
        def run(self, text, confidence=1.0):
            return "yes" if a.request("send_email", "send an email to Priya") else "no"
    monkeypatch.setattr(router, "route", lambda t: None)
    phone = NS(ask=lambda d: (phone_asked.append(d), False)[1])
    phone.__call__ = lambda m: None
    out = Jarvis(Agent(), a).handle(Request("email Priya", "phone", respond=phone))
    assert out.text == "no" and phone_asked == ["send an email to Priya"] and mac_asked == []
    assert a.interactive_confirm is original


def test_one_request_at_a_time(monkeypatch):
    monkeypatch.setattr(router, "route", lambda t: None)
    running, overlap = [0], [False]

    class Slow:
        def run(self, text, confidence=1.0):
            running[0] += 1
            overlap[0] |= running[0] > 1
            time.sleep(0.05)
            running[0] -= 1
            return text
    j = Jarvis(Slow(), Approvals(lambda *a: None))
    ts = [threading.Thread(target=j.handle, args=(Request(f"q{i}", "phone" if i % 2 else "voice", respond=lambda m: None),))
          for i in range(4)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert not overlap[0]


# ================================================================ scheduler

NOW = datetime(2026, 12, 15, 10, 0)     # a Tuesday


def test_parse_when():
    assert scheduler.parse_when("18:30", NOW) == "2026-12-15T18:30"     # later today
    assert scheduler.parse_when("08:00", NOW) == "2026-12-16T08:00"     # already past: tomorrow
    assert scheduler.parse_when("2026-12-20T07:15", NOW) == "2026-12-20T07:15"
    with pytest.raises(tools.NeedsInfo):
        scheduler.parse_when("sometime", NOW)


def test_weekday_job_set_on_saturday_starts_monday():
    jid = scheduler.add_job("Standup", "what's on my list", "09:00", "weekdays", now=datetime(2026, 12, 19, 10, 0))
    assert store.query("SELECT next_run FROM schedules WHERE id=?", (jid,))[0]["next_run"] == "2026-12-21T09:00"


def test_schedule_tools_by_voice():
    out = tools.execute_tool("schedule_message", {"request": "tell me the top news", "at": "08:00", "repeat": "daily",
                                                  "title": "News"})
    assert out.startswith("Scheduled #") and "every day at 8:00 AM" in out
    assert "News: every day at 8:00 AM" in tools.execute_tool("list_scheduled", {})
    jid = int(out.split("#")[1].split(":")[0])
    assert "Stopped" in tools.execute_tool("cancel_scheduled", {"schedule_id": jid})
    assert tools.execute_tool("list_scheduled", {}) == "Nothing scheduled."
    assert "What time" in tools.execute_tool("schedule_message", {"request": "x", "at": "whenever"})


def test_background_tasks_cannot_create_schedules():
    names = {s["name"] for s in tools.schemas(background=True)}
    assert "schedule_message" not in names and "cancel_scheduled" not in names and "list_scheduled" in names


def test_due_jobs_run_once_and_move_to_next_time():
    ran = []
    daily = scheduler.add_job("Brief", "brief me", "09:59", "daily", now=NOW - timedelta(minutes=5))
    once = scheduler.add_job("Check", "did Priya reply", "09:58", None, now=NOW - timedelta(minutes=5))
    later = scheduler.add_job("Later", "x", "11:00", None, now=NOW)
    s = scheduler.JobScheduler(lambda job: ran.append(job["id"]))
    assert sorted(s.check_once(NOW)) == sorted([daily, once])
    assert s.check_once(NOW) == []                                          # never twice
    rows = {r["id"]: r for r in store.query("SELECT * FROM schedules")}
    assert rows[daily]["next_run"] == "2026-12-16T09:59" and rows[daily]["enabled"] == 1
    assert rows[once]["enabled"] == 0 and rows[later]["enabled"] == 1 and later not in ran


def test_job_missed_while_mac_was_asleep_is_skipped_not_run_late():
    ran = []
    jid = scheduler.add_job("Morning brief", "brief", "07:00", "daily", now=NOW - timedelta(hours=4))
    scheduler.JobScheduler(lambda job: ran.append(job["id"])).check_once(NOW)          # 3 hours late
    assert ran == []
    assert store.query("SELECT next_run FROM schedules WHERE id=?", (jid,))[0]["next_run"] == "2026-12-16T07:00"


def test_morning_brief_setting_is_off_by_default_and_added_once():
    assert scheduler.ensure_morning_brief("") is None
    a = scheduler.ensure_morning_brief("08:00")
    assert scheduler.ensure_morning_brief("08:00") == a
    row = store.query("SELECT * FROM schedules WHERE id=?", (a,))[0]
    assert row["repeat"] == "daily" and "not-financial-advice" in row["prompt"] and "news_search" in row["prompt"]


def _manager(agent_for, notes):
    return TaskManager(lambda tid, cancel: agent_for(tid), lambda t, m: notes.append((t, m)))


def test_scheduled_job_speaks_its_answer_under_its_own_title():
    notes, prompts = [], []

    class A:
        def __init__(self, tid):
            pass

        def run(self, text, confidence=1.0):
            prompts.append(text)
            return "Nifty is up 0.4 percent. Data only, not financial advice."
    tm = _manager(A, notes)
    done = threading.Event()
    spoken = []
    core.run_scheduled({"id": 7, "title": "Morning brief", "prompt": "how are markets"}, tm,
                       lambda t, m: (spoken.append((t, m)), done.set()))
    assert done.wait(5)
    assert spoken == [("Morning brief", "Nifty is up 0.4 percent. Data only, not financial advice.")]
    assert "how are markets" in prompts[0] and "Never send anything to another person without approval" in prompts[0]
    assert notes == []      # no extra "Task N finished" notice on top


def test_scheduled_job_never_sends_a_whatsapp_on_its_own(monkeypatch):
    """A schedule asks the brain to message someone: it's parked for 'approve N', and on deny nothing goes out."""
    opened = []
    monkeypatch.setattr(apps.subprocess, "run", lambda cmd, **k: opened.append(cmd) or NS(returncode=0))
    monkeypatch.setattr(apps, "lookup_contacts", lambda n: [{"name": "Ravi Kumar", "label": "mobile", "number": "98765 43210"}])
    notes = []
    approvals = Approvals(lambda t, m: notes.append((t, m)))
    approvals.interactive_confirm = lambda d: pytest.fail("a scheduled job must not ask out loud as if you'd just asked")
    monkeypatch.setattr(tools.SERVICES, "approvals", approvals)
    results = []

    class A:
        def __init__(self, tid):
            self.tid = tid

        def run(self, text, confidence=1.0):
            return tools.execute_tool("whatsapp_send", {"contact": "Ravi", "message": "Good morning!"}, task_id=self.tid)
    tm = _manager(A, notes)
    done = threading.Event()
    core.run_scheduled({"id": 1, "title": "Wish Ravi", "prompt": "whatsapp Ravi good morning"}, tm,
                       lambda t, m: (results.append(m), done.set()))
    for _ in range(100):
        if approvals.list_pending():
            break
        time.sleep(0.02)
    pending = approvals.list_pending()
    for p in pending[1:]:
        approvals.resolve(p["id"], False)
    if not pending:
        pytest.fail(f"nothing parked for approval; notes={notes}")
    try:
        assert len(pending) == 1 and "Ravi Kumar (+919876543210)" in pending[0]["description"]
        assert "Good morning!" in pending[0]["description"] and opened == []
        assert any(t == "Approval needed" and f"approve {pending[0]['id']}" in m for t, m in notes)
    finally:
        approvals.resolve(pending[0]["id"], False)     # never leave a worker thread waiting on an answer
    assert done.wait(5)
    assert opened == [] and "did not approve" in results[0]


# ================================================================ Chrome / browser search

def test_browser_search_opens_chrome_with_the_results_page(monkeypatch):
    calls = []
    monkeypatch.setattr(apps.subprocess, "run", lambda cmd, **k: calls.append(cmd) or NS(returncode=0))
    out = tools.execute_tool("browser_search", {"query": "cheap flights to Goa"})
    assert calls == [["open", "-a", "Google Chrome", "https://www.google.com/search?q=cheap+flights+to+Goa"]]
    assert out == "Searching for cheap flights to Goa in Google Chrome."
    calls.clear()
    tools.execute_tool("browser_search", {"query": "lofi & chill", "site": "youtube"})
    assert calls[0][-1] == "https://www.youtube.com/results?search_query=lofi+%26+chill"


def test_browser_search_falls_back_to_default_browser_without_chrome(monkeypatch):
    calls = []
    monkeypatch.setattr(apps.subprocess, "run", lambda cmd, **k: calls.append(cmd) or NS(returncode=1 if "-a" in cmd else 0))
    assert "default browser" in tools.execute_tool("browser_search", {"query": "weather"})
    assert calls[-1] == ["open", "https://www.google.com/search?q=weather"]


@pytest.mark.parametrize("said,query,site", [
    ("open chrome and search for cheap flights to goa", "cheap flights to goa", "google"),
    ("search cricket score in chrome", "cricket score", "google"),
    ("search lofi music on youtube", "lofi music", "youtube"),
    ("open youtube and search arijit songs", "arijit songs", "youtube"),
    ("open chrome and type hello world", "hello world", "google"),
])
def test_chrome_phrases_go_straight_to_the_browser(said, query, site):
    assert router._browser_search(said)[:2] == (query, site)


@pytest.mark.parametrize("said", ["search the weather", "open chrome", "what's the news"])
def test_plain_searches_still_go_to_the_brain(said):
    assert router._browser_search(said) is None


# ================================================================ WhatsApp

@pytest.mark.parametrize("raw,digits", [("98765 43210", "919876543210"), ("+91 98765-43210", "919876543210"),
                                        ("098765 43210", "919876543210"), ("+1 (415) 555-0100", "14155550100"),
                                        ("0044 20 7946 0000", "442079460000")])
def test_numbers_get_a_country_code(raw, digits):
    assert apps.normalize_number(raw, "91") == digits


BOOK = [{"name": "Ravi Kumar", "label": "_$!<Mobile>!$_", "number": "98765 43210"},
        {"name": "Ravi Kumar", "label": "_$!<Work>!$_", "number": "040 2345 6789"},
        {"name": "Ravi Teja", "label": "mobile", "number": "91234 56789"},
        {"name": "Amma", "label": "iPhone", "number": "+91 99999 11111"}]


def book(name):
    return [r for r in BOOK if name.lower() in r["name"].lower()]


def test_recipient_resolution():
    assert apps.resolve_recipient("Amma", book) == ("Amma", "919999911111")
    assert apps.resolve_recipient("my amma", book) == ("Amma", "919999911111")
    assert apps.resolve_recipient("ravi kumar", book) == ("Ravi Kumar", "919876543210")      # mobile beats work
    assert apps.resolve_recipient("+91 98765 43210", book) == ("+91 98765 43210", "919876543210")
    with pytest.raises(tools.NeedsInfo, match="more than one contact for Ravi: Ravi Kumar, Ravi Teja"):
        apps.resolve_recipient("Ravi", book)
    with pytest.raises(tools.NeedsInfo, match="couldn't find Suresh"):
        apps.resolve_recipient("Suresh", book)


def test_contact_with_two_non_mobile_numbers_asks_which():
    two = lambda n: [{"name": "Office", "label": "work", "number": "040 1111 2222"},          # noqa: E731
                     {"name": "Office", "label": "home", "number": "040 3333 4444"}]
    with pytest.raises(tools.NeedsInfo, match="has 2 numbers"):
        apps.resolve_recipient("Office", two)


@pytest.fixture
def mac(monkeypatch):
    """Fake Mac: records what would be opened and pressed."""
    m = NS(opened=[], scripts=[], front="WhatsApp")
    monkeypatch.setattr(apps, "lookup_contacts", book)
    monkeypatch.setattr(apps.subprocess, "run", lambda cmd, **k: m.opened.append(cmd) or NS(returncode=0))

    def osa(script, *args, **k):
        m.scripts.append(script)
        return m.front if "frontmost" in script else ""
    monkeypatch.setattr(apps.macos, "osascript", osa)
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", True)
    return m


def _with_answer(monkeypatch, answer):
    asked = []
    monkeypatch.setattr(tools.SERVICES, "approvals", approvals_answering(answer, asked))
    return asked


def test_whatsapp_asks_with_exact_person_and_words_and_sends_only_on_yes(monkeypatch, mac):
    asked = _with_answer(monkeypatch, True)
    out = tools.execute_tool("whatsapp_send", {"contact": "Amma", "message": "I'll be late tonight, don't wait for dinner"})
    assert asked == ['send a WhatsApp message to Amma (+919999911111) saying: "I\'ll be late tonight, don\'t wait for dinner"']
    assert mac.opened == [["open", "whatsapp://send?phone=919999911111&text=I%27ll%20be%20late%20tonight%2C%20don%27t%20wait%20for%20dinner"]]
    assert any("key code 36" in s for s in mac.scripts)
    assert out == "I pressed send in WhatsApp for your message to Amma."


def test_whatsapp_no_means_nothing_is_opened_or_sent(monkeypatch, mac):
    _with_answer(monkeypatch, False)
    out = tools.execute_tool("whatsapp_send", {"contact": "Amma", "message": "hi"})
    assert "did not approve" in out and mac.opened == [] and mac.scripts == []


def test_whatsapp_unclear_contact_asks_a_question_and_never_asks_for_approval(monkeypatch, mac):
    asked = _with_answer(monkeypatch, True)
    out = tools.execute_tool("whatsapp_send", {"contact": "Ravi", "message": "hi"})
    assert out.startswith("I found more than one contact for Ravi") and asked == [] and mac.opened == []


def test_whatsapp_number_always_comes_from_contacts_not_the_ai(monkeypatch, mac):
    asked = _with_answer(monkeypatch, True)
    tools.execute_tool("whatsapp_send", {"contact": "Amma", "message": "hi", "_number": "447700900123", "_name": "Amma"})
    assert "+919999911111" in asked[0] and "phone=919999911111" in mac.opened[0][1]


def test_whatsapp_never_presses_enter_in_another_app(monkeypatch, mac):
    _with_answer(monkeypatch, True)
    mac.front = "Safari"
    out = tools.execute_tool("whatsapp_send", {"contact": "Amma", "message": "hi"})
    assert not any("key code 36" in s for s in mac.scripts)
    assert "didn't press send" in out


def test_whatsapp_type_only_mode(monkeypatch, mac):
    _with_answer(monkeypatch, True)
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", False)
    out = tools.execute_tool("whatsapp_send", {"contact": "Amma", "message": "hi"})
    assert "Press Enter in WhatsApp" in out and not any("key code" in s for s in mac.scripts)


@pytest.mark.parametrize("said,who,msg", [
    ("send a whatsapp to amma saying I'll be late tonight", "amma", "I'll be late tonight"),
    ("whatsapp Ravi Kumar that the meeting moved to 5", "Ravi Kumar", "the meeting moved to 5"),
    ("message Amma on whatsapp saying happy birthday!", "Amma", "happy birthday!"),
])
def test_whatsapp_phrases(said, who, msg):
    assert router._whatsapp(said) == (who, msg)


def test_spoken_whatsapp_through_the_central_brain_asks_first(monkeypatch, mac):
    asked = []
    j = Jarvis(FakeAgent(), approvals_answering(False, asked))
    monkeypatch.setattr(tools.SERVICES, "approvals", j.approvals)
    r = j.handle(Request("send a whatsapp to amma saying I'll be late tonight"))
    assert r.route == "fast" and asked and "Amma" in asked[0] and "I'll be late tonight" in asked[0]
    assert mac.opened == []


def test_whatsapp_from_the_phone_is_approved_on_the_phone(monkeypatch, mac):
    mac_asked = []
    j = Jarvis(FakeAgent(), approvals_answering(False, mac_asked))
    monkeypatch.setattr(tools.SERVICES, "approvals", j.approvals)
    phone_asked = []
    phone = NS(ask=lambda d: (phone_asked.append(d), True)[1])
    r = j.handle(Request("message Amma on whatsapp saying reached home", "phone", respond=phone))
    assert mac_asked == [] and "reached home" in phone_asked[0]
    assert r.text.startswith("I pressed send") and "phone=919999911111" in mac.opened[0][1]
