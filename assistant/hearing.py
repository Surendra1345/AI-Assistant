"""Hearing test: which speech model gets YOUR words right, and how fast.

    python -m assistant --hearing-test

You read a few short lines like the ones you say to Jarvis. Each recording is written down by every model in the
list (the one in .env first): the Whisper models and Parakeet. You see, for each, how many of your words it got right
and how many seconds it took per line. Then it says which to use and the line to put in .env. Nothing is changed
for you. Downloads each Whisper model it hasn't got yet the first time (small.en about 0.5 GB, distil-large-v3 about
1.5 GB); Parakeet (about 670 MB) is only downloaded if you say yes when it asks."""
from __future__ import annotations

import difflib
import re
import time

from . import config

LINES = [
    "Open Chrome and search for Airbus careers",
    "Send a hi message to Ramya on WhatsApp",
    "Yes, go ahead and send it",
    "What's the weather in Hyderabad tomorrow",
]
MODELS = ["small.en", "distil-large-v3", "medium.en"]
PARAKEET = "parakeet"       # the Parakeet entry in the comparison (STT_ENGINE=parakeet)


def _words(text: str) -> list:
    return re.sub(r"[^a-z0-9' ]+", " ", (text or "").lower()).split()


def accuracy(said: str, heard: str) -> float:
    """Share of the words you said that came out right (0 to 1), in order. Extra words count against it too."""
    a, b = _words(said), _words(heard)
    if not a:
        return 0.0
    right = sum(m.size for m in difflib.SequenceMatcher(None, a, b).get_matching_blocks())
    return right / max(len(a), len(b))


def pick(results: dict) -> str:
    """The model to use: the most accurate one that still answers in under 2.5 seconds a line (a slower one makes
    every reply feel late); on a tie, the faster one."""
    usable = {m: r for m, r in results.items() if r["seconds"] <= 2.5} or results
    return max(usable, key=lambda m: (round(usable[m]["accuracy"], 2), -usable[m]["seconds"]))


def advice(best: str, current: str) -> str:
    """What to tell the user once `best` won and `current` is what .env uses now."""
    if best == current:
        return f"Keep {best}: it heard you best for its speed."
    if best == PARAKEET:
        return "Use Parakeet: put this line in your .env file, then restart Jarvis:\n    STT_ENGINE=parakeet"
    lines = ([] if config.STT_ENGINE != "parakeet" else ["STT_ENGINE=whisper"]) + [f"WHISPER_MODEL={best}"]
    return (f"Use Whisper {best}: put {'these lines' if len(lines) > 1 else 'this line'} in your .env file, then restart Jarvis:\n"
            + "\n".join("    " + ln for ln in lines))


def order(current: str, parakeet_ready: bool) -> list:
    """The models to compare: what .env uses first, then the rest (Parakeet only if it can run)."""
    names = MODELS + ([PARAKEET] if parakeet_ready else [])
    return [current] + [m for m in names if m != current]


def score(model_name: str, recordings: list, transcribe) -> dict:
    """transcribe(model_name, audio) -> text. Returns accuracy (mean) and seconds (mean) and what was heard."""
    heard, accs, secs = [], [], []
    for said, audio in recordings:
        t0 = time.time()
        text = transcribe(model_name, audio)
        secs.append(time.time() - t0)
        heard.append(text)
        accs.append(accuracy(said, text))
    return {"accuracy": sum(accs) / len(accs), "seconds": sum(secs) / len(secs), "heard": heard}


def main() -> int:
    from .voice import Voice, hints_prompt
    v = Voice()
    print("Hearing test. Read each line out loud in your normal voice when it says 'Go'.\n")
    recordings = []
    for line in LINES:
        print(f'  "{line}"')
        time.sleep(1.0)
        print("  Go.")
        audio = v.record(max_seconds=8, first_word_timeout=8, interruptible=False)
        if not len(audio):
            print("  (I didn't hear anything there, so I'll skip that line.)\n")
            continue
        recordings.append((line, audio))
        print("  Got it.\n")
    if not recordings:
        print("I didn't hear any of the lines. Run 'python -m assistant --doctor' to check the microphone.")
        return 1

    # Every model hears the same level Jarvis gives its own model (a quiet mic is turned up first), so the test
    # matches what happens when you talk to Jarvis.
    recordings = [(said, Voice.level_up(audio)) for said, audio in recordings]
    from . import parakeet
    current = PARAKEET if config.STT_ENGINE == "parakeet" else config.WHISPER_MODEL
    ready = _parakeet_ready(parakeet)
    loaded = {}

    def transcribe(name, audio):
        if name == PARAKEET:
            return parakeet.transcribe(audio)[0]
        from faster_whisper import WhisperModel
        if name not in loaded:
            print(f"  (loading {name}: the first time it downloads, which can take a few minutes)")
            loaded[name] = WhisperModel(name, device="cpu", compute_type="int8")
        segs, _ = loaded[name].transcribe(audio, language=config.WHISPER_LANGUAGE, vad_filter=True,
                                          beam_size=config.WHISPER_BEAM, initial_prompt=hints_prompt(),
                                          condition_on_previous_text=False)
        return " ".join(s.text.strip() for s in segs).strip()

    results = {}
    for name in order(current, ready):
        if name == PARAKEET and not ready:
            continue
        try:
            transcribe(name, recordings[0][1])           # load (and warm up) before timing
            results[name] = score(name, recordings, transcribe)
        except Exception as e:
            print(f"  {name}: couldn't run it ({type(e).__name__}: {str(e)[:120]})")
    if not results:
        return 1
    print("\nWhat each model heard:")
    for name, r in results.items():
        print(f"\n  {name}: {round(100 * r['accuracy'])}% of your words right, {r['seconds']:.1f} s a line")
        for (said, _), got in zip(recordings, r["heard"]):
            mark = "✓" if accuracy(said, got) >= 0.99 else "✗"
            print(f"    {mark} {got!r}")
    best = pick(results)
    print()
    print(advice(best, current))
    return 0


def _parakeet_ready(parakeet, ask=input) -> bool:
    """True when Parakeet can be part of the test. Offers the download (only on a yes) if that's all that's missing."""
    why = parakeet.runtime_problem()
    if why:
        print(f"(Parakeet is left out: {why}.)\n")
        return False
    if parakeet.installed():
        return True
    try:
        yes = ask(f"Parakeet isn't downloaded yet (about {parakeet.SIZE_MB} MB). Download it now to compare it too? [y/N] ")
    except EOFError:
        yes = ""
    if not yes.strip().lower().startswith("y"):
        print("(Leaving Parakeet out. You can get it later with: python -m assistant --get-parakeet)\n")
        return False
    try:
        parakeet.install(lambda f: None)
    except parakeet.Unavailable as e:
        print(f"(Couldn't download Parakeet: {e}. Leaving it out.)\n")
        return False
    print("(Parakeet downloaded and checked.)\n")
    return True
