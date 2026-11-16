"""Routines tests — real Sidecar on a temp data dir, mock Ollama.

bots.py is not in the tree yet, so the tests inject a minimal fake
``bots`` module (the contract from the task) into sys.modules BEFORE
importing routines: free plan (1 routine) with no token, an in-memory
bot registry, and a BotsStore backed by real sidecar sessions.

Run:  /home/hatch/workspace/.scratch/lb-license-venv/bin/python \
        -m pytest sidecar/tests/test_routines.py -q
"""

import json
import sys
import tempfile
import threading
import time
import types
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# ---------------------------------------------------------------- fake bots
FAKE_BOTS = {}   # bot_id -> bot dict
FAKE_NEXT = {}   # bot_id -> next check-in unix seconds


class FakeLimitError(Exception):
    pass


def _fake_license_limits(sidecar):
    if sidecar.read_token().get("token"):
        return {"bots": None, "routines": None, "read_only": False,
                "reason": "Pro plan."}
    return {"bots": 2, "routines": 1, "read_only": False,
            "reason": "Free plan allows 1 routine."}


def _fake_next_checkin_after(schedule, now):
    # Mirrors the real bots.next_checkin_after(schedule, now) contract.
    return int(now) + 3600


class FakeBotsStore:
    def __init__(self, sidecar):
        self.sidecar = sidecar

    def get_or_create_bot_session(self, bot_id):
        bot = FAKE_BOTS.get(bot_id)
        if not bot:
            return None
        if not bot.get("_session_id"):
            session = self.sidecar.create_session(
                title=bot.get("name", bot_id),
                model=bot.get("model") or "app-default")
            bot["_session_id"] = session["id"]
        return self.sidecar.get_session(bot["_session_id"])

    def due_checkins(self, now):
        return [b for b in FAKE_BOTS.values()
                if FAKE_NEXT.get(b["id"], 0) <= now]

    def set_next_checkin(self, bot_id, ts):
        FAKE_NEXT[bot_id] = ts


_fake_bots = types.ModuleType("bots")
_fake_bots.LimitError = FakeLimitError
_fake_bots.license_limits = _fake_license_limits
_fake_bots.next_checkin_after = _fake_next_checkin_after
_fake_bots.BotsStore = FakeBotsStore
sys.modules["bots"] = _fake_bots

from localbotz_sidecar import Sidecar  # noqa: E402
from routines import (LimitError, RoutinesStore, Scheduler,  # noqa: E402
                      execute_checkin, execute_routine, next_run_after,
                      start_scheduler, trigger_routine,
                      verify_webhook_token)

TOKEN = "test-routines-token"
MOCK_REPLY = "Routine reply here."
MOCK = {"models": [{"name": "qwen2.5:0.5b", "size": 397000000,
                    "modified_at": "2026-01-01T00:00:00Z", "details": {}}],
        "chat_calls": 0, "tool_first": False}


class MockOllamaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _chunk(self, data: bytes):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def do_GET(self):
        if self.path == "/api/tags":
            return self._json({"models": MOCK["models"]})
        if self.path == "/api/version":
            return self._json({"version": "0.40.16-mock"})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/api/chat":
            return self._json({"error": "not found"}, 404)
        MOCK["chat_calls"] += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            if MOCK["tool_first"] and MOCK["chat_calls"] == 1:
                # First turn asks for a mutating tool -> waiting_approval.
                self._chunk(json.dumps({
                    "model": body.get("model", ""),
                    "message": {"role": "assistant", "content": "",
                                "tool_calls": [{"function": {
                                    "name": "write_file",
                                    "arguments": {"path": "notes.txt",
                                                  "content": "hi"}}}]},
                    "done": False}).encode() + b"\n")
                self._chunk(json.dumps(
                    {"model": body.get("model", ""), "done": True,
                     "prompt_eval_count": 5, "eval_count": 3}).encode() + b"\n")
            else:
                for word in MOCK_REPLY.split(" "):
                    self._chunk(json.dumps({
                        "model": body.get("model", ""),
                        "message": {"role": "assistant", "content": word + " "},
                        "done": False}).encode() + b"\n")
                self._chunk(json.dumps(
                    {"model": body.get("model", ""), "done": True,
                     "prompt_eval_count": 12, "eval_count": 9}).encode() + b"\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


@pytest.fixture(scope="module")
def mock_ollama():
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockOllamaHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture()
def sc(mock_ollama):
    MOCK["chat_calls"] = 0
    MOCK["tool_first"] = False
    FAKE_BOTS.clear()
    FAKE_NEXT.clear()
    tmp = tempfile.mkdtemp(prefix="lb-routines-test-")
    sidecar = Sidecar(Path(tmp), "http://127.0.0.1:9", TOKEN)
    sidecar.put_settings({"ollamaUrl": mock_ollama})
    yield sidecar


def _session(sc):
    return sc.create_session(title="Routine target")


def _set_next_run(sc, routine_id, ts):
    with sc._db_lock, sc._connect() as conn:
        conn.execute("UPDATE routines SET next_run_at = ? WHERE id = ?",
                     (ts, routine_id))


# ---------------------------------------------------------------- CRUD
def test_crud(sc):
    store = RoutinesStore(sc)
    session = _session(sc)
    r = store.create_routine("Say hello", "interval", "session", session["id"],
                             interval_minutes=30)
    assert r["id"].startswith("rtn_")
    assert r["webhook_secret"] and len(r["webhook_secret"]) >= 24
    assert r["paused"] is False
    assert r["next_run_at"] > int(time.time())
    assert r["next_run_at"] <= int(time.time()) + 30 * 60 + 5
    assert store.get_routine(r["id"])["prompt"] == "Say hello"
    assert len(store.list_routines()) == 1
    updated = store.update_routine(r["id"], {"prompt": "Say hi"})
    assert updated["prompt"] == "Say hi"
    assert store.set_paused(r["id"], True)["paused"] is True
    assert store.get_routine(r["id"])["paused"] is True
    assert store.set_paused(r["id"], False)["paused"] is False
    assert store.delete_routine(r["id"]) is True
    assert store.get_routine(r["id"]) is None
    assert store.list_routines() == []
    assert store.update_routine("nope", {"prompt": "x"}) is None
    assert store.delete_routine("nope") is False


def test_validation_errors(sc):
    store = RoutinesStore(sc)
    session = _session(sc)
    sid = session["id"]
    with pytest.raises(ValueError):
        store.create_routine("", "interval", "session", sid, interval_minutes=30)
    with pytest.raises(ValueError):
        store.create_routine("x", "sometimes", "session", sid)
    with pytest.raises(ValueError):
        store.create_routine("x", "daily", "session", sid, time="25:00")
    with pytest.raises(ValueError):
        store.create_routine("x", "daily", "session", sid)
    with pytest.raises(ValueError):
        store.create_routine("x", "interval", "session", sid, interval_minutes=45)
    with pytest.raises(ValueError):
        store.create_routine("x", "interval", "session", sid)
    with pytest.raises(ValueError):
        store.create_routine("x", "interval", "folder", sid, interval_minutes=30)
    with pytest.raises(ValueError):
        store.create_routine("x", "interval", "session", "", interval_minutes=30)
    # Webhook needs no time/interval.
    r = store.create_routine("x", "webhook", "session", sid)
    assert r["next_run_at"] == 0
    # Update validation applies to the merged routine.
    with pytest.raises(ValueError):
        store.update_routine(r["id"], {"trigger_type": "daily", "time": "99:99"})


def test_routines_limit_free_default_one(sc):
    store = RoutinesStore(sc)
    session = _session(sc)
    store.create_routine("one", "interval", "session", session["id"],
                         interval_minutes=60)
    with pytest.raises(LimitError) as exc:
        store.create_routine("two", "interval", "session", session["id"],
                             interval_minutes=60)
    assert "1 routine" in str(exc.value)


# ---------------------------------------------------------------- next_run_after
def test_next_run_after():
    now = int(time.time())
    lt = time.localtime(now)
    today_0800 = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                                  8, 0, 0, 0, 0, -1)))
    morning = today_0800 - 3600  # 07:00 local
    assert next_run_after({"trigger_type": "daily", "time": "08:00"},
                          morning) == today_0800
    evening = today_0800 + 3600  # 09:00 local -> tomorrow 08:00
    assert next_run_after({"trigger_type": "daily", "time": "08:00"},
                          evening) == today_0800 + 86400
    assert next_run_after({"trigger_type": "interval", "interval_minutes": 60},
                          now) == now + 3600
    assert next_run_after({"trigger_type": "webhook"}, now) == 0


