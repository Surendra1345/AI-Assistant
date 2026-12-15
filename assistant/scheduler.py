"""Scheduled messages: Jarvis speaks up on his own at a set time with something you asked for
("every morning at 8, tell me the news and how the markets are doing").

Plain reminders ("remind me at 6 to call mum") stay to-dos (tools.add_todo + tasks.ReminderScheduler).
This is for jobs that need the brain to DO something at that time and then tell you the answer.

How a run works: when a job is due, JobScheduler hands it to the central brain (core.Jarvis.run_scheduled),
which runs it as a background task. That means:
- it has its own short conversation, so it never mixes into what you're saying to Jarvis right then;
- anything risky it tries (sending a message, an email) is NOT done on its own: it's parked and you're
  told "say approve N or deny N", exactly like any background task. A schedule never sends for you.
The answer reaches you as a spoken message plus a Mac notification.
"""
import logging
import threading
import time
from datetime import datetime, timedelta
from typing import Callable, Optional

from . import store
from .tasks import next_due
from .tools import NeedsInfo, tool

log = logging.getLogger("scheduler")

REPEATS = ("daily", "weekdays", "weekly", "monthly")
MAX_LATE = timedelta(hours=2)   # Mac was asleep: a job more than this late is skipped, not run at the wrong time
_FMT = "%Y-%m-%dT%H:%M"

MORNING_BRIEF_TITLE = "Morning brief"
MORNING_BRIEF_PROMPT = (
    "Give me my morning brief, in under a minute of speech: what's on my to-do list and reminders today, "
    "the top three news headlines (use news_search), and how the Indian and US markets are doing (use market_movers). "
    "Markets are information only: never tell me to buy or sell, and end the markets part with the not-financial-advice line.")


def parse_when(at: str, now: Optional[datetime] = None) -> str:
    """'08:00' -> the next 08:00 (today if still ahead, else tomorrow); '2026-12-16T08:00' -> as given."""
    now = now or datetime.now()
    at = (at or "").strip()
    try:
        t = datetime.strptime(at, "%H:%M")
        d = now.replace(hour=t.hour, minute=t.minute, second=0, microsecond=0)
        if d <= now:
            d += timedelta(days=1)
        return d.strftime(_FMT)
    except ValueError:
        pass
    try:
        return datetime.fromisoformat(at).strftime(_FMT)
    except ValueError:
        raise NeedsInfo("What time should I do that? For example 8 in the morning, or a date and time.")


def add_job(title: str, prompt: str, at: str, repeat: Optional[str] = None, now: Optional[datetime] = None) -> int:
    if repeat and repeat not in REPEATS:
        raise NeedsInfo(f"I can repeat it {', '.join(REPEATS[:-1])} or {REPEATS[-1]}. Which one?")
    first = parse_when(at, now)
    if repeat == "weekdays":     # a weekday job first set for a Saturday starts on Monday
        d = datetime.strptime(first, _FMT)
        while d.weekday() >= 5:
            d += timedelta(days=1)
        first = d.strftime(_FMT)
    return store.execute("INSERT INTO schedules (title, prompt, next_run, repeat, enabled, created) VALUES (?,?,?,?,1,?)",
                         (title.strip() or prompt[:40], prompt.strip(), first, repeat or None,
                          datetime.now().isoformat(timespec="seconds")))


def ensure_morning_brief(at: str) -> Optional[int]:
    """MORNING_BRIEF_AT=08:00 in .env turns on a daily brief. Safe to call on every start."""
    if not at:
        return None
    rows = store.query("SELECT id, next_run FROM schedules WHERE title=? AND enabled=1", (MORNING_BRIEF_TITLE,))
    if rows:
        return rows[0]["id"]
    return add_job(MORNING_BRIEF_TITLE, MORNING_BRIEF_PROMPT, at, "daily")


def _when_words(next_run: str, repeat: Optional[str]) -> str:
    d = datetime.strptime(next_run, _FMT)
    clock = d.strftime("%I:%M %p").lstrip("0")
    if repeat == "daily":
        return f"every day at {clock}"
    if repeat == "weekdays":
        return f"every weekday at {clock}"
    if repeat == "weekly":
        return f"every {d.strftime('%A')} at {clock}"
    if repeat == "monthly":
        return f"on day {d.day} of every month at {clock}"
    return f"on {d.strftime('%A %d %B')} at {clock}"


