import pytest

from assistant import instant
from assistant.commands import parse_all


@pytest.mark.parametrize("said, lines", [
    ("Open WhatsApp.", ['open "WhatsApp"']),
    ("please open Notes", ['open "Notes"']),
    ("open github.com", ['open "github.com"']),
    ("open chrome and search TTD darshan tickets", ['search "TTD darshan tickets"']),
    ("search lofi music on youtube", ['search "lofi music" on youtube']),
    ("search cricket score in chrome", ['search "cricket score"']),
    ("go to youtube and search lofi", ['search "lofi" on youtube']),
    ("google airbus careers", ['search "airbus careers"']),
    ("type hello there", ['type "hello there"']),
    ("press cmd+t", ["press cmd+t"]),
])
def test_instant(said, lines):
    out = instant.match(said)
    assert out is not None
    assert [c.raw for c in parse_all(out) if c.verb != "done"] == lines


@pytest.mark.parametrize("said", ["open the settings and turn on dark mode", "when do TTD tickets open",
                                  "search the latest AI models", "look up TTD tickets",   # answered, no browser
                                  "send hi to Ramya", "search for x and then open y", "how are you", ""])
def test_anything_else_goes_to_the_brain(said):
    assert instant.match(said) is None


def test_the_time_needs_no_ai():
    cmds = parse_all(instant.match("what time is it"))
    assert cmds[0].verb == "say" and cmds[0].args["text"].startswith("It is ")


@pytest.mark.parametrize("said", ["quit", "Shut down.", "goodbye", "exit"])
def test_quit(said):
    assert instant.QUIT.match(said)
