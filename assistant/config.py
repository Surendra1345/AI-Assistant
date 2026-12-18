"""Settings. Override any of these in a .env file in the project folder or as environment variables."""
import os
import re
import sys
from pathlib import Path


def _load_dotenv():
    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"):
        if candidate.is_file():
            for line in candidate.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    v = v.split(" #", 1)[0].strip() if not v.strip().startswith("#") else ""  # drop inline comments
                    os.environ.setdefault(k.strip(), v.strip('"').strip("'"))
            break


_load_dotenv()

# Where the assistant keeps its data (database, notes, workspace for code it runs)
HOME = Path(os.environ.get("ASSISTANT_HOME", str(Path.home() / "Assistant"))).expanduser()
NOTES_DIR = HOME / "notes"
WORKSPACE = HOME / "workspace"
PLANS_DIR = HOME / "plans"

# Where "mail me ..." goes (your own address)
USER_EMAIL = os.environ.get("USER_EMAIL", "")

# Brain (cloud). Only the TEXT of your requests and tool results is sent. Audio never leaves the Mac.
API_KEY = os.environ.get("ANTHROPIC_API_KEY", "")
MODEL = os.environ.get("ASSISTANT_MODEL", "claude-sonnet-5-5")
MAX_STEPS = int(os.environ.get("ASSISTANT_MAX_STEPS", "14"))

# Groq (cloud, OpenAI-compatible, free tier). Works as main brain when you have no Anthropic key.
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_REASONING = os.environ.get("GROQ_REASONING", "low")  # gpt-oss thinking effort: low = much faster replies
# When the main Groq model hits its rate limit (free tier: 8000 tokens/min per model), try these next; each has its own limit
GROQ_FALLBACK_MODELS = [m.strip() for m in os.environ.get("GROQ_FALLBACK_MODELS", "openai/gpt-oss-20b").split(",") if m.strip()]
GROQ_URL = os.environ.get("GROQ_URL", "https://api.groq.com/openai/v1")
# Order of brains to try; each is used only if configured. Ollama is local and runs the same tools; tools that change things still ask for approval.
BRAIN_ORDER = [b.strip() for b in os.environ.get("BRAIN_ORDER", "claude,groq,ollama").split(",") if b.strip()]

# Local brain (offline, free, private). Needs Ollama: https://ollama.com. Use a tool-capable model (llama3.2:3b, qwen2.5:7b, llama3.1:8b).
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2:3b")

