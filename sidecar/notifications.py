"""Notifications — the in-app notification centre (Milestone 7).

A tiny SQLite store other sidecar modules write to when something
real happens: a routine finished or failed, an update is available,
the license is about to expire, a run errored. Nothing here invents
events — every row comes from a real app event (see the hooks in
``routines.py`` and ``localbotz_sidecar.py``).

Kind -> sound-toggle mapping (Settings -> Notifications; the
frontend plays the sound, this module only records the row):
  routine_fired     -> routineFired  (a scheduled routine started)
  routine_done      -> done          (a routine finished)
  routine_failed    -> failed        (a routine failed)
  run_failed        -> failed        (an agent run errored)
  update_available  -> (no toggle; recorded silently, no sound)
  license_expiring  -> (no toggle; recorded silently, no sound)
  license_expired   -> (no toggle; recorded silently, no sound)
Quiet hours suppress sounds only; the list still records everything.

The update worker (and any other module) may import this defensively:
    try:
        from notifications import add_notification
    except Exception:
        add_notification = None
"""

from __future__ import annotations

import time

MAX_STORED = 200

# Kinds the centre knows about. Anything else is still stored, just
# with no sound toggle attached.
KINDS = (
    "routine_fired",
    "routine_done",
    "routine_failed",
    "run_failed",
    "update_available",
    "license_expiring",
    "license_expired",
)

# Which Settings -> Notifications sound toggle gates each kind's
# sound. Kinds absent here never play a sound.
KIND_TOGGLE = {
    "routine_fired": "routineFired",
    "routine_done": "done",
    "routine_failed": "failed",
    "run_failed": "failed",
}


class NotificationsStore:
    """Notifications, duck-typed on sidecar._connect()/_db_lock."""

    def __init__(self, sidecar):
        self.sidecar = sidecar
        self.init()

    def init(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS notifications (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    kind TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL DEFAULT '',
                    body TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    read INTEGER NOT NULL DEFAULT 0
                )
                """
            )

    def add(self, kind: str, title: str, body: str = "") -> dict:
        now = int(time.time())
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            cur = conn.execute(
                "INSERT INTO notifications (kind, title, body, created_at, "
                "read) VALUES (?, ?, ?, ?, 0)",
                (str(kind)[:64], str(title)[:200], str(body)[:1000], now))
            row = conn.execute("SELECT * FROM notifications WHERE id = ?",
                               (cur.lastrowid,)).fetchone()
            # Cap the table: keep the newest rows only.
            conn.execute(
                "DELETE FROM notifications WHERE id NOT IN "
                "(SELECT id FROM notifications ORDER BY id DESC LIMIT ?)",
                (MAX_STORED,))
        return dict(row)

    def list(self, limit: int = 100) -> list[dict]:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM notifications ORDER BY id DESC LIMIT ?",
                (max(1, min(limit, 500)),)).fetchall()
        return [dict(r) for r in rows]

    def unread_count(self) -> int:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            row = conn.execute(
                "SELECT COUNT(*) FROM notifications WHERE read = 0"
            ).fetchone()
        return int(row[0])

    def mark_read(self, notification_id: int) -> bool:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            cur = conn.execute(
                "UPDATE notifications SET read = 1 WHERE id = ?",
                (int(notification_id),))
            return cur.rowcount > 0

    def mark_all_read(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute("UPDATE notifications SET read = 1")

    def clear(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute("DELETE FROM notifications")


def add_notification(sidecar, kind: str, title: str, body: str = "",
                     dedupe_key: str | None = None) -> dict | None:
    """Record a notification and return its row.

    ``dedupe_key`` (e.g. ``"update:2.1.0"``) makes the call a no-op
    when the same key was already recorded — stored in the sidecar
    ``meta`` table, so a restart does not re-notify. Returns None
    when deduped.
    """
    if dedupe_key is not None:
        key = f"notif:{dedupe_key}"
        if sidecar._meta(key):
            return None
        row = NotificationsStore(sidecar).add(kind, title, body)
        sidecar._set_meta(key, str(row["id"]))
        return row
    return NotificationsStore(sidecar).add(kind, title, body)
