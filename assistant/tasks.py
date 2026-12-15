"""Background task queue and the reminder scheduler."""
import logging
import re
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Callable, Optional

from . import config, store


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


class TaskManager:
    def __init__(self, agent_factory: Callable, notify: Callable[[str, str], None]):
        self._factory = agent_factory      # (task_id, cancel_event) -> Agent
        self._notify = notify
        self._pool = ThreadPoolExecutor(max_workers=config.MAX_BG_WORKERS)
        self._cancels: dict[int, threading.Event] = {}
        self._futures: list = []
        store.execute("UPDATE tasks SET status='interrupted', updated=? WHERE status IN ('queued','running')", (_now(),))

    def start(self, goal: str, announce: Optional[Callable[[str], None]] = None, prompt: Optional[str] = None) -> int:
        """`announce(result)` replaces the usual "Task N finished" notice (scheduled messages use it to
        speak the answer itself); `prompt` replaces the default background-task instruction."""
        tid = store.execute("INSERT INTO tasks (goal, status, created, updated) VALUES (?,?,?,?)",
                            (goal, "queued", _now(), _now()))
        self._cancels[tid] = threading.Event()
        self._futures = [f for f in self._futures if not f.done()] + [self._pool.submit(self._run, tid, goal, announce, prompt)]
        return tid

    def shutdown(self):
        """Jarvis is quitting: cancel queued and running tasks and don't wait for them."""
        for ev in list(self._cancels.values()):
            ev.set()
        self._pool.shutdown(wait=False, cancel_futures=True)

    def busy(self) -> bool:
        """True while a task is still running (its thread would keep the process alive at exit)."""
        return any(not f.done() for f in self._futures)

    def cancel(self, tid: int) -> bool:
        ev = self._cancels.get(tid)
        if not ev or ev.is_set():
            return False
        ev.set()
        return True

    def _set(self, tid: int, status: str, result: str = None):
        store.execute("UPDATE tasks SET status=?, result=COALESCE(?, result), updated=? WHERE id=?",
                      (status, result, _now(), tid))

    def _run(self, tid: int, goal: str, announce: Optional[Callable[[str], None]] = None, prompt: Optional[str] = None):
        cancel = self._cancels[tid]
        if cancel.is_set():
            self._set(tid, "cancelled")
            return
        self._set(tid, "running")
        try:
            result = self._factory(tid, cancel).run(prompt or (
                f"Background task #{tid}. Complete this fully and finish with a brief spoken-style summary of the outcome "
                f"(save long output as a note and mention the file name).\n\nTask: {goal}"))
            if cancel.is_set():
                self._set(tid, "cancelled", result)
                return
            self._set(tid, "done", result)
            self._cancels.pop(tid, None)
            if announce:
                announce(result)
            else:
                self._notify(f"Task {tid} finished", result[:300])
            store.execute("INSERT OR IGNORE INTO reported (task_id) VALUES (?)", (tid,))
        except Exception as e:
            self._cancels.pop(tid, None)
            self._set(tid, "failed", f"{type(e).__name__}: {e}")
            self._notify(f"Task {tid} failed", str(e)[:200])
            store.execute("INSERT OR IGNORE INTO reported (task_id) VALUES (?)", (tid,))


def next_due(due: str, repeat: str, now: datetime = None) -> str:
    """Next occurrence of a repeating reminder that is after `now`."""
    now = now or datetime.now()
    d = datetime.strptime(due, "%Y-%m-%dT%H:%M")
    while d <= now:
        if repeat == "weekly":
            d += timedelta(days=7)
        elif repeat == "monthly":
            y, m = (d.year + (d.month == 12), d.month % 12 + 1)
            day = d.day
            while True:
                try:
                    d = d.replace(year=y, month=m, day=day)
                    break
                except ValueError:
                    day -= 1          # 31st -> last day of a shorter month
        else:
            d += timedelta(days=1)
            while repeat == "weekdays" and d.weekday() >= 5:
                d += timedelta(days=1)
    return d.strftime("%Y-%m-%dT%H:%M")


class ReminderScheduler(threading.Thread):
    """Checks every 20 seconds for to-dos whose due time has passed and announces them."""

    def __init__(self, notify: Callable[[str, str], None], interval: int = 20):
        super().__init__(daemon=True)
        self._notify = notify
        self._interval = interval
        self._halt = threading.Event()

    def check_once(self):
        now = datetime.now().strftime("%Y-%m-%dT%H:%M")
        for r in store.query("SELECT * FROM todos WHERE done=0 AND notified=0 AND due IS NOT NULL AND due<=?", (now,)):
            if r.get("repeat"):   # schedule the next one instead of finishing
                store.execute("UPDATE todos SET due=?, notified=0, pre_notified=0 WHERE id=?",
                              (next_due(r["due"], r["repeat"]), r["id"]))
            else:
                store.execute("UPDATE todos SET notified=1 WHERE id=?", (r["id"],))
            self._notify("Reminder", r["title"])

    def run(self):
        while not self._halt.is_set():
            try:
                self.check_once()
            except Exception as e:      # keep going, but never fail silently: it shows up in the error log
                logging.getLogger("tasks").warning("%s check failed: %s: %s", type(self).__name__, type(e).__name__, e)
            time.sleep(self._interval)


def battery_status():
    """(percent, on_charger) from macOS, or None if unavailable (desktop Mac, other OS)."""
    try:
        out = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True, timeout=5).stdout
        m = re.search(r"(\d+)%", out)
        if not m:
            return None
        return int(m.group(1)), ("discharging" not in out.lower())
    except Exception:
        return None


class ProactiveMonitor(threading.Thread):
    """Speaks up without being asked: low battery, and a heads-up shortly before a reminder is due."""

    def __init__(self, notify: Callable[[str, str], None], interval: int = 60, battery=battery_status):
        super().__init__(daemon=True)
        self._notify, self._interval, self._battery = notify, interval, battery
        self._warned: set = set()
        self._halt = threading.Event()

    def check_once(self):
        # battery: warn at BATTERY_WARN, 10 and 5 percent while unplugged; re-arm when charging
        st = self._battery()
        if st:
            pct, on_charger = st
            if on_charger:
                self._warned.clear()
            else:
                for level in sorted({config.BATTERY_WARN, 10, 5}, reverse=True):
                    if pct <= level and level not in self._warned:
                        self._warned |= {l for l in {config.BATTERY_WARN, 10, 5} if l >= level}
                        self._notify("Battery low", f"Battery is at {pct} percent. You may want to plug in.")
                        break
        # reminders due within the lead time (the exact-time alert is ReminderScheduler's job)
        now = datetime.now()
        lo, hi = now.strftime("%Y-%m-%dT%H:%M"), (now + timedelta(minutes=config.REMIND_LEAD_MIN)).strftime("%Y-%m-%dT%H:%M")
        for r in store.query("SELECT * FROM todos WHERE done=0 AND notified=0 AND pre_notified=0 "
                             "AND due IS NOT NULL AND due>? AND due<=?", (lo, hi)):
            store.execute("UPDATE todos SET pre_notified=1 WHERE id=?", (r["id"],))
            mins = max(1, round((datetime.fromisoformat(r["due"]) - now).total_seconds() / 60))
            self._notify("Coming up", f"In {mins} minutes: {r['title']}")

    def run(self):
        while not self._halt.is_set():
            try:
                self.check_once()
            except Exception as e:      # keep going, but never fail silently: it shows up in the error log
                logging.getLogger("tasks").warning("%s check failed: %s: %s", type(self).__name__, type(e).__name__, e)
            time.sleep(self._interval)
