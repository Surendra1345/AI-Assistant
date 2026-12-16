"""Jarvis said "Bye." right after "Listening for 'hey jarvis'", with nothing said.

Cause: something on the Mac starts Jarvis again by itself. Each new `python -m assistant` stopped that copy, the
copy came straight back, and its own one-at-a-time check stopped the copy in the Terminal: a SIGTERM, turned into
the normal Ctrl+C exit, so it printed "Bye." with no reason. These tests run real processes to show that a copy
started moments ago, or one with no terminal, is left alone instead, and that every exit now says why.
"""
import json
import os
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path
from types import SimpleNamespace as NS

import pytest

from assistant import config, lifecycle

REPO = Path(__file__).resolve().parents[1]


def _jarvis_like(tmp_path, name="copy.py"):
    """A real process that looks like `python -m assistant` to ps and behaves like Jarvis's main loop:
    installs the same signal handling, writes its pid, and prints the stop reason and "Bye." when it ends."""
    script = tmp_path / name
    script.write_text(textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(REPO)!r})
        from assistant import lifecycle
        sd = lifecycle.Shutdown(); sd.install(); lifecycle.write_pid()
        print("Listening", flush=True)
        try:
            while True:
                time.sleep(0.1)
        except KeyboardInterrupt:
            lifecycle.set_reason("Ctrl+C was pressed")
        sd.run()
        print("(Stopping because " + lifecycle.STOP_REASON + ".)", flush=True)
        print("Bye.", flush=True)
    """))
    env = dict(os.environ, ASSISTANT_HOME=str(tmp_path))
    p = subprocess.Popen([sys.executable, str(script), "-m", "assistant"], stdout=subprocess.PIPE, text=True, env=env)
    assert p.stdout.readline().strip() == "Listening"
    return p


@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "SINGLE_INSTANCE", True)
    return tmp_path


def test_a_copy_restarted_in_the_background_does_not_stop_the_one_you_are_using(home):
    """The bug itself: the copy in your Terminal is running; a background copy starts and runs the check."""
    yours = _jarvis_like(home)
    try:
        with pytest.raises(lifecycle.AlreadyRunning) as e:
            lifecycle.stop_previous(interactive=False)       # the restarted copy has no terminal
        time.sleep(0.5)
        assert yours.poll() is None, "the copy you were talking to was stopped: that printed 'Bye.'"
        assert "already running" in str(e.value) and str(yours.pid) in str(e.value)
    finally:
        yours.kill()


def test_two_copies_never_keep_stopping_each_other(home):
    """Even from a terminal, a copy that started seconds ago is left alone, and the message says what started it."""
    yours = _jarvis_like(home)
    try:
        with pytest.raises(lifecycle.AlreadyRunning) as e:
            lifecycle.stop_previous(interactive=True)
        assert yours.poll() is None
        msg = str(e.value)
        assert "seconds ago" in msg and "started by" in msg and f"kill {yours.pid}" in msg
    finally:
        yours.kill()


def test_an_old_copy_is_still_replaced_and_it_says_who_replaced_it(home, monkeypatch):
    old = _jarvis_like(home)
    try:
        monkeypatch.setattr(lifecycle, "age_seconds", lambda pid: 3600.0)
        note = lifecycle.stop_previous(interactive=True)
        assert "Stopped an earlier Jarvis" in note and "started by" in note
        assert old.wait(timeout=10) == 0
        out = old.stdout.read()
        assert "newer Jarvis" in out and f"process {os.getpid()}" in out and "Bye." in out
    finally:
        old.kill()


def test_a_stop_signal_with_no_takeover_says_so(home):
    p = _jarvis_like(home)
    try:
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=10) == 0
        assert "another program asked Jarvis to stop (SIGTERM)" in p.stdout.read()
    finally:
        p.kill()


def test_closing_the_terminal_window_says_so(home):
    p = _jarvis_like(home)
    try:
        p.send_signal(signal.SIGHUP)
        assert p.wait(timeout=10) == 0
        assert "Terminal window was closed" in p.stdout.read()
    finally:
        p.kill()


def test_age_reads_ps_elapsed_time(monkeypatch):
    for etime, secs in (("00:07", 7), ("01:05", 65), ("02:00:01", 7201), ("1-00:00:00", 86400)):
        monkeypatch.setattr(lifecycle, "_ps", lambda pid, f, e=etime: e)
        assert lifecycle.age_seconds(1) == secs
    monkeypatch.setattr(lifecycle, "_ps", lambda pid, f: "")
    assert lifecycle.age_seconds(1) is None


# ------------------------------------------------------------ main() never quits without saying why

def _run_main(monkeypatch, capsys, listen, stop_previous=lambda: ""):
    from assistant import main
    from assistant.safety import Approvals

    class V:
        def listen(self): return listen()
        def using_speakers(self): return True
        def speak(self, t, barge=True): pass
        def confirm(self, d): return True
    import assistant.voice as voicemod
    monkeypatch.setattr(voicemod, "Voice", V)
    monkeypatch.setattr(main, "build", lambda voice=None, shutdown=None: (NS(run=lambda *a, **k: "ok"),
                                                                         Approvals(lambda *a: None)))
    monkeypatch.setattr(main, "greet", lambda v=None: None)
    monkeypatch.setattr(main, "HealthCheck", lambda: NS(check_all=lambda **kw: True, report=lambda: None))
    monkeypatch.setattr(main.lifecycle, "stop_previous", stop_previous)
    monkeypatch.setattr(main.lifecycle, "write_pid", lambda: None)
    monkeypatch.setattr(main.lifecycle, "STOP_REASON", "")
    monkeypatch.setattr(config, "SHOW_VISUALIZER", False)
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)
    monkeypatch.setattr("sys.argv", ["assistant"])
    with pytest.raises(SystemExit) as e:
        main.main()
    return e.value.code, capsys.readouterr().out


def test_main_says_a_takeover_stopped_it(monkeypatch, capsys):
    def taken_over():
        main_lc = lifecycle
        main_lc.set_reason("a newer Jarvis (process 3955, started by launchd) started and asked this one to stop")
        raise KeyboardInterrupt
    code, out = _run_main(monkeypatch, capsys, taken_over)
    assert code == 0 and "(Stopping because a newer Jarvis (process 3955" in out and out.rstrip().endswith("Bye.")


def test_main_says_ctrl_c(monkeypatch, capsys):
    def ctrl_c():
        raise KeyboardInterrupt
    code, out = _run_main(monkeypatch, capsys, ctrl_c)
    assert "(Stopping because Ctrl+C was pressed.)" in out


def test_main_says_end_of_input(monkeypatch, capsys):
    def eof():
        raise EOFError
    code, out = _run_main(monkeypatch, capsys, eof)
    assert "end of input" in out


def test_main_says_what_you_said_when_you_quit(monkeypatch, capsys):
    code, out = _run_main(monkeypatch, capsys, lambda: "Shut down.")
    assert "(Stopping because you said 'Shut down.'.)" in out


def test_main_exits_with_a_reason_when_another_copy_should_stay(monkeypatch, capsys):
    def refuse():
        raise lifecycle.AlreadyRunning("Another Jarvis (process 3955) started only 4 seconds ago")
    code, out = _run_main(monkeypatch, capsys, lambda: "", stop_previous=refuse)
    assert code == 1 and "started only 4 seconds ago" in out and "Listening" not in out
