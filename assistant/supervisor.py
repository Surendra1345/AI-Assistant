"""Always-on crash recovery: `python -m assistant` runs Jarvis as a child and starts it again when it crashes.

    you quit (say "quit", Ctrl+C)     the child ends with code 0: the supervisor ends too
    Jarvis crashes                    the error is saved in ~/Assistant/crashes.log, and Jarvis starts again after a
                                      short wait (1, 2, 4... up to 30 s); it says "I'm back" when it's up
    it keeps crashing                 after RESTART_LIMIT crashes within 10 minutes it stops and says why, so a
                                      broken setup doesn't loop for ever

The child gets the same terminal (typing, the key, the voice all work as before). KEEP_ALIVE=0 turns this off.
Inside a run, main.watchdog starts the push-to-talk helper and the microphone again if they die.
"""
from __future__ import annotations

import os
import subprocess
import sys
import time
from typing import Callable

from . import config

WINDOW = 600.0


def _note(text: str) -> None:
    try:
        config.HOME.mkdir(parents=True, exist_ok=True)
        with open(config.HOME / "crashes.log", "a") as f:
            f.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {text}\n")
    except OSError:
        pass


def run(argv: list, spawn: Callable = None, sleep: Callable = time.sleep, clock: Callable = time.time) -> int:
    """Run Jarvis with `argv` until it quits on purpose. spawn(cmd, env) -> exit code (tests pass a fake)."""
    spawn = spawn or (lambda cmd, env: subprocess.call(cmd, env=env))
    crashes: list = []
    restarted = 0
    while True:
        env = dict(os.environ, JARVIS_CHILD="1")
        if restarted:
            env["JARVIS_RESTARTED"] = str(restarted)
        try:
            code = spawn([sys.executable, "-m", "assistant", *argv], env)
        except KeyboardInterrupt:
            return 0
        if code in (0, 130, -2):                       # quit, or Ctrl+C
            return 0
        now = clock()
        crashes = [t for t in crashes if now - t < WINDOW] + [now]
        _note(f"Jarvis stopped with code {code} (crash {len(crashes)} in the last 10 minutes)")
        if len(crashes) > config.RESTART_LIMIT:
            print(f"\nJarvis crashed {len(crashes)} times in 10 minutes, so I've stopped restarting it. "
                  f"The errors are in {config.HOME / 'crashes.log'} and jarvis.log; paste them to me.")
            return 1
        wait = min(30, 2 ** (len(crashes) - 1))
        print(f"\nJarvis stopped unexpectedly (code {code}). Starting it again in {wait} s... (Ctrl+C to stop)",
              flush=True)
        try:
            sleep(wait)
        except KeyboardInterrupt:
            return 0
        restarted += 1


def wanted(argv: list) -> bool:
    """Supervise this run? Not for one-off commands, and never inside the child itself."""
    if os.environ.get("JARVIS_CHILD") or not config.KEEP_ALIVE:
        return False
    return not any(a in argv for a in ("--ptt-test", "--import-contacts", "--no-keep-alive", "--call-audio-test",
                                     "--call-watch-test"))
