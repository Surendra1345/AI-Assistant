"""voice.Voice.confirm() - strict yes/no parsing for approvals.

The regression this guards against: the old parser checked "yes" words before "no" words, so
any reply containing a yes-shaped substring ("do it" inside "don't do it", "sure" inside "not
sure") was read as approval even though the user was clearly refusing.
"""
from assistant.voice import Voice


def _confirming(heard):
    """A Voice whose listen_now() returns `heard` once, then "" forever (no retry input)."""
    v = Voice()
    v.speak = lambda *a, **k: None
    replies = iter([heard] + [""] * 5)
    v.listen_now = lambda: next(replies)
    return v


NO_PHRASINGS = [
    "no",
    "no, don't do it",
    "not sure",
    "no don't",
    "nope",
    "nah",
    "negative",
    "cancel that",
    "cancel",
    "deny it",
    "denied",
    "stop",
    "don't",
    "do not do that",
    "wait, no",
    "not really sure about that",
    "no way",
    "absolutely not",
    "I don't think so",
    "hold on, no",
]

YES_PHRASINGS = [
    "yes",
    "yeah",
    "yep",
    "yup",
    "yes please",
    "approve",
    "approved",
    "go ahead",
    "do it",
    "sure",
    "okay",
    "ok",
    "confirmed",
    "that's correct",
    "affirmative",
    "yes, go ahead and do it",
]


def test_no_phrasings_are_never_approved():
    for phrase in NO_PHRASINGS:
        v = _confirming(phrase)
        assert v.confirm("send the email") is False, f"{phrase!r} was wrongly treated as yes"


def test_yes_phrasings_are_approved():
    for phrase in YES_PHRASINGS:
        v = _confirming(phrase)
        assert v.confirm("send the email") is True, f"{phrase!r} was wrongly treated as no"


def test_unclear_reply_retries_then_defaults_to_no():
    v = _confirming("banana")
    assert v.confirm("send the email") is False


def test_empty_reply_defaults_to_no():
    v = _confirming("")
    assert v.confirm("send the email") is False


def test_no_wins_even_after_an_earlier_unclear_reply():
    v = Voice()
    v.speak = lambda *a, **k: None
    replies = iter(["huh", "no, don't do it"])
    v.listen_now = lambda: next(replies)
    assert v.confirm("send the email") is False


def test_yes_after_an_unclear_first_reply():
    v = Voice()
    v.speak = lambda *a, **k: None
    replies = iter(["what?", "yes"])
    v.listen_now = lambda: next(replies)
    assert v.confirm("send the email") is True
