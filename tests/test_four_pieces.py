"""Jarvis built around four pieces (Dec 17): wake word, conversation, talking over it, staying alive.

What Ira said on the call: "it's continuing what it's saying ... while he playing also, it need to listen my voice."
Cause: on the laptop speakers the mic hears Jarvis far louder than it hears you. To stop, the mic had to hear
something above (echo x 2 + 0.035) x 1.5, at least 0.0525 even in Jarvis's pauses, while ordinary speech on a
MacBook mic is about 0.01 to 0.05. So only shouting stopped it, and every false alarm made it 1.6 times harder
still (up to 6 times) for the rest of the answer.

Fix: macOS's own echo cancellation (the voice processing FaceTime uses), through a small Swift helper that plays
Jarvis's speech and hands back the mic with Jarvis's voice taken out. Without it, the bar is now set from the
room's noise and calms back down after a false alarm. The wake word listener reopens the mic after an error, a
dead stream or sleep, and Jarvis can start at login and again after a crash.
"""
import os
import plistlib
import re
import signal
import subprocess
import sys
import textwrap
import time
import wave
from pathlib import Path
from types import SimpleNamespace as NS

import numpy as np
import pytest

from assistant import autostart, config, lifecycle, macaudio
from assistant.voice import Voice

REPO = Path(__file__).resolve().parents[1]
_REAL_SLEEP = time.sleep


# ------------------------------------------------------------------ a stand-in for the Swift helper
FAKE_HELPER = r'''
import struct, sys, threading, time
args = sys.argv[1:]
mode = args[0] if args else "ok"
loud_after = float(args[1]) if len(args) > 1 else 99.0
out, err = sys.stdout.buffer, sys.stderr
running = {"on": False, "t0": 0.0, "playing": None, "paused": False}
log = open(args[2], "a") if len(args) > 2 else None

def note(s):
    err.write(s + "\n"); err.flush()

def mic():
    import math, random
    while True:
        time.sleep(0.02)
        if not running["on"]:
            continue
        t = time.time() - running["t0"]
        # echo cancelled: our own voice is gone, so it's quiet room noise; "you" start talking at loud_after
        level = 0.05 if loud_after <= t < loud_after + 1.0 else 0.001   # you say one short sentence
        out.write(struct.pack("<320f", *[level * random.gauss(0, 1) for _ in range(320)])); out.flush()

def player(pid, seconds=3.0):
    left = seconds
    while left > 0:
        time.sleep(0.05)
        if running["playing"] != pid:
            return
        if not running["paused"]:
            left -= 0.05
    if running["playing"] == pid:
        running["playing"] = None
        note(f"DONE {pid}")

threading.Thread(target=mic, daemon=True).start()
for line in sys.stdin:
    line = line.strip()
    if log: log.write(line + "\n"); log.flush()
    cmd, _, rest = line.partition(" ")
    if cmd == "begin":
        if mode == "refuse":
            note("ERROR voice processing is not available: test"); continue
        running["on"], running["t0"] = True, time.time(); note("READY 16000")
    elif cmd == "play":
        pid, _, path = rest.partition(" ")
        running["playing"], running["paused"] = pid, False
        note(f"PLAYING {pid}")
        threading.Thread(target=player, args=(pid,), daemon=True).start()
    elif cmd == "pause": running["paused"] = True
    elif cmd == "resume": running["paused"] = False
    elif cmd == "stop": running["playing"] = None
    elif cmd == "end": running["on"] = False; running["playing"] = None; note("ENDED")
    elif cmd == "quit": break
'''


@pytest.fixture
def fake_helper(tmp_path):
    script = tmp_path / "fake_helper.py"
    script.write_text(FAKE_HELPER)
    made = []

    def make(*args):
        exe = tmp_path / f"jarvis-audio-{len(made)}"
        exe.write_text(f"#!/bin/sh\nexec {sys.executable} {script} {' '.join(map(str, args))}\n")
        exe.chmod(0o755)
        h = macaudio.Helper(exe)
        made.append(h)
        return h
    yield make
    for h in made:
        h.quit()


def test_helper_plays_pauses_stops_and_hands_back_the_mic(fake_helper):
    h = fake_helper("ok")
    assert h.begin()
    p = h.play("/tmp/x.wav")
    assert p.poll() is None and p.pid is None             # looks like a Popen still playing
    x = h.mic().read(1600)[0]
    assert x.shape == (1600, 1) and x.dtype == np.float32 and 0 < float(np.abs(x).max()) < 0.05
    p.pause(); p.resume()
    p.terminate()
    assert p.poll() == 0
    h.end()


