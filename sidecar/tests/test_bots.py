"""Bots backend tests — BotsStore, license limits, check-ins and the
bot-instructions transcript.

Run:  python3 -m pip install -r requirements-dev.txt && \
        python3 -m pytest sidecar/tests/test_bots.py -q
"""

import sys
import time
from datetime import datetime
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import jwt  # noqa: E402

from bots import (AVATAR_ACCESSORIES, AVATAR_COLOURS, AVATAR_SHAPES,  # noqa: E402
                  BotsStore, LimitError, license_limits, next_checkin_after)
from localbotz_sidecar import Sidecar  # noqa: E402

from signing_key_fixture import private_key_pem  # noqa: E402

_TEST_KEY = private_key_pem()  # ephemeral TEST-ONLY keypair, see fixture


def _mint_token(bots=None, routines=None, exp=None, offline_until=None):
    now = int(time.time())
    claims = {
        "sub": "user_test", "license_id": "lic_test", "plan": "pro",
        "limits": {"bots": bots, "routines": routines, "devices": 2},
        "iat": now - 60,
        "exp": exp if exp is not None else now + 30 * 86400,
        "offline_until": (offline_until if offline_until is not None
                          else now + 7 * 86400),
    }
    return jwt.encode(claims, _TEST_KEY, algorithm="EdDSA",
                      headers={"kid": "test-1"})


@pytest.fixture()
def store(tmp_path):
    sc = Sidecar(tmp_path, "http://127.0.0.1:9", "test")
    return BotsStore(sc)


@pytest.fixture()
def sc(store):
    return store.sidecar


def _bot(**over):
    fields = {"name": "Chief", "persona": "reliable, detail-oriented",
              "instructions": "Triage my inbox every morning.",
              "avatar_shape": "robot", "avatar_colour": "teal",
              "avatar_accessory": "glasses",
              "description": "My chief of staff.", "check_in": "daily",
              "model": "app-default"}
    fields.update(over)
    return fields


# -- CRUD + validation ---------------------------------------------------
def test_create_and_get(store):
    bot = store.create_bot(_bot())
    assert bot["id"].startswith("bot_")
    assert bot["name"] == "Chief" and bot["check_in"] == "daily"
    assert bot["next_check_in_at"] > 0
    assert store.get_bot(bot["id"])["name"] == "Chief"
    assert store.get_bot("bot_nope") is None
    assert [b["id"] for b in store.list_bots()] == [bot["id"]]


def test_create_defaults(store):
    bot = store.create_bot({"name": "Minimal"})
    assert bot["persona"] == "" and bot["instructions"] == ""
    assert bot["avatar_shape"] == "robot" and bot["avatar_colour"] == "teal"
    assert bot["avatar_accessory"] == "none"
    assert bot["check_in"] == "off" and bot["next_check_in_at"] == 0
    assert bot["model"] == "app-default"


def test_create_validation(store):
    with pytest.raises(ValueError, match="Give the bot a name"):
        store.create_bot({"name": "   "})
    with pytest.raises(ValueError, match="Give the bot a name"):
        store.create_bot({})
    with pytest.raises(ValueError, match="80 characters"):
        store.create_bot({"name": "x" * 81})
    with pytest.raises(ValueError, match="Unknown check-in"):
        store.create_bot(_bot(check_in="monthly"))
    with pytest.raises(ValueError, match="Unknown avatar shape"):
        store.create_bot(_bot(avatar_shape="triangle"))
    with pytest.raises(ValueError, match="Unknown avatar colour"):
        store.create_bot(_bot(avatar_colour="pink"))
    with pytest.raises(ValueError, match="Unknown avatar accessory"):
        store.create_bot(_bot(avatar_accessory="crown"))
    with pytest.raises(ValueError, match="128 characters"):
        store.create_bot(_bot(model="m" * 129))
    assert store.list_bots() == []


