"""What Ira's Mac run on Dec 17 showed, each as a test:

- A Jarvis started in Terminal and the one a LaunchAgent (with KeepAlive) kept restarting pushed each other off the mic.
- In a still room his voice peaked at 0.003 against a fixed 0.006 bar, so Jarvis sat there "still listening".
- "(still listening ...)" printed every 10 s while nobody talked.
- "The second ducky" stopped Jarvis mid "Opening WhatsApp." (a sound the echo canceller can't remove, heard as words).
- "Go to Chrome and search ..." and "open WhatsApp" then "send hi to Ramya" opened the app and stopped there.
- With Accessibility off for Terminal, WhatsApp send failed with only an error in the terminal.
"""
import plistlib
from types import SimpleNamespace as NS

import numpy as np
import pytest

from assistant import apps, autostart, config, lifecycle, macos, router, tools
from assistant.voice import Voice


class _Stream:
    def __init__(self, levels):
        self.levels, self.i = list(levels), 0

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def read(self, n):
        lvl = self.levels[min(self.i, len(self.levels) - 1)]
        self.i += 1
        t = np.arange(n) / 16000
        return (np.sin(2 * np.pi * 220 * t) * lvl * np.sqrt(2)).astype("float32").reshape(-1, 1), False


def _voice(monkeypatch, levels):
    v = Voice()
    monkeypatch.setattr(v, "_audio", lambda: NS(InputStream=lambda **kw: _Stream(levels)))
    monkeypatch.setattr(v, "input_device", lambda: None)
    return v


# ------------------------------------------------------------------ a soft voice counts, without editing .env

def test_his_soft_voice_in_a_still_room_is_heard(monkeypatch):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = _voice(monkeypatch, [0.0003] * 6 + [0.003] * 10 + [0.0003] * 20)     # the levels in his log
    audio = v.record(first_word_timeout=3, silence_seconds=0.8, min_threshold=0.006)
    assert len(audio) / 16000 >= 1.0


def test_a_voice_just_under_the_bar_lowers_it_for_the_session(monkeypatch, capsys):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    levels = [0.0012] * 6 + [0.005] * 8 + [0.0012] * 20          # a noisier room: bar 0.006, voice at 0.005
    v = _voice(monkeypatch, levels)
    assert len(v.record(first_word_timeout=1.5, min_threshold=0.006)) == 0
    v._hint_if_too_quiet()
    out = capsys.readouterr().out
    assert "I've lowered it to" in out and "say that again" in out and ".env" not in out
    assert 0.0015 <= v.quiet_floor < 0.005
    v._audio = lambda: NS(InputStream=lambda **kw: _Stream(levels))
    assert len(v.record(first_word_timeout=3, silence_seconds=0.8, min_threshold=0.006)) > 0     # now it counts


def test_a_hum_barely_above_the_room_doesnt_lower_the_bar(monkeypatch):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.0)
    v = _voice(monkeypatch, [0.0015] * 6 + [0.004] * 15)           # under 4x the room: not a voice
    v.record(first_word_timeout=1.5, min_threshold=0.006)
    assert v.quiet_floor == 0.0


def test_a_bar_you_set_yourself_is_left_alone(monkeypatch):
    monkeypatch.setattr(config, "MIC_THRESHOLD", 0.008)
    v = _voice(monkeypatch, [0.0005] * 6 + [0.005] * 15)
    v.record(first_word_timeout=1.5, min_threshold=0.006)
    assert v.quiet_floor == 0.0 and Voice.speech_threshold(0.0001, 0.006) == 0.008


def test_the_listening_line_is_printed_once_not_every_ten_seconds(monkeypatch, capsys):
    monkeypatch.setattr(config, "WAKE_MODE", "whisper")
    v = Voice()
    v._start_ptt = lambda: None
    v._wait_while_paused = lambda: None
    calls = []

    def record(**k):
        calls.append(1)
        if len(calls) >= 4:
            v._listen_paused.set()
        return np.zeros(0, "float32")
    v.record = record
    assert v._listen_whisper() == ""
    assert capsys.readouterr().out.count("Listening for") == 1 and len(calls) == 4


# ------------------------------------------------------------------ talking over it needs clear speech

