"""Bots — standing agents with their own instructions, schedule and chats.

A bot is a row in the local ``bots`` table plus one session (its chats)
in the existing ``sessions``/``messages`` tables, linked by
``sessions.bot_id``. The bot's instructions reach the model as a
``system`` message stored first in that session: ``_build_transcript``
in agent.py passes system messages through in order, so no change to
the run loop was needed.

License limits come from the stored license token: the token was
already verified by the frontend when it was stored, so the payload
is only base64url-decoded here, never re-verified.
"""

from __future__ import annotations

import base64
import json
import secrets
import sqlite3
import time
from datetime import datetime, timedelta

AVATAR_SHAPES = ["robot", "circle", "square", "spark"]
AVATAR_COLOURS = ["teal", "blue", "green", "amber", "rose", "slate"]
AVATAR_ACCESSORIES = ["none", "glasses", "hat", "headphones", "bow"]

CHECK_INS = ["off", "hourly", "daily", "weekdays", "weekly"]

# What a user with no stored license gets (the Free plan).
FREE_LIMITS = {"bots": 2, "routines": 1}


class LimitError(ValueError):
    """Creating a bot is refused by the license (limit or read-only)."""


def _decode_payload(token: str) -> dict:
    """The license token's claims, decoded without verifying the
    signature (the frontend verified it when the token was stored).
    Returns {} when the token is not a readable JWT."""
    try:
        payload = token.split(".")[1]
        payload += "=" * (-len(payload) % 4)
        return json.loads(base64.urlsafe_b64decode(payload))
    except Exception:
        return {}


def license_limits(sidecar) -> dict:
    """{"bots": int|None, "routines": int|None, "read_only": bool,
    "reason": str}. None means unlimited. read_only is True once the
    token is expired or the offline grace period has passed."""
    now = int(time.time())
    stored = sidecar.read_token() or {}
    token = stored.get("token")
    if not token:
        return {"bots": FREE_LIMITS["bots"], "routines": FREE_LIMITS["routines"],
                "read_only": False, "reason": ""}
    claims = _decode_payload(token)
    limits = claims.get("limits") or {}
    bots = limits.get("bots", FREE_LIMITS["bots"])
    routines = limits.get("routines", FREE_LIMITS["routines"])
    exp = int(claims.get("exp") or 0)
    offline_until = int(claims.get("offline_until") or 0)
    if exp and now >= exp:
        return {"bots": bots, "routines": routines, "read_only": True,
                "reason": "Your license has expired. Sign in again to keep using LocalBotz."}
    if offline_until and now >= offline_until:
        return {"bots": bots, "routines": routines, "read_only": True,
                "reason": "LocalBotz has been offline too long. Connect to the internet and sign in again to keep using it."}
    return {"bots": bots, "routines": routines, "read_only": False, "reason": ""}


def next_checkin_after(schedule: str, now: int) -> int:
    """When a bot with this check-in schedule is next due, in local
    time. 0 means never (check-in off)."""
    if schedule == "off":
        return 0
    t = datetime.fromtimestamp(now)
    if schedule == "hourly":
        return int((t.replace(minute=0, second=0, microsecond=0)
                    + timedelta(hours=1)).timestamp())
    target = t.replace(hour=8, minute=0, second=0, microsecond=0)
    if schedule == "daily":
        if target <= t:
            target += timedelta(days=1)
        return int(target.timestamp())
    if schedule == "weekdays":
        while target <= t or target.weekday() >= 5:
            target += timedelta(days=1)
        return int(target.timestamp())
    if schedule == "weekly":
        while target <= t or target.weekday() != 0:
            target += timedelta(days=1)
        return int(target.timestamp())
    raise ValueError(f"Unknown check-in schedule '{schedule}'.")


def _system_text(bot: dict) -> str:
    def _sentence(text: str) -> str:
        return text.rstrip().rstrip(".") + "."
    parts = [f"You are {bot['name']}."]
    if bot.get("persona"):
        parts.append(f"Persona: {_sentence(bot['persona'])}")
    if bot.get("instructions"):
        parts.append(f"Instructions: {_sentence(bot['instructions'])}")
    return " ".join(parts)


