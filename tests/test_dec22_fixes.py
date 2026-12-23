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
