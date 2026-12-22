#!/usr/bin/env python3
"""LocalBotz sidecar — local services for the Tauri desktop app.

Runs on 127.0.0.1 only, behind a per-launch bearer token (env
``LOCALBOTZ_SIDECAR_TOKEN``; generated and printed on start when unset).

What it does, all on the PC:
  * device fingerprint — SHA-256 of stable hardware/OS IDs + a random
    install ID. Raw IDs never leave the PC; only the hash is ever sent.
  * license token storage — OS keychain when available (``keyring``),
    otherwise a protected file (mode 0600) in the app data dir. The
    fallback is reported honestly in every response.
  * license calls to the VPS — activate / validate (heartbeat) /
    license status / deactivate. These carry ONLY the device hash, app
    version, OS and (for activation) the one-time code or license key.
    No prompts, files or outputs ever go to the VPS.
  * settings + usage in a local SQLite database.

Stdlib only — no third-party packages. Token signature verification
happens in the app (frontend, ``jose`` + the embedded public key);
this sidecar additionally verifies with PyJWT when it is importable,
and records which path was used.

Run:  python3 sidecar/localbotz_sidecar.py [--port 18721]
        [--data-dir DIR] [--vps-url https://api.localbotz.io]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import secrets
import shutil
import sqlite3
import subprocess
import sys
import threading
import time
import traceback
import urllib.error
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

VERSION = "2.0.0"
DEFAULT_PORT = 18721
DEFAULT_VPS_URL = "https://api.localbotz.io"

# Starter cards shown when the VPS is unreachable. The VPS manifest
# (GET /v1/starters) is the source of truth when it answers; these
# built-ins are the offline fallback — same six cards the app ships.
BUILTIN_STARTERS = [
    {"id": "pr-review", "title": "Review my pull requests",
     "prompt": "Review my open pull requests and summarise what needs attention."},
    {"id": "repo-infographic", "title": "Turn a repo into an infographic",
     "prompt": "Turn this repository into a one-page infographic summary."},
    {"id": "online-store", "title": "Build an online store",
     "prompt": "Plan and scaffold a small online store for my products."},
    {"id": "spreadsheet", "title": "Clean up a spreadsheet",
     "prompt": "Clean up this spreadsheet: fix headers, remove duplicates, tidy the formatting."},
    {"id": "restyle-app", "title": "Restyle this app",
     "prompt": "Restyle this app with a cleaner, more modern look."},
    {"id": "flights", "title": "Find me flights",
     "prompt": "Find me flights for my next trip and compare the options."},
]
SERVICE_NAME = "localbotz"


def log(msg: str) -> None:
    print(f"[{time.strftime('%H:%M:%S')}] {msg}", file=sys.stderr, flush=True)


def default_data_dir() -> Path:
    override = os.environ.get("LOCALBOTZ_DATA_DIR")
    if override:
        return Path(override)
    home = Path.home()
    system = platform.system()
    if system == "Windows":
        base = Path(os.environ.get("APPDATA", home / "AppData" / "Roaming"))
        return base / "LocalBotz"
    if system == "Darwin":
        return home / "Library" / "Application Support" / "LocalBotz"
    return home / ".local" / "share" / "LocalBotz"


class Sidecar:
    def __init__(self, data_dir: Path, vps_url: str, token: str):
        self.data_dir = data_dir
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._default_vps_url = vps_url.rstrip("/")
        self.token = token
        self.db_path = data_dir / "localbotz.db"
        self.keychain_dir = data_dir / "keychain"
        self._db_lock = threading.Lock()
        self._airllm = None  # AirLLMProvider, created on first use
        self._runs = None  # agent.RunManager, created on first use
        self._bots = None  # bots.BotsStore, created on first use
        self._routines = None  # routines.RoutinesStore, created on first use
        self._engine = None  # engine.EngineManager, created on first use
        self._videokit = None  # videokit.VideoKit, created on first use
        self._youtube = None  # youtube_research.YouTubeResearch (lazy)
        self._git_accounts = None  # git_accounts.GitAccounts (lazy)
        self._multiagent = None  # multiagent.MultiAgentStore (lazy)
        self._agent_memory = None  # agent_memory.MemoryStore (lazy)
        self._skills_manager = None  # skills_manager.SkillsManager (lazy)
        self._add_from_link = None  # add_from_link.AddFromLink (lazy)
        self._init_db()

    def run_manager(self):
        """The agent run manager (lazy — importing agent never pulls
        in model libraries)."""
        if self._runs is None:
            import agent as agent_mod

            self._runs = agent_mod.RunManager(self)
        return self._runs

    def airllm_provider(self):
        """The AirLLM provider (lazy — importing it never imports
        airllm/torch, so the sidecar starts fine without them)."""
        if self._airllm is None:
            from airllm_provider import AirLLMProvider

            self._airllm = AirLLMProvider(self.data_dir)
        return self._airllm

    def engine(self):
        """LocalBotz Engine manager (lazy)."""
        if self._engine is None:
            import engine as engine_mod

            self._engine = engine_mod.EngineManager(self.data_dir)
            settings = self.get_settings()
            self._engine.idle_unload_minutes = int(
                settings.get("hubUnloadIdleMinutes") or 30)
            self._engine.ram_cap_gb = float(
                settings.get("hubMemoryLimitGb") or 0)
        return self._engine

    def bots_store(self):
        """Bots store (lazy — importing bots never pulls in model
        libraries)."""
        if self._bots is None:
            from bots import BotsStore

            self._bots = BotsStore(self)
        return self._bots

    def routines_store(self):
        """Routines store (lazy)."""
        if self._routines is None:
            from routines import RoutinesStore

            self._routines = RoutinesStore(self)
        return self._routines

    def videokit(self):
        """Video Kit pipeline (lazy). Provider keys are read
        server-side from the secret store via get_secret — names
        elevenlabs-api-key / ai33-api-key — and never returned."""
        if self._videokit is None:
            from videokit import VideoKit

            self._videokit = VideoKit(
                self.data_dir,
                secret_getter=lambda name: self.get_secret(name))
        return self._videokit

    def youtube_research(self):
        """YouTube research (lazy). The Data API v3 key is read
        server-side from the secret store (youtube-api-key)."""
        if self._youtube is None:
            from youtube_research import YouTubeResearch

            self._youtube = YouTubeResearch(
                secret_getter=lambda name: self.get_secret(name))
        return self._youtube

    def git_accounts(self):
        """Git account switcher (lazy). Profiles live in the app data
        folder; tokens stay in gh / the OS credential manager and
        private SSH keys are never read."""
        if self._git_accounts is None:
            from git_accounts import GitAccounts

            self._git_accounts = GitAccounts(self.data_dir)
        return self._git_accounts

    def multiagent(self):
        """Team Chat / Broadcast / Canvas / Notebook / Backup /
        Safety (lazy). Agents use hub aliases (official provider
        APIs) or the local Engine only."""
        if self._multiagent is None:
            from multiagent import MultiAgentStore

            self._multiagent = MultiAgentStore(
                self.data_dir, sidecar=self,
                config_provider=lambda: self.get_settings(),
                config_applier=lambda cfg: self.put_settings(cfg),
                memory_provider=lambda: self.agent_memory(),
                skills_provider=lambda: self.skills_manager())
        return self._multiagent

    def agent_memory(self):
        """Agent Memory (lazy): local SQLite store under
        <data_dir>/memory/. Auto-capture uses hub-cheap, embeddings
        use the hub /v1/embeddings route when configured; search
        works fully offline either way."""
        if self._agent_memory is None:
            from agent_memory import MemoryStore

            self._agent_memory = MemoryStore(self.data_dir, sidecar=self)
        return self._agent_memory

    def skills_manager(self):
        """Skills Manager (lazy): registry skills + design tools
        installed into <data_dir>/skills/. Scripts never auto-run."""
        if self._skills_manager is None:
            from skills_manager import SkillsManager

            self._skills_manager = SkillsManager(self.data_dir)
        return self._skills_manager

    def add_from_link(self):
        """Add-from-link wizard backend (lazy): link/upload -> draft
        -> safety scan -> approved install."""
        if self._add_from_link is None:
            from add_from_link import AddFromLink

            self._add_from_link = AddFromLink(sidecar=self)
        return self._add_from_link

    # -- database ------------------------------------------------------
    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._db_lock, self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT);
                CREATE TABLE IF NOT EXISTS usage_events (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    model TEXT NOT NULL,
                    tokens INTEGER NOT NULL DEFAULT 0,
                    kind TEXT NOT NULL DEFAULT 'run'
                );
                CREATE TABLE IF NOT EXISTS sessions (
                    id TEXT PRIMARY KEY,
                    title TEXT NOT NULL DEFAULT 'New session',
                    folder TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT 'app-default',
                    permission_mode TEXT NOT NULL DEFAULT 'ask',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    session_id TEXT NOT NULL REFERENCES sessions(id),
                    role TEXT NOT NULL,
                    content TEXT NOT NULL DEFAULT '',
                    model TEXT NOT NULL DEFAULT '',
                    tokens INTEGER NOT NULL DEFAULT 0,
                    stopped INTEGER NOT NULL DEFAULT 0,
                    created_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS artifacts (
                    id TEXT PRIMARY KEY,
                    session_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    filename TEXT NOT NULL,
                    path TEXT NOT NULL,
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tool_log (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts INTEGER NOT NULL,
                    session_id TEXT NOT NULL DEFAULT '',
                    run_id TEXT NOT NULL DEFAULT '',
                    tool TEXT NOT NULL,
                    target TEXT NOT NULL DEFAULT '',
                    allowed INTEGER NOT NULL DEFAULT 1,
                    reason TEXT NOT NULL DEFAULT '',
                    duration_ms INTEGER NOT NULL DEFAULT 0
                );
                CREATE TABLE IF NOT EXISTS session_approvals (
                    session_id TEXT NOT NULL,
                    tool TEXT NOT NULL,
                    scope TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    PRIMARY KEY (session_id, tool, scope)
                );
                """
            )

    def _meta(self, key: str) -> str | None:
        with self._db_lock, self._connect() as conn:
            row = conn.execute("SELECT value FROM meta WHERE key = ?", (key,)).fetchone()
            return row["value"] if row else None

    def _set_meta(self, key: str, value: str) -> None:
        with self._db_lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO meta (key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, value),
            )

    # -- identity ------------------------------------------------------
    def install_id(self) -> str:
        iid = self._meta("install_id")
        if not iid:
            iid = uuid.uuid4().hex
            self._set_meta("install_id", iid)
        return iid

    def _stable_ids(self) -> str:
        parts = [platform.system(), platform.release(), platform.machine()]
        machine_id = ""
        for candidate in ("/etc/machine-id", "/var/lib/dbus/machine-id"):
            try:
                machine_id = Path(candidate).read_text().strip()
                if machine_id:
                    break
            except Exception:
                continue
        if machine_id:
            parts.append(machine_id)
        else:
            # Fallback: MAC address as an integer (hashed below, never sent).
            parts.append(str(uuid.getnode()))
        return "|".join(parts)

    def device_hash(self) -> str:
        return hashlib.sha256(
            (self._stable_ids() + "|" + self.install_id()).encode()
        ).hexdigest()

    def os_name(self) -> str:
        system = platform.system()
        if system == "Darwin":
            return f"macOS {platform.mac_ver()[0]}"
        if system == "Windows":
            return f"Windows {platform.release()}"
        return f"Linux {platform.release()}"

    # -- keychain ------------------------------------------------------
    def _keyring_backend(self):
        try:
            import keyring  # type: ignore

            keyring.get_password(SERVICE_NAME, "__probe__")
            return keyring
        except Exception:
            return None

    def store_token(self, token: str) -> dict:
        kr = self._keyring_backend()
        if kr is not None:
            try:
                kr.set_password(SERVICE_NAME, "license_token", token)
                return {"stored": True, "keychain": "os"}
            except Exception:
                pass
        self.keychain_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.keychain_dir, 0o700)
        path = self.keychain_dir / "license_token"
        path.write_text(token, encoding="utf-8")
        os.chmod(path, 0o600)
        return {"stored": True, "keychain": "file"}

    def read_token(self) -> dict:
        kr = self._keyring_backend()
        if kr is not None:
            try:
                token = kr.get_password(SERVICE_NAME, "license_token")
                if token:
                    return {"token": token, "keychain": "os"}
            except Exception:
                pass
        path = self.keychain_dir / "license_token"
        if path.exists():
            return {"token": path.read_text(encoding="utf-8").strip(), "keychain": "file"}
        return {"token": None, "keychain": "os" if kr is not None else "file"}

    def clear_token(self) -> None:
        kr = self._keyring_backend()
        if kr is not None:
            try:
                kr.delete_password(SERVICE_NAME, "license_token")
            except Exception:
                pass
        path = self.keychain_dir / "license_token"
        if path.exists():
            path.unlink()

    # -- generic secrets (provider API keys) ---------------------------
    # Values are never returned by any endpoint — only presence.
    def store_secret(self, name: str, value: str) -> dict:
        name = "".join(c for c in name if c.isalnum() or c in "-_")[:64]
        if not name or not value:
            return {"stored": False}
        kr = self._keyring_backend()
        if kr is not None:
            try:
                kr.set_password(SERVICE_NAME, f"secret:{name}", value)
                return {"stored": True, "keychain": "os"}
            except Exception:
                pass
        self.keychain_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(self.keychain_dir, 0o700)
        path = self.keychain_dir / f"secret-{name}"
        path.write_text(value, encoding="utf-8")
        os.chmod(path, 0o600)
        return {"stored": True, "keychain": "file"}

    def get_secret(self, name: str) -> str | None:
        # Internal only (e.g. the Creator Hub app key): never exposed
        # by any endpoint, same as provider keys.
        name = "".join(c for c in name if c.isalnum() or c in "-_")[:64]
        kr = self._keyring_backend()
        if kr is not None:
            try:
                value = kr.get_password(SERVICE_NAME, f"secret:{name}")
                if value:
                    return value
            except Exception:
                pass
        path = self.keychain_dir / f"secret-{name}"
        if path.exists():
            return path.read_text(encoding="utf-8").strip() or None
        return None

    def secret_present(self, name: str) -> bool:
        name = "".join(c for c in name if c.isalnum() or c in "-_")[:64]
        kr = self._keyring_backend()
        if kr is not None:
            try:
                if kr.get_password(SERVICE_NAME, f"secret:{name}"):
                    return True
            except Exception:
                pass
        return (self.keychain_dir / f"secret-{name}").exists()

    def delete_secret(self, name: str) -> None:
        name = "".join(c for c in name if c.isalnum() or c in "-_")[:64]
        kr = self._keyring_backend()
        if kr is not None:
            try:
                kr.delete_password(SERVICE_NAME, f"secret:{name}")
            except Exception:
                pass
        path = self.keychain_dir / f"secret-{name}"
        if path.exists():
            path.unlink()

    # -- settings ------------------------------------------------------
    def get_settings(self) -> dict:
        with self._db_lock, self._connect() as conn:
            rows = conn.execute("SELECT key, value FROM settings").fetchall()
        out = {}
        for r in rows:
            try:
                out[r["key"]] = json.loads(r["value"])
            except Exception:
                out[r["key"]] = r["value"]
        return out

    def put_settings(self, patch: dict) -> dict:
        with self._db_lock, self._connect() as conn:
            for k, v in patch.items():
                conn.execute(
                    "INSERT INTO settings (key, value) VALUES (?, ?) "
                    "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                    (str(k)[:128], json.dumps(v)),
                )
        return self.get_settings()

    def vps_url(self) -> str:
        return str(self.get_settings().get("vps_base_url") or self._default_vps_url)

    # -- usage ---------------------------------------------------------
    def record_usage(self, model: str, tokens: int, kind: str = "run") -> None:
        with self._db_lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO usage_events (ts, model, tokens, kind) VALUES (?, ?, ?, ?)",
                (int(time.time()), model[:128], int(tokens), kind[:32]),
            )

    def usage_summary(self) -> dict:
        now = time.localtime()
        month_start = int(time.mktime((now.tm_year, now.tm_mon, 1, 0, 0, 0, 0, 0, -1)))
        with self._db_lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT ts, model, tokens FROM usage_events WHERE ts >= ? ORDER BY ts",
                (month_start,),
            ).fetchall()
            by_model = conn.execute(
                "SELECT model, COUNT(*) runs, SUM(tokens) tokens FROM usage_events "
                "WHERE ts >= ? GROUP BY model",
                (month_start,),
            ).fetchall()
            # Per-day, per-model runs straight from the messages table
            # (assistant replies only) — this is what the Usage page shows.
            daily_by_model_rows = conn.execute(
                "SELECT CAST(created_at AS INTEGER) ts, model, COUNT(*) runs, "
                "SUM(tokens) tokens FROM messages "
                "WHERE role = 'assistant' AND created_at >= ? "
                "GROUP BY date(created_at, 'unixepoch'), model "
                "ORDER BY date(created_at, 'unixepoch') DESC, model",
                (month_start,),
            ).fetchall()
        daily: dict[str, dict] = {}
        total_runs = 0
        total_tokens = 0
        for r in rows:
            day = time.strftime("%Y-%m-%d", time.localtime(r["ts"]))
            d = daily.setdefault(day, {"date": day, "runs": 0, "tokens": 0})
            d["runs"] += 1
            d["tokens"] += int(r["tokens"])
            total_runs += 1
            total_tokens += int(r["tokens"])
        return {
            "runs_this_month": total_runs,
            "tokens_this_month": total_tokens,
            "by_model": [
                {"model": b["model"], "runs": b["runs"], "tokens": b["tokens"]}
                for b in by_model
            ],
            "daily": [daily[k] for k in sorted(daily)],
            "daily_by_model": [
                {
                    "date": time.strftime("%Y-%m-%d", time.localtime(r["ts"])),
                    "model": r["model"] or "unknown",
                    "runs": r["runs"],
                    "tokens": int(r["tokens"] or 0),
                }
                for r in daily_by_model_rows
            ],
        }

    def dashboard_stats(self, days: int) -> dict:
        """Home dashboard aggregates for the last `days` days, from the
        tables that already exist — sessions, messages, tool_log,
        artifacts. Nothing is invented: a day with no activity reports
        zeros, and a database with nothing in it reports all zeros.
        Days are bucketed in local time. Bots and routines have no
        stored data yet (milestone 5), so they are not counted here.
        \"runs\" is the count of distinct agent runs that called a tool
        (distinct non-empty run_id in tool_log)."""
        today = time.localtime()
        start = int(time.mktime((today.tm_year, today.tm_mon, today.tm_mday,
                                 0, 0, 0, 0, 0, -1))) - (days - 1) * 86400
        end = start + days * 86400
        with self._db_lock, self._connect() as conn:
            sessions = conn.execute(
                "SELECT COUNT(*) FROM sessions WHERE created_at >= ? AND created_at < ?",
                (start, end)).fetchone()[0]
            msg = conn.execute(
                "SELECT COUNT(*), COALESCE(SUM(tokens), 0) FROM messages "
                "WHERE created_at >= ? AND created_at < ?",
                (start, end)).fetchone()
            tools = conn.execute(
                "SELECT COUNT(*), SUM(allowed = 1), SUM(allowed = 0), "
                "COUNT(DISTINCT CASE WHEN run_id != '' THEN run_id END) "
                "FROM tool_log WHERE ts >= ? AND ts < ?",
                (start, end)).fetchone()
            artifacts = conn.execute(
                "SELECT COUNT(*) FROM artifacts WHERE created_at >= ? AND created_at < ?",
                (start, end)).fetchone()[0]
            daily_rows = conn.execute(
                "SELECT date(created_at, 'unixepoch', 'localtime') d, "
                "COUNT(*), COALESCE(SUM(tokens), 0) FROM messages "
                "WHERE created_at >= ? AND created_at < ? GROUP BY d",
                (start, end)).fetchall()
            daily_tools = conn.execute(
                "SELECT date(ts, 'unixepoch', 'localtime') d, COUNT(*) "
                "FROM tool_log WHERE ts >= ? AND ts < ? GROUP BY d",
                (start, end)).fetchall()
            by_model = conn.execute(
                "SELECT COALESCE(NULLIF(model, ''), 'unknown') model, "
                "COUNT(*), COALESCE(SUM(tokens), 0) FROM messages "
                "WHERE role = 'assistant' AND created_at >= ? AND created_at < ? "
                "GROUP BY model ORDER BY SUM(tokens) DESC",
                (start, end)).fetchall()
            recent_sessions = conn.execute(
                "SELECT s.id, s.title, s.updated_at, "
                "(SELECT COUNT(*) FROM messages m WHERE m.session_id = s.id) messages "
                "FROM sessions s ORDER BY s.updated_at DESC LIMIT 5").fetchall()
            recent_artifacts = conn.execute(
                "SELECT id, title, kind, created_at FROM artifacts "
                "ORDER BY created_at DESC LIMIT 5").fetchall()
            recent_tools = conn.execute(
                "SELECT tool, target, allowed, ts FROM tool_log "
                "ORDER BY ts DESC LIMIT 5").fetchall()
        by_day: dict[str, dict] = {}
        for i in range(days):
            d = time.strftime("%Y-%m-%d", time.localtime(start + i * 86400))
            by_day[d] = {"date": d, "messages": 0, "tokens": 0, "tool_calls": 0}
        for r in daily_rows:
            if r[0] in by_day:
                by_day[r[0]]["messages"] = int(r[1])
                by_day[r[0]]["tokens"] = int(r[2] or 0)
        for r in daily_tools:
            if r[0] in by_day:
                by_day[r[0]]["tool_calls"] = int(r[1])
        return {
            "range_days": days,
            "start_date": time.strftime("%Y-%m-%d", time.localtime(start)),
            "end_date": time.strftime("%Y-%m-%d", time.localtime(end - 1)),
            "totals": {
                "sessions": int(sessions),
                "messages": int(msg[0]),
                "tokens": int(msg[1] or 0),
                "tool_calls": int(tools[0]),
                "tool_calls_allowed": int(tools[1] or 0),
                "tool_calls_denied": int(tools[2] or 0),
                "artifacts": int(artifacts),
                "runs": int(tools[3] or 0),
            },
            "daily": [by_day[d] for d in sorted(by_day)],
            "by_model": [
                {"model": r[0], "messages": int(r[1]), "tokens": int(r[2] or 0)}
                for r in by_model
            ],
            "recent": {
                "sessions": [
                    {"id": r[0], "title": r[1], "updated_at": int(r[2]),
                     "messages": int(r[3])}
                    for r in recent_sessions
                ],
                "artifacts": [
                    {"id": r[0], "title": r[1], "kind": r[2], "created_at": int(r[3])}
                    for r in recent_artifacts
                ],
                "tool_calls": [
                    {"tool": r[0], "target": r[1], "allowed": bool(r[2]), "ts": int(r[3])}
                    for r in recent_tools
                ],
            },
        }

    # -- Ollama (local models; localhost only) ------------------------
    def ollama_url(self) -> str:
        url = str(self.get_settings().get("ollamaUrl") or "").strip()
        if url:
            return url.rstrip("/")
        return os.environ.get("LOCALBOTZ_OLLAMA_URL", "http://127.0.0.1:11434").rstrip("/")

    def _ollama_req(self, method: str, path: str, body: dict | None = None,
                    timeout: float = 10.0) -> tuple[int, dict]:
        """One Ollama call. Returns (status, parsed JSON). Status 0
        means Ollama could not be reached at all."""
        req = urllib.request.Request(
            self.ollama_url() + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                raw = resp.read() or b"{}"
                try:
                    return resp.status, json.loads(raw)
                except Exception:
                    return resp.status, {}
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read() or b"{}")
            except Exception:
                detail = {}
            return e.code, {"error": detail.get("error") or f"Ollama answered HTTP {e.code}"}
        except Exception as e:
            return 0, {"error": f"Could not reach Ollama at {self.ollama_url()}: {e}"}

    def ollama_status(self) -> dict:
        status, tags = self._ollama_req("GET", "/api/tags", timeout=3.0)
        if status == 0:
            return {"running": False, "url": self.ollama_url(),
                    "error": tags.get("error", "Ollama is not running."),
                    "models": [], "models_count": 0, "version": None,
                    "resolved_default": None}
        models = tags.get("models") or []
        clean = [{
            "name": m.get("name", ""),
            "size": int(m.get("size") or 0),
            "modified_at": m.get("modified_at", ""),
            "details": m.get("details") or {},
        } for m in models if m.get("name")]
        _, ver = self._ollama_req("GET", "/api/version", timeout=3.0)
        return {"running": True, "url": self.ollama_url(), "version": ver.get("version"),
                "models": clean, "models_count": len(clean),
                "resolved_default": self.resolve_app_default(clean)}

    def resolve_app_default(self, models: list[dict] | None = None) -> str | None:
        """App default: the router's fast model when it is installed,
        otherwise the smallest installed model. None when no model is
        installed at all."""
        if models is None:
            status, tags = self._ollama_req("GET", "/api/tags", timeout=3.0)
            if status == 0:
                return None
            models = [{"name": m.get("name", ""), "size": int(m.get("size") or 0)}
                      for m in (tags.get("models") or []) if m.get("name")]
        if not models:
            return None
        fast = str(self.get_settings().get("routerFastModel") or "").strip()
        if fast and any(m["name"] == fast for m in models):
            return fast
        smallest = min(models, key=lambda m: (m.get("size") or 0, m["name"]))
        return smallest["name"]

    def hardware_info(self) -> dict:
        """RAM / CPU / GPU on this PC, plus a model-size suggestion.

        Rule (documented in the README): 32 GB+ RAM or 16 GB+ VRAM →
        13B–14B class; 16 GB RAM or 8 GB+ VRAM → 7B–8B class; 8 GB RAM →
        1B–3B class; less → 0.5B–1B class. The model is only ever a
        suggestion — the user picks what to install."""
        ram_total = ram_free = 0
        try:
            with open("/proc/meminfo", encoding="utf-8") as f:
                mem = {}
                for line in f:
                    parts = line.split()
                    if len(parts) >= 2 and parts[0].endswith(":"):
                        mem[parts[0][:-1]] = int(parts[1]) * 1024
            ram_total = mem.get("MemTotal", 0)
            ram_free = mem.get("MemAvailable", 0)
        except Exception:
            pass
        if not ram_total:
            try:
                pages = os.sysconf("SC_PAGE_SIZE")
                ram_total = os.sysconf("SC_PHYS_PAGES") * pages
                ram_free = os.sysconf("SC_AVPHYS_PAGES") * pages
            except Exception:
                pass
        gpu = None
        nvidia = shutil.which("nvidia-smi")
        if nvidia:
            try:
                out = subprocess.run(
                    [nvidia, "--query-gpu=name,memory.total",
                     "--format=csv,noheader"], capture_output=True,
                    text=True, timeout=5).stdout.strip().splitlines()
                if out:
                    name, total = [p.strip() for p in out[0].split(",", 1)]
                    vram = int(re.sub(r"[^0-9]", "", total or "0") or 0)
                    gpu = {"name": name, "vram_mib": vram,
                           "vram_gb": round(vram / 1024, 1)}
            except Exception:
                gpu = None
        ram_gb = round(ram_total / (1024 ** 3), 1) if ram_total else 0
        vram_gb = gpu["vram_gb"] if gpu else 0
        if vram_gb >= 16 or ram_gb >= 32:
            suggested, why = ("qwen2.5:14b", "13B–14B class — plenty of memory for a strong local model")
        elif vram_gb >= 8 or ram_gb >= 16:
            suggested, why = ("qwen2.5:7b", "7B–8B class — a good balance for this machine")
        elif ram_gb >= 8:
            suggested, why = ("qwen2.5:3b", "1B–3B class — a small model that fits comfortably")
        else:
            suggested, why = ("qwen2.5:0.5b", "0.5B–1B class — the smallest models for a small machine")
        return {"ram_total_gb": ram_gb,
                "ram_free_gb": round(ram_free / (1024 ** 3), 1) if ram_free else 0,
                "cpu_count": os.cpu_count() or 0,
                "gpu": gpu,
                "suggested_model": suggested,
                "suggested_reason": why}

    # -- sessions ------------------------------------------------------
    def _row_to_session(self, row) -> dict:
        with self._db_lock, self._connect() as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM messages WHERE session_id = ?",
                (row["id"],)).fetchone()[0]
        return {"id": row["id"], "title": row["title"], "folder": row["folder"],
                "model": row["model"], "permission_mode": row["permission_mode"],
                "created_at": row["created_at"], "updated_at": row["updated_at"],
                "message_count": int(count)}

    def create_session(self, title: str = "", folder: str = "",
                       model: str = "app-default",
                       permission_mode: str = "ask") -> dict:
        now = int(time.time())
        sid = "ses_" + secrets.token_hex(8)
        title = (title or "").strip()[:120] or "New session"
        with self._db_lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO sessions (id, title, folder, model, permission_mode, "
                "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, title, (folder or "").strip()[:200], model[:128],
                 permission_mode if permission_mode in ("ask", "edit", "full") else "ask",
                 now, now))
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
        return self._row_to_session(row)

    def list_sessions(self) -> list[dict]:
        with self._db_lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM sessions ORDER BY updated_at DESC").fetchall()
        return [self._row_to_session(r) for r in rows]

    def get_session(self, sid: str) -> dict | None:
        with self._db_lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM sessions WHERE id = ?", (sid,)).fetchone()
            if not row:
                return None
            messages = conn.execute(
                "SELECT id, role, content, model, tokens, stopped, created_at "
                "FROM messages WHERE session_id = ? ORDER BY id",
                (sid,)).fetchall()
        out = self._row_to_session(row)
        out["messages"] = [dict(m) for m in messages]
        return out

    def update_session(self, sid: str, patch: dict) -> dict | None:
        fields = {}
        if "title" in patch:
            fields["title"] = str(patch["title"] or "").strip()[:120] or "New session"
        if "folder" in patch:
            fields["folder"] = str(patch["folder"] or "").strip()[:200]
        if "model" in patch:
            fields["model"] = str(patch["model"] or "")[:128]
        if "permission_mode" in patch and patch["permission_mode"] in ("ask", "edit", "full"):
            fields["permission_mode"] = patch["permission_mode"]
        if not fields:
            return self.get_session(sid)
        fields["updated_at"] = int(time.time())
        with self._db_lock, self._connect() as conn:
            conn.execute(
                "UPDATE sessions SET " + ", ".join(f"{k} = ?" for k in fields) +
                " WHERE id = ?", (*fields.values(), sid))
        return self.get_session(sid)

    def delete_session(self, sid: str) -> bool:
        with self._db_lock, self._connect() as conn:
            cur = conn.execute("DELETE FROM sessions WHERE id = ?", (sid,))
            conn.execute("DELETE FROM messages WHERE session_id = ?", (sid,))
            return cur.rowcount > 0

    def add_message(self, sid: str, role: str, content: str,
                    model: str = "", tokens: int = 0, stopped: bool = False) -> dict:
        now = int(time.time())
        with self._db_lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO messages (session_id, role, content, model, tokens, "
                "stopped, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, role[:32], content, model[:128], int(tokens),
                 1 if stopped else 0, now))
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, sid))
            mid = cur.lastrowid
        return {"id": mid, "session_id": sid, "role": role, "content": content,
                "model": model, "tokens": int(tokens), "stopped": 1 if stopped else 0,
                "created_at": now}

    def delete_all_data(self) -> None:
        self.clear_token()
        with self._db_lock, self._connect() as conn:
            conn.execute("DELETE FROM settings")
            conn.execute("DELETE FROM usage_events")
            conn.execute("DELETE FROM sessions")
            conn.execute("DELETE FROM messages")
            conn.execute("DELETE FROM artifacts")
            conn.execute("DELETE FROM tool_log")
            conn.execute("DELETE FROM session_approvals")
            conn.execute("DELETE FROM meta")
            # Milestone 5 tables may not exist yet (no bot or routine
            # ever made — their stores create them lazily).
            for table in ("bots", "routines", "run_log", "notifications",
                          # Milestone 6 tables, same lazy rule. Keychain
                          # secrets (connector/messaging/MCP tokens) are
                          # not enumerable, so they are removed per item
                          # by that item's Remove/Disconnect button, not here.
                          "connectors", "messaging",
                          "mcp_servers", "mcp_logs", "skills"):
                try:
                    conn.execute(f"DELETE FROM {table}")
                except sqlite3.OperationalError:
                    pass

    # -- VPS calls (activation / heartbeat only) -----------------------
    def _vps(self, method: str, path: str, body: dict | None = None,
             bearer: str | None = None) -> tuple[int, dict]:
        req = urllib.request.Request(
            self.vps_url() + path,
            method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers={"Content-Type": "application/json",
                     **({"Authorization": f"Bearer {bearer}"} if bearer else {})},
        )
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            try:
                detail = json.loads(e.read() or b"{}")
            except Exception:
                detail = {}
            return e.code, {"error": detail.get("detail") or detail.get("message")
                            or f"VPS answered HTTP {e.code}"}
        except Exception as e:
            return 0, {"error": f"Could not reach the license server: {e}"}

    def verify_token_signature(self, token: str) -> dict:
        """Best-effort Ed25519 verification (needs PyJWT + cryptography).
        The app frontend is the verifier of record (jose + embedded
        public key); this only records whether the sidecar could check
        it too."""
        try:
            import jwt as pyjwt  # type: ignore
            from cryptography.hazmat.primitives.serialization import load_der_public_key  # type: ignore
        except Exception:
            return {"verified": None, "note": "PyJWT/cryptography not installed; the app verified it."}
        pub_b64 = os.environ.get("LOCALBOTZ_LICENSE_PUBLIC_KEY", "")
        if not pub_b64:
            return {"verified": None, "note": "No public key configured for the sidecar."}
        try:
            import base64

            raw = base64.b64decode(pub_b64)
            key = load_der_public_key(raw)
            claims = pyjwt.decode(token, key, algorithms=["EdDSA"],
                                  options={"verify_exp": False})
            return {"verified": True, "claims": claims}
        except Exception as e:
            return {"verified": False, "note": str(e)[:200]}