def test_avatar_constants():
    assert AVATAR_SHAPES == ["robot", "circle", "square", "spark"]
    assert AVATAR_COLOURS == ["teal", "blue", "green", "amber", "rose", "slate"]
    assert AVATAR_ACCESSORIES == ["none", "glasses", "hat", "headphones", "bow"]


def test_update_and_validation(store):
    bot = store.create_bot(_bot())
    updated = store.update_bot(bot["id"], {"name": "Chief 2",
                                            "avatar_colour": "blue",
                                            "model": "qwen2.5:7b"})
    assert updated["name"] == "Chief 2" and updated["avatar_colour"] == "blue"
    assert updated["model"] == "qwen2.5:7b"
    assert updated["updated_at"] >= bot["updated_at"]
    with pytest.raises(ValueError, match="80 characters"):
        store.update_bot(bot["id"], {"name": "x" * 81})
    with pytest.raises(ValueError, match="Unknown check-in"):
        store.update_bot(bot["id"], {"check_in": "never"})
    assert store.update_bot("bot_nope", {"name": "Ghost"}) is None
    # Empty patch is a no-op, not an error.
    assert store.update_bot(bot["id"], {})["name"] == "Chief 2"


def test_update_checkin_recomputes_next(store):
    bot = store.create_bot(_bot(check_in="off"))
    assert bot["next_check_in_at"] == 0
    updated = store.update_bot(bot["id"], {"check_in": "hourly"})
    assert updated["next_check_in_at"] > int(time.time())


def test_init_is_idempotent(store):
    store.init()
    store.init()
    bot = store.create_bot(_bot())
    assert store.get_bot(bot["id"]) is not None


# -- license limits --------------------------------------------------------
def test_free_limit_refuses_third_bot(store):
    store.create_bot(_bot(name="One"))
    store.create_bot(_bot(name="Two"))
    with pytest.raises(LimitError, match="You have used all 2 bot slots on the Free plan. Upgrade to make more."):
        store.create_bot(_bot(name="Three"))
    assert len(store.list_bots()) == 2


def test_update_does_not_count_against_limit(store):
    first = store.create_bot(_bot(name="One"))
    store.create_bot(_bot(name="Two"))
    updated = store.update_bot(first["id"], {"name": "One, renamed"})
    assert updated["name"] == "One, renamed"


def test_unlimited_with_token_bots_none(store, sc):
    sc.store_token(_mint_token(bots=None, routines=None))
    limits = license_limits(sc)
    assert limits == {"bots": None, "routines": None,
                      "read_only": False, "reason": ""}
    for i in range(5):
        store.create_bot(_bot(name=f"Bot {i}"))
    assert len(store.list_bots()) == 5


def test_limited_token_enforced(store, sc):
    sc.store_token(_mint_token(bots=1, routines=1))
    store.create_bot(_bot(name="One"))
    with pytest.raises(LimitError, match="You have used all 1 bot slots"):
        store.create_bot(_bot(name="Two"))


def test_read_only_when_token_expired(store, sc):
    sc.store_token(_mint_token(bots=None, exp=int(time.time()) - 10))
    limits = license_limits(sc)
    assert limits["read_only"] is True and limits["reason"]
    with pytest.raises(LimitError, match="expired"):
        store.create_bot(_bot(name="Too late"))


def test_read_only_when_offline_grace_passed(store, sc):
    sc.store_token(_mint_token(bots=None, offline_until=int(time.time()) - 10))
    assert license_limits(sc)["read_only"] is True
    with pytest.raises(LimitError):
        store.create_bot(_bot(name="Too late"))


def test_no_token_is_free_limits(sc):
    assert license_limits(sc) == {"bots": 2, "routines": 1,
                                  "read_only": False, "reason": ""}