# Voice
WAKE_MODE = os.environ.get("WAKE_MODE", "wakeword")  # "wakeword" (tiny model), "whisper" (accent-tolerant, uses more CPU) or "enter" (press Enter)
WAKE_WORD = os.environ.get("WAKE_WORD", "hey_jarvis")
WAKE_DEBUG = os.environ.get("WAKE_DEBUG", "") == "1"  # print everything heard while waiting for the wake word
WAKE_THRESHOLD = float(os.environ.get("WAKE_THRESHOLD", "0.3"))
# Microphone: "auto" prefers the MacBook's built-in mic (Bluetooth earbuds give quiet, low-quality input).
# Or set part of a device name (e.g. "MacBook") or a device number.
INPUT_DEVICE = os.environ.get("INPUT_DEVICE", "auto")
# Which Whisper model hears you. small.en is a good start; "python -m assistant --hearing-test" has you read a few
# lines and shows which model got your words right, and how fast, so you can pick (distil-large-v3 hears accents and
# names much better, at about 1.5 GB to download).
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small.en")
# Which speech model writes down what you said: "whisper" (WHISPER_MODEL below) or "parakeet" (NVIDIA Parakeet v3 on
# the CPU: faster, invents fewer words; download it once with: python -m assistant --get-parakeet). If Parakeet can't
# run, Jarvis says why once and uses Whisper. "python -m assistant --hearing-test" compares them on your voice.
STT_ENGINE = (os.environ.get("STT_ENGINE", "whisper") or "whisper").strip().lower()
# Push to talk: hold PTT_KEY and talk, let go when you're done. No wake word, and nothing has to guess when you
# started or stopped talking. "on" = the shortcut as well as the wake word; "only" = the microphone is open only
# while you hold it; "off" = wake word only. On by default, like Freefall's. Check it with: python -m assistant --ptt-test
PUSH_TO_TALK = (os.environ.get("PUSH_TO_TALK", "on") or "on").strip().lower()
# Empty = Control+Space, or Control+Shift+Space on a Mac where macOS uses Control+Space to switch keyboard language.
PTT_KEY = (os.environ.get("PTT_KEY", "") or "").strip()
PTT_MAX_SECONDS = float(os.environ.get("PTT_MAX_SECONDS", "60") or 60)   # longest you can hold it for one request
# Extra words to expect: names, companies, places, comma separated ("Ramya, Airbus, Hyderabad").
WHISPER_HINTS = os.environ.get("WHISPER_HINTS", "")
# Below this Whisper confidence (avg log-prob, 0 = certain), Jarvis asks "Did you say ...?" before doing anything.
ASK_BELOW_CONFIDENCE = float(os.environ.get("ASK_BELOW_CONFIDENCE", "-0.95"))
WHISPER_LANGUAGE = os.environ.get("WHISPER_LANGUAGE", "en") or None
# How many guesses Whisper weighs for each word. 1 is fastest; 5 (its own default) catches noticeably more names and
# short words ("WhatsApp", "Ramya") for a fraction of a second more on a short request.
WHISPER_BEAM = max(1, int(os.environ.get("WHISPER_BEAM", "5") or 5))
# Speech output: "piper" = natural neural voice (offline, downloaded to ~/Assistant/voices), "say" = macOS voice
TTS_ENGINE = os.environ.get("TTS_ENGINE", "piper")
PIPER_MODEL = os.environ.get("PIPER_MODEL", str(HOME / "voices" / "en_US-ryan-medium.onnx"))
BARGE_WAKE = os.environ.get("BARGE_WAKE", "1")             # saying the wake word while it talks always stops it and listens; 0 = off
BARGE_IN = os.environ.get("BARGE_IN", "auto")             # talk over it to interrupt (speakers too: it pauses and checks it isn't its own voice); 0 = never
ECHO_CANCEL = os.environ.get("ECHO_CANCEL", "auto")      # Mac: hear you over its own voice with macOS echo cancellation (built with swiftc once); 0 = off
# Where Whisper runs. "auto" = the CPU (int8): reliable and fast enough on Apple Silicon. "mps" = the Apple GPU,
# which CTranslate2 itself calls experimental; if it ever gives no words for clear speech, Jarvis switches to the CPU.
WHISPER_DEVICE = os.environ.get("WHISPER_DEVICE", "auto")
# How loud a sound must be (0-1 RMS) to count as you starting to talk. Empty = automatic: a little above the
# room's own noise, never above MIC_THRESHOLD_CAP. Lower it (e.g. 0.005) if it says it can hear you but too quietly.
MIC_THRESHOLD = float(os.environ.get("MIC_THRESHOLD", "") or 0)
MIC_THRESHOLD_CAP = float(os.environ.get("MIC_THRESHOLD_CAP", "0.012"))   # speech on a MacBook mic is usually 0.01-0.05
# Below this macOS input volume (0 to 100) the startup check says the mic is turned down: speech then reads around
# 0.001 to 0.003, a tenth of the usual level, and Whisper misses words.
MIN_INPUT_VOLUME = int(os.environ.get("MIN_INPUT_VOLUME", "50") or 50)
# At or above this input volume, a faint voice isn't the setting's fault: Jarvis suggests speaking closer or push to
# talk instead of "raise the input volume".
HIGH_INPUT_VOLUME = int(os.environ.get("HIGH_INPUT_VOLUME", "75") or 75)
# A recording whose typical level is under this is a sign the mic is turned down (said once per run).
FAINT_LEVEL = float(os.environ.get("FAINT_LEVEL", "0.004"))
# Mid-conversation (no wake word) Whisper must be at least this confident (avg log-prob; 0 = certain).
FOLLOWUP_MIN_CONFIDENCE = float(os.environ.get("FOLLOWUP_MIN_CONFIDENCE", "-1.1"))
# ElevenLabs voice (cloud, natural). Needs a key from elevenlabs.io in .env. Falls back to the macOS voice on any problem.
ELEVENLABS_API_KEY = os.environ.get("ELEVENLABS_API_KEY", "")
ELEVENLABS_VOICE_ID = os.environ.get("ELEVENLABS_VOICE_ID", "9375G6zswFk7v9bKTVQF")   # "Vikram", Indian English
ELEVENLABS_MODEL = os.environ.get("ELEVENLABS_MODEL", "eleven_flash_v2_5")            # fast, cheap (half price per character)
ELEVENLABS_MONTHLY_CHARS = int(os.environ.get("ELEVENLABS_MONTHLY_CHARS", "9000"))    # stop using it past this (free plan = 10,000)
TTS_RATE = int(os.environ.get("TTS_RATE", "170"))                 # macOS voice speed, words per minute
FOLLOWUP_SECONDS = int(os.environ.get("FOLLOWUP_SECONDS", "-1"))   # conversation mode: after it speaks or hears you, keep listening without the wake word until you have been quiet this many seconds; -1 = auto (120), 0 = always need the wake word
TTS_VOICE = os.environ.get("TTS_VOICE", "Samantha")

