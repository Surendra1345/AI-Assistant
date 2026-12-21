from assistant import gate
from assistant.commands import parse_line


def _c(line):
    return parse_line(line)


def test_a_whatsapp_asks_first_naming_who_and_what():
    v = gate.check(_c('whatsapp "Ramya" "Hi"'), "send hi to Ramya")
    assert v.action == "confirm" and v.question == 'Type "Hi" to Ramya in WhatsApp? You press Enter to send it.'


def test_with_auto_send_the_question_says_send(monkeypatch):
    from assistant import config
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", True)
    assert gate.check(_c('whatsapp "Ramya" "Hi"'), "send hi to Ramya").question == 'Send "Hi" to Ramya on WhatsApp?'


def test_a_whatsapp_to_someone_not_in_this_request_is_refused():
    """Dec 19: "As always." (just "hey Jarvis") became an offer to message Ramya from an earlier conversation."""
    for heard in ("As always.", "You have to send it, right?", "yes send it"):
        assert gate.check(_c('whatsapp "Ramya" "Hi"'), heard).action == "deny"


def test_typing_with_return_asks():
    assert gate.check(_c('type "hi\\nthere"'), "type hi there").action == "confirm"
    assert gate.check(_c('type "hi there"'), "type hi there").action == "allow"


def test_quit_close_delete_shortcuts_ask():
    for line in ("press cmd+q", "press cmd+w", "press cmd+delete"):
        assert gate.check(_c(line), "x").action == "confirm"
    assert gate.check(_c("press cmd+t"), "x").action == "allow"


def test_return_in_a_messaging_app_asks():
    assert gate.check(_c("press return"), "x", front_app=lambda: "WhatsApp").action == "confirm"
    assert gate.check(_c("press return"), "x", front_app=lambda: "Google Chrome").action == "allow"


def test_looking_and_opening_never_ask():
    for line in ('open "Notes"', 'search "x"', 'read "x"', 'say "hi"'):
        assert gate.check(_c(line), "x").action == "allow"


def test_run_checked():
    asked = []
    assert gate.run_checked(_c('whatsapp "Ramya" "Hi"'), "hi to Ramya", lambda q: asked.append(q) or True) is None
    assert "said no" in gate.run_checked(_c('whatsapp "Ramya" "Hi"'), "hi to Ramya", lambda q: False)
    assert gate.run_checked(_c('whatsapp "Ramya" "Hi"'), "as always", lambda q: True).startswith("Refused")
    assert len(asked) == 1
