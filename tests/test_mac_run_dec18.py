"""What Surendra's Mac run on Dec 18 showed, each as a test:

- After "APPROVAL NEEDED", an answer given by holding Control+Space was heard as '' and then ran as a new request.
- "The user did not approve this action. Do not retry it; ..." (a note for the AI) was said out loud.
- Chrome got whole sentences as the search ("that TTD. I don't agree with that much when the date and time").
- The follow-up "what's the date and time it's going to release?" didn't know the topic: quick commands skipped the AI's
  conversation.
- "your voice is reaching me very faintly (level 0.0004)" while using push to talk: the level counted the pauses.
- It greeted him as "Turam"; the crystal-ring browser page opened by itself.
Plus Freefall's way of showing the work: each step printed as it starts, and a search typed into Chrome letter by letter.
"""
import threading
import time
from types import SimpleNamespace as NS

import numpy as np
import pytest

from assistant import apps, config, core, macos, router, tools
from assistant.voice import Voice


class _Stream:
    def __init__(self, levels, on_read=None):
        self.levels, self.i, self.on_read = list(levels), 0, on_read

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        if self.on_read:
            self.on_read(self.i)
        lvl = self.levels[min(self.i, len(self.levels) - 1)]
        self.i += 1
        t = np.arange(n) / 16000
        return (np.sin(2 * np.pi * 220 * t) * lvl * np.sqrt(2)).astype("float32").reshape(-1, 1), False


def _voice(monkeypatch, levels, on_read=None, mode="on"):
    v = Voice()
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **kw: _Stream(levels, on_read)))
    monkeypatch.setattr(v, "input_device", lambda: None)
    v.ptt_mode = mode
    return v


# ------------------------------------------------------------------ yes/no by push to talk or typing

def test_a_yes_given_with_push_to_talk_is_the_answer(monkeypatch):
    """His voice was too faint for the loudness bar; he held Control+Space and said "Yes, send it"."""
    v = _voice(monkeypatch, [0.0004] * 400)

    def press(i):
        if i == 5:                                  # half a second in, he holds the shortcut
            v._ptt_down()
        if i == 15:
            v._ptt_up()
    v._audio = lambda: NS(InputStream=lambda **kw: _Stream([0.0004] * 400, press))
    heard = {}

    def transcribe(audio, prompt=None, fast=False, held=False):
        heard["prompt"] = prompt
        return "Yes, send it.", -0.2
    monkeypatch.setattr(v, "transcribe", transcribe)
    assert v.listen_now(wait=4) == "Yes, send it."
    assert heard["prompt"] == Voice.YES_NO_PROMPT
    assert not v.ptt_waiting()                     # the press was used up: it doesn't run again as a new request


def test_confirm_takes_the_push_to_talk_yes(monkeypatch):
    v = _voice(monkeypatch, [0.0004] * 400)
    said = []
    monkeypatch.setattr(v, "speak", lambda text, **k: said.append(text))
    monkeypatch.setattr(v, "listen_now", lambda wait=8: "Yes, send it.")
    assert v.confirm('WhatsApp Ramya: "hi"') is True


def test_a_typed_y_answers_the_approval(monkeypatch, capsys):
    v = _voice(monkeypatch, [0.0004] * 400, mode="off")
    v._ptt_thread = object()                        # the terminal is being read
    monkeypatch.setattr(v, "speak", lambda text, **k: None)

    def typed_later(i):
        if i == 3:
            v._typed_answer = "y"                   # what the stdin reader stores while an approval is open
    v._audio = lambda: NS(InputStream=lambda **kw: _Stream([0.0004] * 400, typed_later))
    assert v.confirm('WhatsApp Ramya: "hi"') is True
    assert "type y or n" in capsys.readouterr().out
    assert v._typed_answer is None and not v._typed_wanted.is_set()


def test_a_typed_n_says_no(monkeypatch):
    v = _voice(monkeypatch, [0.0004] * 400, mode="off")
    monkeypatch.setattr(v, "speak", lambda text, **k: None)
    v._audio = lambda: NS(InputStream=lambda **kw: _Stream([0.0004] * 400,
                                                         lambda i: setattr(v, "_typed_answer", "n") if i == 2 else None))
    assert v.confirm("run this code") is False