def test_a_finished_sentence_reports_done(fake_helper):
    h = fake_helper("ok")
    assert h.begin()
    p = h.play("/tmp/x.wav")
    p.wait(6)
    assert p.poll() == 0


def test_a_late_done_for_an_old_sentence_never_ends_the_next_one(fake_helper):
    h = fake_helper("ok")
    assert h.begin()
    first = h.play("/tmp/a.wav")
    first.terminate()
    second = h.play("/tmp/b.wav")
    time.sleep(0.3)
    assert second.poll() is None


def test_when_voice_processing_refuses_begin_says_so(fake_helper):
    h = fake_helper("refuse")
    assert h.begin() is False and "not available" in h.error


def test_a_helper_that_dies_never_hangs_a_read(fake_helper):
    h = fake_helper("ok")
    assert h.begin()
    h.proc.kill()
    h.proc.wait()
    t = time.time()
    x = h.read(1600, timeout=0.5)
    assert x.shape == (1600, 1) and time.time() - t < 2


def test_swift_helper_understands_every_command_python_sends():
    swift = (REPO / "assistant" / "mac_audio" / "JarvisAudio.swift").read_text()
    cases = set(re.findall(r'case "(\w+)"', swift))
    assert {"begin", "end", "play", "pause", "resume", "stop", "quit"} <= cases
    assert "setVoiceProcessingEnabled(true)" in swift            # macOS echo cancellation, not our own guesswork
    assert "URLSession" not in swift and "Process(" not in swift  # plays and listens, nothing else


def test_building_needs_a_mac_and_swiftc(monkeypatch, tmp_path):
    monkeypatch.setattr(macaudio.macos, "IS_MAC", False)
    path, why = macaudio.build()
    assert path is None and "Mac" in why
    monkeypatch.setattr(macaudio.macos, "IS_MAC", True)
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(macaudio.shutil, "which", lambda name: None)
    path, why = macaudio.build()
    assert path is None and "xcode-select --install" in why


def test_building_compiles_once_and_reuses_it(monkeypatch, tmp_path):
    monkeypatch.setattr(macaudio.macos, "IS_MAC", True)
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(macaudio.shutil, "which", lambda name: "/usr/bin/swiftc")
    runs = []

    def fake_run(cmd, **kw):
        runs.append(cmd)
        Path(cmd[cmd.index("-o") + 1]).write_text("binary")
        return NS(returncode=0, stdout="", stderr="")
    monkeypatch.setattr(macaudio.subprocess, "run", fake_run)
    path, why = macaudio.build()
    assert path == tmp_path / "bin" / "jarvis-audio" and path.read_text() == "binary" and why == ""
    assert macaudio.build()[0] == path and len(runs) == 1          # second time: already built


def test_a_compile_error_is_reported_in_words(monkeypatch, tmp_path):
    monkeypatch.setattr(macaudio.macos, "IS_MAC", True)
    monkeypatch.setattr(config, "HOME", tmp_path)
    monkeypatch.setattr(macaudio.shutil, "which", lambda name: "/usr/bin/swiftc")
    monkeypatch.setattr(macaudio.subprocess, "run", lambda cmd, **kw: NS(
        returncode=1, stdout="", stderr="JarvisAudio.swift:40:5: error: cannot find 'x' in scope\n"))
    path, why = macaudio.build()
    assert path is None and "cannot find 'x'" in why


def test_unavailable_echo_cancelling_is_explained_once(monkeypatch, capsys):
    monkeypatch.setattr(macaudio.macos, "IS_MAC", True)
    monkeypatch.setattr(config, "ECHO_CANCEL", "auto")
    monkeypatch.setattr(macaudio, "build", lambda: (None, "Apple's Swift compiler isn't installed"))
    e = macaudio.EchoFree()
    assert e.ready.wait(2)
    assert e.get() is None and e.get() is None
    out = capsys.readouterr().out
    assert out.count("isn't working on this Mac right now") == 1 and "Swift compiler" in out and "say 'stop'" in out