@tool("schedule_message", "Have Jarvis message the user on his own at a set time with the answer to a request, once or repeating "
                          "(e.g. 'every morning at 8 tell me the news and markets', 'at 6 pm check if Ravi replied'). The request runs "
                          "at that time and the answer is spoken and shown as a notification. For a plain reminder use add_todo instead.",
      {"request": {"type": "string", "description": "what to do at that time, written as a complete instruction"},
       "at": {"type": "string", "description": "time of day 'HH:MM' (24h) for the next occurrence, or a local ISO datetime"},
       "repeat": {"type": "string", "enum": list(REPEATS), "description": "optional"},
       "title": {"type": "string", "description": "short name, e.g. 'Morning brief'"}},
      ["request", "at"], foreground_only=True)
def schedule_message(request: str, at: str, repeat: Optional[str] = None, title: Optional[str] = None) -> str:
    jid = add_job(title or request[:40], request, at, repeat)
    row = store.query("SELECT next_run, repeat FROM schedules WHERE id=?", (jid,))[0]
    return f"Scheduled #{jid}: I'll do that {_when_words(row['next_run'], row['repeat'])}."


@tool("list_scheduled", "List the messages Jarvis is scheduled to send the user on his own.", {})
def list_scheduled() -> str:
    rows = store.query("SELECT * FROM schedules WHERE enabled=1 ORDER BY next_run")
    if not rows:
        return "Nothing scheduled."
    return "\n".join(f"#{r['id']} {r['title']}: {_when_words(r['next_run'], r['repeat'])}" for r in rows)


@tool("cancel_scheduled", "Stop a scheduled message by its number (see list_scheduled).",
      {"schedule_id": {"type": "integer"}}, ["schedule_id"], foreground_only=True)
def cancel_scheduled(schedule_id: int) -> str:
    rows = store.query("SELECT title FROM schedules WHERE id=? AND enabled=1", (schedule_id,))
    if not rows:
        return f"There's no scheduled message #{schedule_id}."
    store.execute("UPDATE schedules SET enabled=0 WHERE id=?", (schedule_id,))
    return f"Stopped #{schedule_id}, {rows[0]['title']}."


class JobScheduler(threading.Thread):
    """Every `interval` seconds, hands due jobs to `run_job(job_row)`. The next time is saved BEFORE the
    job runs, so a crash or a slow job can never make the same job fire twice."""

    def __init__(self, run_job: Callable[[dict], None], interval: int = 20):
        super().__init__(daemon=True)
        self._run_job = run_job
        self._interval = interval
        self._halt = threading.Event()

    def check_once(self, now: Optional[datetime] = None) -> list[int]:
        now = now or datetime.now()
        ran = []
        for job in store.query("SELECT * FROM schedules WHERE enabled=1 AND next_run<=? ORDER BY next_run",
                               (now.strftime(_FMT),)):
            late = now - datetime.strptime(job["next_run"], _FMT)
            if job["repeat"]:
                store.execute("UPDATE schedules SET next_run=? WHERE id=?", (next_due(job["next_run"], job["repeat"], now), job["id"]))
            else:
                store.execute("UPDATE schedules SET enabled=0 WHERE id=?", (job["id"],))
            if late > MAX_LATE:
                log.info("skipped scheduled job #%s (%s): %s late, probably the Mac was asleep", job["id"], job["title"], late)
                continue
            store.execute("UPDATE schedules SET last_run=? WHERE id=?", (now.isoformat(timespec="seconds"), job["id"]))
            try:
                self._run_job(job)
                ran.append(job["id"])
            except Exception as e:
                log.warning("scheduled job #%s failed to start: %s", job["id"], e)
        return ran

    def run(self):
        while not self._halt.is_set():
            try:
                self.check_once()
            except Exception as e:
                log.warning("scheduler check failed: %s", e)
            time.sleep(self._interval)

    def stop(self):
        self._halt.set()
