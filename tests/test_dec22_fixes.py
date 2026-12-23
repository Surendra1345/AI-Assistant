"""The open bugs from the Dec 22 Mac runs: a correction at a yes/no question, typing landing in Terminal, and
"chat" heard as "chart"."""
import pytest

from assistant import actions, config, gate, hearing, instant, macos, main
from assistant.actions import Result
from assistant.brain import Brain
from assistant.speech import Speaker
from tests.test_brain import Log, chat_of


# ---------------------------------------------------------------- 1. a correction at the yes/no question

@pytest.mark.parametrize("said, how, fix", [
    ("Manvita", "fix", "Manvita"), ("No, Manvita.", "fix", "Manvita"), ("no it's Manvita", "fix", "Manvita"),
    ("not Manitha, Manvita", "fix", "Manvita"), ("Manvita, not Manitha", "fix", "Manvita"),
    ("No no, I said Manvita", "fix", "Manvita"), ("send it to Manvita", "fix", "Manvita"),
    ("yes but send it to Manvita", "fix", "Manvita"), ("open chrome", "fix", "open chrome"),
    ("yes", "yes", ""), ("Yes. Yes.", "yes", ""), ("yes yes", "yes", ""), ("okay sure", "yes", ""),
    ("no", "no", ""), ("no, wait", "no", ""), ("don't send it", "no", ""), ("yes, no wait", "no", ""),
    ("maybe", "unclear", ""), ("uh", "unclear", ""), ("hmm what", "unclear", ""), ("", "unclear", ""),
])
def test_reading_an_answer(said, how, fix):
    assert hearing.read_answer(said) == (how, fix)


def test_a_correction_is_a_no_that_says_what_instead():
    c = gate.Correction("Manvita")
    assert not c and c.fix == "Manvita"
    from assistant.commands import Command
    cmd = Command("whatsapp", {"to": "Manitha", "text": "Ok"}, 'whatsapp "Manitha" "Ok"')
    assert gate.run_checked(cmd, "send ok to Manitha on WhatsApp", lambda q: c) == "Corrected: Manvita"
    assert gate.run_checked(cmd, "send ok to Manitha on WhatsApp", lambda q: False).startswith("You said no")


def _inputs():
    sp = Speaker(enabled=False)

    class Rec:
        error = ""

        def start(self):
            return True

        def stop(self):
            return None
    return main.Inputs(sp, Rec()), sp


def test_asking_never_asks_yes_or_no_again_after_a_correction(monkeypatch):
    """Dec 22: he said the right name, Jarvis asked "Yes or no?", and his yes went to the wrong person."""
    monkeypatch.setattr(main.config, "CONFIRM_TIMEOUT", 0.05)
    inp, sp = _inputs()
    said = []
    sp.say = lambda text, show=True: said.append(text)
    inp.events.put(("typed", "No, Manvita"))
    inp.events.put(("typed", "yes"))                      # must not be read as the answer
    answer = main.make_ask(inp, sp)('Type "Ok" to Manitha in WhatsApp?')
    assert not answer and answer.fix == "Manvita"
    assert "Yes or no?" not in said
    assert inp.next(timeout=0.05) == ("typed", "yes", 0.0)


def _brain(*turns, answers):
    log = Log()
    answers = list(answers)
    asked, ran = [], []

    def ask(q):
        asked.append(q)
        return answers.pop(0) if answers else False

    def execute(cmd):
        ran.append(cmd.raw)
        return Result(True, f"did {cmd.raw}")
    b = Brain(execute, ask, log, chat=chat_of(*turns), show=lambda line: None)
    return b, log, asked, ran


def test_a_name_correction_redoes_the_whatsapp_for_the_right_person_and_asks_again():
    b, log, asked, ran = _brain(answers=[gate.Correction("Manvita"), True])
    b.run("send ok to Manitha on WhatsApp", script='whatsapp "Manitha" "Ok"\ndone')
    assert asked == ['Type "Ok" to Manitha in WhatsApp? You press Enter to send it.',
                     'Type "Ok" to Manvita in WhatsApp? You press Enter to send it.']
    assert ran == ['whatsapp "Manvita" "Ok"']           # nothing ever went to Manitha


def test_a_no_after_the_correction_still_does_nothing():
    b, log, asked, ran = _brain(answers=[gate.Correction("Manvita"), False])
    b.run("send ok to Manitha on WhatsApp", script='whatsapp "Manitha" "Ok"\ndone')
    assert ran == [] and len(asked) == 2


def test_other_corrections_go_back_to_the_model_with_his_words():
    b, log, asked, ran = _brain('whatsapp "Ramya" "Hi"\ndone\n', 'whatsapp "Ramya" "Hello"\ndone\n',
                                answers=[gate.Correction("the message is hello"), True])
    b.run("send hi to Ramya on WhatsApp")
    assert ran == ['whatsapp "Ramya" "Hello"']
    second = b.chat.seen[1][-1]["content"]
    assert "the message is hello" in second and "corrected" in second


def test_corrections_stop_after_two():
    b, log, asked, ran = _brain(answers=[gate.Correction("Manvita"), gate.Correction("Manitha"),
                                         gate.Correction("Manvita"), True])
    b.run("send ok to Manitha on WhatsApp", script='whatsapp "Manitha" "Ok"\ndone')
    assert ran == [] and len(asked) == 3