def test_echo_cancelling_gets_one_fresh_start_before_it_is_switched_off(monkeypatch, capsys):
    """His Mac: "couldn't start audio ... error -10875". A new helper process (a fresh audio engine) is tried once;
    if that fails too, it is off for the run and said once, in plain words."""
    monkeypatch.setattr(macaudio.macos, "IS_MAC", True)
    monkeypatch.setattr(config, "ECHO_CANCEL", "auto")
    monkeypatch.setattr(macaudio, "build", lambda force=False: ("/fake/jarvis-audio", ""))
    started = []

    class FakeHelper:
        def __init__(s, path): started.append(s); s.error = ""
        def alive(s): return True
        def quit(s): pass
    monkeypatch.setattr(macaudio, "Helper", FakeHelper)
    e = macaudio.EchoFree()
    assert e.ready.wait(2) and len(started) == 1
    e.failed("macOS voice processing didn't start (error -10875)")
    assert e.retry() and len(started) == 2 and e.get() is started[1]
    e.failed("macOS voice processing didn't start (error -10875)")
    assert not e.retry() and e.get() is None and e.get() is None
    out = capsys.readouterr().out
    assert out.count("isn't working on this Mac right now") == 1 and "-10875" in out


# ------------------------------------------------------------------ talking over it, end to end through speak()
def _wav(tmp_path, seconds=3.0):
    path = tmp_path / f"s{time.time_ns()}.wav"
    t = np.arange(int(16000 * seconds)) / 16000
    x = (0.2 * np.sin(2 * np.pi * 220 * t) * 32767).astype("<i2")
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1); w.setsampwidth(2); w.setframerate(16000); w.writeframes(x.tobytes())
    return str(path)


@pytest.fixture
def no_signals(monkeypatch):
    sent = []
    monkeypatch.setattr("assistant.voice.os.kill", lambda pid, sig: sent.append((pid, sig)))
    return sent


def _echo_free_voice(monkeypatch, tmp_path, helper):
    v = Voice()
    monkeypatch.setattr(config, "BARGE_IN", "auto")
    monkeypatch.setattr(v, "_echo_helper", lambda: helper)
    monkeypatch.setattr(v, "using_speakers", lambda: True)              # the hard case: the laptop speakers
    monkeypatch.setattr(v, "_synth", lambda sentence: _wav(tmp_path))
    monkeypatch.setattr(v, "_wake_model_for_barge", lambda: None)
    monkeypatch.setattr("assistant.voice.subprocess.Popen",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("afplay used instead of the helper")))
    return v


def test_on_the_speakers_a_normal_voice_stops_it_through_echo_cancelling(monkeypatch, tmp_path, fake_helper, no_signals):
    h = fake_helper("ok", 1.2)                                     # you start talking 1.2 s into the answer
    v = _echo_free_voice(monkeypatch, tmp_path, h)
    v.transcribe = lambda a, **k: ("what about tomorrow", -0.3)
    v.last_conf = -0.3
    t = time.time()
    v.speak("The weather today is sunny. Tomorrow looks cloudy with some rain in the evening.")
    assert v.barged and v.barge_text == "what about tomorrow"
    assert time.time() - t < 5                                     # stopped, didn't finish both sentences
    assert not any(sig == signal.SIGSTOP for _, sig in no_signals) # paused through the helper, not with signals
    assert v.echo_free is False and not v._mic_lock.locked()


def test_its_own_voice_never_stops_it_when_echo_is_cancelled(monkeypatch, tmp_path, fake_helper, no_signals):
    h = fake_helper("ok")                                          # nobody talks: only quiet room noise comes back
    v = _echo_free_voice(monkeypatch, tmp_path, h)
    v.transcribe = lambda a, **k: (_ for _ in ()).throw(AssertionError("paused to check for nothing"))
    v.speak("Here is the news.")
    assert not v.barged


