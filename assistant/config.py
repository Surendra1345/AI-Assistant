"""Settings. Override any of these in a .env file in the project folder, or as environment variables."""
import os
from pathlib import Path


def _load_dotenv():
    for candidate in (Path.cwd() / ".env", Path(__file__).resolve().parent.parent / ".env"):
        if candidate.is_file():
            for line in candidate.read_text().splitlines():
                line = line.strip()
                if line and not line.startswith("#") and "=" in line:
                    k, v = line.split("=", 1)
                    v = v.split(" #", 1)[0].strip() if not v.strip().startswith("#") else ""   # drop inline comments
                    os.environ.setdefault(k.strip(), v.strip('"').strip("'"))
            break


_load_dotenv()


def _on(name: str, default: str = "1") -> bool:
    return os.environ.get(name, default).strip().lower() not in ("0", "false", "off", "no", "")


# Where Jarvis keeps its helpers (the push-to-talk and pointer programs it builds with swiftc).
HOME = Path(os.environ.get("ASSISTANT_HOME", str(Path.home() / "Assistant"))).expanduser()

ASSISTANT_NAME = os.environ.get("ASSISTANT_NAME", "Jarvis")


def _first_name() -> str:
    """USER_NAME from .env, else the first name of this Mac's account."""
    if os.environ.get("USER_NAME"):
        return os.environ["USER_NAME"].strip()
    try:
        import pwd
        return (pwd.getpwuid(os.getuid()).pw_gecos or "").split(",")[0].split()[0]
    except Exception:
        return ""


USER_NAME = _first_name()

# ---- the brain: Groq first (free tier), then Ollama on this Mac
GROQ_API_KEY = os.environ.get("GROQ_API_KEY", "")
GROQ_URL = os.environ.get("GROQ_URL", "https://api.groq.com/openai/v1")
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_FALLBACK_MODELS = [m.strip() for m in os.environ.get(
    "GROQ_FALLBACK_MODELS", "llama-3.3-70b-versatile,openai/gpt-oss-20b").split(",") if m.strip()]
OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://localhost:11434")
OLLAMA_MODEL = os.environ.get("OLLAMA_MODEL", "llama3.2:3b")
BRAIN_ORDER = [b.strip() for b in os.environ.get("BRAIN_ORDER", "groq,ollama").split(",") if b.strip()]
MAX_TURNS = int(os.environ.get("MAX_TURNS", "5"))           # look, then act again, at most this many times per request

# ---- hearing: push to talk, then speech to text
PTT_KEY = os.environ.get("PTT_KEY", "")                     # e.g. "ctrl+shift+space"; empty: Control+Space
# Speech to text, as Freefall does it: a cloud transcription model when a key is there (Groq's Whisper large v3:
# far more accurate than a small model on this Mac, and free on Groq's plan), else Whisper on this Mac.
STT = os.environ.get("STT", "groq" if GROQ_API_KEY else "local")
# whisper-large-v3: the most accurate (accuracy over speed, as asked on Dec 19); whisper-large-v3-turbo is quicker.
GROQ_STT_MODEL = os.environ.get("GROQ_STT_MODEL", "whisper-large-v3")
# Names and words to expect, comma separated, so Whisper spells them right. The defaults are what he talks about.
STT_HINTS = os.environ.get("STT_HINTS", "AI models, ChatGPT, Claude, Gemini, stock market, Nifty, Sensex, TTD, Tirumala")
# Below this sureness (Whisper's average log probability) Jarvis asks "Did you say ...?" before acting on it. -1.0 is
# Whisper's own line for "this part failed"; clear speech, short phrases included, scores above it. Dec 24: -0.75 asked
# about words that were heard right ("It should happen only when it's not been listened carefully. Not every time.")
UNSURE_BELOW = float(os.environ.get("UNSURE_BELOW", "-1.0"))
WHISPER_MODEL = os.environ.get("WHISPER_MODEL", "small.en")
STT_LANGUAGE = os.environ.get("STT_LANGUAGE", "en")
MIC_DEVICE = os.environ.get("MIC_DEVICE", "")               # name or number; empty: the Mac's current input
# Keep the mic stream open while Jarvis runs, so a press never waits for it to open (Dec 22: 4 of ~10 presses came
# back 0.0-0.2 s). Only the last MIC_PREROLL seconds are held in memory between presses; nothing is saved or sent.
MIC_WARM = _on("MIC_WARM", "1")
MIC_PREROLL = float(os.environ.get("MIC_PREROLL", "0.3"))   # seconds from just before the press kept with it
MIN_PRESS = float(os.environ.get("MIN_PRESS", "0.25"))      # a shorter press is a tap, not a request
# Contacts: names in ~/Assistant/contacts.txt (and chats WhatsApp opened) go to speech to text as expected words, and a
# heard name close to a known one ("Manitha" for Manvita) is asked about first. Below this likeness, no question.
CONTACT_MATCH = float(os.environ.get("CONTACT_MATCH", "0.75"))