def _talked_over(monkeypatch, heard, conf):
    v = Voice()
    v.speaking_text = "Opening WhatsApp."
    proc = NS(pid=None, paused=0, resumed=0, stopped=0)
    proc.pause = lambda: setattr(proc, "paused", proc.paused + 1)
    proc.resume = lambda: setattr(proc, "resumed", proc.resumed + 1)
    proc.terminate = lambda: setattr(proc, "stopped", proc.stopped + 1)

    def transcribe(audio, fast=False, prompt=None):
        v.last_conf = conf
        return heard, conf
    monkeypatch.setattr(v, "transcribe", transcribe)
    stream = _Stream([0.0005])
    st = {"buf": [np.zeros(1600, "float32")] * 3, "boost": 1.0}
    return v._heard_user(proc, stream, st), proc


def test_a_few_unclear_words_over_the_reply_dont_stop_it(monkeypatch):
    stopped, proc = _talked_over(monkeypatch, "The second ducky.", -0.95)
    assert not stopped and proc.stopped == 0 and proc.resumed == 1


def test_clear_speech_over_the_reply_still_stops_it(monkeypatch):
    stopped, proc = _talked_over(monkeypatch, "What's the weather tomorrow?", -0.35)
    assert stopped and proc.stopped == 1


def test_stop_always_stops_it(monkeypatch):
    stopped, proc = _talked_over(monkeypatch, "stop", -1.0)
    assert stopped


# ------------------------------------------------------------------ "open X and do Y" carried through

@pytest.mark.parametrize("said,query,browser", [
    ("Go to Chrome and search for cheap flights to Goa", "cheap flights to Goa", "Google Chrome"),
    ("go to chrome, search IPL score", "IPL score", "Google Chrome"),
    ("Open up Safari and look up train times", "train times", "Safari"),
    ("in chrome search for weather in Hyderabad", "weather in Hyderabad", "Google Chrome"),
    ("search in firefox for python tutorials", "python tutorials", "Firefox"),
    ("Hey Jarvis, open the browser and search lofi music", "lofi music", None),
])
def test_open_a_browser_and_search_in_one_go(said, query, browser):
    assert router._browser_search(said) == (query, "google", browser)


def test_search_right_after_opening_chrome_searches_in_chrome(monkeypatch):
    called = []
    monkeypatch.setattr(tools, "open_app", lambda name: f"Opened {name}.")
    monkeypatch.setattr(tools, "execute_tool", lambda name, args: called.append((name, args)) or "Searching.")
    router.route("open chrome")
    assert router.route("search for cheap flights to Goa") == "Searching."
    assert called == [("browser_search", {"query": "cheap flights to Goa", "site": "google", "browser": "Google Chrome"})]


def test_the_follow_on_ends_after_a_while(monkeypatch):
    router.remember_opened("Google Chrome")
    monkeypatch.setattr(router.time, "time", lambda: router._opened["at"] + router.FOLLOW_ON_SECONDS + 1)
    assert router._browser_search("search for cheap flights") is None       # a plain question again


def test_search_for_this_one_is_left_to_the_brain():
    """'this one' means the thing just talked about: only the brain knows what that is."""
    assert router._browser_search("go to chrome and search for this one") is None


@pytest.mark.parametrize("said,who,msg", [
    ("open WhatsApp and send hi to Ramya", "Ramya", "hi"),
    ("go to whatsapp and message Ravi saying I'm running late", "Ravi", "I'm running late"),
])
def test_open_whatsapp_and_send_in_one_go(said, who, msg):
    assert router._whatsapp(said) == (who, msg)


def test_send_right_after_opening_whatsapp_goes_on_whatsapp():
    assert router._whatsapp("send hi to Ramya") is None                    # nothing opened: not a WhatsApp request
    router.remember_opened("WhatsApp")
    assert router._whatsapp("send hi to Ramya") == ("Ramya", "hi")
    assert router._whatsapp("send the report to Ravi") is None            # a file isn't a message


# ------------------------------------------------------------------ Accessibility off: say so