class BotsStore:
    """Bots on top of a Sidecar (duck-typed: only _connect, _db_lock,
    create_session, add_message, get_session and read_token are used)."""

    def __init__(self, sidecar):
        self.sidecar = sidecar
        self._ready = False

    def init(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS bots (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    persona TEXT NOT NULL DEFAULT '',
                    instructions TEXT NOT NULL DEFAULT '',
                    avatar_shape TEXT NOT NULL DEFAULT 'robot',
                    avatar_colour TEXT NOT NULL DEFAULT 'teal',
                    avatar_accessory TEXT NOT NULL DEFAULT 'none',
                    description TEXT NOT NULL DEFAULT '',
                    check_in TEXT NOT NULL DEFAULT 'off',
                    model TEXT NOT NULL DEFAULT 'app-default',
                    next_check_in_at INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """)
        try:
            with self.sidecar._db_lock, self.sidecar._connect() as conn:
                conn.execute(
                    "ALTER TABLE sessions ADD COLUMN bot_id TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError as e:
            if "duplicate column" not in str(e).lower():
                raise
        self._ready = True

    def _ensure_init(self) -> None:
        if not self._ready:
            self.init()

    # -- validation ----------------------------------------------------
    @staticmethod
    def _validate(fields: dict) -> dict:
        out = {}
        if "name" in fields:
            name = str(fields["name"] or "").strip()
            if not name:
                raise ValueError("Give the bot a name.")
            if len(name) > 80:
                raise ValueError("The bot name must be 80 characters or less.")
            out["name"] = name
        for key in ("persona", "instructions", "description"):
            if key in fields:
                out[key] = str(fields[key] or "")
        if "avatar_shape" in fields:
            if fields["avatar_shape"] not in AVATAR_SHAPES:
                raise ValueError(
                    f"Unknown avatar shape '{fields['avatar_shape']}' — use one of: "
                    + ", ".join(AVATAR_SHAPES) + ".")
            out["avatar_shape"] = fields["avatar_shape"]
        if "avatar_colour" in fields:
            if fields["avatar_colour"] not in AVATAR_COLOURS:
                raise ValueError(
                    f"Unknown avatar colour '{fields['avatar_colour']}' — use one of: "
                    + ", ".join(AVATAR_COLOURS) + ".")
            out["avatar_colour"] = fields["avatar_colour"]
        if "avatar_accessory" in fields:
            if fields["avatar_accessory"] not in AVATAR_ACCESSORIES:
                raise ValueError(
                    f"Unknown avatar accessory '{fields['avatar_accessory']}' — use one of: "
                    + ", ".join(AVATAR_ACCESSORIES) + ".")
            out["avatar_accessory"] = fields["avatar_accessory"]
        if "check_in" in fields:
            if fields["check_in"] not in CHECK_INS:
                raise ValueError(
                    f"Unknown check-in '{fields['check_in']}' — use one of: "
                    + ", ".join(CHECK_INS) + ".")
            out["check_in"] = fields["check_in"]
        if "model" in fields:
            model = str(fields["model"] or "").strip() or "app-default"
            if len(model) > 128:
                raise ValueError("The model name must be 128 characters or less.")
            out["model"] = model
        return out

    @staticmethod
    def _row_to_bot(row) -> dict:
        return {
            "id": row["id"], "name": row["name"], "persona": row["persona"],
            "instructions": row["instructions"],
            "avatar_shape": row["avatar_shape"], "avatar_colour": row["avatar_colour"],
            "avatar_accessory": row["avatar_accessory"],
            "description": row["description"], "check_in": row["check_in"],
            "model": row["model"], "next_check_in_at": int(row["next_check_in_at"]),
            "created_at": int(row["created_at"]), "updated_at": int(row["updated_at"]),
        }

    def _count(self) -> int:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM bots").fetchone()[0]

    # -- CRUD ----------------------------------------------------------
    def create_bot(self, fields: dict) -> dict:
        self._ensure_init()
        clean = self._validate(fields)
        if "name" not in clean:
            raise ValueError("Give the bot a name.")
        limits = license_limits(self.sidecar)
        if limits["read_only"]:
            raise LimitError(limits["reason"])
        if limits["bots"] is not None and self._count() >= limits["bots"]:
            raise LimitError(
                f"You have used all {limits['bots']} bot slots on the Free plan. "
                "Upgrade to make more.")
        now = int(time.time())
        bot = {
            "id": "bot_" + secrets.token_hex(8),
            "name": clean["name"],
            "persona": clean.get("persona", ""),
            "instructions": clean.get("instructions", ""),
            "avatar_shape": clean.get("avatar_shape", "robot"),
            "avatar_colour": clean.get("avatar_colour", "teal"),
            "avatar_accessory": clean.get("avatar_accessory", "none"),
            "description": clean.get("description", ""),
            "check_in": clean.get("check_in", "off"),
            "model": clean.get("model", "app-default"),
            "next_check_in_at": 0,
            "created_at": now, "updated_at": now,
        }
        bot["next_check_in_at"] = next_checkin_after(bot["check_in"], now)
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "INSERT INTO bots (id, name, persona, instructions, avatar_shape, "
                "avatar_colour, avatar_accessory, description, check_in, model, "
                "next_check_in_at, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (bot["id"], bot["name"], bot["persona"], bot["instructions"],
                 bot["avatar_shape"], bot["avatar_colour"], bot["avatar_accessory"],
                 bot["description"], bot["check_in"], bot["model"],
                 bot["next_check_in_at"], bot["created_at"], bot["updated_at"]))
        return bot

    def list_bots(self) -> list[dict]:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM bots ORDER BY created_at, name").fetchall()
        return [self._row_to_bot(r) for r in rows]

    def get_bot(self, bot_id: str) -> dict | None:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            row = conn.execute("SELECT * FROM bots WHERE id = ?",
                               (bot_id,)).fetchone()
        return self._row_to_bot(row) if row else None

    def update_bot(self, bot_id: str, patch: dict) -> dict | None:
        self._ensure_init()
        bot = self.get_bot(bot_id)
        if not bot:
            return None
        clean = self._validate(patch)
        if "check_in" in clean and clean["check_in"] != bot["check_in"]:
            clean["next_check_in_at"] = next_checkin_after(
                clean["check_in"], int(time.time()))
        if not clean:
            return bot
        clean["updated_at"] = int(time.time())
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "UPDATE bots SET " + ", ".join(f"{k} = ?" for k in clean) +
                " WHERE id = ?", (*clean.values(), bot_id))
        updated = self.get_bot(bot_id)
        self._sync_system_message(updated)
        return updated

    def delete_bot(self, bot_id: str) -> bool:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            cur = conn.execute("DELETE FROM bots WHERE id = ?", (bot_id,))
            if cur.rowcount == 0:
                return False
            # The bot's sessions and their messages go with it. Run-log
            # rows (tool_log) are NOT deleted.
            conn.execute(
                "DELETE FROM messages WHERE session_id IN "
                "(SELECT id FROM sessions WHERE bot_id = ?)", (bot_id,))
            conn.execute("DELETE FROM sessions WHERE bot_id = ?", (bot_id,))
            return True

    # -- bot session + instructions ------------------------------------
    def _sync_system_message(self, bot: dict | None) -> None:
        """Make the bot session's first message the current system
        prompt. Updates it in place on edit, so it stays first."""
        if not bot:
            return
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            row = conn.execute(
                "SELECT id FROM sessions WHERE bot_id = ? ORDER BY created_at LIMIT 1",
                (bot["id"],)).fetchone()
            if not row:
                return
            session_id = row["id"]
            sys_row = conn.execute(
                "SELECT id FROM messages WHERE session_id = ? AND role = 'system' "
                "ORDER BY id LIMIT 1", (session_id,)).fetchone()
        text = _system_text(bot)
        if sys_row:
            with self.sidecar._db_lock, self.sidecar._connect() as conn:
                conn.execute("UPDATE messages SET content = ? WHERE id = ?",
                             (text, sys_row["id"]))
        else:
            self.sidecar.add_message(session_id, "system", text)

    def get_or_create_bot_session(self, bot_id: str) -> dict:
        self._ensure_init()
        bot = self.get_bot(bot_id)
        if not bot:
            raise ValueError("No such bot.")
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            row = conn.execute(
                "SELECT * FROM sessions WHERE bot_id = ? ORDER BY created_at LIMIT 1",
                (bot_id,)).fetchone()
        if row:
            self._sync_system_message(bot)
            return self.sidecar._row_to_session(row)
        session = self.sidecar.create_session(title=bot["name"], model=bot["model"])
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute("UPDATE sessions SET bot_id = ? WHERE id = ?",
                         (bot_id, session["id"]))
            row = conn.execute("SELECT * FROM sessions WHERE id = ?",
                               (session["id"],)).fetchone()
        self.sidecar.add_message(session["id"], "system", _system_text(bot))
        return self.sidecar._row_to_session(row)

    # -- check-ins -------------------------------------------------------
    def due_checkins(self, now: int) -> list[dict]:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM bots WHERE check_in != 'off' "
                "AND next_check_in_at > 0 AND next_check_in_at <= ? "
                "ORDER BY next_check_in_at", (int(now),)).fetchall()
        return [self._row_to_bot(r) for r in rows]

    def set_next_checkin(self, bot_id: str, ts: int) -> dict | None:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "UPDATE bots SET next_check_in_at = ?, updated_at = ? WHERE id = ?",
                (int(ts), int(time.time()), bot_id))
        return self.get_bot(bot_id)
