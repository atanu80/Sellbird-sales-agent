"""Today's counts are counts, not the length of a capped list.

Today read the Outbox as a list of at most 200 rows and reported its length,
so 264 drafts showed as "200 waiting on you" while Pipeline said 264.
"""

import asyncio
import sqlite3

from sellbird.state import StateManager
from tests.test_dashboard_signals import client  # noqa: F401  (fixture)
from tests.test_outbox_native import _now_iso


def _fill(db_path, status, n, prefix):
    db = sqlite3.connect(db_path)
    with db:   # commits; close() below lets Windows delete the temp database
        db.executemany(
            "INSERT INTO outbox (id, prospect_id, kind, step, to_email, subject, body, status, send_at) "
            "VALUES (?, ?, 'sequence', 1, ?, 's', 'b', ?, ?)",
            [(f"{prefix}{i}", f"p{prefix}{i}", f"{prefix}{i}@example.com", status, _now_iso())
             for i in range(n)])
    db.close()


def test_today_counts_every_draft_past_200(client):
    asyncio.run(StateManager(str(client.db_path)).init_db())
    _fill(client.db_path, "pending_review", 264, "d")
    _fill(client.db_path, "approved", 203, "a")

    data = client.get("/api/today").json()
    assert data["stats"]["outbox_pending"] == 264
    assert data["stats"]["outbox_approved"] == 203
    [card] = [i for i in data["items"] if i["key"] == "outbox"]
    assert card["title"].startswith("264 emails")
