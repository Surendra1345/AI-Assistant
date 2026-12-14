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

from assistant import config, macos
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


# ------------------------------------------------------------ deep checks (--health-check)

def test_claude_live_check_skips_without_a_key(monkeypatch, hc):
    monkeypatch.setattr(config, "API_KEY", "")
    hc._check_claude_live()
    assert hc.ok and not hc.issues


def test_claude_live_check_reports_a_real_failure(monkeypatch, hc):
    monkeypatch.setattr(config, "API_KEY", "sk-test")
    fake_anthropic = types.ModuleType("anthropic")

    class FakeClient:
        def __init__(self, **kw):
            self.messages = types.SimpleNamespace(create=self._create)
        def _create(self, **kw):
            raise RuntimeError("401 unauthorized")
    fake_anthropic.Anthropic = FakeClient
    monkeypatch.setitem(sys.modules, "anthropic", fake_anthropic)
    hc._check_claude_live()
    assert any("Anthropic" in i and "401" in i for i in hc.issues)


def test_groq_live_check_skips_without_a_key(monkeypatch, hc):
    monkeypatch.setattr(config, "GROQ_API_KEY", "")
    hc._check_groq_live()
    assert hc.ok and not hc.issues


def test_groq_live_check_reports_http_errors(monkeypatch, hc):
    import httpx
    monkeypatch.setattr(config, "GROQ_API_KEY", "x")

    class _R:
        status_code = 500
        text = "server error"
    monkeypatch.setattr(httpx, "post", lambda *a, **kw: _R())
    hc._check_groq_live()
    assert any("Groq" in i and "500" in i for i in hc.issues)


def test_phone_server_check_actually_starts_a_server(hc):
    hc._check_phone_server()
    assert hc.ok and not hc.issues


def test_debug_flag_raises_console_log_level(monkeypatch):
    import logging
    from assistant import logging_config
    for h in list(logging.getLogger().handlers):
        logging.getLogger().removeHandler(h)
    try:
        logger = logging_config.setup(debug=True)
        console_handlers = [h for h in logger.handlers if isinstance(h, logging.StreamHandler) and not isinstance(h, logging.FileHandler)]
        assert any(h.level == logging.DEBUG for h in console_handlers)
    finally:
        for h in list(logging.getLogger().handlers):
            logging.getLogger().removeHandler(h)


def test_health_check_flag_runs_deep_checks_and_exits(monkeypatch):
    """`python -m assistant --health-check` must run the full diagnostics (including the deep,
    live checks) and exit without starting the voice/text loop."""
    from assistant import main
    calls = []
    monkeypatch.setattr(main, "HealthCheck", lambda: NSHealthCheck(calls))
    monkeypatch.setattr("sys.argv", ["assistant", "--health-check"])
    with pytest.raises(SystemExit) as e:
        main.main()
    assert calls == ["check_all", "check_deep", "report"]
    assert e.value.code == 0


class NSHealthCheck:
    def __init__(self, calls):
        self.calls, self.ok, self.issues = calls, True, []
    def check_all(self, voice_mode=True):
        self.calls.append("check_all")
        return True
    def check_deep(self):
        self.calls.append("check_deep")
    def report(self):
        self.calls.append("report")
