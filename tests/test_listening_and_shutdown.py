"""Listening that actually hears you (the speech bar, follow-ups without the wake word, saying why something
was ignored, the Apple GPU fallback), and a clean shutdown (the visualizer port is free again right away,
an older Jarvis still running is stopped, SIGTERM ends it like Ctrl+C)."""
import os
import signal
import socket
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import urllib.request
from pathlib import Path
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())
for k in ("ANTHROPIC_API_KEY", "GROQ_API_KEY"):
    os.environ.pop(k, None)

import numpy as np  # noqa: E402
import pytest  # noqa: E402

from assistant import config, lifecycle, main  # noqa: E402
from assistant.safety import Approvals  # noqa: E402
from assistant.tasks import TaskManager  # noqa: E402
from assistant.voice import Voice  # noqa: E402
from assistant.webserver import WebVisualizer  # noqa: E402

REPO = Path(__file__).resolve().parent.parent


# ------------------------------------------------------------ a fake microphone

def _block(rms: float, n: int = 1600) -> np.ndarray:
    """100 ms of a tone at the given loudness (RMS), shaped like sounddevice's (frames, channels) output."""
    t = np.arange(n) / 16000
    return (np.sin(2 * np.pi * 220 * t) * rms * np.sqrt(2)).astype("float32").reshape(-1, 1)


class _ScriptedStream:
    """Plays back a list of block loudnesses, then room noise forever."""

    def __init__(self, levels, tail=0.0005):
        self._levels, self._tail = list(levels), tail

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        rms = self._levels.pop(0) if self._levels else self._tail
        return _block(rms, n), False


def _voice_hearing(monkeypatch, levels):
    v = Voice()
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **kw: _ScriptedStream(levels)))
    monkeypatch.setattr(v, "input_device", lambda: None)
    return v


# ------------------------------------------------------------ the speech bar

def test_speech_that_starts_right_away_is_heard(monkeypatch):
    """The reported bug: the room noise was measured from the first 0.3 s only, so if you were already
    talking the bar was set at your own voice, capped at 0.03 - three times normal laptop-mic speech -
    and nothing after that counted. Speech at 0.02 from the first moment must still be recorded."""
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = _voice_hearing(monkeypatch, [0.02] * 15 + [0.0005] * 30)
    audio = v.record(first_word_timeout=3, silence_seconds=0.8, min_threshold=0.006)
    assert len(audio) / 16000 >= 1.0


def test_ordinary_speech_over_a_fan_is_heard(monkeypatch):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = _voice_hearing(monkeypatch, [0.004] * 20 + [0.015] * 12 + [0.004] * 20)
    assert len(v.record(first_word_timeout=4, silence_seconds=0.8, min_threshold=0.006)) > 0


def test_a_fan_alone_is_not_speech(monkeypatch):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = _voice_hearing(monkeypatch, [])
    v._audio = lambda: NS(InputStream=lambda **kw: _ScriptedStream([], tail=0.004))
    assert len(v.record(first_word_timeout=0.5, min_threshold=0.006)) == 0


def test_the_bar_never_goes_above_the_cap():
    assert Voice.speech_threshold(0.05, 0.006) == pytest.approx(config.MIC_THRESHOLD_CAP)
    assert Voice.speech_threshold(0.002, 0.006) == pytest.approx(0.006)
    assert Voice.speech_threshold(0.0005, 0.006) == pytest.approx(0.0025)    # a very still room: a soft voice counts


def test_mic_threshold_setting_wins(monkeypatch):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.004)
    assert Voice.speech_threshold(0.05, 0.006) == 0.004


def test_too_quiet_speech_says_so_and_how_to_fix_it(monkeypatch, capsys):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = _voice_hearing(monkeypatch, [0.0005] * 5 + [0.0015] * 10)   # a sound just under the 0.0025 bar, too faint to learn from
    assert len(v.record(first_word_timeout=1.0, min_threshold=0.006)) == 0
    v._hint_if_too_quiet()
    out = capsys.readouterr().out
    assert "too quiet to count as speech" in out and "Input volume" in out
    assert "MIC_THRESHOLD=" not in out      # suggesting a bar would have made it deafer, not better


