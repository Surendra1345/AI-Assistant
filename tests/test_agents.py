"""The boss agent and its workers (Dec 23 design): routing, the tasks queue, drafts and approvals, one owner per
shared thing, and numbers that come from code."""
import json
import re

import pytest

from assistant import config, memory
from assistant.actions import Result
from assistant.agents import models, router, store, workers
from assistant.agents.boss import Boss
from assistant.commands import Command


# ---------------------------------------------------------------- routing

@pytest.mark.parametrize("text, agent", [
    ("send hi to Ramya on WhatsApp", "messenger"),
    ("open Afzal's chat", "messenger"),
    ("send a message to Manvita saying I'm late", "messenger"),
    ("open my notes", "messenger"),
    ("draft a cover letter for the Qualcomm role", "writer"),
    ("write an email to Kalyani asking for feedback", "writer"),
    ("how is the Nifty doing today", "analyst"),
    ("check the stock market and tell me", "analyst"),
    ("what's the share price of Reliance", "analyst"),
    ("review the pull request on my Jarvis repo", "coder"),
    ("what's on my screen", "screen"),
    ("scroll down a bit", "screen"),
    ("open Spotify and play", "main"),
    ("what's the time", "main"),
    ("remember that my self chat is called my notes", "main"),
])
def test_plain_code_routes_without_a_model(text, agent):
    def no_model(messages):
        raise AssertionError("the router model was asked")
    [r] = router.route(text, chat=no_model)
    assert (r.agent, r.how) == (agent, "code")


def _model(answer):
    return lambda messages: iter([answer])


def test_the_model_routes_what_code_cant():
    [r] = router.route("I need help with my evening plan", chat=_model('{"agent": "main", "confidence": "high"}'))
    assert (r.agent, r.how) == ("main", "model")


def test_a_low_confidence_route_asks_one_question():
    [r] = router.route("do the thing for Kalyani", chat=_model(
        '{"agent": "writer", "confidence": "low", "question": "Should I draft a mail to Kalyani or message her?"}'))
    assert r.question == "Should I draft a mail to Kalyani or message her?"


def test_a_broken_or_missing_router_falls_back_to_main():
    def down(messages):
        raise RuntimeError("no network")
        yield ""
    assert router.route("blorp", chat=down)[0].agent == "main"
    assert router.route("blorp", chat=_model("sure! main"))[0].agent == "main"
    assert router.route("blorp", chat=_model('{"agent": "root", "confidence": "high"}'))[0].agent == "main"


def test_two_jobs_are_split_in_order_but_one_job_stays_whole():
    parts = router.route("check the Nifty and then send it to my notes", chat=_model("{}"))
    assert [(r.agent, r.request) for r in parts] == [("analyst", "check the Nifty"), ("messenger", "send it to my notes")]
    assert len(router.route("open Spotify then play", chat=_model("{}"))) == 1


def test_model_settings_per_agent(monkeypatch):
    monkeypatch.setenv("AGENT_WRITER_MODEL", "gemini:gemini-3.8-flash")
    assert models.spec("writer") == "gemini:gemini-3.8-flash"
    assert models._split("gemini:gemini-3.8-flash") == ("gemini", "gemini-3.8-flash")
    assert models._split("ollama:llama3.2:3b") == ("ollama", "llama3.2:3b")
    assert models._split("openai/gpt-oss-120b") == ("groq", "openai/gpt-oss-120b")


# ---------------------------------------------------------------- the store

def test_the_tasks_table_is_the_queue():
    a = store.enqueue("first", "writer")
    b = store.enqueue("urgent", "writer", priority=5)
    assert store.claim("writer")["id"] == b                   # the most urgent first, then the oldest
    assert store.claim("writer")["id"] == a
    assert store.claim("writer") is None
    store.finish(a, "done", "ok")
    assert store.task(a)["status"] == "done" and store.left_running()[0]["id"] == b


def test_a_task_is_claimed_once():
    t = store.enqueue("x", "coder")
    assert store.claim("coder", t) and store.claim("coder", t) is None
    assert store.claim("writer", t) is None                    # only its own agent takes it