def test_if_voice_processing_wont_start_it_falls_back_to_afplay(monkeypatch, tmp_path, fake_helper):
    h = fake_helper("refuse")
    v = Voice()
    monkeypatch.setattr(config, "BARGE_IN", "auto")
    failed = []
    v._echo = NS(get=lambda: h, failed=lambda why: failed.append(why), close=lambda: None)
    monkeypatch.setattr(v, "using_speakers", lambda: True)
    monkeypatch.setattr(v, "_synth", lambda sentence: _wav(tmp_path, 0.3))
    monkeypatch.setattr(v, "_wake_model_for_barge", lambda: None)

    class Stream:
        read_available = 0
        def start(s): pass
        def stop(s): pass
        def close(s): pass
        def read(s, n): return np.zeros((n, 1), "float32"), False
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **k: Stream()))
    monkeypatch.setattr(v, "input_device", lambda: None)
    played = []

    class Proc:
        pid = 99
        def __init__(s, cmd): played.append(cmd); s.n = 3
        def poll(s):
            s.n -= 1
            return 0 if s.n <= 0 else None
        def terminate(s): pass
    monkeypatch.setattr("assistant.voice.subprocess.Popen", Proc)
    v.speak("Okay.")
    assert played and played[0][0] == "afplay" and failed and "didn't start" in failed[0]


def test_on_the_speakers_without_echo_cancelling_the_bar_follows_the_room(monkeypatch, tmp_path):
    """The bar used to start at 0.035 (times 1.5): above ordinary speech. Now it comes from the room's noise."""
    v = Voice()
    monkeypatch.setattr(config, "BARGE_IN", "auto")
    monkeypatch.setattr(v, "_echo_helper", lambda: None)
    monkeypatch.setattr(v, "using_speakers", lambda: True)
    monkeypatch.setattr(v, "_synth", lambda sentence: _wav(tmp_path, 0.2))
    monkeypatch.setattr(v, "_wake_model_for_barge", lambda: None)
    monkeypatch.setattr(v, "input_device", lambda: None)
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **k: NS(start=lambda: None, stop=lambda: None,
                                                                         close=lambda: None, read_available=0)))
    monkeypatch.setattr("assistant.voice.subprocess.Popen", lambda cmd: NS(pid=1, poll=lambda: 0, terminate=lambda: None))
    seen = {}
    monkeypatch.setattr(v, "_wait", lambda proc, stream, st, env=None: seen.update(st) or False)
    v.last_noise = 0.002                                           # a quiet room
    v.speak("Okay then.")
    assert seen["floor"] == pytest.approx(0.012) and seen["boost"] == 1.5
    bar_in_a_pause = seen["boost"] * seen["floor"]
    assert bar_in_a_pause < 0.02 < 0.0525                         # a normal voice gets through in its pauses now


def test_one_false_alarm_doesnt_leave_it_deaf_for_the_whole_answer():
    st = {"boost": 1.5}
    Voice._calm_down(st)                                            # remembers where it started
    st["boost"] = 3.0                                               # after its own echo set it off a few times
    for _ in range(60):                                             # six seconds of nothing
        Voice._calm_down(st)
    assert 1.5 < st["boost"] < 1.8


def test_when_it_pauses_to_listen_your_whole_sentence_is_kept(no_signals):
    """The pause used to end at a fixed level of 0.012: about a normal voice, so it often cut you off after a word."""
    v = Voice()
    v.last_noise = 0.001
    got = {}

    def transcribe(audio, **k):
        got["seconds"] = len(audio) / 16000
        return "can you check tomorrow instead", -0.3
    v.transcribe = transcribe
    v.last_conf = -0.3
    blocks = [np.random.RandomState(i).randn(1600, 1).astype("float32") * 0.01 for i in range(25)]   # 2.5 s, softly
    blocks += [np.zeros((1600, 1), "float32")] * 10

    class S:
        def read(s, n): return (blocks.pop(0) if blocks else np.zeros((n, 1), "float32")), False
    proc = NS(pid=7, terminate=lambda: None)
    assert v._heard_user(proc, S(), {"buf": []}) is True
    assert got["seconds"] >= 2.5


# ------------------------------------------------------------------ the wake word listener stays alive
class _Model:
    def __init__(s, fire_after): s.n, s.fire_after, s.resets = 0, fire_after, 0
    def predict(s, x):
        s.n += 1
        return {"hey_jarvis": 0.9 if s.n >= s.fire_after else 0.0}
    def reset(s): s.resets += 1


def _sd(streams):
    opened = []

    class SD:
        def InputStream(self, **k):
            s = streams.pop(0)
            opened.append(s)
            if isinstance(s, Exception):
                raise s
            return s
    return SD(), opened