def test_whatsapp_send_says_accessibility_is_off_and_presses_nothing(monkeypatch):
    pressed = []
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "_AX", {"at": 0.0, "ok": True})
    monkeypatch.setattr(apps.subprocess, "run", lambda *a, **k: NS(returncode=0, stdout="", stderr=""))
    monkeypatch.setattr(apps.time, "sleep", lambda s: None)
    monkeypatch.setattr(config, "WHATSAPP_AUTO_SEND", True)

    def osa(script, *args, **k):
        if "UI elements enabled" in script:
            return "false"
        if "key code 36" in script:
            pressed.append(script)
        return "WhatsApp"
    monkeypatch.setattr(macos, "osascript", osa)
    out = apps.whatsapp_send("Ramya", "hi", _name="Ramya", _number="919876543210")
    assert not pressed and "Accessibility" in out and "Terminal" in out and "press Enter" in out


def test_accessibility_check_never_blocks_when_it_cant_tell(monkeypatch):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(macos, "_AX", {"at": 0.0, "ok": True})
    monkeypatch.setattr(macos, "osascript", lambda *a, **k: (_ for _ in ()).throw(RuntimeError("no")))
    assert macos.accessibility_ok() is True


# ------------------------------------------------------------------ the login copy and the Terminal copy

@pytest.fixture
def home(monkeypatch, tmp_path):
    monkeypatch.setattr(autostart.Path, "home", classmethod(lambda cls: tmp_path))
    monkeypatch.setattr(config, "HOME", tmp_path / "Assistant")
    (tmp_path / "Library" / "LaunchAgents").mkdir(parents=True)
    return tmp_path


def _his_agent(home):
    p = home / "Library" / "LaunchAgents" / "com.surendra.mac-assistant.plist"
    p.write_bytes(plistlib.dumps({"Label": "com.surendra.mac-assistant", "KeepAlive": True, "RunAtLoad": True,
                                  "ProgramArguments": ["/x/.venv/bin/python", "-m", "assistant"]}))
    return p


def _launchctl(pids):
    calls = []

    def run(cmd, **kw):
        calls.append(cmd)
        if cmd[1] == "print":
            label = cmd[2].split("/")[-1]
            pid = pids.get(label)
            return NS(returncode=0 if pid else 113, stdout=f"\tpid = {pid}\n" if pid else "", stderr="")
        return NS(returncode=0, stdout="", stderr="")
    return run, calls


def test_his_own_launch_agent_is_found(home):
    p = _his_agent(home)
    (home / "Library" / "LaunchAgents" / "com.apple.other.plist").write_bytes(plistlib.dumps({"Label": "x", "Program": "/bin/ls"}))
    assert autostart.jarvis_agents() == [(p, "com.surendra.mac-assistant")]


def test_terminal_jarvis_unloads_the_background_copy_instead_of_killing_it(home):
    """A kill isn't enough with KeepAlive: macOS starts it again a second later (his "started only 1 seconds ago")."""
    _his_agent(home)
    run, calls = _launchctl({"com.surendra.mac-assistant": 28517})
    assert autostart.step_aside(run=run) == [("com.surendra.mac-assistant", 28517)]
    assert ["launchctl", "bootout", f"gui/{autostart.os.getuid()}/com.surendra.mac-assistant"] in calls
    assert (home / "Library" / "LaunchAgents" / "com.surendra.mac-assistant.plist").exists()   # back at next login


def test_nothing_to_unload_when_the_background_copy_isnt_running(home):
    _his_agent(home)
    run, calls = _launchctl({})
    assert autostart.step_aside(run=run) == [] and not any(c[1] == "bootout" for c in calls)


def test_starting_in_terminal_pauses_the_login_copy_even_if_it_just_started(monkeypatch, home):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "SINGLE_INSTANCE", True)
    monkeypatch.setattr(autostart, "step_aside", lambda run=None: [("com.surendra.mac-assistant", 2 ** 22 + 12345)])
    monkeypatch.setattr(lifecycle, "pid_file", lambda: home / "none.pid")
    msg = lifecycle.stop_previous(wait=0.2, interactive=True)
    assert "Paused the Jarvis that runs in the background" in msg and "next login" in msg