def test_the_stdin_reader_hands_a_typed_line_to_the_approval(monkeypatch):
    import io
    import sys
    v = Voice()
    lines = io.StringIO("yes\n")
    lines.isatty = lambda: True
    monkeypatch.setattr(sys, "stdin", lines)
    v._typed_wanted.set()
    v._start_ptt()
    for _ in range(50):
        if v._typed_answer:
            break
        time.sleep(0.02)
    assert v._typed_answer == "yes" and v.ptt_until == 0.0     # an answer, not "I'm talking to you now"


def test_only_mode_waits_for_the_press(monkeypatch):
    v = _voice(monkeypatch, [0.0004] * 400, mode="only")
    monkeypatch.setattr(v, "_listen_ptt", lambda prompt=None: "no")
    threading.Timer(0.2, v._ptt_down).start()
    assert v.listen_now(wait=3) == "no"


def test_nobody_answering_is_no_answer(monkeypatch):
    v = _voice(monkeypatch, [0.0004] * 400, mode="only")
    t0 = time.time()
    assert v.listen_now(wait=0.3) == "" and time.time() - t0 < 2


def test_a_press_from_before_the_question_isnt_the_answer(monkeypatch):
    v = _voice(monkeypatch, [0.0004] * 400)
    v._ptt_pressed_at = time.time() - 5             # pressed for the request itself, already used? not yet marked
    got = {}
    monkeypatch.setattr(v, "speak", lambda text, **k: None)

    def listen_now(wait=8):
        got["waiting"] = v.ptt_waiting()
        return "yes"
    monkeypatch.setattr(v, "listen_now", listen_now)
    v.confirm("run this code")
    assert got["waiting"] is False


# ------------------------------------------------------------------ the AI's note isn't said out loud

def test_a_no_to_a_quick_command_is_said_plainly(monkeypatch):
    monkeypatch.setattr(router, "_route", lambda text: "The user did not approve this action. Do not retry it; tell them.")
    assert router.route("send hi to Ramya") == router.DECLINED_SPOKEN == "Okay, I didn't do it."


# ------------------------------------------------------------------ the search box gets the search

@pytest.mark.parametrize("said,query", [
    ("open chrome and search that when was the TTD electronic dip for March is released",
     "when was the TTD electronic dip for March is released"),
    ("open chrome and search for um, TTD March release date please", "TTD March release date"),
    ("open chrome and search about TTD darshan tickets", "TTD darshan tickets"),
    ("open chrome and search for cricket score", "cricket score"),
])
def test_filler_around_a_search_is_dropped(said, query):
    assert router._browser_search(said)[0] == query


@pytest.mark.parametrize("said", [
    "open chrome and search that TTD. I don't agree with that much when the date and time",
    "open chrome and search I think it was the one with the long name that we saw on the news yesterday evening",
    "open chrome and search for that",
])
def test_talk_rather_than_a_search_goes_to_the_ai(said):
    assert router._browser_search(said) is None


def test_quick_commands_are_part_of_the_conversation(monkeypatch):
    """The follow-up "when is it going to release?" goes to the AI, which now has the search before it."""
    recorded = []
    agent = NS(_record_turn=lambda u, r: recorded.append((u, r)), run=lambda t, c=1.0: "brain", history=[])
    approvals = NS(interactive_confirm=None)
    j = core.Jarvis(agent, approvals)
    monkeypatch.setattr(router, "route", lambda text: "Searching for TTD March release in Google Chrome."
                        if "search" in text else None)
    j.handle(core.Request("open chrome and search for TTD March release", "text", 1.0, None))
    assert recorded == [("open chrome and search for TTD March release",
                         "Searching for TTD March release in Google Chrome.")]


# ------------------------------------------------------------------ the faint-voice tip