# Background tasks. Keep low on an 8 GB Air.
MAX_BG_WORKERS = int(os.environ.get("MAX_BG_WORKERS", "2"))

# Tools that run WITHOUT asking you first (comma separated). Empty = always ask for risky actions.
AUTO_APPROVE = {t.strip() for t in os.environ.get("AUTO_APPROVE_TOOLS", "").split(",") if t.strip()}

# Credential/bank/browser-data blocking lives in guard.py

# Proactive heads-ups (spoken + notification)
PROACTIVE = os.environ.get("PROACTIVE", "1") == "1"
REMIND_LEAD_MIN = int(os.environ.get("REMIND_LEAD_MIN", "10"))   # warn this many minutes before a reminder is due
BATTERY_WARN = int(os.environ.get("BATTERY_WARN", "20"))         # warn at this % (and again at 10% and 5%)

# Scheduled messages: Jarvis speaks up on his own at times you set ("every morning at 8, tell me the news").
# MORNING_BRIEF_AT=08:00 adds a daily brief (to-dos, top news, markets); empty = off. You can also just ask:
# "every weekday at 9, tell me what's on my list". Nothing scheduled ever sends a message without your yes.
MORNING_BRIEF_AT = os.environ.get("MORNING_BRIEF_AT", "")

# App actions
BROWSER_APP = os.environ.get("BROWSER_APP", "Google Chrome")             # used for "open chrome and search ..."
HOME_CITY = os.environ.get("HOME_CITY", "")              # weather when no place is named, e.g. Hyderabad
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")            # phone alerts through the free ntfy app; empty = off
NTFY_SERVER = os.environ.get("NTFY_SERVER", "https://ntfy.sh")
OPEN_CHARTS = os.environ.get("OPEN_CHARTS", "1")         # open market analysis charts on screen; 0 = just save them
MARKET = os.environ.get("MARKET", "")                     # "india" or "us": which stock market "the market" means (default: India when DEFAULT_COUNTRY_CODE is 91)
DEFAULT_COUNTRY_CODE = os.environ.get("DEFAULT_COUNTRY_CODE", "91")      # added to 10-digit Contacts numbers for WhatsApp
# WhatsApp: after your spoken yes, Jarvis opens the chat with the message typed in and presses Enter.
# 0 = only type it in and let you press Enter yourself. Pressing Enter needs Accessibility permission.
WHATSAPP_AUTO_SEND = os.environ.get("WHATSAPP_AUTO_SEND", "1") == "1"
WHATSAPP_SEND_DELAY = float(os.environ.get("WHATSAPP_SEND_DELAY", "2.5"))  # seconds to let WhatsApp open the chat first

