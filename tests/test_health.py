"""health.HealthCheck - startup diagnostics.

Covers two real bugs found while auditing the codebase:
- --text mode used to run the microphone/Whisper checks anyway (quitting without a mic, or
  launching Mail, on every start even when neither voice nor mail would be touched).
- the microphone check only enumerated devices (sd.query_devices()), which doesn't require the
  macOS microphone permission - so it could report "ready" even when permission was denied and
  real recording would fail.
"""
import sys
import types

import pytest

from assistant import macos
from assistant.health import HealthCheck


def _fake_sounddevice(on_enter=None):
    """A minimal stand-in for the `sounddevice` module (not installed on this Linux box at all),
    enough to drive HealthCheck._check_microphone's real code path."""
    mod = types.ModuleType("sounddevice")
    mod._terminate = lambda: None
    mod._initialize = lambda: None
    mod.query_devices = lambda: [{"name": "Built-in Mic", "max_input_channels": 1}]
    mod.sleep = lambda ms: None

    class FakeStream:
        def __enter__(self):
            if on_enter:
                on_enter()
            return self
        def __exit__(self, *a):
            return False
    mod.InputStream = lambda **kw: FakeStream()
    return mod


@pytest.fixture
def hc():
    return HealthCheck()


def test_text_mode_skips_microphone_and_whisper(monkeypatch, hc):
    called = []
    monkeypatch.setattr(hc, "_check_microphone", lambda: called.append("mic"))
    monkeypatch.setattr(hc, "_check_whisper_model", lambda: called.append("whisper"))
    monkeypatch.setattr(hc, "_check_api_key", lambda: None)
    monkeypatch.setattr(macos, "IS_MAC", False)
    hc.check_all(voice_mode=False)
    assert called == []


def test_voice_mode_runs_microphone_and_whisper(monkeypatch, hc):
    called = []
    monkeypatch.setattr(hc, "_check_microphone", lambda: called.append("mic"))
    monkeypatch.setattr(hc, "_check_whisper_model", lambda: called.append("whisper"))
    monkeypatch.setattr(hc, "_check_api_key", lambda: None)
    monkeypatch.setattr(macos, "IS_MAC", False)
    hc.check_all(voice_mode=True)
    assert called == ["mic", "whisper"]


def test_mic_check_actually_opens_a_stream(monkeypatch, hc):
    """Enumerating devices alone must not be enough to pass - the fix is specifically that a real
    stream gets opened (which is what the macOS permission gate is actually on)."""
    opened = []
    monkeypatch.setitem(sys.modules, "sounddevice", _fake_sounddevice(on_enter=lambda: opened.append(True)))
    hc._check_microphone()
    assert opened == [True]
    assert hc.ok and not hc.issues


def test_mic_permission_denied_is_reported_with_a_fix(monkeypatch, hc):
    def deny():
        raise OSError("Permission denied for input device")
    monkeypatch.setitem(sys.modules, "sounddevice", _fake_sounddevice(on_enter=deny))
    hc._check_microphone()
    assert hc.ok is False
    assert any("permission denied" in i.lower() and "System Settings" in i for i in hc.issues)


def test_mic_check_with_no_input_devices(monkeypatch, hc):
    mod = _fake_sounddevice()
    mod.query_devices = lambda: [{"name": "Speakers", "max_input_channels": 0}]
    monkeypatch.setitem(sys.modules, "sounddevice", mod)
    hc._check_microphone()
    assert hc.ok is False
    assert any("no input devices" in i.lower() for i in hc.issues)


# ------------------------------------------------------------ mail: don't launch it just to check

def test_mail_check_does_not_launch_mail_when_not_running(monkeypatch, hc):
    calls = []

    def fake_osascript(script, *a, **kw):
        calls.append(script)
        return "false"   # Mail is not among the running processes
    monkeypatch.setattr(macos, "osascript", fake_osascript)
    hc._check_mail_permission()
    assert len(calls) == 1 and "System Events" in calls[0]   # only the running-check ran, Mail itself was never asked
    assert hc.ok   # not an error - just unverified until Mail is actually used


def test_mail_check_probes_when_mail_already_running(monkeypatch, hc):
    calls = []

    def fake_osascript(script, *a, **kw):
        calls.append(script)
        return "true" if "System Events" in script else "Mail"
    monkeypatch.setattr(macos, "osascript", fake_osascript)
    hc._check_mail_permission()
    assert len(calls) == 2
    assert hc.ok and not hc.issues