# ------------------------------------------------------------ conversation mode in WAKE_MODE=whisper (his setup)

def _whisper_voice(monkeypatch, heard):
    """heard: list of (text, confidence, drop_reason) that successive recordings turn into."""
    monkeypatch.setattr(config, "WAKE_MODE", "whisper")
    monkeypatch.setattr(config, "FOLLOWUP_SECONDS", -1)
    v = Voice()
    v._start_ptt = lambda: None
    it = iter(heard)
    monkeypatch.setattr(v, "record", lambda **k: np.ones(16000, "float32") * 0.1)

    def transcribe(audio, prompt=None):
        text, conf, drop = next(it)
        v.last_conf, v.last_drop = conf, drop
        return text, conf
    monkeypatch.setattr(v, "transcribe", transcribe)
    return v


def test_one_wake_word_then_just_talk(monkeypatch):
    """'Hey Jarvis, what's the time' opens the conversation; the next question needs no wake word,
    even before Jarvis has spoken its answer."""
    v = _whisper_voice(monkeypatch, [("Hey Jarvis, what's the time now?", -0.3, ""),
                                     ("And what's the date?", -0.4, "")])
    assert v.listen().strip(" ?") == "what's the time now"
    assert v.listen() == "And what's the date?"


def test_a_slightly_unsure_followup_is_no_longer_thrown_away(monkeypatch):
    """Short questions on a laptop mic often score -0.8 to -1.1. They used to be dropped without a word."""
    v = _whisper_voice(monkeypatch, [("What's the time now?", -0.95, "")])
    v.last_active = time.time() - 10
    assert v.listen() == "What's the time now?"


def test_ignored_followups_say_why(monkeypatch, capsys):
    v = _whisper_voice(monkeypatch, [("What's the time now?", -1.3, ""), ("um", -0.2, ""),
                                     ("", -9.0, "it sounded more like noise than speech; its guess was 'you'"),
                                     ("what's the date", -0.3, "")])
    v.last_active = time.time() - 10
    assert v.listen() == "what's the date"
    out = capsys.readouterr().out
    assert "wasn't sure enough" in out and "filler" in out and "noise than speech" in out


def test_no_wake_word_outside_a_conversation_says_so(monkeypatch, capsys):
    v = _whisper_voice(monkeypatch, [("what's the time now", -0.3, ""), ("hey jarvis what's the time now", -0.3, "")])
    assert v.listen() == "what's the time now"
    assert "no 'hey jarvis' first" in capsys.readouterr().out


def test_own_voice_is_reported_not_silently_skipped(monkeypatch, capsys):
    v = _whisper_voice(monkeypatch, [("it's 4 48 pm on tuesday", -0.3, ""), ("what's the date", -0.3, "")])
    v.last_spoken, v.spoke_end, v.last_active = "It's 4:48 PM on Tuesday, 15 December 2026.", time.time(), time.time()
    assert v.listen() == "what's the date"
    assert "my own voice" in capsys.readouterr().out


def test_wakeword_mode_also_keeps_the_conversation_open(monkeypatch):
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    v = Voice()
    monkeypatch.setattr(v, "wait_for_wake", lambda: True)
    monkeypatch.setattr(v, "record", lambda **k: np.ones(16000, "float32") * 0.1)
    monkeypatch.setattr(v, "transcribe", lambda a, prompt=None: ("what's the time", -0.3))
    monkeypatch.setattr("assistant.voice.macos.IS_MAC", False)
    monkeypatch.setattr("assistant.voice.time.sleep", lambda s: None)
    assert v.listen() == "what's the time"
    assert v.in_conversation()


# ------------------------------------------------------------ Whisper device

class _Seg(NS):
    pass


