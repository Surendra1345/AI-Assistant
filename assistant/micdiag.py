"""Microphone check.  python -m assistant.micdiag

Records you a few times and says how loudly your voice reaches Jarvis. On a Mac it also checks whether macOS's
voice processing (the echo cancelling helper Jarvis uses while it talks, ECHO_CANCEL) turns your microphone down:
it measures you once with the plain mic, once with the helper running in the background, and once through the
helper itself. Say the same thing at the same distance each time (counting from one to ten works well)."""
from __future__ import annotations

SECONDS = 4
RATE = 16000


def speech_level(a) -> float:
    """How loud your voice was: the level of the loudest tenth of 100 ms slices (a whole-recording average would
    count the pauses between words and look much quieter than you are)."""
    import numpy as np
    a = np.asarray(a, dtype="float32").reshape(-1)
    n = len(a) // 1600
    if n == 0:
        return 0.0
    blocks = a[: n * 1600].reshape(n, 1600)
    rms = np.sqrt(np.mean(blocks ** 2, axis=1))
    return float(np.percentile(rms, 90))


def verdict(plain: float, idle: float | None = None, processed: float | None = None, volume: int | None = None,
            high_volume: int = 75) -> list:
    """Plain-words advice from the measurements (levels from speech_level). idle: the plain mic while the voice
    processing helper ran in the background; processed: through the helper itself."""
    if plain <= 0:
        return ["Totally silent = macOS is blocking the mic. System Settings > Privacy & Security > Microphone: turn ON "
                "Terminal (or VS Code if you run it there), then quit and reopen it."]
    out = [f"Your voice reached me at {plain:.4f} (a normal voice at arm's length is about 0.01)."]
    if idle is not None and 0 < idle < 0.6 * plain:
        out.append(f"With macOS voice processing running in the background your voice dropped to {idle:.4f}, "
                   f"{plain / idle:.1f} times quieter. Voice processing is turning your microphone down: add ECHO_CANCEL=0 "
                   "to .env (then say 'stop' or press Enter to interrupt me on the speakers).")
    elif idle is not None and idle > 0:
        out.append(f"macOS voice processing running in the background didn't turn your microphone down ({idle:.4f}).")
    if processed is not None and processed > 0:
        out.append(f"Through voice processing (what I hear while I'm talking) your voice was {processed:.4f}.")
    if plain < 0.004:
        if volume is not None and volume >= high_volume:
            out.append(f"That's faint even though the input volume is already {volume} out of 100, so it's distance or the "
                       "microphone, not the setting. Sit closer and face the Mac, check System Settings > Sound > Input "
                       "shows the MacBook microphone, or use push to talk (PUSH_TO_TALK=on), which has no loudness bar.")
        else:
            now = f" (it's at {volume} out of 100)" if volume is not None else ""
            out.append(f"That's faint. Raise System Settings > Sound > Input > Input volume{now} to about 90, and speak a "
                       "little closer.")
    elif plain < 0.01:
        out.append("That's a little quiet but workable; I level quiet recordings up before I write them down.")
    return out


def _record(dev):
    import numpy as np
    import sounddevice as sd
    audio = sd.rec(int(SECONDS * RATE), samplerate=RATE, channels=1, dtype="float32", device=dev)
    sd.wait()
    return np.squeeze(audio)


def _record_helper(helper):
    import numpy as np
    if not helper.begin():
        return None
    try:
        parts = [helper.read(1600, timeout=2.0) for _ in range(SECONDS * 10)]
    finally:
        helper.end()
    return np.concatenate([p.reshape(-1) for p in parts])


def _say(step: str):
    input(f"\n{step} Press Enter, then talk for {SECONDS} seconds...")
    print("  Listening...")


def main():
    import sounddevice as sd
    from . import config, macaudio, macos
    from .voice import Voice

    print("Input devices:")
    for i, d in enumerate(sd.query_devices()):
        if d["max_input_channels"] > 0:
            print(f"  [{i}] {d['name']}{'   <- default' if i == sd.default.device[0] else ''}")
    v = Voice()
    dev = v.input_device()
    print(f"\nUsing device: {sd.query_devices(dev)['name'] if dev is not None else 'system default'}")
    volume = macos.input_volume() if macos.IS_MAC else None
    if volume is not None:
        print(f"Mac input volume: {volume} out of 100")

    _say("1 of 3: the plain microphone.")
    plain_audio = _record(dev)
    plain = speech_level(plain_audio)
    print(f"  level {plain:.4f}")

    idle = processed = None
    if macaudio.enabled():
        path, why = macaudio.build()
        if path is None:
            print(f"\n(Skipping the voice processing check: {why})")
        else:
            helper = macaudio.Helper(path)
            try:
                _say("2 of 3: the plain microphone again, with voice processing running in the background.")
                idle = speech_level(_record(dev))
                print(f"  level {idle:.4f}")
                _say("3 of 3: through voice processing (what I hear while I'm talking).")
                got = _record_helper(helper)
                if got is None:
                    print(f"  voice processing didn't start ({helper.error or 'no answer'})")
                else:
                    processed = speech_level(got)
                    print(f"  level {processed:.4f}")
            finally:
                helper.quit()
    else:
        print("\n(Skipping the voice processing check: ECHO_CANCEL is off or this isn't a Mac.)")

    print()
    for line in verdict(plain, idle, processed, volume, config.HIGH_INPUT_VOLUME):
        print(line)
    if plain > 0:
        print("\nTranscribing the first recording...")
        print("Heard:", repr(v.transcribe(plain_audio)))


if __name__ == "__main__":
    main()
