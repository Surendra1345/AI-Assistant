"""Approval gate. Risky actions (send email, run code, move files) need an explicit yes.

- Foreground request: asks you right away (spoken or typed).
- Background task: parks the request; you get a notification and answer with
  "approve 3" / "deny 3" (typed or spoken). This is matched directly against your own raw
  input by a regex fast-path in main.handle(), before the model ever runs - there is
  intentionally no tool the model can call to resolve an approval itself, so content it reads
  (an email, a web page) can never talk it into self-approving.
"""
import itertools
import logging
import threading
import time
from typing import Callable, Optional

from . import config

log = logging.getLogger("safety")


class Approvals:
    def __init__(self, notify: Callable[[str, str], None]):
        self._notify = notify
        self._lock = threading.Lock()
        self._pending: dict[int, dict] = {}
        self._ids = itertools.count(1)
        self.interactive_confirm: Optional[Callable[[str], bool]] = None

    def request(self, tool: str, description: str, task_id: Optional[int] = None, timeout: int = 1800) -> bool:
        if tool in config.AUTO_APPROVE:
            log.info("auto-approved (tool=%s in AUTO_APPROVE_TOOLS): %s", tool, description)
            return True
        if task_id is None:
            if self.interactive_confirm is None:
                log.warning("denied (no way to ask): tool=%s: %s", tool, description)
                return False
            approved = bool(self.interactive_confirm(description))
            log.info("%s (foreground): tool=%s: %s", "approved" if approved else "denied", tool, description)
            return approved
        # background: park and wait
        aid = next(self._ids)
        entry = {"id": aid, "tool": tool, "description": description, "task_id": task_id,
                 "event": threading.Event(), "approved": None, "created": time.time()}
        with self._lock:
            self._pending[aid] = entry
        log.info("approval #%s requested: tool=%s task=%s: %s", aid, tool, task_id, description)
        self._notify("Approval needed", f"Task {task_id} wants to: {description}. Say 'approve {aid}' or 'deny {aid}'.")
        entry["event"].wait(timeout)
        with self._lock:
            self._pending.pop(aid, None)
        outcome = "approved" if entry["approved"] is True else ("denied" if entry["approved"] is False else "timed out, unresolved")
        log.info("approval #%s %s: tool=%s task=%s", aid, outcome, tool, task_id)
        return entry["approved"] is True

    def resolve(self, approval_id: int, approve: bool) -> bool:
        with self._lock:
            entry = self._pending.get(approval_id)
        if not entry:
            log.warning("resolve requested for unknown/expired approval #%s", approval_id)
            return False
        entry["approved"] = approve
        entry["event"].set()
        return True

    def list_pending(self) -> list[dict]:
        with self._lock:
            return [{k: v for k, v in e.items() if k != "event"} for e in self._pending.values()]