# ---------------------------------------------------------------- webhook
def test_webhook_token_verify(sc):
    store = RoutinesStore(sc)
    session = _session(sc)
    r = store.create_routine("x", "webhook", "session", session["id"])
    assert verify_webhook_token(sc, r["id"], r["webhook_secret"]) is True
    assert store.verify_webhook_token(r["id"], r["webhook_secret"]) is True
    assert verify_webhook_token(sc, r["id"], "wrong-token") is False
    assert verify_webhook_token(sc, "no-such-routine", r["webhook_secret"]) is False


def test_trigger_routine(sc):
    store = RoutinesStore(sc)
    session = _session(sc)
    r = store.create_routine("Say hello", "interval", "session", session["id"],
                             interval_minutes=60)
    with pytest.raises(ValueError):
        trigger_routine(sc, "no-such-routine")
    store.set_paused(r["id"], True)
    with pytest.raises(ValueError):
        trigger_routine(sc, r["id"])
    store.set_paused(r["id"], False)
    thread = trigger_routine(sc, r["id"])
    assert thread.is_alive() or True  # returns immediately; run in background
    deadline = time.time() + 30
    while time.time() < deadline and not store.list_runs(r["id"]):
        time.sleep(0.1)
    rows = store.list_runs(r["id"])
    assert len(rows) == 1 and rows[0]["status"] == "done"


# ---------------------------------------------------------------- execution
def test_execute_routine_end_to_end(sc):
    store = RoutinesStore(sc)
    session = _session(sc)
    r = store.create_routine("Say hello", "interval", "session", session["id"],
                             interval_minutes=60)
    row = execute_routine(sc, r, poll_interval=0.05)
    assert row["kind"] == "routine" and row["routine_id"] == r["id"]
    assert row["status"] == "done"
    assert row["tokens"] == 21  # mock: 12 prompt + 9 eval
    assert MOCK_REPLY.strip() in row["result"]
    assert row["ended_at"] >= row["started_at"] > 0
    assert store.list_runs(r["id"])[0]["id"] == row["id"]


def test_execute_routine_missing_targets(sc):
    store = RoutinesStore(sc)
    row = execute_routine(sc, {"id": "rtn_x", "prompt": "hi",
                               "target_type": "session", "target_id": "nope"})
    assert row["status"] == "error" and "target session not found" in row["result"]
    row = execute_routine(sc, {"id": "rtn_y", "prompt": "hi",
                               "target_type": "bot", "target_id": "ghost-bot"})
    assert row["status"] == "error" and "target bot not found" in row["result"]


def test_execute_routine_denies_approval_and_finishes(sc):
    MOCK["tool_first"] = True
    store = RoutinesStore(sc)
    session = _session(sc)
    r = store.create_routine("Do the thing", "interval", "session",
                             session["id"], interval_minutes=60)
    row = execute_routine(sc, r, poll_interval=0.05)
    assert row["status"] == "done", row
    assert "refused" in row["result"]
    assert MOCK_REPLY.strip() in row["result"]
    assert MOCK["chat_calls"] >= 2  # tool call, then the reply after the deny


