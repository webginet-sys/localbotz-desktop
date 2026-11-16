"""Routines — scheduled prompts that run on their own (Milestone 5).

A routine runs a prompt on a schedule (daily time, every N minutes) or
when a webhook calls it, against a bot or a folder session. Each run is
written to ``run_log`` with start, end, result and tokens.

Unattended runs use permission mode "ask" (the same mode a user chat
uses) but nobody is there to answer an approval card, so the polling
loop denies any tool that waits for approval once and lets the run
finish — an unattended run never blocks forever on approval. (Agent's
``_run_one_tool`` records a "deny" as a denied step and feeds that back
to the model, so no change to agent.py was needed.)

No thread starts here on import or on Sidecar construction: the
coordinator calls ``start_scheduler(sidecar)`` from main().
"""

from __future__ import annotations

import hmac
import re
import secrets
import threading
import time

# -- bots.py contract (owned by the bots worker) -----------------------
#   license_limits(sidecar) -> {"bots", "routines", "read_only", "reason"}
#   BotsStore: get_or_create_bot_session(bot_id), due_checkins(now),
#              set_next_checkin(bot_id, ts)
#   next_checkin_after(schedule, now) -> int  (schedule is a string:
#              off/hourly/daily/weekdays/weekly)
#   LimitError
# If the import fails (bots.py missing), the fallback below keeps
# routines working with the documented free defaults (1 routine,
# not read-only) and bot targets report "target bot not found".
try:
    from bots import BotsStore, LimitError, license_limits, next_checkin_after
    _BOTS_AVAILABLE = True
except ImportError:
    _BOTS_AVAILABLE = False

    class LimitError(Exception):
        """Raised when a plan limit (or read-only) blocks a routine."""

    def license_limits(sidecar) -> dict:  # fallback: free plan, no token
        return {"bots": 2, "routines": 1, "read_only": False,
                "reason": "Free plan allows 1 routine."}

    def next_checkin_after(schedule: str, now: int) -> int:
        return int(now) + 24 * 3600

    class BotsStore:  # fallback: no bots exist yet
        def __init__(self, sidecar):
            self.sidecar = sidecar

        def get_or_create_bot_session(self, bot_id: str):
            return None

        def due_checkins(self, now: int) -> list:
            return []

        def set_next_checkin(self, bot_id: str, ts: int) -> None:
            return None


TRIGGER_TYPES = ("daily", "interval", "webhook")
TARGET_TYPES = ("bot", "session")
INTERVAL_MINUTES = (30, 60, 180, 360, 720, 1440)
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
POLL_INTERVAL = 2.0
RUN_TIMEOUT = 600  # 10 minutes, same as the agent's approval timeout
RESULT_LIMIT = 2000


def _notify(sidecar, kind: str, title: str, body: str = "") -> None:
    """Record a notification; never let it break the run itself."""
    try:
        from notifications import add_notification
    except Exception:
        return
    try:
        add_notification(sidecar, kind, title, body)
    except Exception:
        pass


def next_run_after(routine: dict, now: int) -> int:
    """Next scheduled run (unix seconds, local time). Webhook routines
    are never scheduled, so they return 0."""
    trigger = routine.get("trigger_type")
    if trigger == "daily":
        hh, mm = (routine.get("time") or "00:00").split(":")
        lt = time.localtime(now)
        candidate = int(time.mktime((lt.tm_year, lt.tm_mon, lt.tm_mday,
                                     int(hh), int(mm), 0, 0, 0, -1)))
        if candidate <= now:
            candidate += 86400
        return candidate
    if trigger == "interval":
        return int(now) + int(routine.get("interval_minutes") or 0) * 60
    return 0  # webhook


def _validate(prompt, trigger_type, target_type, target_id, time_str,
              interval_minutes) -> None:
    if not (prompt or "").strip():
        raise ValueError("A routine needs a prompt.")
    if trigger_type not in TRIGGER_TYPES:
        raise ValueError("Trigger must be daily, interval or webhook.")
    if target_type not in TARGET_TYPES:
        raise ValueError("Target must be a bot or a session.")
    if not (target_id or "").strip():
        raise ValueError("A routine needs a target bot or session.")
    if trigger_type == "daily" and not _TIME_RE.match(time_str or ""):
        raise ValueError("Time must be HH:MM, e.g. 08:00.")
    if trigger_type == "interval" and interval_minutes not in INTERVAL_MINUTES:
        raise ValueError("Interval must be 30, 60, 180, 360, 720 or 1440 minutes.")