# -- delete ------------------------------------------------------------------
def test_delete_removes_bot_session_but_not_run_log(store, sc):
    bot = store.create_bot(_bot())
    session = store.get_or_create_bot_session(bot["id"])
    sc.add_message(session["id"], "user", "hello")
    with sc._db_lock, sc._connect() as conn:
        conn.execute(
            "INSERT INTO tool_log (ts, session_id, run_id, tool, target, allowed) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (int(time.time()), session["id"], "run_x", "read_file", "notes.txt", 1))
    assert store.delete_bot(bot["id"]) is True
    assert store.get_bot(bot["id"]) is None
    assert sc.get_session(session["id"]) is None
    with sc._db_lock, sc._connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM messages WHERE session_id = ?",
                            (session["id"],)).fetchone()[0] == 0
        # Run-log rows are NOT deleted.
        assert conn.execute("SELECT COUNT(*) FROM tool_log WHERE run_id = 'run_x'"
                            ).fetchone()[0] == 1
    assert store.delete_bot(bot["id"]) is False


# -- bot session + instructions ----------------------------------------------
def test_get_or_create_bot_session_is_idempotent(store):
    bot = store.create_bot(_bot())
    first = store.get_or_create_bot_session(bot["id"])
    second = store.get_or_create_bot_session(bot["id"])
    assert first["id"] == second["id"]
    assert first["title"] == "Chief" and first["model"] == "app-default"


def test_get_or_create_unknown_bot(store):
    with pytest.raises(ValueError, match="No such bot"):
        store.get_or_create_bot_session("bot_nope")


def test_bot_run_transcript_starts_with_instructions(store, sc):
    bot = store.create_bot(_bot())
    session = store.get_or_create_bot_session(bot["id"])
    sc.add_message(session["id"], "user", "What is on my calendar?")
    run = {"run_id": "run_test", "session_id": session["id"],
           "model": "app-default", "transcript": []}
    sc.run_manager()._build_transcript(run)
    assert run["transcript"][0]["role"] == "system"
    assert run["transcript"][0]["content"] == (
        "You are Chief. Persona: reliable, detail-oriented. "
        "Instructions: Triage my inbox every morning.")
    assert run["transcript"][1] == {"role": "user", "content": "What is on my calendar?"}


def test_normal_session_run_is_unaffected(store, sc):
    session = sc.create_session(title="Plain chat")
    sc.add_message(session["id"], "user", "Hello there")
    run = {"run_id": "run_test", "session_id": session["id"],
           "model": "app-default", "transcript": []}
    sc.run_manager()._build_transcript(run)
    assert run["transcript"] == [{"role": "user", "content": "Hello there"}]


def test_editing_bot_updates_system_message_in_place(store, sc):
    bot = store.create_bot(_bot())
    session = store.get_or_create_bot_session(bot["id"])
    sc.add_message(session["id"], "user", "first question")
    store.update_bot(bot["id"], {"instructions": "Watch my calendar instead."})
    with sc._db_lock, sc._connect() as conn:
        rows = conn.execute(
            "SELECT id, role, content FROM messages WHERE session_id = ? ORDER BY id",
            (session["id"],)).fetchall()
    assert rows[0]["role"] == "system"
    assert rows[0]["content"] == (
        "You are Chief. Persona: reliable, detail-oriented. "
        "Instructions: Watch my calendar instead.")
    assert rows[1]["role"] == "user"


# -- check-ins -----------------------------------------------------------------
def _ts(year, month, day, hour, minute=0):
    return int(datetime(year, month, day, hour, minute).timestamp())