def _check_license_expiry(sidecar: Sidecar) -> None:
    """Notify once when the stored license is about to stop working
    offline (offline_until within 2 days) or has already expired.

    Reads the expiry claim out of the stored token (base64 decode
    only — this is a local reminder, not an access decision; the
    frontend verifies the signature). Best-effort: never raises.
    """
    try:
        import base64
        import json

        token = (sidecar.read_token().get("token") or "").strip()
        if token.count(".") != 2:
            return
        payload = token.split(".")[1]
        claims = json.loads(base64.urlsafe_b64decode(
            payload + "=" * (-len(payload) % 4)))
        offline_until = int(claims.get("offline_until") or 0)
        if not offline_until:
            return
        from notifications import add_notification

        now = int(time.time())
        if offline_until <= now:
            add_notification(
                sidecar, "license_expired", "License expired",
                "The license no longer works offline — sign in again "
                "to refresh it.",
                dedupe_key=f"license_expired:{offline_until}")
        elif offline_until - now <= 2 * 86400:
            add_notification(
                sidecar, "license_expiring", "License expiring soon",
                "The license stops working offline within 2 days — "
                "sign in again to refresh it.",
                dedupe_key=f"license_expiring:{offline_until}")
    except Exception:
        pass


def _version_newer(latest: str, current: str) -> bool:
    def parts(v: str) -> list:
        out = []
        for p in str(v).split("."):
            try:
                out.append(int(p))
            except ValueError:
                out.append(0)
        return out

    return parts(latest) > parts(current)