def test_an_approval_is_tied_to_the_exact_text_and_person():
    d = store.add_draft("messenger", "whatsapp", "Hi", recipient="Ramya")
    assert not store.approved(d, "whatsapp", "Ramya", "Hi")
    store.approve(d)
    assert store.approved(d, "whatsapp", "Ramya", "Hi") and store.approved(d, "whatsapp", " ramya ", "Hi")
    assert not store.approved(d, "whatsapp", "Ramya", "Hi!") and not store.approved(d, "whatsapp", "Ravi", "Hi")


def test_one_owner_per_lock(monkeypatch):
    assert store.acquire("screen", "messenger")
    assert not store.acquire("screen", "screen") and store.holder("screen") == "messenger"
    store.release("screen", "screen")                          # only the owner can release
    assert store.holder("screen") == "messenger"
    store.release("screen", "messenger")
    assert store.acquire("screen", "screen")
    monkeypatch.setattr(store, "LOCK_TTL", -1)                 # a lock left by a crash expires
    assert store.acquire("screen", "main")


# ---------------------------------------------------------------- the boss and its workers

class _Speaker:
    def __init__(self):
        self.said = []

    def say(self, text, show=True):
        self.said.append(text)


def _boss(answers=(), asks=(), route=None, fetch=None):
    ran, asked, answers = [], list(asks), list(answers)

    def execute(cmd):
        ran.append(cmd.raw)
        return Result(True, f"did {cmd.raw}")

    def chat(messages):
        return iter([answers.pop(0) if answers else 'say "ok"\ndone'])
    sp = _Speaker()
    b = Boss(execute, lambda q: asked.pop(0) if asked else False, sp, chat=chat, show=lambda l: None,
             background=False, route=route)
    if fetch:
        b.agents["analyst"].fetch = fetch
    return b, sp, ran


def test_a_whatsapp_request_goes_to_the_messenger_and_leaves_an_approved_draft():
    b, sp, ran = _boss(asks=[True])
    b.handle("send hi to Ramya on WhatsApp")
    assert ran == ['whatsapp "Ramya" "Hi"']
    from assistant import db
    with db.connect() as con:
        d = dict(con.execute("SELECT * FROM drafts").fetchone())
        t = dict(con.execute("SELECT * FROM tasks").fetchone())
    assert (d["recipient"], d["body"], d["status"]) == ("Ramya", "Hi", "sent") and d["approval_fingerprint"]
    assert (t["agent"], t["status"]) == ("messenger", "done")
    assert store.holder("screen") is None and store.holder("whatsapp") is None


def test_no_yes_means_no_draft_is_sent():
    b, sp, ran = _boss(asks=[False])
    b.handle("send hi to Ramya on WhatsApp")
    assert ran == []


def test_only_the_messenger_may_message():
    b, sp, ran = _boss(answers=['whatsapp "Ramya" "Hi"\ndone'], asks=[True],
                       route=lambda t: [router.Route("main", t)])
    assert b.handle("send hi to Ramya") == "main: failed"
    assert ran == []


def test_the_messenger_can_only_message():
    agent = workers.Messenger(_boss()[0])
    res = agent.execute(Command("open", {"target": "Notes"}, 'open "Notes"'))
    assert not res.ok and "isn't allowed" in res.text


def test_a_busy_keyboard_is_never_shared():
    b, sp, ran = _boss()
    store.acquire("screen", "screen")
    res = b.agents["main"].execute(Command("type", {"text": "hello"}, 'type "hello"'))
    assert not res.ok and "in use by the screen agent" in res.text and ran == []


def test_a_screen_job_from_main_goes_to_the_screen_agent():
    jobs = []

    class _SB:
        def run(self, job, request):
            jobs.append(job)
            assert store.holder("screen") == "screen"
            return Result(True, "Scrolled.")
    b, sp, ran = _boss(answers=['screen "scroll down"\ndone'], route=lambda t: [router.Route("main", t)])
    b.screen_brain = _SB()
    b.handle("go down the page")
    assert jobs == ["scroll down"] and store.holder("screen") is None


def test_the_writer_only_drafts(monkeypatch):
    b, sp, ran = _boss(answers=["Subject: Feedback on my take-home\n\nHi Kalyani,\n\nCould you share feedback?\n\nSurendra"])
    b.handle("draft a mail to Kalyani asking for feedback on the take-home")
    assert ran == []
    files = list(workers.drafts_dir().glob("*.txt"))
    assert len(files) == 1 and "Hi Kalyani" in files[0].read_text()
    assert '"Feedback on my take-home" is ready' in sp.said[-1] and "haven't sent it" in sp.said[-1]


