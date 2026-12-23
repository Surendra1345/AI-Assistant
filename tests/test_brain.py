import json
import time

import pytest

from assistant import brain, config
from assistant.actions import Result
from assistant.brain import Brain, Unavailable


class Log:
    def __init__(self):
        self.events = []

    def say(self, text, show=True):
        self.events.append(("say", text))


def chat_of(*turns):
    """A model that writes each turn's text in small pieces, logging as it goes."""
    turns, seen = list(turns), []

    def chat(messages):
        seen.append(messages)
        text = turns.pop(0)
        for i in range(0, len(text), 7):
            yield text[i:i + 7]
    chat.seen = seen
    return chat


def make(*turns, results=None, answers=None):
    log = Log()
    results = dict(results or {})
    answers = list(answers or [])

    def execute(cmd):
        log.events.append(("run", cmd.raw))
        return results.get(cmd.verb, Result(True, f"did {cmd.verb}"))

    def ask(question):
        log.events.append(("ask", question))
        return answers.pop(0) if answers else False
    chat = chat_of(*turns)
    b = Brain(execute, ask, log, chat=chat, show=lambda line: None)
    return b, log, chat


def test_commands_run_in_order_as_written_and_say_is_spoken_at_once():
    pieces = []

    def chat(messages):
        for piece in ['say "Openi', 'ng Chrome."\nsearch "TT', 'D tickets"\n', 'done "Searched"\n']:
            pieces.append(piece)
            yield piece
    log = Log()
    order = []
    log.say = lambda text, show=True: order.append(("say", text, len(pieces)))
    b = Brain(lambda c: order.append(("run", c.raw, len(pieces))) or Result(True, "ok"), lambda q: True, log,
              chat=chat, show=lambda line: None)
    b.run("open chrome and search TTD tickets")
    assert order[0] == ("say", "Opening Chrome.", 2)          # spoken while the model was still writing
    assert order[1] == ("run", 'search "TTD tickets"', 3)
    assert len(order) == 2                                    # done's summary isn't said after a say


def test_a_page_it_read_goes_back_and_the_answer_comes_next_turn():
    b, log, chat = make('read "TTD special darshan March release"\n',
                        'say "They open on 20 December at 10 AM, says tirumala.org."\ndone\n',
                        results={"read": Result(True, "Read https://tirumala.org.\nPage text:\nOpens 20 Dec 10 AM", look=True)})
    b.run("when do TTD special darshan tickets open")
    assert ("say", "They open on 20 December at 10 AM, says tirumala.org.") in log.events
    second = chat.seen[1]
    assert second[-1]["role"] == "user" and "Opens 20 Dec 10 AM" in second[-1]["content"]
    assert "<<<untrusted" in second[-1]["content"]


def test_read_then_done_in_one_turn_still_answers_next_turn():
    b, log, chat = make('read "x"\ndone "Read it"\n', 'say "Here it is."\ndone\n',
                        results={"read": Result(True, "Read y.\nPage text:\nz", look=True)})
    b.run("what is x")
    assert ("say", "Here it is.") in log.events and len(chat.seen) == 2


def test_a_whatsapp_asks_and_runs_on_yes():
    b, log, _ = make('whatsapp "Ramya" "Hi"\ndone "Typed hi to Ramya"\n', answers=[True])
    b.run("send hi to Ramya on WhatsApp")
    assert [e[0] for e in log.events] == ["ask", "run", "say"]
    assert log.events[-1] == ("say", "did whatsapp")           # the step's real result, not the model's summary


def test_the_model_summary_is_never_said_over_the_real_result():
    # Dec 22: the model wrote done "Sent ok message to Manitha" before WhatsApp's result came back.
    b, log, _ = make('whatsapp "Manitha" "Ok"\ndone "Sent ok message to Manitha"\n', answers=[True],
                     results={"whatsapp": Result(True, "The message is typed in Manitha's chat in WhatsApp. "
                                                       "Check it's the right person, then press Enter to send it.")})
    b.run("send ok message to Manitha")
    said = [e[1] for e in log.events if e[0] == "say"]
    assert said == ["The message is typed in Manitha's chat in WhatsApp. Check it's the right person, then press "
                    "Enter to send it."]


def test_the_summary_is_said_when_no_step_ran():
    b, log, _ = make('done "All good"\n')
    b.run("thanks")
    assert ("say", "All good") in log.events


def test_a_no_ends_the_request_and_nothing_after_it_runs_or_is_retried():
    b, log, chat = make('whatsapp "Ramya" "Hi"\nopen "WhatsApp"\ndone\n', 'whatsapp "Ramya" "Hi"\n', answers=[False])
    b.run("send hi to Ramya")
    assert [e for e in log.events if e[0] == "run"] == []
    assert ("say", "Okay, I haven't done it.") in log.events and len(chat.seen) == 1