def test_a_background_copy_never_pauses_anything(monkeypatch, home):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(autostart, "step_aside", lambda run=None: pytest.fail("a copy with no terminal stepped in"))
    monkeypatch.setattr(lifecycle, "pid_file", lambda: home / "none.pid")
    assert lifecycle.stop_previous(wait=0.2, interactive=False) == ""


def test_autostart_on_replaces_his_own_agent_so_only_one_starts_jarvis(home):
    p = _his_agent(home)
    run, calls = _launchctl({})
    msg = autostart.install(run=run)
    kept = home / "Assistant" / "old-launchagents" / p.name
    assert not p.exists() and kept.exists() and autostart.plist_path().exists()
    assert "only one copy starts" in msg and str(kept.parent) in msg
    assert [a for a in autostart.jarvis_agents()] == [(autostart.plist_path(), autostart.LABEL)]


def test_autostart_off_turns_off_every_agent_that_starts_jarvis(home):
    p = _his_agent(home)
    run, calls = _launchctl({})
    autostart.install(run=run)
    _his_agent(home)                                     # put back by hand
    msg = autostart.remove(run=run)
    assert autostart.jarvis_agents() == [] and not p.exists()
    assert "no longer starts at login" in msg and "old-launchagents" in msg
    assert (home / "Assistant" / "old-launchagents" / "com.surendra.mac-assistant.1.plist").exists()


def test_autostart_off_with_only_his_agent(home):
    _his_agent(home)
    run, _ = _launchctl({})
    msg = autostart.remove(run=run)
    assert msg.startswith("Jarvis no longer starts by itself") and autostart.jarvis_agents() == []


def test_doctor_points_his_agent_at_autostart(monkeypatch, home):
    from assistant import doctor
    monkeypatch.setattr(macos, "IS_MAC", True)
    p = _his_agent(home)
    monkeypatch.setattr(lifecycle, "auto_starts", lambda: [(f"LaunchAgent {p} (runs: python -m assistant)", "rm it")])
    monkeypatch.setattr(lifecycle, "running_copies", lambda: [])
    d = doctor.Doctor(quick=True)
    d.auto_start()
    fix = " ".join(str(x) for x in d.results[-1])
    assert "--autostart on" in fix and "--autostart off" in fix


# ------------------------------------------------------------------ trouble is said out loud, once

def test_a_failed_turn_is_said_out_loud_once_then_it_carries_on(monkeypatch):
    from assistant import main
    from assistant.safety import Approvals
    spoken = []
    events = iter([OSError("Internal PortAudio error"), OSError("Internal PortAudio error"), "quit"])

    class V:
        visualizer = None
        interactive = None

        def listen(self):
            e = next(events)
            if isinstance(e, Exception):
                raise e
            return e

        def using_speakers(self):
            return True

        def speak(self, t, barge=True):
            spoken.append(t)

        def confirm(self, d):
            return True

    import assistant.voice as voicemod
    monkeypatch.setattr(voicemod, "Voice", V)
    monkeypatch.setattr(config, "REMOTE_ACCESS", False)
    monkeypatch.setattr(config, "SHOW_VISUALIZER", False)
    monkeypatch.setattr(main.time, "sleep", lambda s: None)
    monkeypatch.setattr(main, "build", lambda voice=None, shutdown=None: (NS(run=lambda t, confidence=1.0: f"reply to {t}"), Approvals(lambda *a: None)))
    monkeypatch.setattr(main, "greet", lambda v=None: None)
    monkeypatch.setattr(main, "HealthCheck", lambda: NS(check_all=lambda **kw: True, report=lambda: None))
    monkeypatch.setattr("sys.argv", ["assistant"])
    with pytest.raises(SystemExit):
        main.main()
    sorry = [t for t in spoken if "went wrong" in t]
    assert len(sorry) == 1                                   # two failures in a row: said once, not twice


def test_startup_says_accessibility_is_off_without_stopping(monkeypatch, capsys):
    from assistant.health import HealthCheck
    monkeypatch.setattr(macos, "accessibility_ok", lambda max_age=10.0: False)
    hc = HealthCheck()
    hc._check_accessibility()
    assert hc.ok and any("Accessibility is off" in i and "Privacy & Security > Accessibility" in i for i in hc.issues)
