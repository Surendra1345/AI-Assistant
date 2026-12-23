"""The boss: it routes and never does the work itself (BOSS=1, or python -m assistant --boss).

    request -> router (code, then a small model) -> a row in the tasks table -> the worker named on it claims it,
    does it with only its own tools, and writes back done, failed or needs you -> the boss says the result.

The boss owns three things no worker touches: asking you (approvals), what's said to you, and memory. Workers that
take a while (Writer, Coder) run in the background: "I'll tell you when it's ready", and they speak when done. The
rest run now, one at a time, because they use the keyboard, the mouse or your yes.

Two jobs in one request run in order; the second waits for the first and doesn't run if the first failed.
"""
from __future__ import annotations

import logging
import threading
from typing import Callable, Optional

from .. import memory
from ..actions import Result
from ..commands import Command
from . import router, store
from .workers import WORKERS, Outcome

log = logging.getLogger("boss")


class Boss:
    def __init__(self, execute: Callable[[Command], Result], ask: Callable[[str], bool], speaker,
                 screen_brain=None, chat: Callable = None, show: Callable[[str], None] = None,
                 background: bool = True, route: Callable = None):
        self.execute, self.ask, self.speaker = execute, ask, speaker
        self.screen_brain = screen_brain
        self.chat = chat                         # one chat function for every agent (tests); None: per agent
        self.show = show or (lambda line: print(line, flush=True))
        self.background = background             # False in Live mode: every agent answers before Live speaks
        self.route = route or (lambda text: router.route(text, chat=chat))
        self.cancel = None
        self.threads: list = []
        self.agents = {name: cls(self) for name, cls in WORKERS.items()}

    def recover(self) -> list:
        """Tasks left running by a crash: marked failed and told once, never re-run on their own (one may have been
        a message)."""
        try:
            left = store.left_running()
        except Exception:
            return []
        for t in left:
            store.finish(t["id"], "failed", "Jarvis stopped while this was running")
        if left:
            what = "; ".join(f'"{t["request"][:60]}"' for t in left[:3])
            self.speaker.say(f"When I stopped, I hadn't finished: {what}. Ask again if you still want it.")
        return left

    def handle(self, text: str, script: Optional[str] = None, heard: Optional[str] = None) -> str:
        """Route `text` and have it done. script: an instant command's lines (no routing model is needed)."""
        if script is not None:
            routes = [router.Route("messenger" if "whatsapp" in script else "main", text, "instant")]
        else:
            routes = self.route(text)
        results = []
        for r in routes:
            self.show(f"  ⇢ {r.agent}" + (f" ({r.how})" if r.how != "code" else ""))
            if r.question:
                self.speaker.say(r.question)
                memory.record(heard or text, [r.question], "asked which agent")
                results.append("asked")
                break
            task_id = store.enqueue(r.request, r.agent, {"heard": heard})
            agent = self.agents[r.agent]
            if agent.background and self.background:
                self.speaker.say("I'll work on that and tell you when it's ready.")
                t = threading.Thread(target=self._later, args=(agent, task_id, heard or r.request), daemon=True,
                                     name=f"agent {agent.name}")
                t.start()
                self.threads.append(t)
                results.append(f"{agent.name}: started")
                continue
            out = self._now(agent, task_id, script)
            results.append(f"{agent.name}: {out.status}")
            if out.status != "done":
                break                                    # the next job waits for this one
        return "; ".join(results)

    def _claim(self, agent, task_id: int, script: Optional[str]) -> Optional[dict]:
        task = store.claim(agent.name, task_id)
        if task is not None and script is not None:
            task["_script"] = script
        return task

    def _now(self, agent, task_id: int, script: Optional[str] = None) -> Outcome:
        task = self._claim(agent, task_id, script)
        if task is None:
            return Outcome("failed", "the task was taken already")
        try:
            out = agent.run(task)
        except Exception as e:
            log.exception("%s failed", agent.name)
            out = Outcome("failed", f"The {agent.name} agent broke: {type(e).__name__}.")
            self.speaker.say(out.text)
        store.finish(task_id, out.status, out.text, out.evidence)
        if agent.name not in ("main", "messenger"):      # those two speak and remember through their brain
            self.speaker.say(out.text)
            memory.record(task["request"], [out.text], f"{agent.name}: {out.status}")
        return out

    def _later(self, agent, task_id: int, said: str):
        task = store.claim(agent.name, task_id)
        if task is None:
            return
        try:
            out = agent.run(task)
        except Exception as e:
            log.exception("%s failed", agent.name)
            out = Outcome("failed", f"The {agent.name} agent broke: {type(e).__name__}.")
        store.finish(task_id, out.status, out.text, out.evidence)
        memory.record(said, [out.text], f"{agent.name}: {out.status}")
        self.speaker.say(out.text)