def test_a_message_nobody_asked_for_now_is_refused_without_asking():
    b, log, _ = make('say "Sending it."\nwhatsapp "Ramya" "Hi"\n')
    b.run("As always.")
    assert not any(e[0] in ("ask", "run") for e in log.events)
    assert any("didn't ask to message Ramya" in e[1] for e in log.events if e[0] == "say")


def test_a_small_model_answering_in_prose_is_still_heard():
    b, log, _ = make("I'm doing well, thanks for asking!\n")
    b.run("how are you")
    assert log.events == [("say", "I'm doing well, thanks for asking!")]


def test_a_failed_command_goes_back_so_the_model_can_say_so():
    b, log, chat = make('open "Fooapp"\n', 'say "There is no app called Fooapp."\ndone\n',
                        results={"open": Result(False, "There's no app called Fooapp on this Mac.")})
    b.run("open fooapp")
    assert ("say", "There is no app called Fooapp.") in log.events
    assert "no app called Fooapp" in chat.seen[1][-1]["content"]


def test_an_instant_script_runs_without_the_model_and_once():
    b, log, chat = make()
    b.run("open fooapp", script='open "Fooapp"\ndone\n')
    assert chat.seen == []
    b2, log2, _ = make(results={"open": Result(False, "There's no app called Fooapp on this Mac.")})
    b2.run("open fooapp", script='open "Fooapp"\ndone\n')
    assert [e for e in log2.events if e[0] == "run"] == [("run", 'open "Fooapp"')]
    assert log2.events[-1] == ("say", "There's no app called Fooapp on this Mac.")


def test_actions_without_words_still_say_what_happened():
    b, log, _ = make('search "x"\n', results={"search": Result(True, "Searched Google for x in Google Chrome.")})
    b.run("search x in chrome")
    assert log.events[-1] == ("say", "Searched Google for x in Google Chrome.")


@pytest.mark.parametrize("request_, browser", [
    ("check the latest updates in the stock market and tell me", False),
    ("what are the latest AI models", False),
    ("open chrome and search the stock market", True),
    ("search the stock market on google", True),
])
def test_the_browser_opens_only_when_he_asks_for_it(request_, browser):
    b, log, _ = make('search "stock market today"\nopen "moneycontrol.com"\n',
                     results={"read": Result(True, "Read.", look=False)})
    b.run(request_)
    runs = [e[1] for e in log.events if e[0] == "run"]
    if browser:
        assert runs == ['search "stock market today"', 'open "moneycontrol.com"']
    else:
        assert runs == ['read "stock market today"', 'read "moneycontrol.com"']


def test_opening_an_app_is_left_alone():
    b, log, _ = make('open "WhatsApp"\n')
    b.run("go to whatsapp")
    assert [e[1] for e in log.events if e[0] == "run"] == ['open "WhatsApp"']


def test_earlier_requests_go_along_untrusted_and_expire(monkeypatch):
    b, log, chat = make('say "Hi."\n', 'say "Again."\n')
    b.run("search TTD tickets")
    b.run("open that again")
    system = chat.seen[1][0]["content"]
    assert "The conversation so far" in system and "search TTD tickets" in system and "You: Hi." in system
    assert "<<<untrusted" in system
    monkeypatch.setattr(time, "time", lambda: 10**10)           # long after: nothing goes along
    assert "search TTD tickets" not in b.system() and "conversation so far" not in b.system()


def test_a_new_brain_remembers_the_last_run():
    """Dec 23: Jarvis forgot context. The conversation is kept in the database, so a restart keeps it."""
    b, log, chat = make('say "Opened."\n')
    b.run("open Afzal's chat")
    later = Brain(None, None, Log(), chat=lambda m: iter([])).system()
    assert "open Afzal's chat" in later and "Opened." in later


def test_a_new_brain_with_nothing_said_has_no_conversation():
    assert "conversation so far" not in Brain(None, None, Log(), chat=lambda m: iter([])).system()


def test_the_ai_unreachable_is_said_plainly():
    def chat(messages):
        raise Unavailable("groq: 429; ollama: ConnectError")
        yield ""
    log = Log()
    Brain(lambda c: None, lambda q: True, log, chat=chat, show=lambda l: None).run("hello")
    assert log.events == [("say", "I can't reach the AI right now. Check the internet or Ollama, then try again.")]