def test_a_correction_to_did_you_say_becomes_the_request(monkeypatch):
    ran = []
    got = [("said", "send hi to Manitha on WhatsApp", -5.0), ("typed", "quit", 0.0)]
    monkeypatch.setattr(main.Inputs, "next", lambda self, timeout=None: got.pop(0))
    monkeypatch.setattr(main.Inputs, "start_typing", lambda self: None)
    monkeypatch.setattr(main.Brain, "run", lambda self, text, script=None: ran.append((text, script)) or "ok")
    monkeypatch.setattr(main, "make_ask", lambda i, s: (lambda q: gate.Correction("send hi to Manvita on WhatsApp")
                                                        if q.startswith("Did you say") else False))
    monkeypatch.setattr(main.instant, "match", lambda t: None)
    monkeypatch.setattr(main.config, "UNSURE_BELOW", 0.0)
    monkeypatch.setattr(main, "offer_mic_level", lambda a, s: None)
    main.main(["--type"])
    assert ran == [("send hi to Manvita on WhatsApp", None)]


# ---------------------------------------------------------------- 2. "type" never lands in Terminal

@pytest.fixture
def mac(monkeypatch):
    """A pretend Mac: `front` is the app in front; activating an app brings it to the front."""
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
    monkeypatch.setattr(actions.time, "sleep", lambda s: None)
    monkeypatch.setitem(actions.TARGET, "app", None)
    state = {"front": "Terminal", "typed": [], "activated": [], "stuck": False}

    def osascript(script, *args, timeout=None):
        if "frontmost" in script:
            return state["front"]
        if "activate" in script:
            state["activated"].append(args[0])
            if not state["stuck"]:
                state["front"] = args[0]
            return ""
        state["typed"].append((state["front"], args[0] if args else script))
        return ""
    monkeypatch.setattr(macos, "osascript", osascript)
    return state


def test_typing_with_terminal_in_front_goes_to_the_app_he_was_using(mac):
    actions.remember("Google Chrome")
    r = actions.type_text("hello")
    assert r.ok and mac["activated"] == ["Google Chrome"]
    assert mac["typed"] == [("Google Chrome", "hello")] and "Google Chrome" in r.text


def test_typing_with_no_app_known_types_nothing_and_says_why(mac):
    r = actions.type_text("ls -la\n")
    assert not r.ok and "Terminal is in front" in r.text and mac["typed"] == []


def test_typing_stops_when_the_app_wont_come_forward(mac):
    actions.remember("Safari")
    mac["stuck"] = True
    r = actions.type_text("hello")
    assert not r.ok and "couldn't bring Safari" in r.text and mac["typed"] == []


def test_keys_never_go_to_terminal_either(mac):
    r = actions.press(["return"])
    assert not r.ok and mac["typed"] == []


def test_typing_in_another_app_in_front_types_there_and_remembers_it(mac):
    mac["front"] = "Notes"
    assert actions.type_text("hi").ok and mac["typed"] == [("Notes", "hi")] and mac["activated"] == []
    assert actions.TARGET["app"] == "Notes"


def test_terminal_is_never_remembered(mac):
    actions.remember("Google Chrome")
    actions.remember("Terminal")
    actions.remember("iTerm2")
    assert actions.TARGET["app"] == "Google Chrome"


def test_opening_an_app_makes_it_where_typing_goes(mac, monkeypatch):
    from types import SimpleNamespace as NS
    monkeypatch.setattr(actions, "_run", lambda cmd, timeout=15: NS(returncode=0, stdout="", stderr=""))
    actions.open_target("Notes")
    assert actions.TARGET["app"] == "Notes"


# ---------------------------------------------------------------- 3 and 4. opening a chat, "chart" heard for "chat"

@pytest.mark.parametrize("said, line", [
    ("open the chart with Manvita", 'whatsapp "Manvita"\ndone'),
    ("open Afzal's chart", 'whatsapp "Afzal"\ndone'),
    ("open chat with Manvita", 'whatsapp "Manvita"\ndone'),
    ("open my notes chart in WhatsApp", 'whatsapp "my notes"\ndone'),
    ("open Afzal chart in WhatsApp", 'whatsapp "Afzal"\ndone'),
])
def test_a_chat_opens_without_typing(said, line):
    assert instant.match(instant.tidy(said)) == line


@pytest.mark.parametrize("said", ["open the Nifty chart", "open the sales chart in Excel", "show me the chart of Sensex",
                                  "open Billboard's top chart"])
def test_a_real_chart_stays_a_chart(said):
    assert "chart" in instant.tidy(said)
    assert not (instant.match(instant.tidy(said)) or "").startswith("whatsapp")


def test_chat_is_a_word_to_expect_and_survives_long_hints(monkeypatch):
    assert hearing._vocabulary().endswith(", chat")
    monkeypatch.setattr(config, "STT_HINTS", ", ".join(f"Name{i}" for i in range(200)))
    v = hearing._vocabulary()
    assert len(v) <= 400 and v.endswith(", chat")
