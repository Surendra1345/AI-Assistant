"""Urgent alerts to his phone with ntfy (a free app; Jarvis sends one web request). The Messenger owns outgoing
messages, and this is its only channel that needs no yes each time, because it only ever reaches him.

Set NTFY_TOPIC in .env to a long random name and subscribe to the same topic in the ntfy app on the phone. On the
public ntfy server anyone who knows a topic's name can read and post to it, so treat the name like a password (or
protect it with NTFY_TOKEN). In Android settings, let ntfy's top priority ring through Do Not Disturb.

The alert says only who called and when ("Urgent: Ramya called at 8:52, call back."), because notifications show
on the lock screen. At most one alert per caller every 10 minutes, so nobody can flood the phone by repeating
"urgent".
"""
from __future__ import annotations

import logging
import time
from datetime import datetime

from . import config, db

log = logging.getLogger("alerts")
PER_CALLER_SECONDS = 600


def ready() -> bool:
    return bool(config.NTFY_TOPIC)


def _post(url: str, text: str, headers: dict):
    import httpx
    return httpx.post(url, content=text.encode("utf-8"), headers=headers, timeout=15)


def urgent_call(caller: str, at: float, call_id: int = None, post=None) -> str:
    """Send "Urgent: <caller> called at <time>, call back." Returns what happened, in a line."""
    from . import away  # noqa: F401  (its tables)
    if not ready():
        return "no alert: NTFY_TOPIC isn't set"
    who = caller or "Someone"
    with db.connect() as con:
        row = con.execute("SELECT sent_at FROM alerts WHERE caller_name = ? AND sent_at IS NOT NULL "
                          "ORDER BY id DESC LIMIT 1", (who,)).fetchone()
    if row and time.time() - row["sent_at"] < PER_CALLER_SECONDS:
        return f"no alert: {who} was alerted less than 10 minutes ago"
    text = f"Urgent: {who} called at {datetime.fromtimestamp(at).strftime('%-I:%M %p')}, call back."
    headers = {"Title": f"{config.ASSISTANT_NAME}: urgent call", "Priority": "urgent", "Tags": "rotating_light"}
    if config.NTFY_TOKEN:
        headers["Authorization"] = f"Bearer {config.NTFY_TOKEN}"
    url = f"{config.NTFY_URL.rstrip('/')}/{config.NTFY_TOPIC}"
    try:
        r = (post or _post)(url, text, headers)
        ok = 200 <= r.status_code < 300
        proof = (r.text or "")[:300] if ok else f"{r.status_code} {(r.text or '')[:200]}"
    except Exception as e:
        ok, proof = False, f"{type(e).__name__}: {str(e)[:160]}"
    with db.connect() as con:
        con.execute("INSERT INTO alerts(call_id, caller_name, channel, text, sent_at, proof) VALUES (?, ?, 'ntfy', ?, ?, ?)",
                    (call_id, who, text, time.time() if ok else None, proof))
    log.info("ntfy alert for %s: %s", who, "sent" if ok else proof)
    return "alert sent" if ok else f"the alert didn't go: {proof}"
