"""Conversation memory that survives a restart.

Every finished turn (what you said, what Jarvis answered) is saved to the same SQLite database as
to-dos and remembered facts (~/Assistant/assistant.db). On start, the last few hours of conversation
are loaded back, so "what did I just ask you?" still works after closing and reopening Jarvis.
Older days are boiled down to a one-line summary each, and the last week of summaries goes into
the system prompt, so Jarvis can recall earlier chats without carrying every message around.

Secrets are redacted before anything is written (same guard used for tool output), and only the
main conversation is saved: background tasks are not.
"""
import re
from datetime import datetime, timedelta

from . import guard, store

RESTORE_MESSAGES = 30   # most recent messages loaded back on start
RESTORE_HOURS = 12      # ...but only if they're from the last 12 hours (older ones live on as summaries)
SUMMARY_DAYS = 7        # how many daily summaries go into the system prompt
KEEP_DAYS = 30          # raw messages older than this are deleted once their day has a summary
_TOPICS_PER_DAY = 8

# Notes the agent appends to what you said for the model's benefit ("[The user sounds frustrated...]").
# They're instructions for that one turn, not part of the conversation, so they aren't saved.
_HINTS = re.compile(r"(\s*\n\n\[[^\[\]]*\])+\s*$")


def _now() -> datetime:
    return datetime.now()


def clean(text: str) -> str:
    return guard.redact(_HINTS.sub("", text or "").strip())


def save_turn(user_text: str, reply: str):
    created = _now().isoformat(timespec="seconds")
    for role, content in (("user", clean(user_text)), ("assistant", clean(reply))):
        store.execute("INSERT INTO chat_history (role, content, created) VALUES (?,?,?)", (role, content, created))


def load_recent(limit: int = RESTORE_MESSAGES, hours: float = RESTORE_HOURS) -> list:
    """The most recent messages as [{"role", "content"}], oldest first, always starting with a user turn."""
    since = (_now() - timedelta(hours=hours)).isoformat(timespec="seconds")
    rows = store.query("SELECT role, content FROM chat_history WHERE created >= ? ORDER BY id DESC LIMIT ?",
                       (since, limit))
    msgs = [{"role": r["role"], "content": r["content"]} for r in reversed(rows)]
    while msgs and msgs[0]["role"] != "user":   # never start the history half-way through a turn
        msgs.pop(0)
    return msgs


def summarize_day(day: str) -> str:
    """A short, plain summary of one day's chat: the things you asked about, in order."""
    rows = store.query("SELECT content FROM chat_history WHERE role='user' AND substr(created, 1, 10)=? ORDER BY id",
                       (day,))
    topics, seen = [], set()
    for r in rows:
        t = " ".join(r["content"].split())
        if len(t) > 80:
            t = t[:77].rsplit(" ", 1)[0] + "..."
        key = t.lower()
        if t and key not in seen:
            seen.add(key)
            topics.append(t)
    if not topics:
        return ""
    extra = f" (and {len(topics) - _TOPICS_PER_DAY} more)" if len(topics) > _TOPICS_PER_DAY else ""
    return "You asked about: " + "; ".join(topics[:_TOPICS_PER_DAY]) + extra


def update_summaries():
    """Summarise every finished day that has no summary yet, then drop raw messages past KEEP_DAYS."""
    today = _now().strftime("%Y-%m-%d")
    days = store.query("SELECT DISTINCT substr(created, 1, 10) AS day FROM chat_history WHERE substr(created, 1, 10) < ? "
                       "AND substr(created, 1, 10) NOT IN (SELECT day FROM chat_summaries) ORDER BY day", (today,))
    for d in days:
        summary = summarize_day(d["day"])
        if summary:
            store.execute("INSERT OR REPLACE INTO chat_summaries (day, summary) VALUES (?,?)", (d["day"], summary))
    cutoff = (_now() - timedelta(days=KEEP_DAYS)).strftime("%Y-%m-%d")
    store.execute("DELETE FROM chat_history WHERE substr(created, 1, 10) < ? "
                  "AND substr(created, 1, 10) IN (SELECT day FROM chat_summaries)", (cutoff,))


def summary_block(days: int = SUMMARY_DAYS) -> str:
    rows = store.query("SELECT day, summary FROM chat_summaries ORDER BY day DESC LIMIT ?", (days,))
    return "\n".join(f"- {r['day']}: {r['summary']}" for r in reversed(rows))