def _seg(text, logprob=-0.3, no_speech=0.05, comp=1.2):
    return _Seg(text=text, avg_logprob=logprob, no_speech_prob=no_speech, compression_ratio=comp)


class _FakeModel:
    def __init__(self, segments):
        self.segments, self.calls = segments, 0

    def transcribe(self, audio, **kw):
        self.calls += 1
        return iter(self.segments), None


def test_gpu_giving_no_words_for_clear_speech_switches_to_cpu(monkeypatch, capsys):
    v = Voice()
    v._stt, v._stt_dev = _FakeModel([]), "mps"
    v._stt_cpu = _FakeModel([_seg(" What's the time now?")])
    text, conf = v.transcribe(_block(0.05, 16000).ravel())
    assert text == "What's the time now?" and v._stt_dev == "cpu" and v._stt is v._stt_cpu
    assert "switched it to the CPU" in capsys.readouterr().out


def test_cpu_is_the_default_device(monkeypatch):
    made = []
    fake = NS(WhisperModel=lambda name, device, compute_type: made.append(device) or _FakeModel([]))
    monkeypatch.setitem(sys.modules, "faster_whisper", fake)
    monkeypatch.setattr(config, "WHISPER_DEVICE", "auto")
    Voice()._load_stt()
    assert made == ["cpu"]


def test_reasons_for_no_words():
    assert "no words" in Voice._why_no_words([])
    assert "noise" in Voice._why_no_words([_seg(" you", no_speech=0.9)])
    assert "too unsure" in Voice._why_no_words([_seg(" what", logprob=-1.6)])
    assert "repeated" in Voice._why_no_words([_seg(" la la la", comp=3.0)])


# ------------------------------------------------------------ visualizer port

def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def no_remote(monkeypatch):
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)


def test_port_is_free_again_right_after_stop_even_with_a_browser_tab_open(no_remote):
    port = _free_port()
    v = WebVisualizer(port=port, open_browser=False)
    v.start()
    assert v._ok and v.port == port
    tab = urllib.request.urlopen(f"http://127.0.0.1:{port}/events", timeout=5)   # the open crystal-ring page
    t0 = time.time()
    v.stop()
    assert time.time() - t0 < 3
    tab.close()
    again = WebVisualizer(port=port, open_browser=False)
    again.start()
    try:
        assert again._ok and again.port == port
    finally:
        again.stop()


def test_busy_port_names_the_old_jarvis_and_moves_on(no_remote, capsys):
    port = _free_port()
    old = WebVisualizer(port=port, open_browser=False)
    old.start()
    try:
        new = WebVisualizer(port=port, open_browser=False)
        new.start()
        try:
            assert new._ok and new.port != port
            out = capsys.readouterr().out
            assert f"older Jarvis (process {os.getpid()})" in out and f"kill {os.getpid()}" in out
        finally:
            new.stop()
    finally:
        old.stop()


def test_health_says_it_is_jarvis(no_remote):
    import json
    v = WebVisualizer(port=0, open_browser=False)
    v.start()
    try:
        info = json.loads(urllib.request.urlopen(f"http://127.0.0.1:{v.port}/health", timeout=5).read())
        assert info == {"app": "jarvis", "pid": os.getpid()}
    finally:
        v.stop()


# ------------------------------------------------------------ one Jarvis at a time

def _spawn(args):
    return subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def test_an_older_jarvis_still_running_is_stopped(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "SINGLE_INSTANCE", True)
    # Looks like "python -m assistant" to ps, but just waits.
    old = _spawn([sys.executable, "-c", "import time; time.sleep(60)", "-m", "assistant"])
    try:
        lifecycle.pid_file().write_text(str(old.pid))
        monkeypatch.setattr(lifecycle, "age_seconds", lambda pid: 600.0)   # it has been running a while
        note = lifecycle.stop_previous(interactive=True)
        assert "Stopped an earlier Jarvis" in note and old.wait(timeout=5) is not None
    finally:
        old.kill()