# ---- speaking
SPEAK = _on("SPEAK")
# Jarvis's voice: macOS voices to try, comma separated; the first one installed on this Mac is used (Dec 23: "change
# the voice of the Jarvis to like Ira"). Ava (Premium) is the most natural Mac voice; download it in System Settings >
# Accessibility > Spoken Content > System voice > Manage Voices. For a deeper voice set TTS_VOICE=Evan (Enhanced).
# None installed: the Mac's default voice.
TTS_VOICE = os.environ.get("TTS_VOICE", "Ava (Premium), Ava (Enhanced), Zoe (Premium), Samantha (Enhanced)")
# Live mode's voice (a Gemini voice name). Sulafat is Google's "warm" voice; Achird is its "friendly" one. Empty: Gemini's default.
LIVE_VOICE = os.environ.get("LIVE_VOICE", "Sulafat")
TTS_RATE = int(os.environ.get("TTS_RATE", "190"))           # words a minute
# Dec 24: he found the Mac's Ava voice "not too nice" and chose to try a Gemini cloud voice. TTS_ENGINE=gemini speaks
# with Gemini's text to speech (each reply's text goes to Google to be turned into sound), falling back to the Mac
# voice above when Gemini fails, is offline or its limit is used up. TTS_ENGINE=mac uses only the Mac voice.
TTS_ENGINE = os.environ.get("TTS_ENGINE", "gemini" if (os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")) else "mac").strip().lower()
GEMINI_TTS_MODEL = os.environ.get("GEMINI_TTS_MODEL", "gemini-3.8-flash-lite-tts")   # the lighter one, for a limited key
GEMINI_TTS_VOICE = os.environ.get("GEMINI_TTS_VOICE", "")   # empty: LIVE_VOICE (Sulafat, "warm")
GEMINI_TTS_STYLE = os.environ.get("GEMINI_TTS_STYLE", "warm, calm and natural, like a helpful friend")

# ---- news: where "today's news" comes from when no place is named (Dec 24: it came back with Australian local
# stories). NEWS_REGION is DuckDuckGo's region code: in-en is India in English; wt-wt is no region.
NEWS_COUNTRY = os.environ.get("NEWS_COUNTRY", "India")
NEWS_REGION = os.environ.get("NEWS_REGION", "in-en")

# ---- acting
BROWSER_APP = os.environ.get("BROWSER_APP", "Google Chrome")
TYPE_DELAY = float(os.environ.get("TYPE_DELAY", "0.04"))    # seconds between letters when typing a search
SHOW_POINTER = _on("SHOW_POINTER")                          # Jarvis's own pointer shows where it acts
# WhatsApp: the message is typed into the chat and left for you to send, unless this is on (then Jarvis presses
# Enter after you said yes). Off by default: WhatsApp's own search can open the wrong person's chat.
WHATSAPP_AUTO_SEND = _on("WHATSAPP_AUTO_SEND", "0")
CONFIRM_TIMEOUT = float(os.environ.get("CONFIRM_TIMEOUT", "60"))   # seconds to answer a yes/no; no answer is no

# ---- Gemini: seeing the screen (screen control) and Live mode. Put your key in .env as GEMINI_API_KEY=...
# (GOOGLE_API_KEY works too). Without a key everything else works and screen control says it needs one.
GEMINI_API_KEY = os.environ.get("GEMINI_API_KEY", "") or os.environ.get("GOOGLE_API_KEY", "")
GEMINI_URL = os.environ.get("GEMINI_URL", "https://generativelanguage.googleapis.com/v1beta")
# A flash-lite model: the cheapest of Google's stable models, so a free key's limit lasts (Dec 19: "I have Gemini as
# a limited"). gemini-3.8-flash sees small things better and uses the limit faster.
GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-3.5-flash-lite")
GEMINI_LIVE_MODEL = os.environ.get("GEMINI_LIVE_MODEL", "gemini-3.8-live")
SCREEN_MAX_TURNS = int(os.environ.get("SCREEN_MAX_TURNS", "8"))   # screenshots to Gemini per job, at most
SCREEN_MAX_SIDE = int(os.environ.get("SCREEN_MAX_SIDE", "1280"))  # pixels; smaller uses less of the limit
LIVE_BARGE_IN = _on("LIVE_BARGE_IN", "0")   # 1 with headphones: talk over Gemini to cut it off; 0 = the mic waits

# ---- memory (memory.py): kept in ~/Assistant/jarvis.db, so it lasts across a restart
MEMORY_TURNS = int(os.environ.get("MEMORY_TURNS", "12"))       # earlier requests sent along with each new one
MEMORY_MINUTES = float(os.environ.get("MEMORY_MINUTES", "180"))  # ...from at most this long ago
MEMORY_FACTS = int(os.environ.get("MEMORY_FACTS", "30"))       # facts he asked to remember, sent with each request

# ---- hands-free (wake.py): "hey Jarvis" instead of the key, and talking over Jarvis
def _wake_default() -> str:
    try:
        import importlib.util
        return "1" if importlib.util.find_spec("openwakeword") else "0"
    except Exception:
        return "0"


WAKE_WORD = _on("WAKE_WORD", _wake_default())                # on when openwakeword is installed (needs MIC_WARM=1)
WAKE_MODEL = os.environ.get("WAKE_MODEL", "hey_jarvis")
WAKE_THRESHOLD = float(os.environ.get("WAKE_THRESHOLD", "0.5"))            # 0..1: higher = fewer false wakes
WAKE_THRESHOLD_TALKING = float(os.environ.get("WAKE_THRESHOLD_TALKING", "0.7"))   # while Jarvis talks (its own voice)
WAKE_COOLDOWN = float(os.environ.get("WAKE_COOLDOWN", "2"))                 # seconds before it can wake again
WAKE_PREROLL = float(os.environ.get("WAKE_PREROLL", "0.8"))                 # seconds before the wake kept with it
WAKE_SILENCE = float(os.environ.get("WAKE_SILENCE", "0.9"))                 # a pause this long ends the request
WAKE_MAX_SECONDS = float(os.environ.get("WAKE_MAX_SECONDS", "15"))
WAKE_START_SECONDS = float(os.environ.get("WAKE_START_SECONDS", "5"))       # say something within this long
WAKE_SPEECH_DBFS = float(os.environ.get("WAKE_SPEECH_DBFS", "-58"))         # quieter than this is never speech
WAKE_CHIME = _on("WAKE_CHIME")                                               # a Tink when it starts listening
ANSWER_HANDS_FREE = _on("ANSWER_HANDS_FREE")      # after a yes/no question, listen for the answer with no wake word

# ---- staying up (supervisor.py)
KEEP_ALIVE = _on("KEEP_ALIVE")                    # start Jarvis again when it crashes
RESTART_LIMIT = int(os.environ.get("RESTART_LIMIT", "5"))    # crashes within 10 minutes before it gives up

# ---- the boss agent (agents/): a router hands each request to one worker; BOSS=0 keeps the single brain
BOSS = _on("BOSS", "0")                                    # off until tested on the Mac; python -m assistant --boss
CODER_DIR = os.environ.get("CODER_DIR", "")                # a repo folder: the Coder runs Claude Code there (plan mode)
CODER_TIMEOUT = int(os.environ.get("CODER_TIMEOUT", "600"))

# ---- away mode and the call agent (away.py, callwatch.py, callagent.py, alerts.py)
CALL_ANSWER = _on("CALL_ANSWER", "0")              # 0 = away mode only logs WhatsApp calls; 1 = the call agent answers
CALL_ANSWER_AFTER = float(os.environ.get("CALL_ANSWER_AFTER", "12"))   # seconds of ringing (about 2-4 rings) first
CALL_MAX_SECONDS = float(os.environ.get("CALL_MAX_SECONDS", "120"))    # the call agent ends politely after this
CALL_POLL = float(os.environ.get("CALL_POLL", "1"))                    # how often WhatsApp is checked for a ring
CALL_REPEAT_MINUTES = float(os.environ.get("CALL_REPEAT_MINUTES", "5"))   # calling again within this is urgent
CALL_IN_DEVICE = os.environ.get("CALL_IN_DEVICE", "BlackHole 2ch")     # WhatsApp's speaker goes here; Jarvis hears it
CALL_OUT_DEVICE = os.environ.get("CALL_OUT_DEVICE", "BlackHole 16ch")  # Jarvis speaks here; WhatsApp's microphone
CALL_LIVE_MODEL = os.environ.get("CALL_LIVE_MODEL", "") or GEMINI_LIVE_MODEL
CALL_VOICE = os.environ.get("CALL_VOICE", "") or LIVE_VOICE
CALL_ACCEPT_LABELS = [x.strip() for x in os.environ.get("CALL_ACCEPT_LABELS", "Accept,Answer").split(",") if x.strip()]
CALL_DECLINE_LABELS = [x.strip() for x in os.environ.get("CALL_DECLINE_LABELS", "Decline,Reject").split(",") if x.strip()]
CALL_END_LABELS = [x.strip() for x in os.environ.get("CALL_END_LABELS", "End,End call,Leave,Hang up").split(",")
                   if x.strip()]
# Urgent alerts to his phone with ntfy (free app). NTFY_TOPIC is like a password: a long random name.
NTFY_TOPIC = os.environ.get("NTFY_TOPIC", "")
NTFY_URL = os.environ.get("NTFY_URL", "https://ntfy.sh")
NTFY_TOKEN = os.environ.get("NTFY_TOKEN", "")     # only if the topic is protected with ntfy's access control