# Personality ("Jarvis mode")
ASSISTANT_NAME = os.environ.get("ASSISTANT_NAME", "Jarvis")
USER_TITLE = os.environ.get("USER_TITLE", "")        # how it addresses you, e.g. "sir" or your first name; empty = rarely uses one


def _mac_first_name() -> str:
    """The first name on this Mac's user account ("Surendra" for "Surendra Reddy"), or "" when there isn't one."""
    if sys.platform != "darwin":
        return ""
    try:
        import pwd
        full = (pwd.getpwuid(os.getuid()).pw_gecos or "").split(",")[0].strip()
    except Exception:
        return ""
    first = full.split()[0] if full else ""
    return first if re.fullmatch(r"[A-Za-z][A-Za-z'-]{1,30}", first) else ""


# Your name. It outranks a name the AI remembered from speech (it once remembered "Turam" for "Surendra" and greeted you
# with it). Default: the first name on your Mac's user account.
USER_NAME = os.environ.get("USER_NAME", "").strip() or _mac_first_name()
# Show the work as it happens, as Freefall does: each step Jarvis takes is printed as it starts, and a Google search
# is typed into Chrome's address bar letter by letter (needs Accessibility; TYPE_SEARCHES=0 opens the results page
# straight away instead). TYPE_DELAY: seconds between letters.
SHOW_STEPS = os.environ.get("SHOW_STEPS", "1") == "1"
TYPE_SEARCHES = os.environ.get("TYPE_SEARCHES", "1") == "1"
TYPE_DELAY = float(os.environ.get("TYPE_DELAY", "0.04"))
# Freefall-style on-screen pointer: Jarvis's own pointer glides to where it acts (the address bar it types into, the
# page it reads) with a label for each step. Drawn on a click-through layer; your own mouse never moves. 0 = off.
SHOW_POINTER = os.environ.get("SHOW_POINTER", "1") == "1"
# Print the AI's answer word by word as it arrives (Groq and Ollama), instead of all at once at the end. 0 = off.
STREAM_REPLIES = os.environ.get("STREAM_REPLIES", "1") == "1"
ACK_SPOKEN = os.environ.get("ACK_SPOKEN", "1") == "1"  # say a short "On it" before slow work (searching, markets, code)

# How long you can talk. A request ends after PAUSE_SECONDS of silence or MAX_REQUEST_SECONDS in total.
MAX_REQUEST_SECONDS = float(os.environ.get("MAX_REQUEST_SECONDS", "30"))
PAUSE_SECONDS = float(os.environ.get("PAUSE_SECONDS", "1.3"))    # raise to 2+ if it still cuts you off mid-thought

SHOW_VISUALIZER = os.environ.get("SHOW_VISUALIZER", "0") == "1"  # crystal-ring browser page that pulses with voice (off by default: SHOW_VISUALIZER=1 opens it)
VISUALIZER_PORT = int(os.environ.get("VISUALIZER_PORT", "8765"))
# Starting Jarvis again stops an older copy of it that is still running (it would hold the mic, the
# visualizer port and answer you twice). 0 = leave it alone.
SINGLE_INSTANCE = os.environ.get("SINGLE_INSTANCE", "1") == "1"

# Off by default: turning this on binds the web server to every network interface (not just this Mac),
# so your phone can reach http://<this-Mac's-LAN-IP>:8765/chat on the same Wi-Fi and talk to the same
# assistant, same conversation, same tools. Still no encryption - fine on a home network you trust, not
# something to port-forward onto the internet - but every request now needs REMOTE_ACCESS_TOKEN, is
# rate-limited, and is checked against a private-network IP (see webserver.py). Set your own token in
# .env, or leave it blank and main.py generates a random one each run and prints the link to use.
REMOTE_ACCESS = os.environ.get("REMOTE_ACCESS", "0") == "1"
REMOTE_ACCESS_TOKEN = os.environ.get("REMOTE_ACCESS_TOKEN", "")
REMOTE_ACCESS_RATE_LIMIT = int(os.environ.get("REMOTE_ACCESS_RATE_LIMIT", "30"))  # requests per IP per 60s
