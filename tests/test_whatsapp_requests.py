"""Dec 22 run: requests that name WhatsApp go to the WhatsApp step, never to the Notes app or to "open an app"."""
import pytest

from assistant import gate, instant
from assistant.actions import Result
from assistant.commands import parse_line

from test_brain import make


@pytest.mark.parametrize("said, line", [
    ("send hi to my notes on WhatsApp", 'whatsapp "my notes" "Hi"'),
    ("Go to WhatsApp in that open my notes and send hi", 'whatsapp "my notes" "Hi"'),
    ("Open WhatsApp and send hi message to Afzal", 'whatsapp "Afzal" "Hi"'),
    ("send ok message to Manvita on whatsapp", 'whatsapp "Manvita" "Ok"'),
    ("send going to the shop to Ramya on WhatsApp", 'whatsapp "Ramya" "Going to the shop"'),
    ("Open Afzal chart in WhatsApp", 'whatsapp "Afzal"'),
    ("open my notes in WhatsApp", 'whatsapp "my notes"'),
    ("in WhatsApp open my notes", 'whatsapp "my notes"'),
    ("Absol contact in WhatsApp", 'whatsapp "Absol"'),
])
def test_whatsapp_requests_go_straight_to_whatsapp(said, line):
    assert instant.match(instant.tidy(said)) == line + "\ndone"


@pytest.mark.parametrize("said", [
    "send something to my notes",          # no WhatsApp named: the brain decides, with this run's history
    "Open WhatsApp and send it to her",    # no name: the brain asks
    "Now go to WhatsApp",
])
def test_unclear_ones_go_to_the_brain(said):
    assert instant.match(instant.tidy(said)) is None


def test_plain_open_whatsapp_still_opens_the_app():
    assert instant.match("open WhatsApp") == 'open "WhatsApp"\ndone'


def test_chart_next_to_whatsapp_is_chat():
    assert instant.tidy("Open Afzal chart in WhatsApp") == "Open Afzal chat in WhatsApp"
    assert instant.tidy("open the sales chart") == "open the sales chart"


def test_opening_a_chat_needs_no_yes_but_only_for_a_name_said_now():
    assert gate.check(parse_line('whatsapp "Afzal"'), "open Afzal chat in WhatsApp").action == "allow"
    assert gate.check(parse_line('whatsapp "Ramya"'), "open Afzal chat in WhatsApp").action == "deny"
    assert gate.check(parse_line('whatsapp "Afzal" "Hi"'), "send hi to Afzal").action == "confirm"


def test_the_brain_turns_open_name_in_whatsapp_into_the_chat():
    b, log, _ = make('open "Afzal Charta in WhatsApp"\ndone\n',
                     results={"whatsapp": Result(True, "Opened Afzal Charta's chat in WhatsApp.")})
    b.run("Open Afzal Charta in WhatsApp")
    assert ("run", 'whatsapp "Afzal Charta"') in log.events
    assert not any(e[0] == "run" and e[1].startswith("open") for e in log.events)


def test_the_brain_is_told_whatsapp_requests_never_use_notes():
    from assistant import brain
    assert 'never open "Notes"' in brain.SYSTEM and 'whatsapp "Name"' in brain.SYSTEM