class _Stream:
    def __init__(s, blocks, slow_at=None): s.blocks, s.i, s.slow_at = blocks, 0, slow_at
    def __enter__(s): return s
    def __exit__(s, *a): return False
    def read(s, n):
        if s.slow_at is not None and s.i == s.slow_at:
            _REAL_SLEEP(0.25)                                       # the Mac slept between two reads
        s.i += 1
        return (s.blocks(s.i) if callable(s.blocks) else s.blocks), False


def test_wake_listener_reconnects_after_an_error_a_dead_stream_and_sleep(monkeypatch, capsys):
    v = Voice()
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    monkeypatch.setattr(v, "input_device", lambda: None)
    real_sleep = time.sleep
    monkeypatch.setattr("assistant.voice.time.sleep", lambda s: None if s >= 1 else real_sleep(s))
    monkeypatch.setattr(Voice, "STALL_SECONDS", 0.2)
    monkeypatch.setattr(Voice, "DEAD_SECONDS", 0.05)
    noise = lambda i: (np.random.RandomState(i).randn(1280, 1) * 300).astype("int16")
    dead = np.zeros((1280, 1), "int16")

    class DeadStream(_Stream):
        def read(s, n):
            real_sleep(0.01)
            return super().read(n)
    sd, opened = _sd([OSError("Internal PortAudio error"),   # the mic went away
                      DeadStream(dead),                      # opened, but only digital silence comes back
                      _Stream(noise, slow_at=3),             # the Mac slept
                      _Stream(noise)])                       # fine again
    model = _Model(fire_after=10 ** 9)
    monkeypatch.setattr(v, "_audio", lambda: sd)
    monkeypatch.setattr(v, "_load_wake", lambda: model)
    calls = {"n": 0}
    real_loop = v._wake_loop

    def loop(m, s):
        calls["n"] += 1
        if calls["n"] == 4:
            model.fire_after = model.n + 2                         # on the good stream, "hey jarvis"
        return real_loop(m, s)
    monkeypatch.setattr(v, "_wake_loop", loop)
    assert v.wait_for_wake() is True
    assert len(opened) == 4 and model.resets >= 2
    out = capsys.readouterr().out
    assert "stopped working" in out and "reconnecting the microphone" in out


def test_a_recording_that_stalls_gives_up_so_the_mic_is_reopened(monkeypatch):
    v = Voice()
    monkeypatch.setattr(Voice, "STALL_SECONDS", 0.1)
    monkeypatch.setattr(v, "input_device", lambda: None)
    quiet = lambda i: (np.random.RandomState(i).randn(1600, 1) * 0.0005).astype("float32")
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **k: _Stream(quiet, slow_at=4)))
    t = time.time()
    assert len(v.record(first_word_timeout=10)) == 0 and time.time() - t < 3


# ------------------------------------------------------------------ conversation mode (already there: kept working)
def test_after_the_wake_word_follow_ups_need_no_wake_word(monkeypatch):
    v = Voice()
    v.last_active = time.time()
    assert v.in_conversation() and v.followup_seconds() >= 60
    heard = iter([np.ones(16000, "float32")])
    monkeypatch.setattr(v, "record", lambda **k: next(heard))
    v.transcribe = lambda a, **k: ("and what about tomorrow", -0.2)
    monkeypatch.setattr(v, "wait_for_wake", lambda: (_ for _ in ()).throw(AssertionError("asked for the wake word")))
    monkeypatch.setattr(config, "WAKE_MODE", "wakeword")
    assert v.listen() == "and what about tomorrow"