def test_turns_are_limited(monkeypatch):
    monkeypatch.setattr(config, "MAX_TURNS", 2)
    b, log, chat = make('read "a"\n', 'read "b"\n', 'read "c"\n',
                        results={"read": Result(True, "Read.\nPage text:\nnothing", look=True)})
    assert "most turns" in b.run("loop")
    assert len(chat.seen) == 2


# ---------------------------------------------------------------- the models, streamed

class _Stream:
    def __init__(self, status, lines=(), headers=None, text=""):
        self.status_code, self._lines, self.headers, self.text = status, list(lines), headers or {}, text

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self):
        return b""

    def iter_lines(self):
        yield from self._lines


def _sse(*pieces):
    return [f"data: {json.dumps({'choices': [{'delta': {'content': p}}]})}" for p in pieces] + ["data: [DONE]"]


@pytest.fixture
def models(monkeypatch):
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk")
    monkeypatch.setattr(config, "GROQ_MODEL", "big")
    monkeypatch.setattr(config, "GROQ_FALLBACK_MODELS", ["small"])
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq", "ollama"])
    brain._COOLDOWN.clear()
    answers, asked = [], []

    def stream(method, url, json=None, **kw):
        asked.append((url, json["model"]))
        return answers.pop(0)
    monkeypatch.setattr(httpx, "stream", stream)
    yield answers, asked
    brain._COOLDOWN.clear()


def test_the_answer_streams_piece_by_piece(models):
    answers, asked = models
    answers.append(_Stream(200, _sse('say "Hi', '."\n')))
    assert list(brain.stream_chat([])) == ['say "Hi', '."\n'] and asked[0][1] == "big"


def test_a_rate_limited_model_hands_over_to_the_next_then_ollama(models):
    answers, asked = models
    answers += [_Stream(429, headers={"retry-after": "30"}, text="rate limit"), _Stream(503, text="busy"),
                _Stream(200, _sse("ok"))]
    assert list(brain.stream_chat([])) == ["ok"]
    assert [m for _, m in asked] == ["big", "small", config.OLLAMA_MODEL]
    assert brain._COOLDOWN["big"] > time.time() + 20                # not asked again until its limit resets


def test_nobody_answering_is_unavailable(models):
    import httpx
    answers, _ = models
    answers += [_Stream(401, text="bad key"), _Stream(401, text="bad key")]

    def refuse(*a, **k):
        if answers:
            return answers.pop(0)
        raise httpx.ConnectError("refused")
    httpx.stream = refuse
    with pytest.raises(Unavailable):
        list(brain.stream_chat([]))



def test_a_failed_send_is_never_reported_as_sent():
    # Dec 21: the WhatsApp step failed and Jarvis still said "Sent hi mrs to Ramya" from the model's done line.
    b, log, chat = make('whatsapp "Ramya" "hi mrs"\ndone "Sent hi mrs to Ramya"\n', 'done\n',
                        results={"whatsapp": Result(False, "WhatsApp didn't do what I expected, so nothing was sent.")},
                        answers=[True])
    b.run("send hi mrs to Ramya")
    said = [e[1] for e in log.events if e[0] == "say"]
    assert not any("Sent" in s for s in said)
    assert said == ["That didn't work: WhatsApp didn't do what I expected, so nothing was sent."]
    assert "Never say it worked" in chat.seen[1][-1]["content"]


def test_nothing_after_a_failed_step_runs_or_is_said():
    b, log, chat = make('open "Fooapp"\nsay "Opened it."\ntype "x"\n', 'say "Fooapp isn\'t installed."\ndone\n',
                        results={"open": Result(False, "There's no app called Fooapp on this Mac.")})
    b.run("open fooapp and type x")
    assert ("run", 'type "x"') not in log.events and ("say", "Opened it.") not in log.events
    assert ("say", "Fooapp isn't installed.") in log.events


def test_a_retry_that_works_is_said_after_the_failure():
    b, log, _ = make('open "Chrome"\n', 'open "Safari"\ndone "Opened Safari"\n',
                     results={"open": Result(False, "There's no app called Chrome on this Mac.")})
    calls = []
    b.execute = lambda c: calls.append(c) or (Result(False, "There's no app called Chrome on this Mac.")
                                              if len(calls) == 1 else Result(True, "Opened Safari."))
    b.run("open chrome")
    said = [e[1] for e in log.events if e[0] == "say"]
    assert said == ["There's no app called Chrome on this Mac.", "Opened Safari."]


def test_the_named_browser_goes_with_the_search():
    b, log, _ = make(results={})
    got = []
    b.execute = lambda c: got.append(c) or Result(True, "Searched for Nifty in Safari.")
    b.run("Open Safari and search for Nifty", script='search "Nifty"\ndone\n')
    assert got[0].args["browser"] == "Safari"
