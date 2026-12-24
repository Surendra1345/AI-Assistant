"""Dec 24: "then search for contacts, observe and send hi message" went to screen control instead of asking who."""
from test_brain import make


def test_a_message_with_no_name_asks_who_instead_of_screen_control():
    b, log, _ = make('screen "search contacts in WhatsApp"\ndone\n')
    b.run("then search for contacts, observe and send hi message")
    assert not any(e[0] == "run" for e in log.events)
    said = [e[1] for e in log.events if e[0] == "say"]
    assert said == ["Who should I send it to? Say the name, like: send hi to Afzal on WhatsApp."]


def test_screen_control_still_does_screen_jobs():
    b, log, _ = make('screen "solve the sudoku on the screen"\ndone\n')
    b.run("solve this sudoku on my screen")
    assert ("run", 'screen "solve the sudoku on the screen"') in log.events


def test_the_brain_is_told_to_ask_who():
    from assistant import brain
    assert "Never use screen for messages or contacts" in brain.SYSTEM