# ------------------------------------------------------------------ starting at login, and after a crash
@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(autostart.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(config, "HOME", tmp_path / "Assistant")
    return tmp_path


def test_the_login_agent_restarts_after_a_crash_but_not_after_a_clean_stop(home):
    a = autostart.agent()
    assert a["RunAtLoad"] is True and a["KeepAlive"] == {"SuccessfulExit": False}
    assert a["EnvironmentVariables"][autostart.LAUNCHD_ENV] == "1"
    assert a["WorkingDirectory"] == str(REPO) and a["ProgramArguments"][-2:] == ["-m", "assistant"]
    assert a["StandardOutPath"].endswith("jarvis-login.log")


def test_it_uses_jarvis_app_when_you_built_it(monkeypatch, tmp_path):
    app = tmp_path / "dist" / "Jarvis.app" / "Contents" / "MacOS" / "Jarvis"
    app.parent.mkdir(parents=True)
    app.write_text("")
    monkeypatch.setattr(autostart, "project_dir", lambda: tmp_path)
    assert autostart.program() == [str(app)]


def test_turning_it_on_status_and_off(home):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[1] == "print":
            return NS(returncode=0, stdout="state = running\n\tpid = 4242\n", stderr="")
        return NS(returncode=0, stdout="", stderr="")
    msg = autostart.install(run=run)
    plist = home / "Library" / "LaunchAgents" / f"{autostart.LABEL}.plist"
    assert plist.exists() and plistlib.loads(plist.read_bytes())["Label"] == autostart.LABEL
    assert [c[1] for c in calls] == ["bootout", "bootstrap"] and "starts when you log in" in msg
    assert "process 4242" in autostart.status(run=run)
    assert "no longer starts at login" in autostart.remove(run=run) and not plist.exists()
    assert autostart.status(run=run).startswith("Off")


def test_a_login_copy_that_finds_jarvis_running_exits_cleanly(monkeypatch, capsys):
    from tests.test_jarvis_quits_at_start import _run_main

    def refuse():
        raise lifecycle.AlreadyRunning("Another Jarvis (process 3955) is already running")
    monkeypatch.setenv(autostart.LAUNCHD_ENV, "1")
    code, out = _run_main(monkeypatch, capsys, lambda: "", stop_previous=refuse)
    assert code == 0                                                  # so launchd doesn't start it again and again
    monkeypatch.delenv(autostart.LAUNCHD_ENV)
    code, out = _run_main(monkeypatch, capsys, lambda: "", stop_previous=refuse)
    assert code == 1


def test_autostart_command(monkeypatch, capsys):
    from assistant import main
    monkeypatch.setattr("sys.argv", ["assistant", "--autostart", "status"])
    monkeypatch.setattr(autostart, "main", lambda arg: print(f"autostart {arg}") or 0)
    with pytest.raises(SystemExit) as e:
        main.main()
    assert e.value.code == 0 and "autostart status" in capsys.readouterr().out


def test_doctor_calls_our_own_login_agent_fine(monkeypatch):
    from assistant import doctor
    d = doctor.Doctor(quick=True)
    monkeypatch.setattr(doctor.macos, "IS_MAC", True)
    monkeypatch.setattr(lifecycle, "auto_starts", lambda: [(f"LaunchAgent /x/{autostart.LABEL}.plist (runs: python -m assistant)", "off")])
    monkeypatch.setattr(lifecycle, "running_copies", lambda: [(55, lifecycle._LAUNCHD, "python -m assistant")])
    d.auto_start()
    levels = [r[0] for r in d.results]
    assert levels and all(lv == doctor.OK for lv in levels)


def test_taking_over_from_the_login_copy_says_it_comes_back(monkeypatch, home, tmp_path):
    plist = autostart.plist_path()
    plist.parent.mkdir(parents=True)
    plist.write_text("x")
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
    try:
        lifecycle.pid_file().parent.mkdir(parents=True, exist_ok=True)
        lifecycle.pid_file().write_text(str(child.pid))
        monkeypatch.setattr(lifecycle, "_looks_like_jarvis", lambda pid: True)
        monkeypatch.setattr(lifecycle, "age_seconds", lambda pid: 600)
        monkeypatch.setattr(lifecycle, "started_by", lambda pid: lifecycle._LAUNCHD)
        msg = lifecycle.stop_previous(interactive=True)
        assert "started at login" in msg and "--autostart on" in msg
    finally:
        child.kill()
        child.wait()


def test_doctor_builds_the_echo_helper_so_problems_show_up_there(monkeypatch):
    from assistant import doctor
    monkeypatch.setattr(doctor.macos, "IS_MAC", True)
    monkeypatch.setattr(macaudio.macos, "IS_MAC", True)
    monkeypatch.setattr(config, "ECHO_CANCEL", "auto")
    monkeypatch.setattr(macaudio, "build", lambda: (None, "building the echo cancelling helper failed: error: x"))
    d = doctor.Doctor(quick=True)
    d.talk_over()
    assert d.results[0][0] == doctor.WARN and "error: x" in d.results[0][2] and "headphones" in d.results[0][3]
    monkeypatch.setattr(macaudio, "build", lambda: (Path("/Users/x/Assistant/bin/jarvis-audio"), ""))
    d = doctor.Doctor(quick=True)
    d.talk_over()
    assert d.results[0][0] == doctor.OK
