"""The agents' shared tables in ~/Assistant/jarvis.db (db.py). Each table has one owner that writes it:

    tasks      the boss writes new rows; the agent named on a row claims it and writes its result. The table is the
               queue: an agent takes the oldest "queued" row and marks it "running", so a crash leaves the row
               there to be seen, never lost.
    drafts     the Writer and the Coder write drafts; the Messenger writes approvals and sends. An approval is tied to
               a fingerprint of the exact channel, recipient and text: if any of them change, it needs a new yes.
    locks      who drives a shared thing right now: "screen" (keyboard and mouse), "whatsapp", "audio". One owner
               at a time; a lock older than LOCK_TTL seconds is taken as left behind by a crash.
    snapshots  numbers the Analyst's code fetched, with where and when; the Analyst answers only from these.
"""
from __future__ import annotations

import hashlib
import json
import time
from typing import Optional

from .. import db

LOCK_TTL = 180.0

db.add_schema([
    """CREATE TABLE IF NOT EXISTS tasks (
        id INTEGER PRIMARY KEY, request TEXT NOT NULL, agent TEXT NOT NULL, input_json TEXT DEFAULT '{}',
        status TEXT NOT NULL DEFAULT 'queued', priority INTEGER DEFAULT 0, result_text TEXT DEFAULT '',
        evidence_json TEXT DEFAULT '{}', created_at REAL NOT NULL, started_at REAL, finished_at REAL,
        attempts INTEGER DEFAULT 0)""",
    "CREATE INDEX IF NOT EXISTS tasks_queue ON tasks(agent, status, priority, id)",
    """CREATE TABLE IF NOT EXISTS drafts (
        id INTEGER PRIMARY KEY, task_id INTEGER, agent TEXT NOT NULL, channel TEXT NOT NULL, recipient TEXT DEFAULT '',
        subject TEXT DEFAULT '', body TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'draft', created_at REAL NOT NULL,
        approved_at REAL, approval_fingerprint TEXT, sent_at REAL, sent_proof TEXT DEFAULT '')""",
    """CREATE TABLE IF NOT EXISTS locks (
        resource TEXT PRIMARY KEY, owner_agent TEXT NOT NULL, task_id INTEGER, since REAL NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS snapshots (
        id INTEGER PRIMARY KEY, kind TEXT NOT NULL, key TEXT NOT NULL, value_json TEXT NOT NULL,
        source_url TEXT DEFAULT '', fetched_at REAL NOT NULL)""",
])


# ---------------------------------------------------------------- tasks: the queue

def enqueue(request: str, agent: str, data: dict = None, priority: int = 0) -> int:
    with db.connect() as con:
        cur = con.execute("INSERT INTO tasks(request, agent, input_json, priority, created_at) VALUES (?, ?, ?, ?, ?)",
                          (request, agent, json.dumps(data or {}), priority, time.time()))
        return cur.lastrowid


def claim(agent: str, task_id: int = None) -> Optional[dict]:
    """Take a queued task for `agent` (that one, or the most urgent then oldest) and mark it running."""
    with db.connect() as con:
        if task_id is None:
            row = con.execute("SELECT id FROM tasks WHERE agent = ? AND status = 'queued' "
                              "ORDER BY priority DESC, id LIMIT 1", (agent,)).fetchone()
            if row is None:
                return None
            task_id = row["id"]
        n = con.execute("UPDATE tasks SET status = 'running', started_at = ?, attempts = attempts + 1 "
                        "WHERE id = ? AND agent = ? AND status = 'queued'", (time.time(), task_id, agent)).rowcount
        if not n:
            return None
        return dict(con.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone())


def finish(task_id: int, status: str, text: str = "", evidence: dict = None) -> None:
    """status: done | failed | needs_you"""
    with db.connect() as con:
        con.execute("UPDATE tasks SET status = ?, result_text = ?, evidence_json = ?, finished_at = ? WHERE id = ?",
                    (status, text[:4000], json.dumps(evidence or {}), time.time(), task_id))


