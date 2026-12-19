"""Startup diagnostics: check mic, API keys, permissions, models."""
import subprocess
import sys
from pathlib import Path

from . import config, macos

class HealthCheck:
    def __init__(self):
        self.ok = True
        self.issues = []

    def check_all(self, voice_mode: bool = True) -> bool:
        """Run all checks. voice_mode=False (--text) skips the microphone and Whisper checks,
        since text mode never touches either - it used to run them unconditionally, which meant
        typing `--text` still required a working mic and model and quit if either was missing.
        Return True if all passed."""
        if voice_mode:
            self._check_microphone()
            self._check_whisper_model()
        self._check_api_key()
        if macos.IS_MAC:
            self._check_mail_permission()
            self._check_accessibility()
        self._check_ollama() if config.BRAIN_ORDER and "ollama" in config.BRAIN_ORDER else None
        return self.ok

    def report(self):
        """Print the status report."""
        if not self.issues:
            print("✓ Health check passed. Ready to go.")
            return
        print("⚠ Startup issues found:\n")
        for issue in self.issues:
            print(f"  {issue}")
        if self.ok:
            print("\n(Continuing anyway.)")
        else:
            print("\n(Exiting.)")
            sys.exit(1)

    def _check_microphone(self):
        """Microphone permission and device availability. Enumerating devices with
        sd.query_devices() never needs the macOS microphone (TCC) permission - only actually
        opening an input stream does - so this used to report "ready" even when permission was
        denied, and recording would only fail later, mid-request. Actually open a short stream here
        so a denial surfaces now, with a fix, not mid-conversation."""
        try:
            import sounddevice as sd
            sd._terminate()
            sd._initialize()
            devs = [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
            if not devs:
                self.issues.append("❌ Microphone: no input devices found")
                self.ok = False
                return
            with sd.InputStream(samplerate=16000, channels=1, dtype="float32"):
                sd.sleep(150)   # briefly actually record - this is what the permission gate is on
            print(f"✓ Microphone: {devs[0][1]} ready (permission confirmed)")
            self._check_input_volume()
        except Exception as e:
            msg = str(e).lower()
            if any(w in msg for w in ("permission", "access", "denied", "-50", "unanticipated host error", "-9986")):
                self.issues.append(
                    "❌ Microphone: permission denied (or blocked by macOS). "
                    "Open System Settings > Privacy & Security > Microphone, turn on Terminal (or Jarvis.app "
                    "if you built it with setup.py), then restart the assistant."
                )
                self.ok = False
            else:
                self.issues.append(
                    f"❌ Microphone: couldn't open it ({type(e).__name__}: {str(e)[:150]}). Check a microphone is "
                    "connected and chosen in System Settings > Sound > Input, set INPUT_DEVICE in .env if you use an "
                    "external one, then restart. 'python -m assistant.doctor' lists the devices it can see."
                )
                self.ok = False

    def _check_input_volume(self):
        """Not fatal, but the most common reason Jarvis "isn't hearing me clearly": the Mac's input volume is turned
        down, so a normal voice reaches it at a tenth of the usual level and Whisper gets almost nothing."""
        vol = macos.input_volume() if macos.IS_MAC else None
        if vol is not None and vol < config.MIN_INPUT_VOLUME:
            self.issues.append(
                f"! Your Mac's microphone level is low ({vol} out of 100), so I hear your voice very faintly and "
                "miss words. Say or type \"turn up my mic\" and I'll set it to 90, or raise it yourself: System Settings "
                "> Sound > Input > Input volume.")

    def _check_accessibility(self):
        """Not fatal: everything else works. But without it typing, WhatsApp send and media keys fail, so say so now
        rather than when you're waiting on a message to go."""
        if not macos.accessibility_ok(max_age=0):
            self.issues.append("! Accessibility is off for Terminal, so I can't type, press send in WhatsApp or use media "
                               "keys. Turn it on: System Settings > Privacy & Security > Accessibility > Terminal, "
                               "then restart Terminal.")
        else:
            print("✓ Accessibility: on (typing, WhatsApp send)")

    def _check_api_key(self):
        """API keys: Anthropic or Groq."""
        if config.API_KEY:
            print("✓ Anthropic API key: set")
        elif config.GROQ_API_KEY:
            print("✓ Groq API key: set (free tier)")
        else:
            self.issues.append("⚠ No ANTHROPIC_API_KEY or GROQ_API_KEY. Using local Ollama only.")

    def _check_mail_permission(self):
        """Mail automation permission. Asking Mail its name via AppleScript launches Mail.app if it
        isn't already running - that's a real side effect of the Apple Event, not a bug in how we
        ask. So only actually probe Mail if it's already open; otherwise skip the probe (we'll find
        out the real answer the first time a mail tool is used) rather than launching Mail on every
        single startup just to run a health check."""
        try:
            running = macos.osascript('tell application "System Events" to (name of processes) contains "Mail"')
        except RuntimeError as e:
            self.issues.append(f"⚠ Mail: {e}")
            return
        if running.strip().lower() != "true":
            print("✓ Mail permission: Mail isn't running, so not launching it just to check - will verify on first real use.")
            return
        try:
            macos.osascript('tell application "Mail" to return name')
            print("✓ Mail permission: OK")
        except RuntimeError as e:
            if "1743" in str(e) or "not allowed" in str(e).lower():
                self.issues.append(
                    "⚠ Mail permission: not granted yet. "
                    "Open System Settings > Privacy & Security > Automation and allow Terminal."
                )
            else:
                self.issues.append(f"⚠ Mail: {e}")

    def _check_whisper_model(self):
        """Whisper speech-to-text model availability."""
        model_path = Path(config.WHISPER_MODEL)
        if model_path.exists():
            print(f"✓ Whisper model: {model_path.name}")
            return
        try:
            from faster_whisper import WhisperModel
            if config.STT_ENGINE == "parakeet":
                print(f"✓ Whisper: {config.WHISPER_MODEL} (the backup; STT_ENGINE=parakeet picks Parakeet to hear you)")
            else:
                print(f"✓ Whisper: {config.WHISPER_MODEL} (downloads on first use; 'python -m assistant --hearing-test' compares models on your voice)")
        except ImportError:
            self.issues.append("❌ Whisper: faster_whisper not installed")
            self.ok = False

    def _check_ollama(self):
        """Local Ollama for offline fallback."""
        try:
            r = subprocess.run(["curl", "-s", f"{config.OLLAMA_URL}/api/tags"],
                             capture_output=True, timeout=2)
            if r.returncode == 0:
                print(f"✓ Ollama: running ({config.OLLAMA_MODEL})")
            else:
                self.issues.append(f"⚠ Ollama: not reachable at {config.OLLAMA_URL}")
        except Exception:
            self.issues.append(f"⚠ Ollama: not reachable at {config.OLLAMA_URL}")

    # ---------------------------------------------------------------- deep checks (--health-check only)
    # check_all() above runs on every startup and deliberately stays cheap (no live model calls, no
    # network round-trip beyond Ollama's). These make a real call to each configured model and spin
    # up the phone server for a moment - too slow/costly to run on every launch, so they're only run
    # when the user explicitly asks with `python -m assistant --health-check`.

    def check_deep(self):
        """Live-test whichever model backends are configured, and the phone/visualizer server."""
        self._check_claude_live()
        self._check_groq_live()
        self._check_phone_server()

    def _check_claude_live(self):
        if not config.API_KEY:
            print("✓ Anthropic: skipped (no ANTHROPIC_API_KEY set)")
            return
        try:
            import anthropic
            client = anthropic.Anthropic(api_key=config.API_KEY)
            client.messages.create(model=config.MODEL, max_tokens=1, messages=[{"role": "user", "content": "hi"}])
            print(f"✓ Anthropic: reachable ({config.MODEL})")
        except Exception as e:
            self.issues.append(f"⚠ Anthropic: {type(e).__name__}: {str(e)[:200]}")

    def _check_groq_live(self):
        if not config.GROQ_API_KEY:
            print("✓ Groq: skipped (no GROQ_API_KEY set)")
            return
        try:
            import httpx
            r = httpx.post(f"{config.GROQ_URL}/chat/completions",
                            json={"model": config.GROQ_MODEL, "max_tokens": 1, "messages": [{"role": "user", "content": "hi"}]},
                            headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"}, timeout=15)
            if r.status_code < 400:
                print(f"✓ Groq: reachable ({config.GROQ_MODEL})")
            else:
                self.issues.append(f"⚠ Groq: HTTP {r.status_code}: {r.text[:200]}")
        except Exception as e:
            self.issues.append(f"⚠ Groq: {type(e).__name__}: {str(e)[:200]}")

    def _check_phone_server(self):
        """Actually starts the same server class main.py uses (on an ephemeral port, briefly) rather
        than just checking config - this is what "the phone server" being reachable really means."""
        try:
            from .webserver import WebVisualizer
            vis = WebVisualizer(port=0, open_browser=False, request_queue=None)
            vis.start()
            if vis._ok:
                print(f"✓ Phone server: starts OK (REMOTE_ACCESS is {'on' if config.REMOTE_ACCESS else 'off'})")
            else:
                self.issues.append("⚠ Phone server: failed to start (see the warning above)")
            vis.stop()
        except Exception as e:
            self.issues.append(f"⚠ Phone server: {type(e).__name__}: {str(e)[:200]}")