def make_handler(sidecar: Sidecar):
    class Handler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, *args):  # keep the console clean
            pass

        def _send(self, status: int, payload: dict) -> None:
            data = json.dumps(payload).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            origin = self.headers.get("Origin", "")
            if origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost"):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            self.end_headers()
            self.wfile.write(data)

        def _send_file(self, filename: str, data: bytes) -> None:
            """A file download (artifact export). The filename is
            ours (slug + id), never user input, so no header tricks."""
            safe = "".join(c for c in filename if c.isalnum() or c in "-_.") or "artifact"
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition", f'attachment; filename="{safe}"')
            origin = self.headers.get("Origin", "")
            if origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost"):
                self.send_header("Access-Control-Allow-Origin", origin)
            self.end_headers()
            self.wfile.write(data)

        def _auth_ok(self) -> bool:
            auth = self.headers.get("Authorization", "")
            return auth == f"Bearer {sidecar.token}"

        def _body(self) -> dict:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                data = json.loads(raw or b"{}")
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

        # -- streaming (chunked NDJSON) --------------------------------
        def _stream_start(self) -> None:
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.send_header("Cache-Control", "no-cache")
            origin = self.headers.get("Origin", "")
            if origin.startswith("http://127.0.0.1") or origin.startswith("http://localhost"):
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type")
                self.send_header("Access-Control-Allow-Methods", "GET, POST, PUT, PATCH, DELETE, OPTIONS")
            self.end_headers()

        def _stream_chunk(self, data: bytes) -> None:
            # NDJSON: every event is one line, terminated by \n, so a
            # browser reader can parse each event as it arrives. (The
            # pull proxy forwards raw Ollama lines that already end
            # with \n — do not double them.)
            if not data.endswith(b"\n"):
                data = data + b"\n"
            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
            self.wfile.flush()

        def _stream_json(self, obj: dict) -> None:
            self._stream_chunk(json.dumps(obj).encode())

        def _stream_end(self) -> None:
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()

        def do_OPTIONS(self):
            self._send(204, {})

        def do_GET(self):
            self._route()

        def do_POST(self):
            self._route()

        def do_PUT(self):
            self._route()

        def do_PATCH(self):
            self._route()

        def do_DELETE(self):
            self._route()

        def _route(self):
            try:
                path = self.path.split("?", 1)[0]
                if path == "/health":
                    return self._send(200, {"ok": True, "version": VERSION,
                                            "service": "localbotz-sidecar"})
                # Webhook trigger for a routine (milestone 5): checked
                # BEFORE the bearer gate — the caller authenticates with
                # the routine's own secret, not the sidecar token.
                if path.startswith("/webhooks/routines/") and self.command == "POST":
                    from urllib.parse import parse_qs, urlparse

                    from routines import trigger_routine, verify_webhook_token

                    rid = path[len("/webhooks/routines/"):]
                    token = (
                        parse_qs(urlparse(self.path).query).get("token", [""])[0]
                        or self.headers.get("X-Webhook-Token") or ""
                    )
                    if not verify_webhook_token(sidecar, rid, token):
                        return self._send(401, {"error": "Bad webhook token."})
                    try:
                        trigger_routine(sidecar, rid)
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(202, {"ok": True, "run": "started"})
                if not self._auth_ok():
                    return self._send(401, {"error": "Missing or wrong sidecar token."})
                if path == "/device":
                    return self._send(200, {
                        "install_id": sidecar.install_id(),
                        "device_hash": sidecar.device_hash(),
                        "os": sidecar.os_name(),
                        "app_version": VERSION,
                    })
                if path == "/license/token" and self.command == "GET":
                    return self._send(200, sidecar.read_token())
                if path == "/license/store" and self.command == "POST":
                    body = self._body()
                    token = (body.get("token") or "").strip()
                    if not token or token.count(".") != 2:
                        return self._send(400, {"error": "Not a license token."})
                    result = sidecar.store_token(token)
                    result.update(sidecar.verify_token_signature(token))
                    return self._send(200, result)
                if path == "/license/clear" and self.command == "POST":
                    sidecar.clear_token()
                    return self._send(200, {"ok": True})
                if path.startswith("/engine/"):
                    import engine as engine_mod
                    eng = sidecar.engine()
                    try:
                        if path == "/engine/status" and self.command == "GET":
                            return self._send(200, eng.status())
                        if path == "/engine/catalog" and self.command == "GET":
                            return self._send(200, {"models": eng.catalog()})
                        if path == "/engine/download" and self.command == "POST":
                            return self._send(200, eng.start_download(
                                str(self._body().get("id") or "")))
                        if path == "/engine/import" and self.command == "POST":
                            body = self._body()
                            return self._send(200, eng.import_model(
                                str(body.get("id") or ""),
                                str(body.get("path") or "")))
                        if path == "/engine/load" and self.command == "POST":
                            return self._send(200, eng.load(
                                str(self._body().get("id") or "")))
                        if path == "/engine/unload" and self.command == "POST":
                            return self._send(200, eng.unload())
                        if path == "/engine/settings" and self.command == "GET":
                            from urllib.parse import parse_qs, urlparse
                            model_id = (parse_qs(urlparse(self.path).query)
                                        .get("id") or [""])[0]
                            return self._send(200, eng.get_settings(model_id))
                        if path == "/engine/settings" and self.command == "POST":
                            body = self._body()
                            return self._send(200, eng.save_settings(
                                str(body.get("id") or ""),
                                body.get("settings") or {}))
                        if path == "/engine/settings/reset" and self.command == "POST":
                            return self._send(200, eng.reset_settings(
                                str(self._body().get("id") or "")))
                        if path == "/engine/hf/search" and self.command == "GET":
                            from urllib.parse import parse_qs, urlparse
                            import hf_models
                            import machine as machine_mod
                            qs = parse_qs(urlparse(self.path).query)
                            return self._send(200, hf_models.search_hf(
                                (qs.get("q") or [""])[0],
                                machine_mod.detect_machine(),
                                (qs.get("filter") or ["popular"])[0]))
                        if path == "/engine/hf/resolve" and self.command == "POST":
                            import hf_models
                            import machine as machine_mod
                            return self._send(200, hf_models.resolve_hf_link(
                                str(self._body().get("link") or ""),
                                machine_mod.detect_machine()))
                        if path == "/engine/families" and self.command == "GET":
                            import hf_models
                            return self._send(200, {
                                "families": hf_models.SUPPORTED_FAMILIES,
                                "note": "GGUF families the LocalBotz Engine "
                                        "(llama.cpp) backend can load; exact "
                                        "support depends on the bundled build."})
                        if path == "/engine/custom" and self.command == "POST":
                            return self._send(200, eng.register_custom(self._body()))
                        if path == "/engine/delete" and self.command == "POST":
                            return self._send(200, eng.delete_model(
                                str(self._body().get("id") or "")))
                        if path == "/engine/folders" and self.command == "GET":
                            return self._send(200, eng.list_folders())
                        if path == "/engine/folders" and self.command == "POST":
                            return self._send(200, eng.add_folder(
                                str(self._body().get("folder") or "")))
                        if path == "/engine/v1/models" and self.command == "GET":
                            loaded = eng.loaded
                            return self._send(200, {"object": "list", "data": [
                                {"id": loaded["id"], "object": "model",
                                 "owned_by": "localbotz-engine"}] if loaded else []})
                        if path == "/engine/v1/chat/completions" and self.command == "POST":
                            body = self._body()
                            messages = body.get("messages") or []
                            # Per-request params win over saved model
                            # settings; hub passes these through.
                            params = {k: body.get(k) for k in (
                                "temperature", "top_p", "max_tokens",
                                "max_completion_tokens", "seed")}
                            def engine_usage(text):
                                # Local engine reports no exact counts;
                                # split estimate, labeled estimated.
                                prompt_chars = sum(
                                    len(str(m.get("content") or ""))
                                    for m in messages if isinstance(m, dict))
                                prompt_tokens = max(1, prompt_chars // 4) if prompt_chars else 0
                                completion_tokens = max(1, len(text) // 4) if text else 0
                                return {"prompt_tokens": prompt_tokens,
                                        "completion_tokens": completion_tokens,
                                        "total_tokens": prompt_tokens + completion_tokens,
                                        "cached_tokens": 0, "estimated": True}
                            def record_direct(text):
                                # Hub-routed calls are recorded by the
                                # hub; direct engine calls land in the
                                # sidecar usage log instead (no doubles).
                                if not self.headers.get("X-Creator-Hub"):
                                    model_id = eng.loaded["id"] if eng.loaded else "localbotz-engine"
                                    sidecar.record_usage(
                                        f"localbotz-engine:{model_id}",
                                        engine_usage(text)["total_tokens"],
                                        kind="engine")
                            if body.get("stream"):
                                self._stream_start()
                                def emit(text, _sent=[0]):
                                    piece = text[_sent[0]:]
                                    _sent[0] = len(text)
                                    if piece:
                                        chunk = {"choices": [{"delta": {"content": piece}}]}
                                        self._stream_chunk(
                                            f"data: {json.dumps(chunk)}\n\n".encode())
                                text, tokens = eng.chat(messages, on_text=emit, params=params)
                                record_direct(text)
                                final = {"choices": [{"delta": {}, "finish_reason": "stop"}],
                                         "usage": engine_usage(text)}
                                self._stream_chunk(f"data: {json.dumps(final)}\n\n".encode())
                                self._stream_chunk(b"data: [DONE]\n\n")
                                self._stream_end()
                                return None
                            text, tokens = eng.chat(messages, params=params)
                            record_direct(text)
                            return self._send(200, {
                                "id": "chatcmpl-localbotz-engine",
                                "object": "chat.completion",
                                "model": eng.loaded["id"] if eng.loaded else "",
                                "choices": [{"message": {"role": "assistant",
                                                         "content": text},
                                             "finish_reason": "stop"}],
                                "usage": engine_usage(text)})
                    except engine_mod.EngineError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {"error": f"Unknown engine route: {path}"})
                if path == "/machine" and self.command == "GET":
                    import machine as machine_mod
                    return self._send(200, machine_mod.detect_machine(
                        refresh="refresh=1" in self.path))
                if path == "/machine/providers" and self.command == "GET":
                    import machine as machine_mod
                    return self._send(200, machine_mod.provider_status())
                if path == "/hub/status" and self.command == "GET":
                    import hub_client
                    return self._send(200, hub_client.hub_status())
                # -- Video Kit (script -> voiceover -> 1440p render) --
                if path == "/videokit/projects" or \
                        path.startswith("/videokit/projects/"):
                    from videokit import VideoKitError
                    kit = sidecar.videokit()
                    try:
                        if path == "/videokit/projects" \
                                and self.command == "POST":
                            body = self._body()
                            media = body.get("media") or []
                            if not isinstance(media, list):
                                return self._send(400, {
                                    "error": "media must be a list of "
                                             "local file paths."})
                            project = kit.create_project(
                                title=str(body.get("title") or ""),
                                script=str(body.get("script") or ""),
                                voice_provider=str(
                                    body.get("voice_provider")
                                    or body.get("voiceProvider")
                                    or "none"),
                                voice_id=str(body.get("voice_id")
                                             or body.get("voiceId") or ""),
                                media=[str(m) for m in media],
                                width=int(body.get("width") or 2560),
                                height=int(body.get("height") or 1440))
                            return self._send(201, {"project": project})
                        if path == "/videokit/projects" \
                                and self.command == "GET":
                            return self._send(
                                200, {"projects": kit.list_projects()})
                        rest = path[len("/videokit/projects/"):]
                        if rest.endswith("/run") \
                                and self.command == "POST":
                            project_id = rest[:-len("/run")]
                            if kit.get_project(project_id) is None:
                                return self._send(
                                    404, {"error": "No such Video Kit "
                                                   "project."})
                            return self._send(202, {
                                "project": kit.run_project(project_id)})
                        if rest and "/" not in rest \
                                and self.command == "GET":
                            project = kit.get_project(rest)
                            if project is None:
                                return self._send(
                                    404, {"error": "No such Video Kit "
                                                   "project."})
                            return self._send(200, {"project": project})
                    except VideoKitError as e:
                        status = 409 if "already running" in str(e) else 400
                        return self._send(status, {"error": str(e)})
                    except (TypeError, ValueError):
                        return self._send(400, {
                            "error": "width/height must be numbers."})
                    return self._send(404, {
                        "error": f"Unknown Video Kit route: {path}"})
                # -- YouTube research (official Data API v3) ----------
                if path.startswith("/youtube/") \
                        and self.command == "POST":
                    from youtube_research import YouTubeError
                    research = sidecar.youtube_research()
                    body = self._body()
                    channel = str(body.get("channel")
                                  or body.get("channel_id")
                                  or body.get("handle")
                                  or body.get("query") or "")
                    try:
                        if path == "/youtube/outliers":
                            return self._send(200, research.outliers(
                                channel,
                                limit=int(body.get("limit") or 50)))
                        if path == "/youtube/titles":
                            return self._send(200, research.titles(
                                channel,
                                limit=int(body.get("limit") or 50)))
                        if path == "/youtube/competitors":
                            channels = body.get("channels") or []
                            if not isinstance(channels, list):
                                return self._send(400, {
                                    "error": "channels must be a list "
                                             "of 2-5 channels."})
                            return self._send(200, research.competitors(
                                channels,
                                limit=int(body.get("limit") or 30)))
                        if path == "/youtube/trends":
                            return self._send(200, research.trends(
                                region=str(body.get("region")
                                           or body.get("region_code")
                                           or "US"),
                                category_id=body.get("category_id",
                                                     body.get("categoryId")),
                                limit=int(body.get("limit") or 25)))
                        if path == "/youtube/transcript":
                            return self._send(200, research.transcript(
                                str(body.get("video")
                                    or body.get("video_id")
                                    or body.get("url") or ""),
                                language=str(body.get("language")
                                             or "en")))
                    except YouTubeError as e:
                        return self._send(e.status, {"error": str(e)})
                    except (TypeError, ValueError):
                        return self._send(400, {
                            "error": "limit must be a number."})
                    return self._send(404, {
                        "error": f"Unknown YouTube route: {path}"})
                if path == "/secrets/set" and self.command == "POST":
                    body = self._body()
                    return self._send(200, sidecar.store_secret(
                        str(body.get("name") or ""), str(body.get("value") or "")))
                if path == "/secrets/present" and self.command == "GET":
                    from urllib.parse import parse_qs, urlparse
                    name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
                    return self._send(200, {"present": sidecar.secret_present(name)})
                if path == "/secrets/get" and self.command == "GET":
                    # Only the network API key may be read back (Settings
                    # > Network shows/copies it). Provider keys and
                    # license tokens are never returned.
                    from urllib.parse import parse_qs, urlparse
                    name = parse_qs(urlparse(self.path).query).get("name", [""])[0]
                    if name != "network-api-key":
                        return self._send(403, {"error": "That secret cannot be read back."})
                    return self._send(200, {"value": sidecar.get_secret(name)})
                if path == "/secrets/delete" and self.command == "POST":
                    body = self._body()
                    sidecar.delete_secret(str(body.get("name") or ""))
                    return self._send(200, {"ok": True})
                if path == "/license/activate" and self.command == "POST":
                    body = self._body()
                    payload = {
                        "device_fingerprint_hash": sidecar.device_hash(),
                        "app_version": VERSION,
                        "os": sidecar.os_name(),
                    }
                    if body.get("code"):
                        payload["code"] = str(body["code"])[:128]
                    if body.get("license_key"):
                        payload["license_key"] = str(body["license_key"])[:64]
                    status, resp = sidecar._vps("POST", "/v1/activate", payload)
                    if status == 200 and resp.get("license_token"):
                        stored = sidecar.store_token(resp["license_token"])
                        resp["keychain"] = stored["keychain"]
                    return self._send(status if status else 502, resp)
                if path == "/license/validate" and self.command == "POST":
                    stored = sidecar.read_token()
                    if not stored.get("token"):
                        return self._send(401, {"error": "No license token stored yet. Sign in first."})
                    status, resp = sidecar._vps("POST", "/v1/validate", {},
                                               bearer=stored["token"])
                    if status == 200 and resp.get("license_token"):
                        sidecar.store_token(resp["license_token"])
                        _check_license_expiry(sidecar)
                        return self._send(200, resp)
                    if status == 0:
                        # VPS unreachable — offline grace: the stored
                        # token keeps working until offline_until.
                        # Nothing was refreshed; say so honestly.
                        _check_license_expiry(sidecar)
                        return self._send(200, {
                            "license_token": stored["token"],
                            "server_time": int(time.time()),
                            "refreshed": False,
                            "offline": True,
                        })
                    return self._send(status, resp)
                if path == "/license/status" and self.command == "GET":
                    stored = sidecar.read_token()
                    if not stored.get("token"):
                        return self._send(401, {"error": "No license token stored yet. Sign in first."})
                    _check_license_expiry(sidecar)
                    status, resp = sidecar._vps("GET", "/v1/license/status",
                                               bearer=stored["token"])
                    return self._send(status if status else 502, resp)
                if path == "/license/deactivate" and self.command == "POST":
                    stored = sidecar.read_token()
                    status, resp = sidecar._vps(
                        "POST", "/v1/deactivate",
                        {"device_fingerprint_hash": sidecar.device_hash()},
                        bearer=stored.get("token"))
                    if status == 200:
                        sidecar.clear_token()
                    return self._send(status if status else 502, resp)
                if path == "/license/devices" and self.command == "GET":
                    stored = sidecar.read_token()
                    if not stored.get("token"):
                        return self._send(401, {"error": "No license token stored yet."})
                    status, resp = sidecar._vps("GET", "/v1/devices",
                                               bearer=stored["token"])
                    return self._send(status if status else 502, resp)
                if path == "/settings" and self.command == "GET":
                    return self._send(200, sidecar.get_settings())
                if path == "/settings" and self.command == "PUT":
                    return self._send(200, sidecar.put_settings(self._body()))
                if path == "/vps/starters" and self.command == "GET":
                    # Public signed manifest, proxied so the frontend stays
                    # same-origin (the gateway does not send CORS headers).
                    # When the VPS cannot be reached, answer with the
                    # built-in starters instead of a 502 — the app works
                    # offline, and the page says where they came from.
                    status, resp = sidecar._vps("GET", "/v1/starters")
                    if status == 200 and resp.get("starters"):
                        resp = dict(resp)
                        resp["source"] = "vps"
                        return self._send(200, resp)
                    return self._send(200, {"starters": BUILTIN_STARTERS,
                                            "source": "built-in"})
                if path == "/vps/updates" and self.command == "GET":
                    # Verified update check (sidecar/updates.py): the
                    # manifest signature is checked before anything in
                    # it is trusted. ?notify=1 is the check on app
                    # start — it records an "update available"
                    # notification when the notifications module exists.
                    from urllib.parse import parse_qs, urlparse
                    from updates import check_updates, maybe_notify_update_available

                    status, result = check_updates(sidecar, VERSION)
                    if parse_qs(urlparse(self.path).query).get("notify") == ["1"]:
                        maybe_notify_update_available(sidecar, result)
                    return self._send(status if status else 502, result)
                if path.startswith("/connections"):
                    import connections as conn_mod
                    try:
                        if path == "/connections" and self.command == "GET":
                            return self._send(200, {"tools": conn_mod.detect_tools()})
                        body = self._body() if self.command == "POST" else {}
                        tool_id = str(body.get("tool") or "")
                        if path == "/connections/preview" and self.command == "POST":
                            return self._send(200, conn_mod.preview(
                                tool_id, str(body.get("hub_url") or ""),
                                str(body.get("alias") or "hub-quality")))
                        if path == "/connections/connect" and self.command == "POST":
                            # Hub key is created by the frontend via the
                            # Hub admin API and passed here once to write
                            # into the tool config; never stored/logged.
                            return self._send(200, conn_mod.connect(
                                tool_id, str(body.get("hub_url") or ""),
                                str(body.get("hub_key") or ""),
                                str(body.get("alias") or "hub-quality"),
                                str(body.get("mcp_path") or "hub/mcp-server.js")))
                        if path == "/connections/disconnect" and self.command == "POST":
                            return self._send(200, conn_mod.disconnect(tool_id))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {"error": f"Unknown connections route: {path}"})
                if path.startswith("/git-accounts"):
                    from git_accounts import GitAccountsError
                    from urllib.parse import parse_qs, urlparse

                    ga = sidecar.git_accounts()
                    try:
                        if path == "/git-accounts/status" and self.command == "GET":
                            repo = (parse_qs(urlparse(self.path).query)
                                    .get("repo") or [None])[0]
                            return self._send(200, ga.status(repo))
                        body = self._body() if self.command == "POST" else {}
                        if path == "/git-accounts/profiles" and self.command == "POST":
                            return self._send(200, {"profile": ga.add_profile(body)})
                        if path == "/git-accounts/profiles/update" and self.command == "POST":
                            return self._send(200, {"profile": ga.update_profile(
                                str(body.get("id") or ""), body)})
                        if path == "/git-accounts/profiles/delete" and self.command == "POST":
                            return self._send(200, ga.delete_profile(
                                str(body.get("id") or "")))
                        if path == "/git-accounts/preview" and self.command == "POST":
                            return self._send(200, ga.preview(
                                str(body.get("id") or ""),
                                str(body.get("scope") or "global"),
                                body.get("repo_path") or None))
                        if path == "/git-accounts/apply" and self.command == "POST":
                            return self._send(200, ga.apply(
                                str(body.get("id") or ""),
                                str(body.get("scope") or "global"),
                                body.get("repo_path") or None))
                        if path == "/git-accounts/restore" and self.command == "POST":
                            return self._send(200, ga.restore(
                                str(body.get("backup_id") or "")))
                    except GitAccountsError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {"error": f"Unknown git-accounts route: {path}"})

                # -- Team Chat / Canvas / Notebook / Backup / Safety --
                if path.startswith(("/team/", "/notebook", "/canvas/",
                                    "/backup/", "/safety/")):
                    from multiagent import MultiAgentError
                    from urllib.parse import parse_qs, urlparse

                    ma = sidecar.multiagent()
                    try:
                        body = self._body() if self.command == "POST" else {}
                        if path == "/team/run" and self.command == "POST":
                            return self._send(200, ma.run_team(
                                str(body.get("mode") or "parallel"),
                                str(body.get("prompt") or ""),
                                body.get("agents") or []))
                        if path == "/team/broadcast" and self.command == "POST":
                            return self._send(200, ma.broadcast(
                                str(body.get("prompt") or ""),
                                body.get("agents") or []))
                        if path == "/team/transcripts" and self.command == "GET":
                            return self._send(200, {
                                "transcripts": ma.list_transcripts()})
                        if path.startswith("/team/transcripts/") \
                                and self.command == "GET":
                            found = ma.get_transcript(
                                path[len("/team/transcripts/"):])
                            if not found:
                                return self._send(404, {
                                    "error": "No such transcript."})
                            return self._send(200, found)
                        if path == "/team/transcripts/delete" \
                                and self.command == "POST":
                            return self._send(200, {"deleted": ma.delete_transcript(
                                str(body.get("id") or ""))})
                        if path == "/notebook" and self.command == "GET":
                            q = (parse_qs(urlparse(self.path).query)
                                 .get("q") or [""])[0]
                            return self._send(200, {"notes": ma.list_notes(q)})
                        if path == "/notebook" and self.command == "POST":
                            return self._send(201, {"note": ma.add_note(
                                str(body.get("title") or ""),
                                str(body.get("body") or ""))})
                        if path == "/notebook/update" and self.command == "POST":
                            note = ma.update_note(
                                str(body.get("id") or ""),
                                str(body.get("title") or ""),
                                str(body.get("body") or ""))
                            if not note:
                                return self._send(404, {"error": "No such note."})
                            return self._send(200, {"note": note})
                        if path == "/notebook/delete" and self.command == "POST":
                            return self._send(200, {"deleted": ma.delete_note(
                                str(body.get("id") or ""))})
                        if path == "/canvas/workflows" and self.command == "GET":
                            return self._send(200, {
                                "workflows": ma.list_workflows()})
                        if path == "/canvas/workflows" and self.command == "POST":
                            return self._send(200, {
                                "workflow": ma.save_workflow(body)})
                        if path == "/canvas/delete" and self.command == "POST":
                            return self._send(200, {"deleted": ma.delete_workflow(
                                str(body.get("id") or ""))})
                        if path == "/canvas/run" and self.command == "POST":
                            return self._send(200, ma.run_workflow(
                                body.get("workflow") or body.get("id") or "",
                                str(body.get("input") or "")))
                        if path == "/backup/export" and self.command == "POST":
                            return self._send(200, ma.export_backup(
                                str(body.get("password") or ""),
                                include_vault=bool(body.get("include_vault"))))
                        if path == "/backup/import" and self.command == "POST":
                            return self._send(200, ma.import_backup(
                                str(body.get("password") or ""),
                                str(body.get("content_b64") or "")))
                        if path == "/safety/status" and self.command == "GET":
                            return self._send(200, ma.safety_status())
                        if path == "/safety/emergency-stop" \
                                and self.command == "POST":
                            status = ma.emergency_stop(
                                str(body.get("reason") or ""))
                            try:
                                stopped = sidecar.run_manager().stop_all()
                            except Exception:
                                stopped = {"stopped_runs": 0}
                            return self._send(200, {**status, **stopped})
                        if path == "/safety/resume" and self.command == "POST":
                            return self._send(200, ma.resume_safety())
                    except MultiAgentError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {
                        "error": f"Unknown route: {path}"})

                # -- Agent Memory --
                if path.startswith("/memory/"):
                    from agent_memory import MemoryError
                    from urllib.parse import parse_qs, urlparse

                    mem = sidecar.agent_memory()
                    try:
                        body = self._body() if self.command == "POST" else {}
                        query = parse_qs(urlparse(self.path).query)
                        q = lambda name: (query.get(name) or [""])[0]
                        if path == "/memory/list" and self.command == "GET":
                            return self._send(200, {"memories": mem.list(
                                scope=q("scope"), kind=q("kind"),
                                tag=q("tag"),
                                pinned_only=q("pinned") == "1",
                                include_archived=q("archived") == "1")})
                        if path == "/memory/search" and self.command == "GET":
                            return self._send(200, mem.search(
                                q("q"), scope=q("scope"), kind=q("kind"),
                                limit=int(q("limit") or 20)))
                        if path == "/memory/stats" and self.command == "GET":
                            return self._send(200, {
                                "stats": mem.stats(),
                                "settings": mem.get_settings()})
                        if path == "/memory/settings" and self.command == "POST":
                            return self._send(200, {
                                "settings": mem.update_settings(body)})
                        if path == "/memory/add" and self.command == "POST":
                            return self._send(200, mem.add(
                                body,
                                allow_duplicate=bool(
                                    body.get("allow_duplicate"))))
                        if path == "/memory/update" and self.command == "POST":
                            return self._send(200, mem.update(
                                str(body.get("id") or ""), body))
                        if path == "/memory/forget" and self.command == "POST":
                            return self._send(200, mem.forget(
                                str(body.get("id") or "")))
                        if path == "/memory/review" and self.command == "GET":
                            return self._send(200, {
                                "candidates": mem.list_review()})
                        if path == "/memory/review/approve" \
                                and self.command == "POST":
                            return self._send(200, mem.approve_review(
                                str(body.get("id") or ""),
                                body.get("edits") or None))
                        if path == "/memory/review/reject" \
                                and self.command == "POST":
                            return self._send(200, mem.reject_review(
                                str(body.get("id") or "")))
                        if path == "/memory/capture" and self.command == "POST":
                            return self._send(200, mem.capture_transcript(
                                str(body.get("transcript") or ""),
                                source=str(body.get("source") or "chat"),
                                scope=str(body.get("scope") or "user"),
                                force=True))
                        if path == "/memory/export" and self.command == "GET":
                            return self._send(200, mem.export_json())
                        if path == "/memory/import" and self.command == "POST":
                            return self._send(200, mem.import_json(
                                body.get("payload") or body))
                        if path == "/memory/mcp" and self.command == "POST":
                            return self._send(200, mem.handle_mcp(
                                str(body.get("tool") or ""),
                                body.get("args") or {}))
                    except MemoryError as e:
                        return self._send(400, {"error": str(e)})
                    except (TypeError, ValueError):
                        return self._send(400, {
                            "error": "That memory request was not "
                                     "understood."})
                    return self._send(404, {
                        "error": f"Unknown memory route: {path}"})

                # -- Skills Manager --
                if path.startswith("/skills-manager/"):
                    from skills_manager import SkillsError
                    from urllib.parse import parse_qs, urlparse

                    sm = sidecar.skills_manager()
                    try:
                        body = self._body() if self.command == "POST" else {}
                        query = parse_qs(urlparse(self.path).query)
                        q = lambda name: (query.get(name) or [""])[0]
                        if path == "/skills-manager/installed" and self.command == "GET":
                            return self._send(200, {
                                "skills": sm.list_installed(),
                                "settings": sm.settings()})
                        if path == "/skills-manager/settings" and self.command == "POST":
                            return self._send(200, {
                                "settings": sm.update_settings(body)})
                        if path == "/skills-manager/registry" and self.command == "GET":
                            return self._send(200, sm.browse_registry(q("source")))
                        if path == "/skills-manager/install" and self.command == "POST":
                            return self._send(200, sm.install(
                                str(body.get("name") or ""),
                                str(body.get("source") or "")))
                        if path == "/skills-manager/remove" and self.command == "POST":
                            return self._send(200, sm.remove(
                                str(body.get("name") or "")))
                        if path == "/skills-manager/enable" and self.command == "POST":
                            return self._send(200, sm.set_enabled(
                                str(body.get("name") or ""),
                                bool(body.get("enabled"))))
                        if path == "/skills-manager/detail" and self.command == "GET":
                            return self._send(200, {
                                "skill": sm.get_installed(q("name"))})
                        if path == "/skills-manager/run-script" and self.command == "POST":
                            return self._send(200, sm.run_script(
                                str(body.get("name") or ""),
                                str(body.get("script") or ""),
                                approved=bool(body.get("approved")),
                                args=body.get("args") or []))
                        if path == "/skills-manager/mcp" and self.command == "POST":
                            return self._send(200, sm.handle_mcp(
                                str(body.get("tool") or ""),
                                body.get("args") or {}))
                    except SkillsError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {
                        "error": f"Unknown skills-manager route: {path}"})

                # -- Add from link --
                if path.startswith("/add-from-link/"):
                    from add_from_link import AddFromLinkError

                    wizard = sidecar.add_from_link()
                    try:
                        body = self._body() if self.command == "POST" else {}
                        if path == "/add-from-link/analyze" and self.command == "POST":
                            return self._send(200, wizard.analyze(
                                url=str(body.get("url") or ""),
                                pasted_text=str(body.get("pasted_text") or ""),
                                upload=body.get("upload") or None))
                        if path == "/add-from-link/install" and self.command == "POST":
                            return self._send(200, wizard.install_draft(
                                body.get("draft") or {},
                                approved=bool(body.get("approved")),
                                env_values=body.get("env_values") or {}))
                    except AddFromLinkError as e:
                        return self._send(400, {"error": str(e)})
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {
                        "error": f"Unknown add-from-link route: {path}"})
                if path == "/updates/github" and self.command == "GET":
                    # GitHub Releases check (Settings -> About). Reports
                    # state + links only; never downloads/installs.
                    from urllib.parse import parse_qs, urlparse
                    from updates import check_github_updates

                    channel = (parse_qs(urlparse(self.path).query)
                               .get("channel") or ["latest"])[0]
                    status, result = check_github_updates(VERSION, channel)
                    return self._send(status, result)
                if path == "/about/info" and self.command == "GET":
                    eng = sidecar.engine()
                    return self._send(200, {
                        "app_version": VERSION,
                        "data_dir": str(sidecar.data_dir),
                        "engine_backend": eng.status()["backend"],
                        "engine_loaded": (eng.loaded or {}).get("id"),
                    })
                if path == "/about/open-data-dir" and self.command == "POST":
                    # Fixed path only (the app data dir) — no user input.
                    import subprocess
                    import sys as _sys
                    target = str(sidecar.data_dir)
                    try:
                        if _sys.platform.startswith("win"):
                            subprocess.Popen(["explorer", target])
                        elif _sys.platform == "darwin":
                            subprocess.Popen(["open", target])
                        else:
                            subprocess.Popen(["xdg-open", target])
                    except Exception as e:
                        return self._send(500, {"error": f"Could not open folder: {e}"})
                    return self._send(200, {"ok": True, "data_dir": target})
                if path == "/storage" and self.command == "GET":
                    # Settings > Storage: real sizes on disk.
                    import shutil as _shutil
                    def _dir_size(folder):
                        total = 0
                        try:
                            for f in Path(folder).rglob("*"):
                                try:
                                    if f.is_file() and not f.is_symlink():
                                        total += f.stat().st_size
                                except OSError:
                                    pass
                        except OSError:
                            pass
                        return total
                    eng = sidecar.engine()
                    disk = _shutil.disk_usage(sidecar.data_dir)
                    models = [m for m in eng.catalog() if m.get("installed")]
                    return self._send(200, {
                        "data_dir": str(sidecar.data_dir),
                        "models_dir": str(eng.dir),
                        "data_bytes": _dir_size(sidecar.data_dir),
                        "models_bytes": _dir_size(eng.dir),
                        "disk_total_bytes": disk.total,
                        "disk_free_bytes": disk.free,
                        "folders": eng.list_folders()["folders"],
                        "downloaded": [{
                            "id": m["id"], "name": m["name"],
                            "quant": m.get("quant"),
                            "installed_gb": m.get("installed_gb"),
                            "loaded": bool(m.get("loaded")),
                        } for m in models],
                    })
                if path == "/hf/status" and self.command == "GET":
                    # Hugging Face sign-in status only: whether a token
                    # exists on this machine (env or the standard token
                    # file). The token itself is never read out, sent
                    # anywhere, or stored by LocalBotz.
                    import os as _os
                    token_file = Path.home() / ".cache" / "huggingface" / "token"
                    signed_in = bool(_os.environ.get("HF_TOKEN")) or token_file.exists()
                    return self._send(200, {
                        "signed_in": signed_in,
                        "source": "environment" if _os.environ.get("HF_TOKEN")
                                  else "token file" if token_file.exists() else None,
                    })
                if path == "/usage" and self.command == "GET":
                    return self._send(200, sidecar.usage_summary())
                if path == "/dashboard/stats" and self.command == "GET":
                    from urllib.parse import parse_qs, urlparse

                    raw = (parse_qs(urlparse(self.path).query).get("range")
                           or ["7d"])[0]
                    days = {"7d": 7, "30d": 30}.get(raw)
                    if days is None:
                        return self._send(
                            400, {"error": "range must be 7d or 30d."})
                    return self._send(200, sidecar.dashboard_stats(days))
                if path == "/usage/record" and self.command == "POST":
                    body = self._body()
                    sidecar.record_usage(str(body.get("model") or "unknown"),
                                         int(body.get("tokens") or 0),
                                         str(body.get("kind") or "run"))
                    return self._send(200, {"ok": True})
                if path == "/data/delete-all" and self.command == "POST":
                    sidecar.delete_all_data()
                    return self._send(200, {"ok": True})
                # -- bots + routines (milestone 5) ---------------------
                if path == "/vps/templates" and self.command == "GET":
                    from bot_templates import fetch_templates

                    templates, source, note = fetch_templates(sidecar)
                    return self._send(200, {"templates": templates,
                                            "source": source, "note": note})
                if path == "/bots" and self.command == "GET":
                    return self._send(200, {"bots": sidecar.bots_store().list_bots()})
                if path == "/bots" and self.command == "POST":
                    from bots import LimitError

                    body = self._body()
                    try:
                        bot = sidecar.bots_store().create_bot(body)
                    except LimitError as e:
                        return self._send(403, {"error": str(e)})
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(200, bot)
                if path.startswith("/bots/"):
                    from bots import LimitError

                    rest = path[len("/bots/"):]
                    bid, _, suffix = rest.partition("/")
                    if suffix == "session" and self.command == "GET":
                        try:
                            session = sidecar.bots_store().get_or_create_bot_session(bid)
                        except ValueError as e:
                            return self._send(404, {"error": str(e)})
                        return self._send(200, {"session_id": session["id"]})
                    if self.command == "GET":
                        bot = sidecar.bots_store().get_bot(bid)
                        if not bot:
                            return self._send(404, {"error": "No such bot."})
                        return self._send(200, bot)
                    if self.command == "PATCH":
                        body = self._body()
                        try:
                            bot = sidecar.bots_store().update_bot(bid, body)
                        except LimitError as e:
                            return self._send(403, {"error": str(e)})
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                        if not bot:
                            return self._send(404, {"error": "No such bot."})
                        return self._send(200, bot)
                    if self.command == "DELETE":
                        if not sidecar.bots_store().delete_bot(bid):
                            return self._send(404, {"error": "No such bot."})
                        return self._send(200, {"ok": True})
                if path == "/routines" and self.command == "GET":
                    return self._send(200, {"routines": sidecar.routines_store().list_routines()})
                if path == "/routines" and self.command == "POST":
                    from bots import LimitError

                    body = self._body()
                    try:
                        routine = sidecar.routines_store().create_routine(
                            prompt=str(body.get("prompt") or ""),
                            trigger_type=str(body.get("trigger_type") or ""),
                            target_type=str(body.get("target_type") or ""),
                            target_id=str(body.get("target_id") or ""),
                            time_str=body.get("time"),
                            interval_minutes=body.get("interval_minutes"))
                    except LimitError as e:
                        return self._send(403, {"error": str(e)})
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(200, routine)
                if path == "/routines/runs" and self.command == "GET":
                    from urllib.parse import parse_qs, urlparse

                    limit = int((parse_qs(urlparse(self.path).query).get("limit")
                                 or ["50"])[0] or 50)
                    return self._send(200, {"runs": sidecar.routines_store().list_runs(
                        limit=max(1, min(limit, 500)))})
                if path.startswith("/routines/"):
                    from routines import trigger_routine

                    rest = path[len("/routines/"):]
                    rid, _, suffix = rest.partition("/")
                    if suffix == "run" and self.command == "POST":
                        try:
                            trigger_routine(sidecar, rid)
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                        return self._send(202, {"ok": True, "run": "started"})
                    if self.command == "GET":
                        routine = sidecar.routines_store().get_routine(rid)
                        if not routine:
                            return self._send(404, {"error": "No such routine."})
                        return self._send(200, routine)
                    if self.command == "PATCH":
                        body = self._body()
                        try:
                            routine = sidecar.routines_store().update_routine(rid, body)
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                        if not routine:
                            return self._send(404, {"error": "No such routine."})
                        return self._send(200, routine)
                    if self.command == "DELETE":
                        if not sidecar.routines_store().delete_routine(rid):
                            return self._send(404, {"error": "No such routine."})
                        return self._send(200, {"ok": True})
                # -- notifications (milestone 7) -----------------------
                if path == "/notifications" and self.command == "GET":
                    from urllib.parse import parse_qs, urlparse

                    from notifications import NotificationsStore

                    store = NotificationsStore(sidecar)
                    limit = int((parse_qs(urlparse(self.path).query).get("limit")
                                 or ["100"])[0] or 100)
                    return self._send(200, {
                        "notifications": store.list(limit=max(1, min(limit, 500))),
                        "unread": store.unread_count()})
                if path == "/notifications/read" and self.command == "POST":
                    from notifications import NotificationsStore

                    store = NotificationsStore(sidecar)
                    body = self._body()
                    if body.get("all"):
                        store.mark_all_read()
                    elif body.get("id") is not None:
                        if not store.mark_read(int(body.get("id") or 0)):
                            return self._send(404, {"error": "No such notification."})
                    else:
                        return self._send(400, {"error": "Pass id or all: true."})
                    return self._send(200, {"ok": True,
                                            "unread": store.unread_count()})
                if path == "/notifications/clear" and self.command == "POST":
                    from notifications import NotificationsStore

                    NotificationsStore(sidecar).clear()
                    return self._send(200, {"ok": True})
                if path == "/launch-at-login" and self.command == "GET":
                    from launch_at_login import get_launch_at_login

                    return self._send(200, get_launch_at_login())
                if path == "/launch-at-login" and self.command == "POST":
                    from launch_at_login import set_launch_at_login

                    body = self._body()
                    return self._send(200, set_launch_at_login(
                        bool(body.get("enabled"))))
                # -- library (milestone 6) -----------------------------
                if path == "/library/plan" and self.command == "GET":
                    from library_limits import library_limits

                    return self._send(200, library_limits(sidecar))
                if path == "/library/pricing" and self.command == "GET":
                    # Public gateway pricing, proxied like /vps/starters.
                    # Unreachable gateway -> honest empty list, not a 502.
                    status, resp = sidecar._vps("GET", "/v1/pricing")
                    if status == 200 and isinstance(resp, dict):
                        return self._send(200, resp)
                    return self._send(200, {"models": [], "note":
                                            "Pricing is not published yet."})
                if path == "/library/connectors" and self.command == "GET":
                    from connectors import list_connectors

                    return self._send(200, {"connectors": list_connectors(sidecar)})
                if path == "/library/connectors" and self.command == "POST":
                    from connectors import save_connector

                    try:
                        return self._send(200, save_connector(sidecar, self._body()))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                if path.startswith("/library/connectors/") and self.command == "POST":
                    from connectors import test_connector

                    rest = path[len("/library/connectors/"):]
                    name, _, suffix = rest.partition("/")
                    if suffix == "test":
                        try:
                            return self._send(200, test_connector(sidecar, name))
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                    return self._send(404, {"error": "Unknown connector action."})
                if path.startswith("/library/connectors/") and self.command == "DELETE":
                    from connectors import delete_connector

                    name = path[len("/library/connectors/"):]
                    if not delete_connector(sidecar, name):
                        return self._send(404, {"error": "No such connector."})
                    return self._send(200, {"ok": True})
                if path == "/library/messaging" and self.command == "GET":
                    from messaging import get_messaging

                    return self._send(200, get_messaging(sidecar))
                if path == "/library/messaging" and self.command == "PUT":
                    from messaging import update_messaging

                    try:
                        return self._send(200, update_messaging(sidecar, self._body()))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                if path.startswith("/library/messaging/") and self.command == "POST":
                    from messaging import (connect_service, disconnect_service,
                                           test_service)

                    rest = path[len("/library/messaging/"):]
                    svc, _, action = rest.partition("/")
                    try:
                        if action == "connect":
                            return self._send(200, connect_service(sidecar, svc, self._body()))
                        if action == "disconnect":
                            return self._send(200, disconnect_service(sidecar, svc))
                        if action == "test":
                            return self._send(200, test_service(sidecar, svc))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                    return self._send(404, {"error": "Unknown messaging action."})
                if path == "/library/mcp" and self.command == "GET":
                    from mcp import list_servers

                    return self._send(200, {"servers": list_servers(sidecar)})
                if path == "/library/mcp" and self.command == "POST":
                    from bots import LimitError
                    from mcp import create_server

                    try:
                        return self._send(200, create_server(sidecar, self._body()))
                    except LimitError as e:
                        return self._send(403, {"error": str(e)})
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/library/mcp/import" and self.command == "POST":
                    from bots import LimitError
                    from mcp import import_servers

                    try:
                        return self._send(200, {"servers": import_servers(sidecar, self._body())})
                    except LimitError as e:
                        return self._send(403, {"error": str(e)})
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                if path.startswith("/library/mcp/"):
                    from mcp import (delete_server, get_server, server_logs,
                                     sign_in, restart_server, update_server)

                    rest = path[len("/library/mcp/"):]
                    sid, _, suffix = rest.partition("/")
                    if suffix == "restart" and self.command == "POST":
                        try:
                            return self._send(200, restart_server(sidecar, sid))
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                    if suffix == "logs" and self.command == "GET":
                        srv = get_server(sidecar, sid)
                        if not srv:
                            return self._send(404, {"error": "No such server."})
                        return self._send(200, {"logs": server_logs(sidecar, sid)})
                    if suffix == "signin" and self.command == "POST":
                        try:
                            return self._send(200, sign_in(sidecar, sid, self._body()))
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                    if self.command == "GET":
                        srv = get_server(sidecar, sid)
                        if not srv:
                            return self._send(404, {"error": "No such server."})
                        return self._send(200, srv)
                    if self.command == "PATCH":
                        try:
                            srv = update_server(sidecar, sid, self._body())
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                        if not srv:
                            return self._send(404, {"error": "No such server."})
                        return self._send(200, srv)
                    if self.command == "DELETE":
                        if not delete_server(sidecar, sid):
                            return self._send(404, {"error": "No such server."})
                        return self._send(200, {"ok": True})
                if path == "/library/skills" and self.command == "GET":
                    from skills import list_skills

                    return self._send(200, list_skills(sidecar))
                if path == "/library/skills/import" and self.command == "POST":
                    from skills import import_skill

                    try:
                        return self._send(200, import_skill(sidecar, self._body()))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                if path.startswith("/library/skills/"):
                    from skills import delete_skill, get_skill, update_skill

                    skid = path[len("/library/skills/"):]
                    if self.command == "GET":
                        skill = get_skill(sidecar, skid)
                        if not skill:
                            return self._send(404, {"error": "No such skill."})
                        return self._send(200, skill)
                    if self.command == "PATCH":
                        try:
                            skill = update_skill(sidecar, skid, self._body())
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                        if not skill:
                            return self._send(404, {"error": "No such skill."})
                        return self._send(200, skill)
                    if self.command == "DELETE":
                        try:
                            deleted = delete_skill(sidecar, skid)
                        except ValueError as e:
                            return self._send(400, {"error": str(e)})
                        if not deleted:
                            return self._send(404, {"error": "No such skill."})
                        return self._send(200, {"ok": True})
                if path == "/library/tool-groups" and self.command == "GET":
                    from tools import list_tool_groups

                    return self._send(200, {"groups": list_tool_groups(sidecar)})
                if path == "/library/tool-groups" and self.command == "PUT":
                    from tools import set_tool_group

                    try:
                        return self._send(200, set_tool_group(sidecar, self._body()))
                    except ValueError as e:
                        return self._send(400, {"error": str(e)})
                # -- Ollama (local models) ---------------------------
                if path == "/ollama/status" and self.command == "GET":
                    return self._send(200, sidecar.ollama_status())
                if path == "/ollama/models" and self.command == "GET":
                    st = sidecar.ollama_status()
                    return self._send(200, {"running": st["running"], "url": st["url"],
                                            "version": st.get("version"),
                                            "models": st["models"],
                                            "resolved_default": st.get("resolved_default"),
                                            "error": st.get("error")})
                if path == "/ollama/hardware" and self.command == "GET":
                    return self._send(200, sidecar.hardware_info())
                if path == "/ollama/pull" and self.command == "POST":
                    body = self._body()
                    name = str(body.get("name") or "").strip()
                    if not re.match(r"^[A-Za-z0-9][A-Za-z0-9._:/-]{0,127}$", name):
                        return self._send(400, {"error": "Not a valid model name."})
                    try:
                        req = urllib.request.Request(
                            sidecar.ollama_url() + "/api/pull", method="POST",
                            data=json.dumps({"name": name, "stream": True}).encode(),
                            headers={"Content-Type": "application/json"})
                        upstream = urllib.request.urlopen(req, timeout=3600)
                    except urllib.error.HTTPError as e:
                        try:
                            detail = json.loads(e.read() or b"{}")
                        except Exception:
                            detail = {}
                        return self._send(e.code, {"error": detail.get("error")
                                                   or f"Ollama refused the pull (HTTP {e.code})."})
                    except Exception as e:
                        return self._send(502, {"error": f"Could not reach Ollama: {e}"})
                    self._stream_start()
                    try:
                        for raw in upstream:
                            line = raw.strip()
                            if line:
                                self._stream_chunk(line)
                    except (BrokenPipeError, ConnectionResetError):
                        # The user stopped the pull; close the upstream
                        # stream and stop quietly.
                        try:
                            upstream.close()
                        except Exception:
                            pass
                        return None
                    finally:
                        try:
                            upstream.close()
                        except Exception:
                            pass
                    self._stream_end()
                    return None
                if path.startswith("/ollama/models/") and self.command == "DELETE":
                    from urllib.parse import unquote
                    name = unquote(path[len("/ollama/models/"):]).strip()
                    if not name:
                        return self._send(400, {"error": "No model name."})
                    status, resp = sidecar._ollama_req(
                        "DELETE", "/api/delete", {"name": name}, timeout=60)
                    if status == 0:
                        return self._send(502, {"error": resp.get("error", "Ollama is not running.")})
                    if status >= 400:
                        return self._send(status, {"error": resp.get("error", f"Ollama answered HTTP {status}.")})
                    return self._send(200, {"ok": True, "deleted": name})
                if path == "/ollama/chat" and self.command == "POST":
                    body = self._body()
                    picked = str(body.get("model") or "app-default").strip()
                    text = str(body.get("message") or "").strip()
                    if not text:
                        return self._send(400, {"error": "The message is empty."})
                    if picked.startswith(("cloud:", "hub:")):
                        return self._send(400, {"error": "Hub/cloud models chat through agent runs (/runs) — the app routes them there."})
                    if picked.startswith("airllm:"):
                        return self._send(400, {"error": "AirLLM models chat through /airllm/chat — the app routes them there."})
                    model = picked[len("ollama:"):] if picked.startswith("ollama:") else picked
                    if model == "app-default":
                        resolved = sidecar.resolve_app_default()
                        if not resolved:
                            st = sidecar.ollama_status()
                            if not st["running"]:
                                return self._send(502, {"error": "Ollama is not running on this computer. Start Ollama, or pull a model in Settings → Models."})
                            return self._send(400, {"error": "No local model is installed yet. Pull one in Settings → Models."})
                        model = resolved
                    sid = str(body.get("session_id") or "").strip()
                    if sid:
                        session = sidecar.get_session(sid)
                        if not session:
                            return self._send(404, {"error": "No such session."})
                    else:
                        settings = sidecar.get_settings()
                        session = sidecar.create_session(
                            title=text[:60],
                            folder=str(settings.get("lastUsedFolder") or ""),
                            model=picked,
                            permission_mode=str(body.get("permission_mode") or "ask"))
                        sid = session["id"]
                    sidecar.add_message(sid, "user", text)
                    # Transcript: system (global instructions, if any) +
                    # the last 20 messages, each capped at 4000 chars.
                    transcript: list[dict] = []
                    global_instructions = str(sidecar.get_settings().get("globalInstructions") or "").strip()
                    if global_instructions:
                        transcript.append({"role": "system", "content": global_instructions[:4000]})
                    full = sidecar.get_session(sid) or {"messages": []}
                    for m in full["messages"][-20:]:
                        role = m["role"] if m["role"] in ("user", "assistant", "system") else "user"
                        transcript.append({"role": role, "content": str(m["content"])[:4000]})
                    try:
                        req = urllib.request.Request(
                            sidecar.ollama_url() + "/api/chat", method="POST",
                            data=json.dumps({"model": model, "messages": transcript,
                                           "stream": True}).encode(),
                            headers={"Content-Type": "application/json"})
                        upstream = urllib.request.urlopen(req, timeout=600)
                    except urllib.error.HTTPError as e:
                        try:
                            detail = json.loads(e.read() or b"{}")
                        except Exception:
                            detail = {}
                        return self._send(e.code, {"error": detail.get("error")
                                                   or f"Ollama refused the chat (HTTP {e.code}). Is '{model}' installed?"})
                    except Exception as e:
                        return self._send(502, {"error": f"Could not reach Ollama: {e}"})
                    self._stream_start()
                    content_parts: list[str] = []
                    tokens = 0
                    stopped = False
                    try:
                        for raw in upstream:
                            line = raw.strip()
                            if not line:
                                continue
                            try:
                                event = json.loads(line)
                            except Exception:
                                continue
                            if event.get("done"):
                                tokens = int((event.get("prompt_eval_count") or 0)
                                             + (event.get("eval_count") or 0))
                                break
                            piece = ((event.get("message") or {}).get("content") or "")
                            if piece:
                                content_parts.append(piece)
                                self._stream_chunk(json.dumps(
                                    {"type": "token", "text": piece}).encode())
                    except (BrokenPipeError, ConnectionResetError):
                        stopped = True
                    finally:
                        try:
                            upstream.close()
                        except Exception:
                            pass
                    reply = "".join(content_parts)
                    msg = sidecar.add_message(sid, "assistant", reply, model=model,
                                              tokens=tokens, stopped=stopped)
                    if tokens:
                        sidecar.record_usage(model, tokens, kind="chat")
                    try:
                        self._stream_json({"type": "done", "session_id": sid,
                                           "message_id": msg["id"], "model": model,
                                           "tokens": tokens, "stopped": stopped,
                                           "title": (sidecar.get_session(sid) or {}).get("title", "")})
                        self._stream_end()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return None
                # -- AirLLM (local models for weak PCs) ---------------
                # AirLLM streams a model's layers from disk, so a big
                # model runs on a small GPU — or on CPU only. All
                # traffic stays on the PC; the provider is a pip
                # dependency (Apache 2.0), never our code.
                if path == "/airllm/status" and self.command == "GET":
                    return self._send(200, sidecar.airllm_provider().status())
                if path == "/airllm/models" and self.command == "GET":
                    provider = sidecar.airllm_provider()
                    return self._send(200, {"installed": provider.is_installed()["installed"],
                                            "models": provider.list_models(),
                                            "loaded": provider.status()["loaded"]})
                if path == "/airllm/recommendations" and self.command == "GET":
                    provider = sidecar.airllm_provider()
                    hw = sidecar.hardware_info()
                    return self._send(200, provider.recommendations(
                        hw["ram_total_gb"], hw["gpu"]["vram_gb"] if hw["gpu"] else 0))
                if path == "/airllm/install" and self.command == "POST":
                    # pip-install airllm + the right torch build into
                    # this Python. A packaged (frozen) release build
                    # has no pip environment to install into — say so
                    # honestly instead of failing obscurely.
                    if getattr(sys, "frozen", False):
                        return self._send(400, {"error": "This is a packaged build — Python packages cannot be installed into it. AirLLM needs to be bundled with the app installer (a later release item)."})
                    provider = sidecar.airllm_provider()
                    if provider.status()["busy"]:
                        return self._send(409, {"error": "AirLLM is busy — wait for the current download, load or chat to finish."})
                    hw = sidecar.hardware_info()
                    has_cuda = bool(hw["gpu"])
                    py = sys.executable
                    cpu_index = ["--index-url", "https://download.pytorch.org/whl/cpu"]
                    steps = ([[py, "-m", "pip", "install", "airllm", "torch"]] if has_cuda else
                             [[py, "-m", "pip", "install", "torch"] + cpu_index,
                              [py, "-m", "pip", "install", "airllm"]])
                    self._stream_start()
                    failed = None
                    try:
                        for cmd in steps:
                            pkg = "airllm + torch" if "airllm" in cmd else "torch (CPU build)"
                            self._stream_json({"type": "progress", "stage": "installing",
                                               "detail": f"Installing {pkg} — this downloads a few hundred MB, please wait…"})
                            proc = subprocess.Popen(
                                cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, bufsize=1)
                            out_lines: list[str] = []
                            for line in proc.stdout or []:
                                line = line.rstrip()
                                out_lines.append(line)
                                if "Downloading" in line or "Installing collected" in line or "Successfully installed" in line:
                                    self._stream_json({"type": "progress", "stage": "installing",
                                                       "detail": line[:200]})
                            proc.wait()
                            if proc.returncode != 0:
                                tail = "\n".join(out_lines[-5:])
                                if "externally-managed-environment" in tail:
                                    # Debian/Ubuntu system Python refuses
                                    # pip without a flag; retry once with
                                    # it, and say so.
                                    self._stream_json({"type": "progress", "stage": "installing",
                                                       "detail": "This Python is system-managed — retrying with --break-system-packages…"})
                                    cmd2 = cmd + ["--break-system-packages"]
                                    proc2 = subprocess.run(cmd2, capture_output=True, text=True, timeout=3600)
                                    if proc2.returncode != 0:
                                        failed = (proc2.stdout + proc2.stderr)[-800:]
                                        break
                                else:
                                    failed = tail or f"pip exited {proc.returncode}"
                                    break
                        if failed:
                            self._stream_json({"type": "error", "error": f"Could not install AirLLM:\n{failed}"})
                        else:
                            self._stream_json({"type": "progress", "stage": "done",
                                               "detail": "AirLLM is installed."})
                            self._stream_json({"type": "done", "ok": True})
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        try:
                            self._stream_end()
                        except Exception:
                            pass
                    return None
                if path == "/airllm/download" and self.command == "POST":
                    from airllm_provider import AirLLMError
                    body = self._body()
                    repo_id = str(body.get("repo_id") or body.get("name") or "").strip()
                    provider = sidecar.airllm_provider()
                    if not repo_id:
                        return self._send(400, {"error": "Which model? Give a Hugging Face repo id, e.g. Qwen/Qwen2.5-0.5B-Instruct."})
                    # Disk check first, before streaming — a refusal
                    # is a plain 400, not a half-started download.
                    check = provider.disk_check(repo_id)
                    if not check["ok"]:
                        return self._send(400, {"error": check["error"]})
                    if provider.status()["busy"]:
                        return self._send(409, {"error": "AirLLM is busy — wait for the current download, load or chat to finish."})
                    self._stream_start()
                    try:
                        def _emit(event):
                            self._stream_json(event)
                        provider.download_model(repo_id, on_event=_emit)
                        self._stream_json({"type": "done", "ok": True, "repo_id": repo_id})
                    except AirLLMError as e:
                        self._stream_json({"type": "error", "error": str(e)})
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        try:
                            self._stream_end()
                        except Exception:
                            pass
                    return None
                if path == "/airllm/load" and self.command == "POST":
                    from airllm_provider import AirLLMError
                    body = self._body()
                    name = str(body.get("name") or body.get("repo_id") or "").strip()
                    provider = sidecar.airllm_provider()
                    if not name:
                        return self._send(400, {"error": "Which model? Pick one that is already downloaded."})
                    self._stream_start()
                    try:
                        provider.load_model(name, on_event=lambda e: self._stream_json(e))
                        self._stream_json({"type": "done", "ok": True, "loaded": name})
                    except AirLLMError as e:
                        self._stream_json({"type": "error", "error": str(e)})
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        try:
                            self._stream_end()
                        except Exception:
                            pass
                    return None
                if path == "/airllm/unload" and self.command == "POST":
                    return self._send(200, sidecar.airllm_provider().unload())
                if path == "/airllm/stop" and self.command == "POST":
                    # Generation is atomic — this only marks the reply
                    # stopped once it finishes (see /airllm/chat).
                    sidecar.airllm_provider().request_stop()
                    return self._send(200, {"ok": True})
                if path.startswith("/airllm/models/") and self.command == "DELETE":
                    from urllib.parse import unquote
                    from airllm_provider import AirLLMError
                    repo_id = unquote(path[len("/airllm/models/"):]).strip()
                    if not repo_id:
                        return self._send(400, {"error": "No model name."})
                    try:
                        return self._send(200, sidecar.airllm_provider().delete_model(repo_id))
                    except AirLLMError as e:
                        return self._send(400, {"error": str(e)})
                if path == "/airllm/chat" and self.command == "POST":
                    from airllm_provider import AirLLMError
                    body = self._body()
                    picked = str(body.get("model") or "").strip()
                    text = str(body.get("message") or "").strip()
                    if not text:
                        return self._send(400, {"error": "The message is empty."})
                    model_name = picked[len("airllm:"):] if picked.startswith("airllm:") else picked
                    if not model_name:
                        return self._send(400, {"error": "Pick an AirLLM model first — download one in Settings → Models."})
                    provider = sidecar.airllm_provider()
                    if not provider.is_installed()["installed"]:
                        return self._send(400, {"error": "AirLLM is not installed yet — install it in Settings → Models → AirLLM."})
                    if provider.status()["loaded"] != model_name:
                        return self._send(400, {"error": f"{model_name} is not loaded yet — load it in Settings → Models → AirLLM first."})
                    if provider.status()["busy"]:
                        return self._send(409, {"error": "AirLLM is already running a chat — wait for it to finish, then try again."})
                    sid = str(body.get("session_id") or "").strip()
                    if sid:
                        session = sidecar.get_session(sid)
                        if not session:
                            return self._send(404, {"error": "No such session."})
                    else:
                        settings = sidecar.get_settings()
                        session = sidecar.create_session(
                            title=text[:60],
                            folder=str(settings.get("lastUsedFolder") or ""),
                            model=picked,
                            permission_mode=str(body.get("permission_mode") or "ask"))
                        sid = session["id"]
                    sidecar.add_message(sid, "user", text)
                    transcript: list[dict] = []
                    global_instructions = str(sidecar.get_settings().get("globalInstructions") or "").strip()
                    if global_instructions:
                        transcript.append({"role": "system", "content": global_instructions[:4000]})
                    full = sidecar.get_session(sid) or {"messages": []}
                    for m in full["messages"][-20:]:
                        role = m["role"] if m["role"] in ("user", "assistant", "system") else "user"
                        transcript.append({"role": role, "content": str(m["content"])[:4000]})
                    self._stream_start()
                    stopped = False
                    try:
                        # Atomic generation: the reply comes back whole,
                        # then streams to the frontend in word chunks so
                        # it still renders progressively. Word-chunking
                        # is display only — never a token-timing claim.
                        reply, tokens = provider.chat(transcript, max_new_tokens=256)
                        stopped = provider.stop_requested
                        words = reply.split(" ")
                        for i, word in enumerate(words):
                            piece = word + (" " if i < len(words) - 1 else "")
                            if piece:
                                self._stream_chunk(json.dumps(
                                    {"type": "token", "text": piece}).encode())
                    except AirLLMError as e:
                        # Generation failed before any token streamed —
                        # the stream is already open, so the error goes
                        # out as an event and nothing is persisted.
                        try:
                            self._stream_json({"type": "error", "error": str(e)})
                            self._stream_end()
                        except (BrokenPipeError, ConnectionResetError):
                            pass
                        return None
                    except (BrokenPipeError, ConnectionResetError):
                        stopped = True
                    msg = sidecar.add_message(sid, "assistant", reply,
                                              model=f"airllm:{model_name}",
                                              tokens=tokens, stopped=stopped)
                    if tokens:
                        sidecar.record_usage(f"airllm:{model_name}", tokens, kind="chat")
                    try:
                        self._stream_json({"type": "done", "session_id": sid,
                                           "message_id": msg["id"],
                                           "model": f"airllm:{model_name}",
                                           "tokens": tokens, "stopped": stopped,
                                           "title": (sidecar.get_session(sid) or {}).get("title", "")})
                        self._stream_end()
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    return None
                # -- agent runs (tools + artifacts) ------------------
                # A run is a state machine the frontend polls: the
                # model may call tools, mutating ones wait for the
                # user's approval in Ask/Edit modes, and artifacts
                # land in the workspace. See sidecar/agent.py.
                if path == "/runs" and self.command == "POST":
                    import agent as agent_mod
                    body = self._body()
                    text = str(body.get("message") or "").strip()
                    if not text:
                        return self._send(400, {"error": "The message is empty."})
                    picked = str(body.get("model") or "app-default").strip()
                    # hub:<alias> and legacy cloud:<provider> route
                    # through Creator Hub (see sidecar/hub_client.py).
                    sid = str(body.get("session_id") or "").strip()
                    permission_mode = str(body.get("permission_mode") or "ask")
                    if sid:
                        session = sidecar.get_session(sid)
                        if not session:
                            return self._send(404, {"error": "No such session."})
                        permission_mode = session["permission_mode"]
                        if body.get("model"):
                            picked = body["model"]
                    else:
                        settings = sidecar.get_settings()
                        session = sidecar.create_session(
                            title=text[:60],
                            folder=str(settings.get("lastUsedFolder") or ""),
                            model=picked,
                            permission_mode=permission_mode)
                        sid = session["id"]
                    sidecar.add_message(sid, "user", text)
                    try:
                        run = sidecar.run_manager().start_run(
                            sid, text, picked, permission_mode,
                            int(body.get("max_steps") or agent_mod.DEFAULT_MAX_STEPS))
                    except agent_mod.RunError as e:
                        return self._send(409, {"error": str(e)})
                    return self._send(200, run)
                if path.startswith("/runs/"):
                    rest = path[len("/runs/"):]
                    run_id, _, action = rest.partition("/")
                    manager = sidecar.run_manager()
                    if action == "approve" and self.command == "POST":
                        import agent as agent_mod
                        try:
                            return self._send(200, manager.approve(
                                run_id, str(self._body().get("decision") or "")))
                        except agent_mod.RunError as e:
                            return self._send(400, {"error": str(e)})
                    if action == "stop" and self.command == "POST":
                        import agent as agent_mod
                        try:
                            return self._send(200, manager.stop(run_id))
                        except agent_mod.RunError as e:
                            return self._send(400, {"error": str(e)})
                    if action == "continue" and self.command == "POST":
                        import agent as agent_mod
                        try:
                            return self._send(200, manager.continue_run(run_id))
                        except agent_mod.RunError as e:
                            return self._send(400, {"error": str(e)})
                    if not action and self.command == "GET":
                        run = manager.get_run(run_id)
                        if not run:
                            return self._send(404, {"error": "No such run."})
                        if run.get("status") == "error":
                            # The endpoint that knows the run failed:
                            # notify once per run.
                            try:
                                from notifications import add_notification

                                add_notification(
                                    sidecar, "run_failed", "Run failed",
                                    (run.get("error") or "The run failed.")[:200],
                                    dedupe_key=f"run_failed:{run_id}")
                            except Exception:
                                pass
                        return self._send(200, run)
                # -- artifacts ----------------------------------------
                if path == "/artifacts" and self.command == "GET":
                    import tools as tools_mod
                    from urllib.parse import parse_qs, urlparse
                    query = parse_qs(urlparse(self.path).query)
                    return self._send(200, {"artifacts": tools_mod.list_artifacts(
                        sidecar,
                        session_id=(query.get("session_id") or [None])[0],
                        query=(query.get("q") or [None])[0])})
                if path.startswith("/artifacts/"):
                    import tools as tools_mod
                    rest = path[len("/artifacts/"):]
                    artifact_id, _, suffix = rest.partition("/")
                    if suffix == "download" and self.command == "GET":
                        art = tools_mod.get_artifact(sidecar, artifact_id)
                        if not art:
                            return self._send(404, {"error": "No such artifact."})
                        try:
                            data = Path(art["path"]).read_bytes()
                        except Exception:
                            return self._send(404, {"error": "The artifact file is gone."})
                        return self._send_file(art["filename"], data)
                    if not suffix and self.command == "GET":
                        art = tools_mod.get_artifact(sidecar, artifact_id)
                        if not art:
                            return self._send(404, {"error": "No such artifact."})
                        return self._send(200, art)
                    if not suffix and self.command == "PATCH":
                        try:
                            renamed = tools_mod.rename_artifact(
                                sidecar, artifact_id,
                                str(self._body().get("title") or ""))
                        except tools_mod.ToolError as e:
                            return self._send(400, {"error": str(e)})
                        if not renamed:
                            return self._send(404, {"error": "No such artifact."})
                        return self._send(200, renamed)
                    if not suffix and self.command == "DELETE":
                        if not tools_mod.delete_artifact(sidecar, artifact_id):
                            return self._send(404, {"error": "No such artifact."})
                        return self._send(200, {"ok": True})
                # -- tool call log ------------------------------------
                if path == "/tools/log" and self.command == "GET":
                    import tools as tools_mod
                    from urllib.parse import parse_qs, urlparse
                    query = parse_qs(urlparse(self.path).query)
                    try:
                        limit = int((query.get("limit") or ["100"])[0])
                    except Exception:
                        limit = 100
                    return self._send(200, {"log": tools_mod.list_tool_log(
                        sidecar, limit=limit,
                        session_id=(query.get("session_id") or [None])[0])})
                # -- sessions ----------------------------------------
                if path == "/sessions" and self.command == "GET":
                    return self._send(200, {"sessions": sidecar.list_sessions()})
                if path == "/sessions" and self.command == "POST":
                    body = self._body()
                    return self._send(200, sidecar.create_session(
                        title=str(body.get("title") or ""),
                        folder=str(body.get("folder") or ""),
                        model=str(body.get("model") or "app-default"),
                        permission_mode=str(body.get("permission_mode") or "ask")))
                if path.startswith("/sessions/"):
                    rest = path[len("/sessions/"):]
                    sid, _, suffix = rest.partition("/")
                    if suffix == "continue" and self.command == "POST":
                        session = sidecar.get_session(sid)
                        if not session:
                            return self._send(404, {"error": "No such session."})
                        messages = session.get("messages") or []
                        if not messages:
                            return self._send(400, {"error": "Nothing to summarise yet — the session has no messages."})
                        transcript_lines = []
                        for m in messages:
                            transcript_lines.append(f"{m['role']}: {m['content']}")
                        transcript = "\n".join(transcript_lines)[:8000]
                        summary = ""
                        resolved = sidecar.resolve_app_default()
                        if resolved:
                            status, resp = sidecar._ollama_req("POST", "/api/chat", {
                                "model": resolved, "stream": False,
                                "messages": [
                                    {"role": "system", "content": "Summarise only what is in this transcript, in a few short bullet points. Do not add facts, dates or names that are not in the transcript. If something is unclear, say so instead of guessing."},
                                    {"role": "user", "content": f"Transcript:\n{transcript}"}]},
                                timeout=120)
                            if status == 200:
                                summary = str(((resp.get("message") or {}).get("content") or "")).strip()
                        if not summary:
                            first = messages[0]["created_at"]
                            last = messages[-1]["created_at"]
                            summary = (f"Previous session '{session['title']}' had {len(messages)} message(s), "
                                       f"from {time.strftime('%Y-%m-%d %H:%M', time.localtime(first))} "
                                       f"to {time.strftime('%Y-%m-%d %H:%M', time.localtime(last))}. "
                                       "No local model was available to summarise it, so this is only the factual outline — nothing was added or invented.")
                        new_session = sidecar.create_session(
                            title=f"Continued: {session['title']}"[:120],
                            folder=session["folder"], model=session["model"],
                            permission_mode=session["permission_mode"])
                        sidecar.add_message(new_session["id"], "system",
                                            f"Summary of the previous session:\n{summary}")
                        new_session["messages"] = sidecar.get_session(new_session["id"])["messages"]
                        return self._send(200, {"session": new_session, "summary": summary})
                    if suffix == "messages" and self.command == "POST":
                        body = self._body()
                        if not sidecar.get_session(sid):
                            return self._send(404, {"error": "No such session."})
                        role = str(body.get("role") or "user")
                        content = str(body.get("content") or "")
                        if role not in ("user", "assistant", "system") or not content:
                            return self._send(400, {"error": "A message needs a role and content."})
                        return self._send(200, sidecar.add_message(
                            sid, role, content, model=str(body.get("model") or ""),
                            tokens=int(body.get("tokens") or 0),
                            stopped=bool(body.get("stopped"))))
                    if not suffix and self.command == "GET":
                        session = sidecar.get_session(sid)
                        if not session:
                            return self._send(404, {"error": "No such session."})
                        return self._send(200, session)
                    if not suffix and self.command == "PATCH":
                        updated = sidecar.update_session(sid, self._body())
                        if not updated:
                            return self._send(404, {"error": "No such session."})
                        return self._send(200, updated)
                    if not suffix and self.command == "DELETE":
                        if not sidecar.delete_session(sid):
                            return self._send(404, {"error": "No such session."})
                        return self._send(200, {"ok": True})
                # -- local folders (folder picker) --------------------
                if path == "/fs/dirs" and self.command == "GET":
                    from urllib.parse import parse_qs, urlparse
                    query = parse_qs(urlparse(self.path).query)
                    raw = (query.get("path") or [""])[0]
                    target = Path(raw).expanduser() if raw else Path.home()
                    try:
                        target = target.resolve()
                    except Exception:
                        return self._send(400, {"error": "Not a valid folder path."})
                    if not target.is_dir():
                        return self._send(400, {"error": "That folder does not exist."})
                    try:
                        dirs = sorted(d.name for d in target.iterdir()
                                      if d.is_dir() and not d.name.startswith("."))
                    except Exception as e:
                        return self._send(400, {"error": f"Cannot list that folder: {e}"})
                    return self._send(200, {"path": str(target),
                                            "parent": str(target.parent),
                                            "home": str(Path.home()),
                                            "dirs": dirs[:200]})
                return self._send(404, {"error": f"Unknown sidecar route: {path}"})
            except Exception:
                traceback.print_exc()
                return self._send(500, {"error": "Sidecar error. See the sidecar log."})

    return Handler