def test_an_unrelated_program_with_a_reused_pid_is_left_alone(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    other = _spawn(["sleep", "60"])
    try:
        lifecycle.pid_file().write_text(str(other.pid))
        assert lifecycle.stop_previous() == "" and other.poll() is None
    finally:
        other.kill()


def test_sigterm_shuts_down_like_ctrl_c_and_frees_the_port(tmp_path):
    """A real separate process: start the visualizer, get SIGTERM, run the cleanup, exit, port free."""
    port = _free_port()
    script = tmp_path / "run.py"
    script.write_text(textwrap.dedent(f"""
        import sys, time
        sys.path.insert(0, {str(REPO)!r})
        from assistant import config, lifecycle
        from assistant.webserver import WebVisualizer
        config.REMOTE_ACCESS = False
        sd = lifecycle.Shutdown(); sd.install()
        v = WebVisualizer(port={port}, open_browser=False); v.start(); sd.add(v.stop)
        print("ready", flush=True)
        try:
            while True:
                time.sleep(0.1)
        except KeyboardInterrupt:
            pass
        sd.run(); print("Bye.", flush=True); sys.exit(0)
    """))
    env = dict(os.environ, ASSISTANT_HOME=str(tmp_path))
    p = subprocess.Popen([sys.executable, str(script)], stdout=subprocess.PIPE, text=True, env=env)
    try:
        assert p.stdout.readline().strip() == "ready"
        p.send_signal(signal.SIGTERM)
        assert p.wait(timeout=10) == 0 and "Bye." in p.stdout.read()
    finally:
        p.kill()
    with socket.socket() as s:            # no SO_REUSEADDR: the port must really be free
        s.bind(("127.0.0.1", port))


def test_main_runs_every_cleanup_step_on_quit(monkeypatch, tmp_path):
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)
    monkeypatch.setattr(config, "SHOW_VISUALIZER", True)
    stopped = []

    class V:
        def __init__(self):
            self.visualizer = None
        def listen(self): return "quit"
        def using_speakers(self): return True
        def speak(self, t, barge=True): pass
        def confirm(self, d): return True
        def close(self): stopped.append("speech")

    class FakeVis:
        def __init__(self, **kw): pass
        def start(self): pass
        def stop(self): stopped.append("visualizer")

    import assistant.voice as voicemod
    import assistant.webserver as webservermod
    monkeypatch.setattr(voicemod, "Voice", V)
    monkeypatch.setattr(webservermod, "WebVisualizer", FakeVis)
    monkeypatch.setattr(main, "build", lambda voice=None, shutdown=None: (NS(run=lambda t, confidence=1.0: "x"), Approvals(lambda *a: None)))
    monkeypatch.setattr(main, "greet", lambda v=None: None)
    monkeypatch.setattr(main, "HealthCheck", lambda: NS(check_all=lambda **kw: True, report=lambda: None))
    monkeypatch.setattr("sys.argv", ["assistant"])
    with pytest.raises(SystemExit):
        main.main()
    signal.signal(signal.SIGINT, signal.default_int_handler)   # main() ignores a second Ctrl+C during cleanup
    assert stopped == ["visualizer", "speech"]
    assert not lifecycle.pid_file().exists()


def test_task_manager_shutdown_cancels_and_reports_busy():
    started, release = threading.Event(), threading.Event()

    class SlowAgent:
        def __init__(self, cancel): self.cancel = cancel
        def run(self, prompt):
            started.set()
            release.wait(5)
            return "done"

    tm = TaskManager(lambda tid, cancel: SlowAgent(cancel), lambda *a: None)
    tm.start("a slow job")
    assert started.wait(5) and tm.busy()
    tm.shutdown()
    assert all(ev.is_set() for ev in tm._cancels.values())
    release.set()
    for _ in range(50):
        if not tm.busy():
            break
        time.sleep(0.05)
    assert not tm.busy()
