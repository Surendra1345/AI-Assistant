"""The doctor command: every check runs, nothing crashes, and every problem comes with the fix."""
import os
import subprocess
import sys
import tempfile
import types
from types import SimpleNamespace as NS

os.environ.setdefault("ASSISTANT_HOME", tempfile.mkdtemp())

import httpx  # noqa: E402
import pytest  # noqa: E402

from assistant import config, doctor, macos  # noqa: E402


def _sd(monkeypatch, mode):
    sd = types.ModuleType("sounddevice")
    sd.query_devices = lambda: ([] if mode == "none" else [{"name": "MacBook Air Microphone", "max_input_channels": 1}])

    def rec(*a, **k):
        if mode == "denied":
            raise RuntimeError("Error starting stream: Internal PortAudio error [PaErrorCode -9986]")
        import numpy as np
        return np.full((6400, 1), 0.0 if mode == "silent" else 0.02, dtype="float32")
    sd.rec, sd.wait = rec, lambda: None
    monkeypatch.setitem(sys.modules, "sounddevice", sd)


def _osascript(monkeypatch, mode):
    def run(cmd, **k):
        script = cmd[-1] if cmd[0] == "osascript" else ""
        if cmd[0] == "screencapture":
            open(cmd[-1], "wb").write(b"png")
            return NS(returncode=0, stdout="", stderr="")
        if mode == "hang":
            raise subprocess.TimeoutExpired(cmd, 20)
        if mode == "denied":
            return NS(returncode=1, stdout="", stderr="execution error: Not authorized to send Apple events to X. (-1743)")
        if "UI elements enabled" in script:
            return NS(returncode=0, stdout="false" if mode == "no accessibility" else "true", stderr="")
        return NS(returncode=0, stdout="3", stderr="")
    monkeypatch.setattr(doctor.subprocess, "run", run)


def _groq(monkeypatch, mode):
    def post(url, **k):
        if mode == "offline":
            raise httpx.ConnectError("Network is unreachable")
        code = {"ok": 200, "bad key": 401, "limited": 429, "down": 500}[mode]
        return NS(status_code=code, text='{"error":{"message":"x"}}',
                  headers={"x-ratelimit-limit-tokens": "8000", "x-ratelimit-remaining-tokens": "7990",
                           "x-ratelimit-limit-requests": "1000", "x-ratelimit-remaining-requests": "999"})
    monkeypatch.setattr(httpx, "post", post)
    monkeypatch.setattr(httpx, "get", lambda *a, **k: (_ for _ in ()).throw(httpx.ConnectError("refused")))


@pytest.mark.parametrize("mic", ["ok", "none", "denied", "silent"])
@pytest.mark.parametrize("perm", ["ok", "denied", "no accessibility", "hang"])
@pytest.mark.parametrize("groq", ["ok", "bad key", "limited", "down", "offline"])
def test_doctor_never_crashes_and_always_says_the_fix(monkeypatch, mic, perm, groq):
    monkeypatch.setattr(macos, "IS_MAC", True)
    monkeypatch.setattr(config, "GROQ_API_KEY", "gsk_x")
    monkeypatch.setattr(config, "BRAIN_ORDER", ["groq", "ollama"])
    _sd(monkeypatch, mic)
    _osascript(monkeypatch, perm)
    _groq(monkeypatch, groq)
    lines = []
    d = doctor.Doctor(quick=False, out=lines.append)
    code = d.run()
    text = "\n".join(lines)
    assert "the check itself failed" not in text, text
    for status, name, detail, fix in d.results:
        if status != doctor.OK:
            assert fix, f"{name} has a problem but no fix: {detail}"
    bad = {name for s, name, *_ in d.results if s == doctor.BAD}
    assert code == (1 if bad else 0)
    if mic != "ok":
        assert any(n == "Microphone" and s != doctor.OK for s, n, *_ in d.results)
    if perm in ("denied", "no accessibility"):
        assert any("Accessibility" in n for n in bad)
    if groq == "bad key":
        assert "Groq" in bad and any("console.groq.com/keys" in f for *_, f in d.results)
    if groq == "ok":
        assert "tokens/min 8000" in text


def test_doctor_from_the_command_line(monkeypatch, capsys):
    monkeypatch.setattr(macos, "IS_MAC", False)
    code = doctor.main(["--quick"])
    out = capsys.readouterr().out
    assert code in (0, 1) and "Jarvis doctor" in out and ("to fix" in out or "All good" in out)
