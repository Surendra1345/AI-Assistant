"""Jarvis's one database: a SQLite file, ~/Assistant/jarvis.db (JARVIS_DB to move it).

SQLite because it's one file on this Mac, needs no server, comes with Python, and in WAL mode lets a few parts of
Jarvis write at once. Every part opens its own short connection; tables are made the first time they're needed.
Each part owns its own tables and writes only those (memory.py: turns and facts).
"""
from __future__ import annotations

import logging
import os
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path

from . import config

log = logging.getLogger("db")

SCHEMA: list = [
    # Memory (memory.py). Every turn: what he said and what Jarvis said and did.
    """CREATE TABLE IF NOT EXISTS turns (
        id INTEGER PRIMARY KEY, at REAL NOT NULL, role TEXT NOT NULL, text TEXT NOT NULL, source TEXT DEFAULT '')""",
    "CREATE INDEX IF NOT EXISTS turns_at ON turns(at)",
    # Things he asked Jarvis to remember, in his words. Only his own words go here.
    """CREATE TABLE IF NOT EXISTS facts (
        id INTEGER PRIMARY KEY, text TEXT NOT NULL, created_at REAL NOT NULL)""",
]
_made: set = set()
_lock = threading.Lock()


def path() -> Path:
    return Path(os.environ.get("JARVIS_DB") or (config.HOME / "jarvis.db")).expanduser()


def add_schema(statements: list) -> None:
    """Other parts add their tables here at import time."""
    for s in statements:
        if s not in SCHEMA:
            SCHEMA.append(s)


@contextmanager
def connect():
    """A connection that commits on success. Tables are made on first use of each file."""
    p = path()
    p.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(str(p), timeout=10, isolation_level=None)
    con.row_factory = sqlite3.Row
    try:
        key = (str(p), len(SCHEMA))
        if key not in _made:
            with _lock:
                con.execute("PRAGMA journal_mode=WAL")
                for s in SCHEMA:
                    con.execute(s)
                _made.add(key)
        con.execute("PRAGMA busy_timeout=10000")
        con.execute("BEGIN")
        yield con
        con.execute("COMMIT")
    except Exception:
        try:
            con.execute("ROLLBACK")
        except Exception:
            pass
        raise
    finally:
        con.close()