def test_the_level_is_the_voice_not_the_pauses(monkeypatch):
    """Held the shortcut, said a few words at 0.003, paused: the median said 0.0004 and the tip said "very faintly"."""
    levels = [0.0003] * 12 + [0.003] * 4 + [0.0003] * 10
    v = _voice(monkeypatch, levels)
    v._audio = lambda: NS(InputStream=lambda **kw: _Stream(levels, lambda i: v.ptt_held.clear() if i == 24 else None))
    v._ptt_pressed_at = time.time()
    v.ptt_held.set()
    v.record_held(tail=0.1)
    assert v.last_level >= 0.0025


def test_push_to_talk_gives_no_faint_tip(monkeypatch, capsys):
    v = _voice(monkeypatch, [0.0005] * 30)
    monkeypatch.setattr(v, "record_held", lambda **k: np.full(16000, 0.0005, dtype="float32"))
    monkeypatch.setattr(v, "transcribe", lambda a, prompt=None, fast=False, held=False: ("what's the time", -0.2))
    v.last_level = 0.0004
    v._ptt_pressed_at = time.time()
    assert v._listen_ptt() == "what's the time"
    assert "faintly" not in capsys.readouterr().out


# ------------------------------------------------------------------ his name, and no browser page by itself

def test_his_name_outranks_a_misheard_one(monkeypatch):
    from assistant import brain, main, store
    monkeypatch.setattr(config, "USER_NAME", "Surendra")
    monkeypatch.setattr(config, "USER_TITLE", "")
    store.execute("INSERT INTO memories (fact, created) VALUES (?, ?)", ("The user's name is Turam.", "2026-12-18"))
    note = main.misheard_name()
    assert "Turam" in note and "Surendra" in note and "Removed memory" in note     # removed since Dec 19
    assert not store.query("SELECT 1 FROM memories WHERE fact LIKE '%Turam%'")
    assert "The user's name is Surendra" in brain._system_prompt()


def test_the_crystal_ring_page_is_off_unless_asked_for():
    import os
    import subprocess
    import sys
    env = {k: v for k, v in os.environ.items() if k != "SHOW_VISUALIZER"}
    out = subprocess.run([sys.executable, "-c", "from assistant import config; print(config.SHOW_VISUALIZER)"],
                         capture_output=True, text=True, env=env, cwd=os.path.dirname(os.path.dirname(__file__)))
    if os.path.exists(os.path.join(os.path.dirname(os.path.dirname(__file__)), ".env")):
        pytest.skip("a .env here may set it")
    assert out.stdout.strip() == "False"


# ------------------------------------------------------------------ showing the work, as Freefall does

def test_each_step_is_shown_as_it_starts(monkeypatch, capsys):
    monkeypatch.setattr(config, "SHOW_STEPS", True)
    tools.show_step("browser_search", {"query": "TTD March release", "site": "google"})
    tools.show_step("set_timer", {"minutes": 5})
    out = capsys.readouterr().out
    assert '→ searching Google for "TTD March release"' in out and "→ set timer" in out


def test_a_search_is_typed_letter_by_letter_and_stops_if_you_switch_apps(monkeypatch, capsys):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: True)
    monkeypatch.setattr(config, "TYPE_SEARCHES", True)
    monkeypatch.setattr(config, "TYPE_DELAY", 0.0)
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0))
    pressed = []

    def osascript(script, *args, timeout=None):
        if not args:
            return "Google Chrome"                   # the app in front
        pressed.append(args[1])
        return "ok"
    monkeypatch.setattr(macos, "osascript", osascript)
    assert apps.type_in_browser("Google Chrome", "TTD") is True
    assert pressed == ["newtab", "T", "T", "D", "return"]
    assert "typing into Google Chrome: TTD" in capsys.readouterr().out

    pressed.clear()
    monkeypatch.setattr(macos, "osascript", lambda s, *a, timeout=None: "Google Chrome" if not a else
                        ("moved:Notes" if a[1] == "D" else (pressed.append(a[1]) or "ok")))
    assert apps.type_in_browser("Google Chrome", "TTD") is False          # stopped: the results page opens instead
    assert pressed == ["newtab", "T", "T"]


def test_no_typing_without_accessibility(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "TYPE_SEARCHES", True)
    monkeypatch.setattr(macos, "accessibility_ok", lambda *a, **k: False)
    assert apps.type_in_browser("Google Chrome", "TTD") is False