class RoutinesStore:
    """Routines + run log, duck-typed on sidecar._connect()/_db_lock."""

    def __init__(self, sidecar):
        self.sidecar = sidecar
        self.init()

    def init(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS routines (
                    id TEXT PRIMARY KEY,
                    prompt TEXT NOT NULL,
                    trigger_type TEXT NOT NULL,
                    time TEXT,
                    interval_minutes INTEGER,
                    target_type TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    paused INTEGER NOT NULL DEFAULT 0,
                    webhook_secret TEXT NOT NULL DEFAULT '',
                    last_run_at INTEGER,
                    next_run_at INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS run_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    routine_id TEXT NOT NULL DEFAULT '',
                    bot_id TEXT NOT NULL DEFAULT '',
                    kind TEXT NOT NULL DEFAULT 'routine',
                    started_at INTEGER NOT NULL,
                    ended_at INTEGER,
                    status TEXT NOT NULL DEFAULT 'error',
                    result TEXT NOT NULL DEFAULT '',
                    tokens INTEGER NOT NULL DEFAULT 0
                );
                """
            )

    # -- rows -----------------------------------------------------------
    @staticmethod
    def _row_to_routine(row) -> dict:
        d = dict(row)
        d["paused"] = bool(d["paused"])
        return d

    @staticmethod
    def _row_to_run(row) -> dict:
        return dict(row)

    def _check_limits(self) -> None:
        limits = license_limits(self.sidecar)
        if limits.get("read_only"):
            raise LimitError(limits.get("reason") or
                             "Your plan is read-only — routines cannot be added.")
        limit = limits.get("routines")
        if limit is not None and len(self.list_routines()) >= limit:
            raise LimitError(limits.get("reason") or
                             f"Your plan allows {limit} routine(s).")

    # -- CRUD -----------------------------------------------------------
    def create_routine(self, prompt: str, trigger_type: str,
                       target_type: str, target_id: str, time_str: str | None = None,
                       interval_minutes: int | None = None, **kw) -> dict:
        # Accept `time=` too (callers may use the field name).
        if time_str is None and "time" in kw:
            time_str = kw["time"]
        _validate(prompt, trigger_type, target_type, target_id, time_str,
                  interval_minutes)
        self._check_limits()
        now = int(time.time())
        rid = "rtn_" + secrets.token_hex(8)
        routine = {
            "id": rid, "prompt": prompt.strip(), "trigger_type": trigger_type,
            "time": time_str if trigger_type == "daily" else None,
            "interval_minutes": (interval_minutes if trigger_type == "interval"
                                 else None),
            "target_type": target_type, "target_id": target_id.strip(),
            "paused": False, "webhook_secret": secrets.token_urlsafe(24),
            "last_run_at": None, "next_run_at": 0,
            "created_at": now, "updated_at": now,
        }
        routine["next_run_at"] = next_run_after(routine, now)
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "INSERT INTO routines (id, prompt, trigger_type, time, "
                "interval_minutes, target_type, target_id, paused, "
                "webhook_secret, last_run_at, next_run_at, created_at, "
                "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (rid, routine["prompt"], trigger_type, routine["time"],
                 routine["interval_minutes"], target_type,
                 routine["target_id"], 0, routine["webhook_secret"],
                 None, routine["next_run_at"], now, now))
        return routine

    def list_routines(self) -> list[dict]:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM routines ORDER BY created_at").fetchall()
        return [self._row_to_routine(r) for r in rows]

    def get_routine(self, routine_id: str) -> dict | None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            row = conn.execute("SELECT * FROM routines WHERE id = ?",
                               (routine_id,)).fetchone()
        return self._row_to_routine(row) if row else None

    def update_routine(self, routine_id: str, patch: dict) -> dict | None:
        current = self.get_routine(routine_id)
        if not current:
            return None
        merged = dict(current)
        for key in ("prompt", "trigger_type", "time", "interval_minutes",
                    "target_type", "target_id", "paused"):
            if key in patch:
                merged[key] = patch[key]
        _validate(merged["prompt"], merged["trigger_type"],
                  merged["target_type"], merged["target_id"],
                  merged.get("time"), merged.get("interval_minutes"))
        now = int(time.time())
        merged["next_run_at"] = next_run_after(merged, now)
        merged["updated_at"] = now
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "UPDATE routines SET prompt = ?, trigger_type = ?, time = ?, "
                "interval_minutes = ?, target_type = ?, target_id = ?, "
                "paused = ?, next_run_at = ?, updated_at = ? WHERE id = ?",
                (merged["prompt"].strip(), merged["trigger_type"],
                 merged["time"] if merged["trigger_type"] == "daily" else None,
                 merged["interval_minutes"]
                 if merged["trigger_type"] == "interval" else None,
                 merged["target_type"], merged["target_id"].strip(),
                 1 if merged["paused"] else 0, merged["next_run_at"], now,
                 routine_id))
        return self.get_routine(routine_id)

    def delete_routine(self, routine_id: str) -> bool:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            cur = conn.execute("DELETE FROM routines WHERE id = ?",
                               (routine_id,))
            return cur.rowcount > 0

    def set_paused(self, routine_id: str, paused: bool) -> dict | None:
        return self.update_routine(routine_id, {"paused": bool(paused)})

    def due_routines(self, now: int) -> list[dict]:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM routines WHERE paused = 0 "
                "AND trigger_type != 'webhook' AND next_run_at > 0 "
                "AND next_run_at <= ? ORDER BY next_run_at",
                (int(now),)).fetchall()
        return [self._row_to_routine(r) for r in rows]

    def _set_next_run(self, routine_id: str, next_run_at: int,
                      last_run_at: int) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "UPDATE routines SET next_run_at = ?, last_run_at = ?, "
                "updated_at = ? WHERE id = ?",
                (next_run_at, last_run_at, int(time.time()), routine_id))

    # -- run log --------------------------------------------------------
    def log_run(self, routine_id: str = "", bot_id: str = "",
                kind: str = "routine", started_at: int = 0,
                ended_at: int | None = None, status: str = "error",
                result: str = "", tokens: int = 0) -> dict:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            cur = conn.execute(
                "INSERT INTO run_log (routine_id, bot_id, kind, started_at, "
                "ended_at, status, result, tokens) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (routine_id, bot_id, kind, started_at, ended_at, status,
                 result[:RESULT_LIMIT], int(tokens)))
            row = conn.execute("SELECT * FROM run_log WHERE id = ?",
                               (cur.lastrowid,)).fetchone()
        return self._row_to_run(row)

    def list_runs(self, routine_id: str | None = None,
                  limit: int = 100) -> list[dict]:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            if routine_id is None:
                rows = conn.execute(
                    "SELECT * FROM run_log ORDER BY id DESC LIMIT ?",
                    (limit,)).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM run_log WHERE routine_id = ? "
                    "ORDER BY id DESC LIMIT ?", (routine_id, limit)).fetchall()
        return [self._row_to_run(r) for r in rows]

    # -- webhook --------------------------------------------------------
    def verify_webhook_token(self, routine_id: str, token: str) -> bool:
        routine = self.get_routine(routine_id)
        if not routine or not routine.get("webhook_secret") or not token:
            return False
        return hmac.compare_digest(routine["webhook_secret"], token)


def verify_webhook_token(sidecar, routine_id: str, token: str) -> bool:
    """Constant-time check of a webhook token against the stored secret.

    (Module-level form of RoutinesStore.verify_webhook_token — it needs
    the sidecar to read the stored secret, so the sidecar comes first.)
    """
    return RoutinesStore(sidecar).verify_webhook_token(routine_id, token)


# -- running ------------------------------------------------------------
def _run_and_log(sidecar, *, kind: str, routine_id: str, bot_id: str,
                 session_id: str, model: str, prompt: str,
                 poll_interval: float = POLL_INTERVAL,
                 timeout: float = RUN_TIMEOUT) -> dict:
    """Start a run, poll until it finishes, write the run_log row.

    Any tool that waits for approval is denied once — nobody is at the
    keyboard in an unattended run, and waiting would block forever
    (the agent waits up to 10 minutes per approval, then errors).
    """
    store = RoutinesStore(sidecar)
    started_at = int(time.time())
    manager = sidecar.run_manager()
    denied_note = ""
    try:
        # The run's message must already be in the session: the agent
        # builds its transcript from persisted messages.
        sidecar.add_message(session_id, "user", prompt)
        run = manager.start_run(session_id, prompt, model,
                                permission_mode="ask", max_steps=10)
        run_id = run["run_id"]
    except Exception as e:
        return store.log_run(routine_id, bot_id, kind, started_at,
                             int(time.time()), "error", str(e)[:RESULT_LIMIT], 0)
    denied = False
    state = None
    deadline = time.time() + timeout
    while time.time() < deadline:
        state = manager.get_run(run_id)
        if state is None:
            break
        if state["status"] == "waiting_approval":
            if not denied:
                try:
                    manager.approve(run_id, "deny")
                except Exception:
                    pass
                denied = True
            # Keep polling: the deny is fed back to the model, which
            # answers or asks for something else.
        elif state["status"] in ("done", "error", "stopped", "capped"):
            break
        time.sleep(poll_interval)
    else:
        state = manager.get_run(run_id)
    if state is None:
        return store.log_run(routine_id, bot_id, kind, started_at,
                             int(time.time()), "error",
                             "The run disappeared.", 0)
    if state["status"] not in ("done", "error", "stopped", "capped"):
        # Timed out without a terminal status: stop it, log an error.
        try:
            manager.stop(run_id)
        except Exception:
            pass
        state = manager.get_run(run_id) or state
        return store.log_run(routine_id, bot_id, kind, started_at,
                             int(time.time()), "error",
                             "The run timed out after 10 minutes.", 0)
    if denied:
        denied_note = "A tool needed approval and was refused. "
    if state["status"] == "error":
        status, result = "error", state.get("error") or "The run failed."
    elif state["status"] == "stopped":
        status, result = "stopped", state.get("final_reply") or "Stopped."
    else:  # done, or capped (bounded run finished; nobody can Continue it)
        status, result = "done", state.get("final_reply") or ""
    return store.log_run(routine_id, bot_id, kind, started_at,
                         int(time.time()), status,
                         (denied_note + result)[:RESULT_LIMIT],
                         int(state.get("tokens") or 0))


def _error_row(sidecar, *, kind, routine_id="", bot_id="", message) -> dict:
    now = int(time.time())
    return RoutinesStore(sidecar).log_run(
        routine_id, bot_id, kind, now, now, "error", message, 0)


def execute_routine(sidecar, routine: dict, poll_interval: float = POLL_INTERVAL,
                    timeout: float = RUN_TIMEOUT) -> dict:
    """Run one routine now and return its run_log row.

    Emits notifications for the real events: ``routine_fired`` when
    the run starts, ``routine_done`` / ``routine_failed`` when it
    finishes. A missing target fails before any run starts, so that
    failure is notified here too.
    """
    target_type = routine.get("target_type")
    target_id = routine.get("target_id") or ""
    prompt = (routine.get("prompt") or "").strip()
    title = f"Routine: {prompt[:80]}" if prompt else "Routine"
    if target_type == "bot":
        try:
            session = BotsStore(sidecar).get_or_create_bot_session(target_id)
        except Exception:
            session = None
        if not session:
            row = _error_row(sidecar, kind="routine",
                             routine_id=routine.get("id", ""),
                             message="target bot not found")
            _notify(sidecar, "routine_failed", title,
                    "The routine failed: target bot not found.")
            return row
        session_id = session["id"]
        model = session.get("model") or "app-default"
    elif target_type == "session":
        session = sidecar.get_session(target_id)
        if not session:
            row = _error_row(sidecar, kind="routine",
                             routine_id=routine.get("id", ""),
                             message="target session not found")
            _notify(sidecar, "routine_failed", title,
                    "The routine failed: target session not found.")
            return row
        session_id = session["id"]
        model = session.get("model") or "app-default"
    else:
        row = _error_row(sidecar, kind="routine",
                         routine_id=routine.get("id", ""),
                         message="routine has no valid target")
        _notify(sidecar, "routine_failed", title,
                "The routine failed: it has no valid target.")
        return row
    _notify(sidecar, "routine_fired", title, "The routine started.")
    row = _run_and_log(sidecar, kind="routine",
                       routine_id=routine.get("id", ""), bot_id="",
                       session_id=session_id, model=model,
                       prompt=routine.get("prompt") or "",
                       poll_interval=poll_interval, timeout=timeout)
    if row.get("status") in ("done", "capped"):
        _notify(sidecar, "routine_done", title,
                "The routine finished.")
    elif row.get("status") == "error":
        _notify(sidecar, "routine_failed", title,
                "The routine failed: "
                + (row.get("result") or "The run failed.")[:200])
    return row


def execute_checkin(sidecar, bot: dict, poll_interval: float = POLL_INTERVAL,
                    timeout: float = RUN_TIMEOUT) -> dict:
    """Run one bot's standing prompt (persona + instructions) and log it
    as a check-in. Same run-and-log core as execute_routine."""
    bot_id = bot.get("id") or ""
    try:
        session = BotsStore(sidecar).get_or_create_bot_session(bot_id)
    except Exception:
        session = None
    if not session:
        return _error_row(sidecar, kind="check-in", bot_id=bot_id,
                          message="target bot not found")
    prompt = "\n\n".join(p for p in (bot.get("persona") or "",
                                     bot.get("instructions") or "")
                         if p.strip())
    if not prompt.strip():
        return _error_row(sidecar, kind="check-in", bot_id=bot_id,
                          message="bot has no instructions")
    model = bot.get("model") or session.get("model") or "app-default"
    return _run_and_log(sidecar, kind="check-in", routine_id="",
                        bot_id=bot_id, session_id=session["id"],
                        model=model, prompt=prompt,
                        poll_interval=poll_interval, timeout=timeout)


def trigger_routine(sidecar, routine_id: str) -> threading.Thread:
    """Run a routine now in a daemon thread; returns immediately.
    Raises ValueError when the routine is missing or paused."""
    store = RoutinesStore(sidecar)
    routine = store.get_routine(routine_id)
    if not routine:
        raise ValueError("No such routine.")
    if routine.get("paused"):
        raise ValueError("That routine is paused.")
    thread = threading.Thread(target=execute_routine,
                              args=(sidecar, routine), daemon=True)
    thread.start()
    return thread


class Scheduler:
    """Ticks every 60s and runs whatever is due, once, in order."""

    def __init__(self, sidecar):
        self.sidecar = sidecar
        self.store = RoutinesStore(sidecar)
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._running: set[str] = set()
        self._guard = threading.Lock()

    def start(self) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._tick, daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)
            self._thread = None

    def _tick(self) -> None:
        while not self._stop.wait(60):
            try:
                self.run_due(int(time.time()))
            except Exception:
                pass  # a failed tick must not kill the scheduler

    def run_due(self, now: int, poll_interval: float = POLL_INTERVAL) -> None:
        """Run every due routine and due bot check-in once, then
        reschedule each — even one whose run failed, so a failing
        routine does not re-run on every tick."""
        for routine in self.store.due_routines(now):
            key = f"routine:{routine['id']}"
            with self._guard:
                if key in self._running:
                    continue
                self._running.add(key)
            try:
                execute_routine(self.sidecar, routine,
                                poll_interval=poll_interval)
            except Exception:
                pass
            finally:
                self.store._set_next_run(
                    routine["id"], next_run_after(routine, int(time.time())),
                    int(time.time()))
                with self._guard:
                    self._running.discard(key)
        if not _BOTS_AVAILABLE:
            return
        try:
            checkins = BotsStore(self.sidecar).due_checkins(now)
        except Exception:
            checkins = []
        for bot in checkins:
            bot_id = bot.get("id") or ""
            key = f"checkin:{bot_id}"
            with self._guard:
                if key in self._running:
                    continue
                self._running.add(key)
            try:
                execute_checkin(self.sidecar, bot,
                                poll_interval=poll_interval)
            except Exception:
                pass
            finally:
                try:
                    BotsStore(self.sidecar).set_next_checkin(
                        bot_id, next_checkin_after(
                            bot.get("check_in") or "off", int(time.time())))
                except Exception:
                    pass
                with self._guard:
                    self._running.discard(key)

    def catch_up(self, poll_interval: float = POLL_INTERVAL) -> None:
        """Run what was missed while the app was closed — exactly once
        per item, never a backlog. This is just run_due(now): a missed
        item has next_run_at in the past, so it runs once, and the
        reschedule moves its next run into the future, so a second
        call does not run it again. Call once at startup."""
        self.run_due(int(time.time()), poll_interval=poll_interval)


def start_scheduler(sidecar) -> Scheduler:
    """Create and start the scheduler. Called from main() — nothing in
    Sidecar.__init__ starts a thread."""
    scheduler = Scheduler(sidecar)
    scheduler.start()
    return scheduler