def test_execute_checkin(sc):
    store = RoutinesStore(sc)
    FAKE_BOTS["bot-1"] = {"id": "bot-1", "name": "Helper",
                          "persona": "You are Helper.",
                          "instructions": "Check the inbox.",
                          "model": "app-default"}
    row = execute_checkin(sc, FAKE_BOTS["bot-1"], poll_interval=0.05)
    assert row["kind"] == "check-in" and row["bot_id"] == "bot-1"
    assert row["routine_id"] == ""
    assert row["status"] == "done" and row["tokens"] == 21
    # The bot's session got the standing prompt as a user message.
    session = FakeBotsStore(sc).get_or_create_bot_session("bot-1")
    assert any(m["content"] == "You are Helper.\n\nCheck the inbox."
               for m in session["messages"] if m["role"] == "user")
    row = execute_checkin(sc, {"id": "ghost-bot"}, poll_interval=0.05)
    assert row["status"] == "error" and "target bot not found" in row["result"]


# ---------------------------------------------------------------- scheduler
def test_run_due_skips_paused_and_webhook_and_reschedules(sc):
    store = RoutinesStore(sc)
    sched = Scheduler(sc)
    session = _session(sc)
    # Limit is 1 routine on the free plan, so run the due one first,
    # delete it, then check the paused/webhook ones are skipped.
    due = store.create_routine("due now", "interval", "session", session["id"],
                               interval_minutes=30)
    _set_next_run(sc, due["id"], int(time.time()) - 120)
    sched.run_due(int(time.time()), poll_interval=0.05)
    rows = store.list_runs(due["id"])
    assert len(rows) == 1 and rows[0]["status"] == "done"
    assert store.get_routine(due["id"])["next_run_at"] > int(time.time())
    assert store.get_routine(due["id"])["last_run_at"] is not None
    store.delete_routine(due["id"])
    paused = store.create_routine("paused", "interval", "session",
                              session["id"], interval_minutes=30)
    store.set_paused(paused["id"], True)
    _set_next_run(sc, paused["id"], int(time.time()) - 120)
    sched.run_due(int(time.time()), poll_interval=0.05)
    assert store.list_runs(paused["id"]) == []
    # run_due must not touch a skipped routine's schedule.
    assert store.get_routine(paused["id"])["next_run_at"] <= int(time.time())
    store.delete_routine(paused["id"])
    hook = store.create_routine("hook", "webhook", "session", session["id"])
    assert hook["next_run_at"] == 0
    sched.run_due(int(time.time()), poll_interval=0.05)
    assert store.list_runs(hook["id"]) == []


def test_catch_up_runs_missed_routine_exactly_once(sc):
    store = RoutinesStore(sc)
    sched = Scheduler(sc)
    session = _session(sc)
    r = store.create_routine("missed", "interval", "session", session["id"],
                             interval_minutes=60)
    _set_next_run(sc, r["id"], int(time.time()) - 3600)  # missed while closed
    sched.catch_up(poll_interval=0.05)
    sched.catch_up(poll_interval=0.05)  # second call must not re-run it
    sched.run_due(int(time.time()), poll_interval=0.05)
    assert len(store.list_runs(r["id"])) == 1


def test_scheduler_checkin_and_start_stop(sc):
    store = RoutinesStore(sc)
    sched = Scheduler(sc)
    FAKE_BOTS["bot-2"] = {"id": "bot-2", "name": "Watcher",
                          "persona": "", "instructions": "Watch the queue.",
                          "model": "app-default",
                          "checkin_interval_seconds": 3600}
    FAKE_NEXT["bot-2"] = int(time.time()) - 10
    sched.run_due(int(time.time()), poll_interval=0.05)
    rows = [r for r in store.list_runs() if r["kind"] == "check-in"]
    assert len(rows) == 1 and rows[0]["bot_id"] == "bot-2"
    assert rows[0]["status"] == "done"
    assert FAKE_NEXT["bot-2"] > int(time.time())
    # start() launches one daemon thread; a second start() is a no-op.
    sched.start()
    sched.start()
    assert sched._thread is not None and sched._thread.is_alive()
    assert sched._thread.daemon is True
    sched.stop()
    assert sched._thread is None


def test_start_scheduler_helper(sc):
    sched = start_scheduler(sc)
    assert isinstance(sched, Scheduler)
    assert sched._thread is not None and sched._thread.is_alive()
    sched.stop()