def requeue(task_id: int) -> None:
    """Put a task back (a ringing call took the screen): it runs again later."""
    with db.connect() as con:
        con.execute("UPDATE tasks SET status = 'queued' WHERE id = ? AND status = 'running'", (task_id,))


def task(task_id: int) -> Optional[dict]:
    with db.connect() as con:
        row = con.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
        return dict(row) if row else None


def left_running() -> list:
    """Tasks still marked running from a run that crashed."""
    with db.connect() as con:
        return [dict(r) for r in con.execute("SELECT * FROM tasks WHERE status = 'running' ORDER BY id")]


# ---------------------------------------------------------------- drafts and approvals

def fingerprint(channel: str, recipient: str, body: str) -> str:
    return hashlib.sha256("\x1f".join([channel, " ".join(recipient.split()).lower(), body]).encode()).hexdigest()


def add_draft(agent: str, channel: str, body: str, recipient: str = "", subject: str = "", task_id: int = None) -> int:
    with db.connect() as con:
        return con.execute("INSERT INTO drafts(task_id, agent, channel, recipient, subject, body, created_at) "
                           "VALUES (?, ?, ?, ?, ?, ?, ?)",
                           (task_id, agent, channel, recipient, subject, body, time.time())).lastrowid


def draft(draft_id: int) -> Optional[dict]:
    with db.connect() as con:
        row = con.execute("SELECT * FROM drafts WHERE id = ?", (draft_id,)).fetchone()
        return dict(row) if row else None


def approve(draft_id: int) -> None:
    """His yes, for exactly this channel, recipient and text."""
    d = draft(draft_id)
    with db.connect() as con:
        con.execute("UPDATE drafts SET status = 'approved', approved_at = ?, approval_fingerprint = ? WHERE id = ?",
                    (time.time(), fingerprint(d["channel"], d["recipient"], d["body"]), draft_id))


def approved(draft_id: int, channel: str, recipient: str, body: str) -> bool:
    """True only if this exact text to this exact recipient on this channel was approved."""
    d = draft(draft_id)
    return bool(d and d["status"] == "approved" and d["approval_fingerprint"] == fingerprint(channel, recipient, body))


def mark(draft_id: int, status: str, proof: str = "") -> None:
    """status: sent | failed | declined"""
    with db.connect() as con:
        con.execute("UPDATE drafts SET status = ?, sent_at = ?, sent_proof = ? WHERE id = ?",
                    (status, time.time() if status == "sent" else None, proof[:1000], draft_id))


# ---------------------------------------------------------------- locks: one owner per shared thing

def acquire(resource: str, owner: str, task_id: int = None) -> bool:
    now = time.time()
    with db.connect() as con:
        row = con.execute("SELECT owner_agent, since FROM locks WHERE resource = ?", (resource,)).fetchone()
        if row and row["owner_agent"] != owner and now - row["since"] < LOCK_TTL:
            return False
        con.execute("INSERT OR REPLACE INTO locks(resource, owner_agent, task_id, since) VALUES (?, ?, ?, ?)",
                    (resource, owner, task_id, now))
        return True


def release(resource: str, owner: str) -> None:
    with db.connect() as con:
        con.execute("DELETE FROM locks WHERE resource = ? AND owner_agent = ?", (resource, owner))


def holder(resource: str) -> Optional[str]:
    with db.connect() as con:
        row = con.execute("SELECT owner_agent, since FROM locks WHERE resource = ?", (resource,)).fetchone()
        return row["owner_agent"] if row and time.time() - row["since"] < LOCK_TTL else None


# ---------------------------------------------------------------- snapshots

def save_snapshot(kind: str, key: str, value: dict, source_url: str) -> int:
    with db.connect() as con:
        return con.execute("INSERT INTO snapshots(kind, key, value_json, source_url, fetched_at) VALUES (?, ?, ?, ?, ?)",
                           (kind, key, json.dumps(value), source_url, time.time())).lastrowid
