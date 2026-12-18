"""Doctor: check everything Jarvis needs on this Mac and say exactly what to fix.

    python -m assistant.doctor            # everything (may open Calendar, Mail and Music once, so macOS can ask for permission)
    python -m assistant.doctor --quick    # skip loading Whisper and the live AI calls

Each line is ✓ (fine), ! (works, but worth a look) or ✗ (broken), and every ! and ✗ ends with the fix. Nothing is
changed on the Mac: it only looks, and the only things it sends are a one-word test message to each AI service you
set up (a few tokens) and nothing else."""
import argparse
import importlib
import os
import shutil
import socket
import subprocess
import sys
import tempfile
from pathlib import Path

from . import config, macos

OK, WARN, BAD = "✓", "!", "✗"


class Doctor:
    def __init__(self, quick: bool = False, out=print):
        self.quick = quick
        self.out = out
        self.results: list = []          # (status, name, detail, fix)

    def add(self, status: str, name: str, detail: str = "", fix: str = ""):
        self.results.append((status, name, detail, fix))
        line = f"{status} {name}" + (f": {detail}" if detail else "")
        self.out(line)
        if fix and status != OK:
            self.out(f"    fix: {fix}")

    # ---------------------------------------------------------------- running it

    def run(self) -> int:
        self.out(f"Jarvis doctor ({'quick' if self.quick else 'full'} check)\n")
        for check in (self.python, self.packages, self.settings, self.log_file, self.port, self.microphone,
                      self.whisper, self.groq, self.claude, self.ollama, self.voices, self.mac_permissions,
                      self.whatsapp, self.phone_alerts, self.talk_over, self.parakeet, self.push_to_talk,
                      self.auto_start):
            try:
                check()
            except Exception as e:                       # a check that breaks is itself a finding, never a crash
                self.add(BAD, check.__name__.replace("_", " "), f"the check itself failed: {type(e).__name__}: {e}",
                         "send this line to whoever maintains Jarvis")
        bad = [r for r in self.results if r[0] == BAD]
        warn = [r for r in self.results if r[0] == WARN]
        self.out("")
        if not bad and not warn:
            self.out("All good. Start Jarvis with: python -m assistant")
        else:
            self.out(f"{len(bad)} to fix, {len(warn)} worth a look:")
            for i, (status, name, _, fix) in enumerate(bad + warn, 1):
                self.out(f"  {i}. {status} {name}: {fix}")
        return 1 if bad else 0

    # ---------------------------------------------------------------- the checks

    def python(self):
        v = sys.version_info
        if v < (3, 10):
            self.add(BAD, "Python", f"{v.major}.{v.minor}", "install Python 3.11 or newer (brew install python@3.12)")
        else:
            self.add(OK, "Python", f"{v.major}.{v.minor}.{v.micro}")

    _PACKAGES = {"anthropic": "anthropic", "httpx": "httpx", "bs4": "beautifulsoup4", "ddgs": "ddgs",
                 "sounddevice": "sounddevice", "numpy": "numpy", "faster_whisper": "faster-whisper",
                 "openwakeword": "openwakeword", "onnxruntime": "onnxruntime", "piper": "piper-tts", "pypdf": "pypdf"}

    def packages(self):
        missing = []
        for module, pip_name in self._PACKAGES.items():
            try:
                importlib.import_module(module)
            except Exception:
                missing.append(pip_name)
        if missing:
            self.add(BAD, "Python packages", "missing " + ", ".join(missing),
                     "pip install -r requirements.txt (in the same Python you start Jarvis with)")
        else:
            self.add(OK, "Python packages", "all installed")

    def settings(self):
        found = [p for p in (Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env") if p.is_file()]
        env = found[0] if found else None
        if env is None:
            self.add(WARN, ".env file", "not found",
                     "copy .env.example to .env in the AI-Assistant folder and put your GROQ_API_KEY in it")
        else:
            self.add(OK, ".env file", str(env))
        if not (config.API_KEY or config.GROQ_API_KEY):
            self.add(WARN if "ollama" in config.BRAIN_ORDER else BAD, "AI key", "no GROQ_API_KEY or ANTHROPIC_API_KEY",
                     "get a free key at console.groq.com/keys and add GROQ_API_KEY=... to .env")
        if not config.HOME_CITY:
            self.add(WARN, "Home city", "HOME_CITY isn't set, so 'what's the weather' needs a place every time",
                     "add HOME_CITY=Hyderabad (or your city) to .env")
        if not config.USER_EMAIL:
            self.add(WARN, "Your email", "USER_EMAIL isn't set, so 'email me that' can't work",
                     "add USER_EMAIL=you@example.com to .env")

    def log_file(self):
        from .logging_config import LOG_PATH
        try:
            LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
            with open(LOG_PATH, "a"):
                pass
            self.add(OK, "Log file", f"{LOG_PATH} (every error goes here in full)")
        except OSError as e:
            self.add(BAD, "Log file", f"can't write {LOG_PATH}: {e}", f"check the folder {LOG_PATH.parent} is yours and writable")

    def port(self):
        if not (config.SHOW_VISUALIZER or config.REMOTE_ACCESS):
            return
        s = socket.socket()
        try:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind(("0.0.0.0" if config.REMOTE_ACCESS else "127.0.0.1", config.VISUALIZER_PORT))
            self.add(OK, "Visualizer port", f"{config.VISUALIZER_PORT} is free")
        except OSError as e:
            self.add(WARN, "Visualizer port", f"{config.VISUALIZER_PORT} is in use ({e.strerror or e})",
                     "another Jarvis may still be running: Jarvis stops it on start, or set VISUALIZER_PORT=8766 in .env")
        finally:
            s.close()

    def microphone(self):
        try:
            import sounddevice as sd
        except Exception as e:
            self.add(BAD, "Microphone", f"sounddevice won't load ({e})", "brew install portaudio, then pip install sounddevice")
            return
        devices = [(i, d["name"]) for i, d in enumerate(sd.query_devices()) if d["max_input_channels"] > 0]
        if not devices:
            self.add(BAD, "Microphone", "no input devices", "connect a microphone, or pick one in System Settings > Sound > Input")
            return
        names = ", ".join(n for _, n in devices[:4])
        try:
            import numpy as np
            data = sd.rec(int(0.4 * 16000), samplerate=16000, channels=1, dtype="float32")
            sd.wait()
            level = float(np.sqrt(np.mean(np.square(data)))) if data is not None else 0.0
        except Exception as e:
            msg = str(e)
            fix = ("allow Terminal in System Settings > Privacy & Security > Microphone, then restart Terminal"
                   if any(w in msg.lower() for w in ("permission", "denied", "-9986", "unanticipated")) else
                   "check the microphone in System Settings > Sound > Input, or set INPUT_DEVICE in .env")
            self.add(BAD, "Microphone", f"found {names}, but couldn't record: {type(e).__name__}: {msg[:150]}", fix)
            return
        if level < 1e-6:
            self.add(WARN, "Microphone", f"{names}: recorded pure silence",
                     "macOS may be blocking it: allow Terminal in Privacy & Security > Microphone. "
                     "'python -m assistant.micdiag' tests each device")
        else:
            self.add(OK, "Microphone", f"{names} (level {level:.4f})")

    def whisper(self):
        if self.quick:
            return
        try:
            from faster_whisper import WhisperModel
        except Exception as e:
            self.add(BAD, "Whisper", f"faster-whisper won't load ({e})", "pip install faster-whisper")
            return
        try:
            WhisperModel(config.WHISPER_MODEL, device="cpu", compute_type="int8")
            self.add(OK, "Whisper", f"model {config.WHISPER_MODEL} loads")
        except Exception as e:
            self.add(BAD, "Whisper", f"model {config.WHISPER_MODEL} won't load: {type(e).__name__}: {str(e)[:150]}",
                     "it downloads on first use, so check the internet, or set WHISPER_MODEL=base.en in .env")

    def groq(self):
        if not config.GROQ_API_KEY:
            return
        if self.quick:
            self.add(OK, "Groq", "key set (live check skipped)")
            return
        import httpx
        try:
            r = httpx.post(f"{config.GROQ_URL}/chat/completions", timeout=20,
                           headers={"Authorization": f"Bearer {config.GROQ_API_KEY}"},
                           json={"model": config.GROQ_MODEL, "max_tokens": 1,
                                 "messages": [{"role": "user", "content": "hi"}]})
        except Exception as e:
            self.add(BAD, "Groq", f"can't reach it: {type(e).__name__}: {e}", "check the internet connection")
            return
        h = getattr(r, "headers", {}) or {}
        limits = ", ".join(f"{what} {h[k]}" for what, k in (
            ("tokens/min", "x-ratelimit-limit-tokens"), ("left this minute", "x-ratelimit-remaining-tokens"),
            ("requests/day", "x-ratelimit-limit-requests"), ("left today", "x-ratelimit-remaining-requests")) if k in h)
        if r.status_code in (401, 403):
            self.add(BAD, "Groq", f"the key was refused (HTTP {r.status_code})",
                     "make a new key at console.groq.com/keys and put it in .env as GROQ_API_KEY")
        elif r.status_code == 404:
            self.add(BAD, "Groq", f"model {config.GROQ_MODEL} not found", "set GROQ_MODEL=openai/gpt-oss-120b in .env")
        elif r.status_code == 429:
            self.add(WARN, "Groq", f"working, but rate limited right now ({(r.text or '')[:150]})",
                     "the free plan allows about 8,000 tokens a minute: wait a minute, or add a paid key")
        elif r.status_code >= 400:
            self.add(BAD, "Groq", f"HTTP {r.status_code}: {(r.text or '')[:150]}", "try again in a minute; check status.groq.com")
        else:
            self.add(OK, "Groq", f"{config.GROQ_MODEL} answers" + (f" ({limits})" if limits else ""))

    def claude(self):
        if not config.API_KEY or self.quick:
            return
        try:
            import anthropic
            anthropic.Anthropic(api_key=config.API_KEY).messages.create(
                model=config.MODEL, max_tokens=1, messages=[{"role": "user", "content": "hi"}])
            self.add(OK, "Claude", f"{config.MODEL} answers")
        except Exception as e:
            self.add(BAD, "Claude", f"{type(e).__name__}: {str(e)[:150]}",
                     "check ANTHROPIC_API_KEY and credit at console.anthropic.com, or remove it to use Groq only")

    def ollama(self):
        if "ollama" not in config.BRAIN_ORDER:
            return
        import httpx
        try:
            r = httpx.get(f"{config.OLLAMA_URL}/api/tags", timeout=3)
            names = [m.get("name", "") for m in r.json().get("models", [])]
        except Exception:
            self.add(WARN, "Ollama (offline backup)", "not running",
                     "optional: install from ollama.com and run 'ollama pull " + config.OLLAMA_MODEL + "' so Jarvis works offline")
            return
        if not any(n.startswith(config.OLLAMA_MODEL.split(":")[0]) for n in names):
            self.add(WARN, "Ollama (offline backup)", f"running, but {config.OLLAMA_MODEL} isn't pulled",
                     f"ollama pull {config.OLLAMA_MODEL}")
        else:
            self.add(OK, "Ollama (offline backup)", f"{config.OLLAMA_MODEL} ready")

    def voices(self):
        have = []
        if shutil.which("say"):
            have.append("macOS say")
        if config.TTS_ENGINE == "piper":
            if Path(config.PIPER_MODEL).exists():
                have.append("Piper")
            else:
                self.add(WARN, "Piper voice", f"{config.PIPER_MODEL} not found, so it falls back to the macOS voice",
                         "download the voice as the README's setup steps say, or set TTS_ENGINE=say in .env")
        if config.ELEVENLABS_API_KEY:
            have.append("ElevenLabs")
        if have:
            self.add(OK, "Voices", ", ".join(have))
        else:
            self.add(BAD, "Voices", "no way to speak", "run on a Mac (the 'say' command), or set up Piper")

    # macOS asks for each of these the first time; a "not allowed" here is the switch that's off.
    _PERMISSIONS = [
        ("Contacts", 'tell application "Contacts" to count people',
         "Privacy & Security > Contacts (for WhatsApp by name)"),
        ("Automation: System Events", 'tell application "System Events" to get name of first process whose frontmost is true',
         "Privacy & Security > Automation > Terminal > System Events"),
        ("Accessibility (typing, WhatsApp send, media keys)",
         'tell application "System Events" to get UI elements enabled',   # true only when Accessibility is on
         "Privacy & Security > Accessibility > Terminal"),
        ("Automation: Calendar", 'tell application "Calendar" to count calendars',
         "Privacy & Security > Calendars and Automation > Terminal > Calendar"),
        ("Automation: Mail", 'tell application "Mail" to count accounts',
         "Privacy & Security > Automation > Terminal > Mail"),
        ("Automation: Music", 'tell application "Music" to get player state',
         "Privacy & Security > Automation > Terminal > Music"),
    ]

    def mac_permissions(self):
        if not macos.IS_MAC:
            self.add(WARN, "macOS permissions", "not a Mac, skipped", "run the doctor on the Mac Jarvis runs on")
            return
        for name, script, where in self._PERMISSIONS:
            try:
                r = subprocess.run(["osascript", "-e", script], capture_output=True, text=True, timeout=20)
                err = (r.stderr or "").strip()
            except subprocess.TimeoutExpired:
                self.add(WARN, name, "no answer in 20s (macOS may be showing a permission prompt)",
                         f"answer the prompt, or allow Terminal in System Settings > {where}")
                continue
            if r.returncode == 0 and (r.stdout or "").strip() == "false":
                self.add(BAD, name, "off", f"System Settings > {where}: turn Terminal on, then restart Terminal")
            elif r.returncode == 0:
                self.add(OK, name, "allowed")
            elif any(c in err for c in ("-1743", "-1719", "-25211", "not allowed", "Not authorized", "not authorised")):
                self.add(BAD, name, "blocked by macOS", f"System Settings > {where}: turn Terminal on, then restart Terminal")
            else:
                self.add(WARN, name, err[:150] or f"osascript exit {r.returncode}", f"check System Settings > {where}")
        shot = Path(tempfile.gettempdir()) / "jarvis-doctor-shot.png"
        try:
            subprocess.run(["screencapture", "-x", "-t", "png", str(shot)], capture_output=True, timeout=15)
            if shot.exists() and shot.stat().st_size > 0:
                self.add(OK, "Screenshots", "screencapture works (if pictures show only the wallpaper, allow Terminal "
                                            "in Privacy & Security > Screen & System Audio Recording)")
            else:
                self.add(BAD, "Screenshots", "screencapture made no picture",
                         "System Settings > Privacy & Security > Screen & System Audio Recording: turn Terminal on")
        finally:
            shot.unlink(missing_ok=True)

    def whatsapp(self):
        if not macos.IS_MAC:
            return
        if any(Path(p).exists() for p in ("/Applications/WhatsApp.app", os.path.expanduser("~/Applications/WhatsApp.app"))):
            self.add(OK, "WhatsApp", "installed")
        else:
            self.add(WARN, "WhatsApp", "app not found in Applications", "install WhatsApp from the App Store to send messages by voice")

    def talk_over(self):
        """Talking over Jarvis on the speakers needs macOS echo cancellation: build its helper now, so a problem
        shows up here rather than as Jarvis not hearing you mid-answer."""
        from . import macaudio
        if not macos.IS_MAC:
            return
        if not macaudio.enabled():
            self.add(OK, "Talking over Jarvis", "echo cancellation is off (ECHO_CANCEL=0): use headphones to interrupt it")
            return
        path, why = macaudio.build()
        if path is None:
            self.add(WARN, "Talking over Jarvis", f"on the laptop speakers you'll need to talk loudly: {why}",
                     "or use headphones, where a normal voice is enough")
            return
        self.add(OK, "Talking over Jarvis", f"echo cancelling helper ready ({path})")

    def parakeet(self):
        """STT_ENGINE=parakeet: can it run? (Otherwise Jarvis quietly uses Whisper, which is worth knowing.)"""
        from . import parakeet
        if config.STT_ENGINE != "parakeet":
            return
        why = parakeet.problem()
        if why:
            self.add(WARN, "Parakeet", f"STT_ENGINE=parakeet, but {why}", "until then Jarvis hears you with Whisper")
        else:
            self.add(OK, "Parakeet", f"downloaded ({parakeet.model_dir()})")

    def push_to_talk(self):
        """PUSH_TO_TALK=on/only: build the shortcut helper now, so a problem shows here rather than as a dead key."""
        from . import hotkey
        if config.PUSH_TO_TALK not in ("on", "only"):
            return
        try:
            sc = hotkey.parse(hotkey.combo())
        except ValueError as e:
            self.add(BAD, "Push to talk", str(e), "set PTT_KEY in .env, e.g. PTT_KEY=ctrl+space")
            return
        shown = sc.display
        if config.PTT_KEY and hotkey.macos_holds(sc):
            self.add(WARN, "Push to talk", f"macOS uses {shown} to switch keyboard language on this Mac, so holding it "
                     "may do that instead", "remove PTT_KEY from .env to use Control+Shift+Space")
            return
        path, why = hotkey.build()
        if path is None:
            self.add(WARN, "Push to talk", why, "the wake word still works meanwhile")
            return
        self.add(OK, "Push to talk", f"hold {shown} (check it with: python -m assistant --ptt-test)")

    def auto_start(self):
        """A second Jarvis started by itself holds the microphone and answers too. Only looks; changes nothing."""
        from . import lifecycle
        starts = lifecycle.auto_starts() if macos.IS_MAC else []
        copies = lifecycle.running_copies()
        if not starts and not copies:
            self.add(OK, "Auto-start", "nothing starts Jarvis by itself, and no other copy is running")
            return
        from . import autostart
        for what, off in starts:
            if autostart.is_ours(what):
                self.add(OK, "Starts at login", "on: Jarvis starts when you log in and again after a crash",
                         "turn it off with: python -m assistant --autostart off")
                continue
            mine = what.startswith("LaunchAgent " + str(Path.home()))     # one in ~/Library/LaunchAgents
            fix = (f"to turn it off, run: {off}" if not mine else
                   "run: python -m assistant --autostart on to use Jarvis's own login start instead (it only restarts "
                   "after a crash), or --autostart off to stop it starting by itself. Either moves this one to "
                   "~/Assistant/old-launchagents")
            self.add(WARN, "Auto-start", f"{what} starts Jarvis by itself", fix)
        ours = any(autostart.is_ours(what) for what, _ in starts)
        for pid, who, cmd in copies:
            if ours and "launchd" in who:
                self.add(OK, "Jarvis running in the background", f"process {pid}, the copy that starts at login")
                continue
            self.add(WARN, "Another Jarvis running", f"process {pid}, started by {who}: {cmd[:90]}",
                     f"stop it with: kill {pid}" + ("" if starts else
                     ". If it comes back after a restart or login, check System Settings > General > Login Items "
                     "and ~/Library/LaunchAgents for Jarvis"))

    def phone_alerts(self):
        if not config.NTFY_TOPIC:
            self.add(OK, "Phone alerts", "off (optional: set NTFY_TOPIC in .env and subscribe in the ntfy app)")
            return
        if len(config.NTFY_TOPIC) < 12:
            self.add(WARN, "Phone alerts", f"topic '{config.NTFY_TOPIC}' is short, and anyone who guesses it can read your alerts",
                     "use a long random topic, e.g. jarvis-ira-7f3k9q2m")
        else:
            self.add(OK, "Phone alerts", f"ntfy topic set ({config.NTFY_SERVER})")


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="Check everything Jarvis needs and say what to fix.")
    ap.add_argument("--quick", action="store_true", help="skip loading Whisper and the live AI calls")
    args = ap.parse_args(argv)
    return Doctor(quick=args.quick).run()


if __name__ == "__main__":
    sys.exit(main())