class QuietServer(ThreadingHTTPServer):
    """ThreadingHTTPServer that stays silent when a client goes away.

    Browsers open speculative connections and close them before sending a
    request; the stdlib logs a full traceback for that by default. A client
    disconnect is not an error, so swallow it and only log real failures.
    """

    def handle_error(self, request, client_address):
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def main() -> None:
    parser = argparse.ArgumentParser(description="LocalBotz sidecar")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT)
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--data-dir", default=None)
    parser.add_argument("--vps-url", default=os.environ.get("LOCALBOTZ_VPS_URL", DEFAULT_VPS_URL))
    args = parser.parse_args()

    token = os.environ.get("LOCALBOTZ_SIDECAR_TOKEN") or secrets.token_hex(24)
    data_dir = Path(args.data_dir) if args.data_dir else default_data_dir()
    sidecar = Sidecar(data_dir, args.vps_url, token)
    server = QuietServer((args.host, args.port), make_handler(sidecar))
    log(f"LocalBotz sidecar {VERSION} on http://{args.host}:{args.port}")
    log(f"data dir: {data_dir}")
    if not os.environ.get("LOCALBOTZ_SIDECAR_TOKEN"):
        log(f"sidecar token (keep it local): {token}")
    # Milestone 5 scheduler: ticks every 60s while the app is open.
    # Catch-up runs anything missed while the app was closed, once.
    scheduler = None
    try:
        from routines import start_scheduler

        scheduler = start_scheduler(sidecar)
        threading.Thread(target=scheduler.catch_up, daemon=True).start()
    except Exception as e:
        log(f"scheduler unavailable: {e}")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        log("sidecar stopped")
    finally:
        if scheduler is not None:
            scheduler.stop()


if __name__ == "__main__":
    main()