def test_next_checkin_after():
    # 2026-11-15 is a Sunday.
    assert next_checkin_after("off", _ts(2026, 11, 15, 10, 30)) == 0
    assert next_checkin_after("hourly", _ts(2026, 11, 15, 10, 30)) == _ts(2026, 11, 15, 11)
    assert next_checkin_after("hourly", _ts(2026, 11, 15, 10, 0)) == _ts(2026, 11, 15, 11)
    assert next_checkin_after("daily", _ts(2026, 11, 15, 10, 30)) == _ts(2026, 11, 16, 8)
    assert next_checkin_after("daily", _ts(2026, 11, 15, 7, 0)) == _ts(2026, 11, 15, 8)
    assert next_checkin_after("daily", _ts(2026, 11, 15, 8, 0)) == _ts(2026, 11, 16, 8)
    # Sunday -> Monday 08:00.
    assert next_checkin_after("weekdays", _ts(2026, 11, 15, 10, 30)) == _ts(2026, 11, 16, 8)
    # Friday 10:30 -> Monday 08:00 (2026-11-20 is a Friday).
    assert next_checkin_after("weekdays", _ts(2026, 11, 20, 10, 30)) == _ts(2026, 11, 23, 8)
    # Friday 07:00 -> Friday 08:00.
    assert next_checkin_after("weekdays", _ts(2026, 11, 20, 7, 0)) == _ts(2026, 11, 20, 8)
    # Weekly is always next Monday 08:00.
    assert next_checkin_after("weekly", _ts(2026, 11, 15, 10, 30)) == _ts(2026, 11, 16, 8)
    assert next_checkin_after("weekly", _ts(2026, 11, 16, 7, 0)) == _ts(2026, 11, 16, 8)
    assert next_checkin_after("weekly", _ts(2026, 11, 16, 9, 0)) == _ts(2026, 11, 23, 8)
    with pytest.raises(ValueError, match="Unknown check-in"):
        next_checkin_after("monthly", _ts(2026, 11, 15, 10, 30))


def test_due_checkins_and_set_next(store, sc):
    sc.store_token(_mint_token(bots=None, routines=None))
    now = int(time.time())
    due = store.create_bot(_bot(name="Due", check_in="daily"))
    future = store.create_bot(_bot(name="Future", check_in="daily"))
    off = store.create_bot(_bot(name="Off", check_in="off"))
    store.set_next_checkin(due["id"], now - 60)
    store.set_next_checkin(future["id"], now + 3600)
    store.set_next_checkin(off["id"], now - 60)
    found = store.due_checkins(now)
    assert [b["id"] for b in found] == [due["id"]]
    store.set_next_checkin(due["id"], now + 3600)
    assert store.due_checkins(now) == []
    assert store.set_next_checkin("bot_nope", now) is None


def test_bot_system_message_survives_long_chat(store, sc):
    """The bot's standing instructions stay in the transcript even
    after the 20-message window (agent._build_transcript keeps system
    messages first)."""
    import agent as agent_mod

    bot = store.create_bot(_bot())
    session = store.get_or_create_bot_session(bot["id"])
    for i in range(25):
        sc.add_message(session["id"], "user" if i % 2 == 0 else "assistant",
                       f"message {i}")
    run = {"session_id": session["id"], "model": "ollama:qwen2.5:0.5b"}
    agent_mod.RunManager(sc)._build_transcript(run)
    systems = [m for m in run["transcript"] if m["role"] == "system"]
    assert systems, "bot instructions missing from transcript"
    assert "Triage my inbox every morning." in systems[0]["content"]
    assert len(run["transcript"]) == 1 + 20  # system + last 20


def test_normal_session_transcript_unchanged(store, sc):
    """A non-bot session has no system message injected by the bot
    path, and the transcript is still the last 20 messages."""
    import agent as agent_mod

    session = sc.create_session(title="plain")
    for i in range(25):
        sc.add_message(session["id"], "user" if i % 2 == 0 else "assistant",
                       f"message {i}")
    run = {"session_id": session["id"], "model": "ollama:qwen2.5:0.5b"}
    agent_mod.RunManager(sc)._build_transcript(run)
    assert not [m for m in run["transcript"] if m["role"] == "system"]
    assert len(run["transcript"]) == 20
    assert run["transcript"][0]["content"] == "message 5"