def test_the_writer_runs_in_the_background_and_says_when_ready():
    b, sp, ran = _boss(answers=["Subject: Hi\n\nBody"])
    b.background = True
    b.handle("draft a mail to Kalyani")
    assert sp.said[0] == "I'll work on that and tell you when it's ready."
    for t in b.threads:
        t.join(5)
    assert "ready" in sp.said[-1]
    assert "draft a mail to Kalyani" in memory.context()


def _yahoo(prices):
    def fetch(url, params=None):
        if "/search" in url:
            return {"quotes": [{"symbol": "RELIANCE.NS"}, {"symbol": "RELI"}]}
        sym = url.rsplit("/", 1)[1]
        price, prev = prices[sym]
        return {"chart": {"result": [{"meta": {"shortName": sym, "regularMarketPrice": price, "currency": "INR",
                                               "chartPreviousClose": prev, "previousClose": prev,
                                               "regularMarketTime": 1766480000},
                                      "indicators": {"quote": [{"close": [prev, price]}]}}]}}
    return fetch


def test_the_analyst_speaks_only_numbers_its_code_fetched():
    b, sp, ran = _boss(fetch=_yahoo({"^NSEI": (24312.5, 24410.0), "^BSESN": (80100.0, 80000.0)}))
    b.handle("check the stock market and tell me")
    said = sp.said[-1]
    assert "Nifty 50 is at 24,312.5, down 0.4% from the last close" in said
    assert "Sensex is at 80,100, up 0.1%" in said and "Yahoo Finance" in said
    from assistant import db
    with db.connect() as con:
        snaps = [json.loads(r["value_json"]) for r in con.execute("SELECT value_json FROM snapshots")]
    spoken = set(re.findall(r"\d[\d,]*\.?\d*", said.split(", as of")[0]))
    assert {s["price"] for s in snaps} == {24312.5, 80100.0}
    assert "24,312.5" in spoken


def test_the_analyst_finds_a_company_and_wont_predict():
    b, sp, ran = _boss(fetch=_yahoo({"RELIANCE.NS": (1400.0, 1380.0)}))
    b.handle("should I buy Reliance shares")
    assert "RELIANCE.NS is at 1,400 rupees, up 1.4%" in sp.said[-1] and "nobody can reliably" in sp.said[-1]


def test_the_analyst_says_when_it_couldnt_get_the_numbers():
    def down(url, params=None):
        raise OSError("offline")
    b, sp, ran = _boss(fetch=down)
    b.handle("how is the Nifty")
    assert "couldn't get Nifty 50" in sp.said[-1]


def test_the_screen_agent_reads_text_before_taking_a_picture(monkeypatch):
    b, sp, ran = _boss(answers=["You're in WhatsApp, on Ramya's chat."])
    monkeypatch.setattr(workers.Screen, "ax_text", lambda self: "app=WhatsApp\nwindow=Ramya")
    b.screen_brain = None                                      # a picture would fail
    b.handle("what's on my screen")
    assert sp.said[-1] == "You're in WhatsApp, on Ramya's chat."


def test_the_second_job_waits_for_the_first_and_doesnt_run_if_it_failed():
    def down(url, params=None):
        raise OSError("offline")
    b, sp, ran = _boss(fetch=down, asks=[True])
    b.handle("check the Nifty and then send it to my notes")
    assert ran == []                                           # nothing sent: the numbers never came


def test_a_crash_leaves_no_task_silently_lost():
    t = store.enqueue("send hi to Ramya", "messenger")
    store.claim("messenger", t)
    b, sp, ran = _boss()
    assert [x["id"] for x in b.recover()] == [t]
    assert store.task(t)["status"] == "failed" and "hadn't finished" in sp.said[0] and ran == []


def test_an_instant_whatsapp_command_goes_to_the_messenger():
    b, sp, ran = _boss(asks=[True])
    b.handle("send hi to Ramya on WhatsApp", script='whatsapp "Ramya" "Hi"\ndone')
    assert ran == ['whatsapp "Ramya" "Hi"']
