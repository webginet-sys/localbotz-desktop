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


_LOG_FILE: Path | None = None


def _log_file() -> Path | None:
    """Sidecar log on disk: <data_dir>/logs/sidecar.log.

    The packaged Windows build is a windowed PyInstaller binary
    (console=False): sys.stdout/sys.stderr may be None there, so
    printing must never be able to crash startup, and the log file
    is the only place a startup failure can be seen.
    """
    global _LOG_FILE
    if _LOG_FILE is None:
        try:
            override = os.environ.get("LOCALBOTZ_LOG_FILE")
            path = Path(override) if override else \
                default_data_dir() / "logs" / "sidecar.log"
            path.parent.mkdir(parents=True, exist_ok=True)
            _LOG_FILE = path
        except Exception:
            _LOG_FILE = Path(os.devnull)
    return _LOG_FILE


def log(msg: str) -> None:
    line = f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}"
    try:
        stream = sys.stderr
        if stream is not None:
            print(line, file=stream, flush=True)
    except Exception:
        pass
    try:
        path = _log_file()
        if path is not None and str(path) != os.devnull:
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line + "\n")
    except Exception:
        pass


# Origins the desktop webview and local dev servers actually send.
# Tauri v2 on Windows serves the app from http://tauri.localhost
# (macOS/Linux: tauri://localhost); without these the browser blocks
# every sidecar response and the UI shows "Failed to fetch" even
# though the sidecar is running.
_CORS_ORIGINS = {
    "http://tauri.localhost",
    "https://tauri.localhost",
    "tauri://localhost",
}


def allowed_cors_origin(origin: str) -> str | None:
    """Return the Origin to echo in CORS headers, or None."""
    if not origin:
        return None
    if origin in _CORS_ORIGINS:
        return origin
    if re.fullmatch(r"https?://(127\.0\.0\.1|localhost)(:\d+)?", origin):
        return origin
    return None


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
        self._skill_import = None  # skill_import.SkillImport (lazy)
        self._file_library = None  # file_library.FileLibrary (lazy)
        # Wired feature stores (lazy; see accessors below).
        self._office_store = None
        self._billing_store = None
        self._reminders_store = None
        self._drawings_store = None
        self._integrations_store = None
        self._feed_ideas_store = None
        self._vault_store = None
        self._permissions_store = None
        self._data_controls_store = None
        self._connectors_catalog_store = None
        self._browser_agent_store = None
        self._coding_store = None
        self._plugins_store = None
        self._feedback_store = None
        self._outreach_store = None
        self._marketing_store = None
        self._employees_store = None
        self._browser_engines = None
        self._life_tracking_store = None
        self._super_agents_store = None
        self._marketplace_store = None
        self._fleet_store = None
        self._profile_store = None
        self._labels_store = None
        self._workspaces_store = None
        self._builtin_tools_store = None
        self._agents_catalog_store = None
        self._planner_store = None
        self._design_intelligence_store = None
        self._multi_agent_rag_store = None
        # Vault passphrase from a successful unlock, kept in memory
        # only so an encrypted backup can be made with the same
        # passphrase the UI promises ("you need your passphrase to
        # open it"). Never persisted, cleared on lock/reset.
        self._vault_passphrase = None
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
        """LocalBotz Engine manager (lazy).

        Memory/idle settings are re-applied on every access so a
        change in Settings takes effect live, without a restart.
        Note 0 is a real value here (no RAM cap / never unload),
        not "unset" — only a missing setting uses the default.
        """
        if self._engine is None:
            import engine as engine_mod

            self._engine = engine_mod.EngineManager(self.data_dir)
        settings = self.get_settings()
        idle = settings.get("hubUnloadIdleMinutes")
        cap = settings.get("hubMemoryLimitGb")
        self._engine.apply_limits(
            ram_cap_gb=0 if cap is None else cap,
            idle_unload_minutes=30 if idle is None else idle)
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
        works fully offline either way. External-connector keys go
        through this sidecar's secret store (get_secret/store_secret)
        and are never returned to the UI."""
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

    def skill_import_store(self):
        """Import Skill dialog backend (lazy): GitHub/link/file ->
        parsed SKILL.md candidates -> selected install."""
        if self._skill_import is None:
            from skill_import import SkillImport

            self._skill_import = SkillImport(self.data_dir,
                                             sidecar=self)
        return self._skill_import

    def file_library(self):
        """Files & Media Library (lazy): Spaces, documents, images,
        videos and podcasts under <data_dir>/library/, plus Video
        Kit exports, artifacts and Notebook notes indexed in place.
        Podcast generation reads elevenlabs-api-key / ai33-api-key
        server-side via get_secret; keys are never returned."""
        if self._file_library is None:
            from file_library import FileLibrary

            self._file_library = FileLibrary(self.data_dir, sidecar=self)
        return self._file_library

    # -- wired feature stores (office/billing/reminders/drawings/
    #    integrations/feed-ideas/vault/permissions/data-controls/
    #    connectors-catalog/browser-agent) -----------------------------
    # Accessor names matter: connectors_catalog, browser_agent and
    # data_controls look sibling stores up on the sidecar by name
    # (integrations(), permissions(), permissions_store(),
    # vault_store(), ...), so those exact names are provided and the
    # same lazy instance is shared everywhere.
    def _hub_chat_messages(self, messages, task="summarization"):
        """chat_fn(messages) -> hub reply dict, for modules that take
        an injected chat function (browser_agent planning/summary).
        Routes through Settings > Service model for ``task`` (Flash
        by default); falls back to hub-cheap when that task is off
        so injected-chat modules keep working."""
        import hub_client
        from service_models import browser_task_for_messages, chat_for_task

        if task == "summarization":
            # Browser Agent shares this chat_fn for planning and
            # summarising; planning routes to the Planning task.
            task = browser_task_for_messages(messages)
        result = chat_for_task(self, task, messages)
        if result is None:
            result = hub_client.chat_once(self, "hub-cheap", messages)
        return result

    def _hub_chat_prompt(self, prompt, task="summarization"):
        """chat_fn(prompt) -> text or None, for office_docs agent
        helpers. None (hub unreachable, or the service-model task
        switched off) lets the module's honest offline fallback
        run instead of failing the request."""
        try:
            from service_models import chat_for_task

            result = chat_for_task(
                self, task,
                [{"role": "user", "content": str(prompt)}])
            if result is None:
                return None
            return str(result.get("text") or "").strip() or None
        except Exception:
            return None

    def office_store(self):
        if self._office_store is None:
            from office import OfficeStore

            self._office_store = OfficeStore(
                self.data_dir, sidecar=self,
                secret_getter=lambda name: self.get_secret(name))
        return self._office_store

    office = office_store

    def billing_store(self):
        if self._billing_store is None:
            from billing import BillingStore

            self._billing_store = BillingStore(
                self.data_dir, sidecar=self)
        return self._billing_store

    billing = billing_store

    def reminders_store(self):
        if self._reminders_store is None:
            from reminders import ReminderStore

            self._reminders_store = ReminderStore(
                self.data_dir, sidecar=self)
        return self._reminders_store

    reminders = reminders_store

    def drawings_store(self):
        if self._drawings_store is None:
            from drawings import DrawingStore

            self._drawings_store = DrawingStore(
                self.data_dir, sidecar=self)
        return self._drawings_store

    drawings = drawings_store

    def integrations(self):
        if self._integrations_store is None:
            from integrations import IntegrationStore

            # Secret callbacks fall back to this sidecar's secret
            # store inside IntegrationStore (get/store/delete/present).
            self._integrations_store = IntegrationStore(
                self.data_dir, sidecar=self)
        return self._integrations_store

    integration_store = integrations

    def feed_ideas_store(self):
        if self._feed_ideas_store is None:
            from feed_ideas import FeedIdeasStore

            self._feed_ideas_store = FeedIdeasStore(
                self.data_dir, sidecar=self)
        return self._feed_ideas_store

    feed_ideas = feed_ideas_store

    def vault_store(self):
        if self._vault_store is None:
            from credentials_vault import VaultStore

            # Sidecar-secret-store mode: the random master key lives
            # in the OS keychain / 0600 secret file; the user's
            # passphrase is the admin re-auth passphrase.
            self._vault_store = VaultStore(self.data_dir, sidecar=self)
        return self._vault_store

    vault = vault_store
    credentials_vault = vault_store

    def permissions(self):
        if self._permissions_store is None:
            from permissions import PermissionStore

            self._permissions_store = PermissionStore(self.data_dir)
        return self._permissions_store

    permissions_store = permissions
    permission_store = permissions

    def data_controls_store(self):
        if self._data_controls_store is None:
            from data_controls import DataControls

            self._data_controls_store = DataControls(
                self.data_dir, sidecar=self)
        return self._data_controls_store

    data_controls = data_controls_store

    def connectors_catalog_store(self):
        if self._connectors_catalog_store is None:
            from connectors_catalog import ConnectorsCatalogStore

            # Share the one IntegrationStore / PermissionStore so a
            # connection made here is the same record the
            # Integrations and Permissions pages see.
            self._connectors_catalog_store = ConnectorsCatalogStore(
                self.data_dir, sidecar=self,
                integration_store=self.integrations(),
                permission_store=self.permissions())
        return self._connectors_catalog_store

    connectors_catalog = connectors_catalog_store

    def browser_agent_store(self):
        if self._browser_agent_store is None:
            from browser_agent import BrowserAgent

            self._browser_agent_store = BrowserAgent(
                self.data_dir, sidecar=self,
                chat_fn=self._hub_chat_messages)
        return self._browser_agent_store

    browser_agent = browser_agent_store

    def coding_store(self):
        if self._coding_store is None:
            from coding import CodingStore

            self._coding_store = CodingStore(self.data_dir, sidecar=self)
        return self._coding_store

    coding = coding_store

    def plugins_store(self):
        if self._plugins_store is None:
            from plugins import PluginsStore

            self._plugins_store = PluginsStore(self.data_dir, sidecar=self)
        return self._plugins_store

    plugins = plugins_store

    def feedback_store(self):
        if self._feedback_store is None:
            from feedback import FeedbackStore

            self._feedback_store = FeedbackStore(self.data_dir,
                                                 sidecar=self)
        return self._feedback_store

    feedback = feedback_store

    def outreach_store(self):
        if self._outreach_store is None:
            from outreach import OutreachStore

            self._outreach_store = OutreachStore(
                self.data_dir, sidecar=self)
        return self._outreach_store

    outreach = outreach_store

    def marketing_store(self):
        if self._marketing_store is None:
            from marketing import MarketingStore

            self._marketing_store = MarketingStore(
                self.data_dir, sidecar=self)
        return self._marketing_store

    marketing = marketing_store

    def employees_store(self):
        if self._employees_store is None:
            from employees import EmployeesStore

            self._employees_store = EmployeesStore(
                self.data_dir, sidecar=self)
        return self._employees_store

    employees = employees_store

    def life_tracking_store(self):
        if self._life_tracking_store is None:
            from life_tracking import LifeTrackingStore

            self._life_tracking_store = LifeTrackingStore(
                self.data_dir, sidecar=self)
        return self._life_tracking_store

    life_tracking = life_tracking_store

    def fleet_store(self):
        if self._fleet_store is None:
            from fleet import FleetStore

            self._fleet_store = FleetStore(
                self.data_dir, sidecar=self)
        return self._fleet_store

    fleet = fleet_store

    def super_agents_store(self):
        if self._super_agents_store is None:
            from super_agents import make_super_agents

            self._super_agents_store = make_super_agents(self)
        return self._super_agents_store

    def marketplace_store(self):
        if self._marketplace_store is None:
            from marketplace import make_marketplace

            self._marketplace_store = make_marketplace(self)
        return self._marketplace_store

    def agents_catalog_store(self):
        if self._agents_catalog_store is None:
            from agents_catalog import make_agents_catalog

            self._agents_catalog_store = make_agents_catalog(self)
        return self._agents_catalog_store

    def planner_store(self):
        if self._planner_store is None:
            from planner import PlannerStore
            self._planner_store = PlannerStore(self.data_dir, sidecar=self)
        return self._planner_store

    def design_intelligence_store(self):
        if self._design_intelligence_store is None:
            from design_intelligence import DesignStore
            self._design_intelligence_store = DesignStore(
                self.data_dir, sidecar=self)
        return self._design_intelligence_store

    def multi_agent_rag_store(self):
        if self._multi_agent_rag_store is None:
            from multi_agent_rag import MultiAgentRagStore
            self._multi_agent_rag_store = MultiAgentRagStore(
                self.data_dir, sidecar=self)
        return self._multi_agent_rag_store

    def labels_store(self):
        if self._labels_store is None:
            from labels import LabelsStore

            self._labels_store = LabelsStore(self.data_dir)
        return self._labels_store

    def builtin_tools_store(self):
        if self._builtin_tools_store is None:
            from builtin_tools import BuiltinToolsStore

            self._builtin_tools_store = BuiltinToolsStore(
                self.data_dir, sidecar=self)
        return self._builtin_tools_store

    def workspaces_store(self):
        if self._workspaces_store is None:
            from workspaces import WorkspacesStore

            self._workspaces_store = WorkspacesStore(
                self.data_dir, sidecar=self)
        return self._workspaces_store

    def profile_store(self):
        if self._profile_store is None:
            from user_profile import ProfileStore

            self._profile_store = ProfileStore(self.data_dir)
        return self._profile_store

    def browser_engines(self):
        if self._browser_engines is None:
            from lightpanda import BrowserEngines

            self._browser_engines = BrowserEngines(self.data_dir)
        return self._browser_engines

    def reset_lazy_stores(self) -> None:
        """Drop cached feature stores after a data reset deleted
        their files, so the next request reopens fresh state."""
        self._office_store = None
        self._billing_store = None
        self._reminders_store = None
        self._drawings_store = None
        self._integrations_store = None
        self._feed_ideas_store = None
        self._vault_store = None
        self._permissions_store = None
        self._data_controls_store = None
        self._connectors_catalog_store = None
        self._browser_agent_store = None
        self._coding_store = None
        self._plugins_store = None
        self._feedback_store = None
        self._outreach_store = None
        self._marketing_store = None
        self._employees_store = None
        self._browser_engines = None
        self._life_tracking_store = None
        self._fleet_store = None
        self._profile_store = None
        self._labels_store = None
        self._workspaces_store = None
        self._builtin_tools_store = None
        self._agents_catalog_store = None
        self._planner_store = None
        self._design_intelligence_store = None
        self._multi_agent_rag_store = None
        self._file_library = None
        self._vault_passphrase = None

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
        model = "" if model is None else str(model)
        kind = "run" if kind is None else str(kind)
        with self._db_lock, self._connect() as conn:
            conn.execute(
                "INSERT INTO usage_events (ts, model, tokens, kind) VALUES (?, ?, ?, ?)",
                (int(time.time()), model[:128], int(tokens or 0), kind[:32]),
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
        # Callers on error paths may hand us None (e.g. a model that
        # never resolved, an empty model reply). Coerce instead of
        # crashing on role[:32]/model[:128] or the NOT NULL content.
        role = "" if role is None else str(role)
        content = "" if content is None else str(content)
        model = "" if model is None else str(model)
        tokens = int(tokens or 0)
        now = int(time.time())
        with self._db_lock, self._connect() as conn:
            cur = conn.execute(
                "INSERT INTO messages (session_id, role, content, model, tokens, "
                "stopped, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (sid, role[:32], content, model[:128], tokens,
                 1 if stopped else 0, now))
            conn.execute("UPDATE sessions SET updated_at = ? WHERE id = ?", (now, sid))
            mid = cur.lastrowid
        return {"id": mid, "session_id": sid, "role": role, "content": content,
                "model": model, "tokens": tokens, "stopped": 1 if stopped else 0,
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



# ---------------------------------------------------------------------------
# Wired feature routes: office, billing, reminders, drawings, CAD,
# office docs, integrations, feed & ideas, credentials vault,
# permissions, data controls, connectors catalog, browser agent.
#
# The frontend clients in src/lib/*.ts define the contract; the backend
# modules (office.py, billing.py, ...) define the storage semantics.
# Where the two disagree, the adaptation lives here and is noted inline:
# field renames, status vocabularies, wrapped list responses, and the
# few client fields a module cannot store (kept in namespaced sidecar
# settings so they survive a reload instead of silently vanishing).
#
# Dispatch helpers take (sidecar, method, path, query, body) and return
# (status, payload_dict), or None for an unknown sub-route. Module
# errors are mapped centrally in _wired_dispatch (ValueError -> 400,
# not-found messages -> 404, billing/drawing .status honoured).
# ---------------------------------------------------------------------------

import base64 as _b64mod
import copy as _copy
import html as _htmlmod
import tempfile as _tempfile
from datetime import date as _date
from datetime import datetime as _datetime


class _RouteError(Exception):
    """User-safe route failure with an HTTP status."""

    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _s(value):
    return str(value).strip() if value is not None else ""


def _body_id(body, *keys):
    for key in keys or ("id",):
        value = _s(body.get(key))
        if value:
            return value
    return ""


def _extra_get(sidecar, key, default=None):
    value = sidecar.get_settings().get(key, default)
    return _copy.deepcopy(value)


def _extra_set(sidecar, key, value):
    sidecar.put_settings({key: value})


def _not_found_status(message):
    text = str(message).lower()
    return 404 if ("not found" in text or "no such" in text) else 400


# -- office -----------------------------------------------------------------

_SALE_TO_MODULE = {"pending": "quote", "invoiced": "sent",
                   "confirmed": "won", "cancelled": "lost",
                   "paid": "paid", "quote": "quote", "sent": "sent",
                   "won": "won", "lost": "lost"}
_SALE_TO_CLIENT = {"quote": "pending", "sent": "invoiced",
                   "won": "confirmed", "lost": "cancelled",
                   "paid": "paid"}


def _goal_out(sidecar, goal):
    out = dict(goal)
    untracked = set(_extra_get(sidecar, "officeUntrackedGoalIds", []) or [])
    status = out.get("status") or "tracking"
    out["tracking"] = status == "tracking" and out.get("id") not in untracked
    out["status"] = "active" if status == "tracking" else status
    out.setdefault("description", "")
    out["space"] = out.get("space_id", "")
    for milestone in out.get("milestones") or []:
        if isinstance(milestone, dict):
            milestone.setdefault("due_date", milestone.get("due", ""))
    return out


def _goal_in(sidecar, body, goal_id=None):
    data = dict(body)
    data.pop("id", None)
    # Client has description + status_note; the module stores only
    # status_note, so fold the description in rather than dropping it.
    description = _s(data.pop("description", ""))
    if description:
        note = _s(data.get("status_note"))
        if not note:
            data["status_note"] = description
        elif description not in note:
            data["status_note"] = f"{description}\n{note}"
    if "space" in data and "space_id" not in data:
        data["space_id"] = data.pop("space") or ""
    else:
        data.pop("space", None)
    status = _s(data.get("status")).lower()
    if status == "active":
        data["status"] = "tracking"
    elif not status:
        data.pop("status", None)
    tracking = data.pop("tracking", None)
    if isinstance(data.get("milestones"), list):
        milestones = []
        for milestone in data["milestones"]:
            if isinstance(milestone, dict):
                milestone = dict(milestone)
                if "due_date" in milestone and "due" not in milestone:
                    milestone["due"] = milestone.pop("due_date") or ""
                else:
                    milestone.pop("due_date", None)
            milestones.append(milestone)
        data["milestones"] = milestones
    return data, tracking


def _goal_tracking_apply(sidecar, goal_id, tracking):
    if tracking is None or not goal_id:
        return
    untracked = set(_extra_get(sidecar, "officeUntrackedGoalIds", []) or [])
    if tracking:
        untracked.discard(goal_id)
    else:
        untracked.add(goal_id)
    _extra_set(sidecar, "officeUntrackedGoalIds", sorted(untracked))


def _task_in(body):
    data = dict(body)
    data.pop("id", None)
    task_type = _s(data.get("type")).lower()
    if "type" in data:
        data["type"] = task_type if task_type in (
            "task", "meeting", "sales") else "task"
    priority = _s(data.get("priority")).lower()
    if "priority" in data:
        # Client also offers "urgent"; the module caps at "high".
        data["priority"] = "high" if priority == "urgent" else (
            priority if priority in ("low", "normal", "high") else "normal")
    for key in ("goal_id", "meeting_id", "file_id"):
        if key in data and data[key] is None:
            data[key] = ""
    status = _s(data.get("status")).lower()
    if status:
        data["status"] = status
    return data


def _meeting_in(body):
    data = dict(body)
    data.pop("id", None)
    starts = _s(data.pop("starts_at", "") or data.pop("start", ""))
    if starts and "date" not in data:
        # ISO / datetime-local -> module date + time.
        data["date"] = starts[:10]
        if len(starts) > 11 and "time" not in data:
            data["time"] = starts[11:16]
    # location / client / goal_id / ends_at have no module field; fold
    # the useful bits into notes so they are not silently lost.
    extras = []
    for key, label in (("location", "Location"), ("client", "Client"),
                       ("ends_at", "Ends")):
        value = _s(data.pop(key, ""))
        if value:
            extras.append(f"{label}: {value}")
    data.pop("goal_id", None)
    if extras:
        notes = _s(data.get("notes"))
        addition = " · ".join(extras)
        if addition not in notes:
            data["notes"] = f"{notes}\n{addition}".strip()
    if isinstance(data.get("action_items"), list):
        items = []
        for item in data["action_items"]:
            if isinstance(item, dict):
                item = dict(item)
                if "due_date" in item and "due" not in item:
                    item["due"] = item.pop("due_date") or ""
                else:
                    item.pop("due_date", None)
            items.append(item)
        data["action_items"] = items
    if "space" in data and "space_id" not in data:
        data["space_id"] = data.pop("space") or ""
    else:
        data.pop("space", None)
    return data


def _meeting_out(meeting):
    out = dict(meeting)
    if out.get("date"):
        out["starts_at"] = out["date"] + (
            f"T{out['time']}" if out.get("time") else "")
    for item in out.get("action_items") or []:
        if isinstance(item, dict):
            item.setdefault("due_date", item.get("due", ""))
    return out


def _sale_in(body):
    data = dict(body)
    data.pop("id", None)
    if "item" in data and "product" not in data:
        data["product"] = data.pop("item") or ""
    else:
        data.pop("item", None)
    status = _s(data.get("status")).lower()
    if status:
        data["status"] = _SALE_TO_MODULE.get(status, status)
    return data


def _sale_out(sale):
    out = dict(sale)
    out["status"] = _SALE_TO_CLIENT.get(out.get("status"), out.get("status"))
    out.setdefault("item", out.get("product", ""))
    return out


def _email_settings_out(settings):
    out = dict(settings)
    out["smtp_user"] = out.get("smtp_username", "")
    out["imap_user"] = out.get("imap_username", "")
    out["smtp_from"] = out.get("from", "")
    out["smtp_use_tls"] = out.get("use_tls", True)
    out["imap_use_ssl"] = out.get("imap_use_tls", True)
    out["configured"] = bool(out.get("smtp_configured"))
    out["inbox_configured"] = bool(out.get("imap_configured"))
    return out


def _office_routes(sidecar, method, path, query, body):
    store = sidecar.office_store()
    if path == "/office/dashboard" and method == "GET":
        dash = store.dashboard()
        sales = dash.get("sales_this_month") or {}
        breakdown = sales.get("currency_breakdown") or {}
        dash["today_meetings"] = dash.get("meetings_today", [])
        dash["today_tasks"] = dash.get("tasks_today", [])
        dash["meetings_today"] = [_meeting_out(m)
                                  for m in dash["today_meetings"]]
        dash["today_meetings"] = dash["meetings_today"]
        dash["goals"] = [_goal_out(sidecar, g)
                         for g in dash.get("goals", [])]
        dash["sales_this_month"] = {
            **sales,
            "total": round(float(sales.get("total_won") or 0)
                           + float(sales.get("total_paid") or 0), 2),
            "currency": next(iter(breakdown), ""),
        }
        counts = dict(dash.get("board_counts") or {})
        counts["goals"] = len(store.list_goals())
        counts["goals_tracking"] = dash.get("goals_tracking", 0)
        counts["meetings_today"] = len(dash["meetings_today"])
        counts["tasks_today"] = len(dash["today_tasks"])
        counts["overdue_tasks"] = len(dash.get("overdue_tasks") or [])
        dash["counts"] = counts
        return 200, dash
    if path == "/office/goals" and method == "GET":
        status = _s(query.get("status")).lower()
        goals = store.list_goals(
            status="tracking" if status == "active" else (status or None),
            category=query.get("category") or None,
            q=query.get("q") or None)
        return 200, {"goals": [_goal_out(sidecar, g) for g in goals]}
    if path == "/office/goals" and method == "POST":
        data, tracking = _goal_in(sidecar, body)
        goal = store.create_goal(data)
        _goal_tracking_apply(sidecar, goal.get("id"), tracking)
        return 200, {"goal": _goal_out(sidecar, goal)}
    if path == "/office/goals/update" and method == "POST":
        goal_id = _body_id(body)
        data, tracking = _goal_in(sidecar, body, goal_id)
        goal = store.update_goal(goal_id, data) if data else \
            store.get_goal(goal_id)
        _goal_tracking_apply(sidecar, goal_id, tracking)
        return 200, {"goal": _goal_out(sidecar, goal)}
    if path == "/office/goals/delete" and method == "POST":
        return 200, store.delete_goal(_body_id(body))
    if path == "/office/goals/complete" and method == "POST":
        return 200, {"goal": _goal_out(
            sidecar, store.complete_goal(_body_id(body)))}
    if path == "/office/goals/archive" and method == "POST":
        return 200, {"goal": _goal_out(
            sidecar, store.archive_goal(_body_id(body)))}
    if path == "/office/goals/milestone" and method == "POST":
        goal_id = _body_id(body, "goal_id", "id")
        goal = store.add_milestone(goal_id, {
            "title": body.get("title") or "",
            "due": body.get("due_date") or body.get("due") or ""})
        return 200, {"goal": _goal_out(sidecar, goal)}
    if path == "/office/goals/milestone-toggle" and method == "POST":
        goal_id = _body_id(body, "goal_id", "id")
        goal = store.toggle_milestone(
            goal_id, _body_id(body, "milestone_id"),
            done=body.get("done") if isinstance(body.get("done"), bool)
            else None)
        return 200, {"goal": _goal_out(sidecar, goal)}
    if path == "/office/goals/plan" and method == "POST":
        # The module plans from the goal itself; the client's free
        # prompt has no module parameter and is not silently used.
        goal = store.agent_plan(_body_id(body, "goal_id", "id"))
        return 200, {"plan": goal.get("plan", ""),
                     "milestones": goal.get("milestones", []),
                     "goal": _goal_out(sidecar, goal)}
    if path == "/office/board" and method == "GET":
        return 200, store.board()
    if path == "/office/tasks" and method == "GET":
        return 200, {"tasks": store.list_tasks(
            status=query.get("status") or None,
            q=query.get("q") or None,
            goal_id=query.get("goal_id") or None,
            meeting_id=query.get("meeting_id") or None)}
    if path == "/office/tasks" and method == "POST":
        return 200, {"task": store.create_task(_task_in(body))}
    if path == "/office/tasks/update" and method == "POST":
        return 200, {"task": store.update_task(
            _body_id(body), _task_in(body))}
    if path == "/office/tasks/move" and method == "POST":
        status = _s(body.get("status") or body.get("column"))
        return 200, {"task": store.move_task(_body_id(body), status)}
    if path == "/office/tasks/delete" and method == "POST":
        return 200, store.delete_task(_body_id(body))
    if path == "/office/meetings" and method == "GET":
        return 200, {"meetings": [_meeting_out(m) for m in
                                  store.list_meetings(
                                      date=query.get("date") or None,
                                      q=query.get("q") or None)]}
    if path == "/office/meetings" and method == "POST":
        return 200, {"meeting": _meeting_out(
            store.create_meeting(_meeting_in(body)))}
    if path == "/office/meetings/update" and method == "POST":
        return 200, {"meeting": _meeting_out(store.update_meeting(
            _body_id(body), _meeting_in(body)))}
    if path == "/office/meetings/delete" and method == "POST":
        return 200, store.delete_meeting(_body_id(body))
    if path == "/office/meetings/action-task" and method == "POST":
        meeting_id = _body_id(body, "meeting_id", "id")
        action_id = _body_id(body, "action_id")
        if not action_id:
            text = _s(body.get("text") or body.get("title"))
            if not text:
                raise _RouteError(
                    "Choose an action item, or give the task a title.")
            meeting = store.add_action_item(meeting_id, {
                "text": text, "assignee": body.get("assignee") or "",
                "due": body.get("due_date") or body.get("due") or ""})
            action_id = (meeting.get("action_items") or [{}])[-1].get("id", "")
        result = store.action_to_task(meeting_id, action_id)
        if isinstance(result, dict) and "meeting" in result:
            result = {**result,
                      "meeting": _meeting_out(result["meeting"])}
        return 200, result if isinstance(result, dict) else {"task": result}
    if path == "/office/meetings/minutes" and method == "GET":
        return 200, {"markdown": store.minutes_markdown(query.get("id", "")),
                     "filename": "meeting-minutes.md"}
    if path == "/office/sales" and method == "GET":
        status = _s(query.get("status")).lower()
        sales = store.list_sales(
            month=query.get("month") or None,
            status=_SALE_TO_MODULE.get(status) if status else None,
            q=query.get("q") or None)
        return 200, {"sales": [_sale_out(s) for s in sales]}
    if path == "/office/sales" and method == "POST":
        return 200, {"sale": _sale_out(store.create_sale(_sale_in(body)))}
    if path == "/office/sales/update" and method == "POST":
        return 200, {"sale": _sale_out(store.update_sale(
            _body_id(body), _sale_in(body)))}
    if path == "/office/sales/delete" and method == "POST":
        return 200, store.delete_sale(_body_id(body))
    if path == "/office/sales/report" and method == "GET":
        month = query.get("month") or None
        report = store.sales_report(month)
        if isinstance(report.get("by_status"), dict):
            report["by_status"] = {
                _SALE_TO_CLIENT.get(k, k): v
                for k, v in report["by_status"].items()}
        report["entries"] = [_sale_out(s)
                             for s in store.list_sales(month=month)]
        return 200, report
    if path == "/office/sales/csv" and method == "GET":
        return 200, {"csv": store.sales_csv_export(
            query.get("month") or None), "filename": "sales.csv"}
    if path == "/office/email/drafts" and method == "GET":
        return 200, {"drafts": store.list_drafts(
            status=query.get("status") or None, q=query.get("q") or None)}
    if path == "/office/email/drafts" and method == "POST":
        data = {k: body.get(k) for k in ("to", "subject", "body",
                                         "template_id", "status")
                if k in body}
        return 200, {"draft": store.create_draft(data)}
    if path == "/office/email/drafts/update" and method == "POST":
        data = {k: body.get(k) for k in ("to", "subject", "body",
                                         "template_id", "status")
                if k in body}
        return 200, {"draft": store.update_draft(_body_id(body), data)}
    if path == "/office/email/drafts/delete" and method == "POST":
        return 200, store.delete_draft(_body_id(body))
    if path == "/office/email/drafts/send" and method == "POST":
        return 200, {"draft": store.send_draft(_body_id(body)),
                     "message": "Email sent."}
    if path == "/office/email/drafts/ai" and method == "POST":
        draft_id = _body_id(body, "draft_id", "id")
        generated = store.ai_draft(
            _s(body.get("prompt")), template=body.get("template"),
            values=body.get("values") if isinstance(
                body.get("values"), dict) else None,
            to=_s(body.get("to")), save=not draft_id)
        if draft_id:
            generated = store.update_draft(draft_id, {
                "subject": generated.get("subject", ""),
                "body": generated.get("body", "")})
        return 200, {"draft": generated}
    if path == "/office/email/templates" and method == "GET":
        return 200, {"templates": store.list_templates()}
    if path == "/office/email/templates/update" and method == "POST":
        data = {k: body.get(k) for k in ("name", "subject", "body")
                if k in body}
        return 200, {"template": store.update_template(
            _body_id(body, "id", "template_id"), data)}
    if path == "/office/email/eml" and method == "GET":
        return 200, {"eml": store.export_eml(query.get("id", "")),
                     "filename": "email.eml"}
    if path == "/office/email/settings" and method == "GET":
        return 200, {"settings": _email_settings_out(store.get_settings())}
    if path == "/office/email/settings" and method == "POST":
        data = dict(body)
        # Passwords are write-only and belong in the secret store,
        # never in office settings (the module rejects them there).
        for field, secret_name in (
                ("smtp_password", "office-smtp-password"),
                ("imap_password", "office-imap-password")):
            value = data.pop(field, "")
            if _s(value):
                sidecar.store_secret(secret_name, str(value))
        for client_key, module_key in (
                ("smtp_user", "smtp_username"),
                ("imap_user", "imap_username"),
                ("smtp_from", "from"), ("smtp_use_tls", "use_tls"),
                ("imap_use_ssl", "imap_use_tls")):
            if client_key in data and module_key not in data:
                data[module_key] = data.pop(client_key)
            else:
                data.pop(client_key, None)
        for derived in ("configured", "inbox_configured",
                        "smtp_password_set", "imap_password_set",
                        "smtp_configured", "imap_configured",
                        "from_address"):
            data.pop(derived, None)
        return 200, {"settings": _email_settings_out(
            store.update_settings(data))}
    if path == "/office/email/test" and method == "POST":
        kind = _s(body.get("kind")).lower()
        settings = store.get_settings()
        kinds = [kind] if kind in ("smtp", "imap") else [
            k for k, flag in (("smtp", "smtp_configured"),
                              ("imap", "imap_configured"))
            if settings.get(flag)]
        if not kinds:
            raise _RouteError(
                "Set up SMTP or IMAP in email settings first, "
                "then test the connection.")
        results = [store.test_connection(k) for k in kinds]
        messages = [_s(r.get("message")) for r in results
                    if isinstance(r, dict) and _s(r.get("message"))]
        return 200, {"ok": all(r.get("ok", True) for r in results
                               if isinstance(r, dict)),
                     "results": results,
                     "message": " ".join(messages)
                     or "Connection works."}
    if path == "/office/email/inbox" and method == "GET":
        try:
            limit = int(query.get("limit") or 20)
        except ValueError:
            limit = 20
        return 200, {"messages": store.inbox_list(limit=limit)}
    if path == "/office/files" and method == "GET":
        result = store.office_files(query.get("space_id") or None)
        result.setdefault("files", result.get("items", []))
        return 200, result
    return None


# -- billing ----------------------------------------------------------------

_COMPANY_EXTRA_KEYS = (
    "legal_name", "city", "country", "registration_no", "bank_name",
    "bank_account_name", "bank_account_number", "bank_iban",
    "bank_swift", "bank_branch", "default_discount_percent",
    "default_notes", "quotation_prefix", "invoice_prefix",
    "invoice_due_days", "logo_filename")


def _company_out(sidecar, company):
    out = dict(company)
    extras = _extra_get(sidecar, "billingCompanyExtras", {}) or {}
    for key in _COMPANY_EXTRA_KEYS:
        out.setdefault(key, extras.get(key, ""))
    out["logo_url"] = out.get("logo_data_uri", "")
    out["default_tax_rate"] = out.get("tax_rate", 0)
    out["default_terms"] = out.get("terms", "")
    out["quotation_validity_days"] = out.get("validity_days", 30)
    return out


def _document_in(body):
    data = dict(body)
    data.pop("id", None)
    # Flat client fields -> the module's nested client object.
    flat = {"client_name": "name", "client_company": "company",
            "client_email": "email", "client_phone": "phone",
            "client_address": "address", "client_contact": "contact"}
    client = data.get("client")
    nested = dict(client) if isinstance(client, dict) else {}
    if isinstance(client, str) and client.strip():
        nested.setdefault("name", client.strip())
    for flat_key, nested_key in flat.items():
        value = data.pop(flat_key, None)
        if value not in (None, "") and not nested.get(nested_key):
            nested[nested_key] = value
    if nested:
        data["client"] = nested
    if isinstance(data.get("items"), list):
        items = []
        for item in data["items"]:
            if isinstance(item, dict):
                item = dict(item)
                if "quantity" in item and "qty" not in item:
                    item["qty"] = item.pop("quantity")
                else:
                    item.pop("quantity", None)
            items.append(item)
        data["items"] = items
    if "document_id" in data and "document_ids" not in data:
        single = data.pop("document_id")
        data["document_ids"] = [single] if single else []
    else:
        data.pop("document_id", None)
    return data


def _quotation_out(quote):
    out = dict(quote)
    if out.get("status") == "accepted" and out.get("invoice_ids"):
        out["status"] = "converted"
    return out


def _invoice_out(invoice):
    out = dict(invoice)
    if out.get("status") == "partial":
        out["status"] = "partially_paid"
    return out


def _billing_routes(sidecar, method, path, query, body):
    store = sidecar.billing_store()
    base = "/office/billing"
    if path == f"{base}/company" and method == "GET":
        return 200, {"company": _company_out(
            sidecar, store.get_company()["company"])}
    if path == f"{base}/company" and method == "POST":
        data = dict(body)
        extras = _extra_get(sidecar, "billingCompanyExtras", {}) or {}
        for key in _COMPANY_EXTRA_KEYS:
            if key in data:
                extras[key] = data.pop(key)
        _extra_set(sidecar, "billingCompanyExtras", extras)
        if "default_tax_rate" in data and "tax_rate" not in data:
            data["tax_rate"] = data.pop("default_tax_rate")
        else:
            data.pop("default_tax_rate", None)
        if "default_terms" in data and "terms" not in data:
            data["terms"] = data.pop("default_terms")
        else:
            data.pop("default_terms", None)
        if "quotation_validity_days" in data \
                and "validity_days" not in data:
            data["validity_days"] = data.pop("quotation_validity_days")
        else:
            data.pop("quotation_validity_days", None)
        if not _s(data.get("bank_details")):
            bank_lines = [f"{label}: {extras[key]}" for key, label in (
                ("bank_name", "Bank"),
                ("bank_account_name", "Account name"),
                ("bank_account_number", "Account number"),
                ("bank_iban", "IBAN"), ("bank_swift", "SWIFT"),
                ("bank_branch", "Branch")) if _s(extras.get(key))]
            if bank_lines:
                data["bank_details"] = "\n".join(bank_lines)
        data.pop("logo_url", None)
        data.pop("logo_data_uri", None)
        data.pop("has_logo", None)
        data.pop("logo_path", None)
        return 200, {"company": _company_out(
            sidecar, store.update_company(data)["company"])}
    if path == f"{base}/company/logo" and method == "POST":
        result = store.set_logo(body.get("filename"),
                                body.get("content_base64"))
        if isinstance(result.get("company"), dict):
            result = {**result, "company": _company_out(
                sidecar, result["company"])}
        return 200, result
    if path == f"{base}/quotations" and method == "GET":
        status = _s(query.get("status")).lower()
        result = store.list_quotations(
            status="accepted" if status == "converted" else status,
            q=query.get("q", ""))
        quotes = [_quotation_out(q) for q in result.get("quotations", [])]
        if status == "converted":
            quotes = [q for q in quotes if q["status"] == "converted"]
        return 200, {"quotations": quotes}
    if path == f"{base}/quotations" and method == "POST":
        data = _document_in(body)
        if _s(data.get("status")).lower() == "converted":
            data["status"] = "accepted"
        return 200, {"quotation": _quotation_out(
            store.create_quotation(data).get("quotation", {}))}
    if path == f"{base}/quotations/update" and method == "POST":
        data = _document_in(body)
        if _s(data.get("status")).lower() == "converted":
            data["status"] = "accepted"
        return 200, {"quotation": _quotation_out(store.update_quotation(
            _body_id(body), data).get("quotation", {}))}
    if path == f"{base}/quotations/duplicate" and method == "POST":
        return 200, {"quotation": _quotation_out(store.duplicate_quotation(
            _body_id(body)).get("quotation", {}))}
    if path == f"{base}/quotations/delete" and method == "POST":
        return 200, store.delete_quotation(_body_id(body))
    if path == f"{base}/quotations/templates" and method == "GET":
        return 200, store.list_templates()
    if path == f"{base}/quotations/from-template" and method == "POST":
        result = store.create_from_template(
            _body_id(body, "template_id", "id"),
            _document_in(body) if len(body) > 1 else None)
        if isinstance(result.get("quotation"), dict):
            result = {**result,
                      "quotation": _quotation_out(result["quotation"])}
        return 200, result
    if path == f"{base}/invoices" and method == "GET":
        status = _s(query.get("status")).lower()
        if status in ("draft", "sent", "cancelled"):
            # The module computes invoice status from payments/due
            # date; these client-only states never occur in storage.
            return 200, {"invoices": []}
        result = store.list_invoices(
            status="partial" if status == "partially_paid" else status,
            q=query.get("q", ""))
        return 200, {"invoices": [_invoice_out(i)
                                  for i in result.get("invoices", [])]}
    if path == f"{base}/invoices" and method == "POST":
        data = _document_in(body)
        data.pop("status", None)  # computed by the module
        return 200, {"invoice": _invoice_out(
            store.create_invoice(data).get("invoice", {}))}
    if path == f"{base}/invoices/update" and method == "POST":
        data = _document_in(body)
        data.pop("status", None)
        return 200, {"invoice": _invoice_out(store.update_invoice(
            _body_id(body), data).get("invoice", {}))}
    if path == f"{base}/invoices/delete" and method == "POST":
        return 200, store.delete_invoice(_body_id(body))
    if path == f"{base}/invoices/convert" and method == "POST":
        result = store.convert_quotation(
            _body_id(body, "quotation_id", "id"),
            _document_in(body) if len(body) > 1 else None)
        if isinstance(result.get("invoice"), dict):
            result = {**result, "invoice": _invoice_out(result["invoice"])}
        return 200, result
    if path == f"{base}/invoices/payment" and method == "POST":
        payment = {k: body.get(k) for k in
                   ("date", "amount", "method", "note") if k in body}
        return 200, {"invoice": _invoice_out(store.add_payment(
            _body_id(body, "id", "invoice_id"), payment).get("invoice", {}))}
    if path == f"{base}/catalog" and method == "GET":
        return 200, store.list_catalog(
            category=query.get("category", ""), q=query.get("q", ""))
    if path == f"{base}/catalog" and method == "POST":
        data = {k: body.get(k) for k in
                ("name", "description", "unit", "unit_price", "category")
                if k in body}
        return 200, store.create_catalog_item(data)
    if path == f"{base}/catalog/update" and method == "POST":
        data = {k: body.get(k) for k in
                ("name", "description", "unit", "unit_price", "category")
                if k in body}
        return 200, store.update_catalog_item(_body_id(body), data)
    if path == f"{base}/catalog/delete" and method == "POST":
        return 200, store.delete_catalog_item(_body_id(body))
    if path == f"{base}/export" and method == "GET":
        kind = _s(query.get("kind")).lower() or "quotation"
        ident = query.get("id", "")
        fmt = _s(query.get("format")).lower() or "html"
        try:
            doc = (store.get_quotation(ident) if kind == "quotation"
                   else store.get_invoice(ident))
            number = _s((doc.get(kind) or doc).get("number"))
        except Exception:
            number = ""
        filename = f"{number or kind}.{fmt}"
        if fmt == "pdf":
            result = store.export_pdf(kind, ident)
            data = result.get("data")
            return 200, {
                "filename": result.get("filename") or filename,
                "content": _b64mod.b64encode(data).decode()
                if data else "",
                "content_type": result.get("content_type")
                or "application/pdf",
                "error": "" if data else _s(result.get("note"))
                or "PDF export is not available; use HTML and print.",
            }
        if fmt == "csv":
            return 200, {"filename": filename,
                         "content": store.export_csv(kind, ident),
                         "content_type": "text/csv", "error": ""}
        if fmt == "html":
            return 200, {"filename": filename,
                         "content": store.export_html(kind, ident),
                         "content_type": "text/html", "error": ""}
        raise _RouteError("Export format must be html, csv or pdf.")
    if path == f"{base}/save-document" and method == "POST":
        result = store.save_to_documents(
            _s(body.get("kind")).lower() or "quotation",
            _body_id(body))
        result.setdefault(
            "message",
            f"Saved {result.get('filename') or 'document'} "
            "to your documents.")
        return 200, result
    if path == f"{base}/dashboard" and method == "GET":
        dash = store.dashboard()
        quotes = (dash.get("quotations") or {}).get("by_status") or {}
        invoices = (dash.get("invoices") or {}).get("by_status") or {}
        money = (dash.get("invoices") or {}).get("by_currency") or {}

        def bucket(table, key):
            entry = table.get(key) or {}
            return entry.get("count", 0), entry.get("value", 0)

        sent_c, sent_v = bucket(quotes, "sent")
        acc_c, acc_v = bucket(quotes, "accepted")
        draft_c, _ = bucket(quotes, "draft")
        unpaid_c, unpaid_v = bucket(invoices, "unpaid")
        partial_c, partial_v = bucket(invoices, "partial")
        overdue_c, overdue_v = bucket(invoices, "overdue")
        company = store.get_company()["company"]
        return 200, {
            **dash,
            "quotes_sent_count": sent_c, "quotes_sent_value": sent_v,
            "quotes_accepted_count": acc_c,
            "quotes_accepted_value": acc_v,
            "quotes_draft_count": draft_c,
            "unpaid_count": unpaid_c + partial_c,
            "unpaid_value": round(unpaid_v + partial_v, 2),
            "overdue_count": overdue_c, "overdue_value": overdue_v,
            "paid_value": round(sum(
                float(v.get("paid") or 0) for v in money.values()
                if isinstance(v, dict)), 2),
            "currency": company.get("currency")
            or next(iter(money), ""),
        }
    return None


# -- reminders --------------------------------------------------------------

def _reminder_in(body):
    data = dict(body)
    data.pop("id", None)
    data.pop("due_at", None)
    repeat = _s(data.get("repeat")).lower()
    if repeat and repeat not in ("none", "daily", "weekly", "monthly"):
        raise _RouteError(
            f"Repeat '{repeat}' is not supported yet; use none, "
            "daily, weekly or monthly.")
    linked = _s(data.get("linked_type")).lower()
    if linked and linked not in ("goal", "task", "meeting", "invoice",
                                  "quotation", "client"):
        # sale/file/other have no module link type; keep the id.
        data["linked_type"] = ""
    if "note" not in data and "description" in data:
        data["note"] = data.pop("description")
    else:
        data.pop("description", None)
    return data


def _reminders_routes(sidecar, method, path, query, body):
    store = sidecar.reminders_store()
    base = "/office/reminders"
    if path == base and method == "GET":
        wanted = _s(query.get("filter")).lower() or "all"
        if wanted == "today":
            rows = store.today()
        elif wanted == "overdue":
            rows = store.overdue()
        elif wanted == "done":
            rows = store.list_reminders(status="done")
        elif wanted == "upcoming":
            today = _date.today().isoformat()
            rows = [r for r in store.list_reminders(status="pending")
                    if str(r.get("remind_at") or "")[:10] > today]
        elif wanted == "all":
            rows = store.list_reminders()
        else:
            raise _RouteError(
                "Filter must be today, overdue, upcoming, done or all.")
        return 200, {"reminders": rows,
                     "badge_count": store.badge_count()}
    if path == base and method == "POST":
        return 200, {"reminder": store.create(_reminder_in(body))}
    if path == f"{base}/update" and method == "POST":
        return 200, {"reminder": store.update(
            _body_id(body), _reminder_in(body))}
    if path == f"{base}/delete" and method == "POST":
        reminder_id = _body_id(body)
        if not store.delete(reminder_id):
            raise _RouteError("Reminder not found.", status=404)
        return 200, {"deleted": True, "id": reminder_id}
    if path == f"{base}/done" and method == "POST":
        reminder_id = _body_id(body)
        done = body.get("done", True)
        reminder = store.done(reminder_id) if done \
            else store.reopen(reminder_id)
        return 200, {"reminder": reminder}
    if path == f"{base}/snooze" and method == "POST":
        return 200, {"reminder": store.snooze(
            _body_id(body), minutes=body.get("minutes"),
            preset=_s(body.get("preset")) or None)}
    if path == f"{base}/quick-add" and method == "POST":
        return 200, {"reminder": store.quick_add(
            _s(body.get("text") or body.get("title")))}
    if path == f"{base}/due" and method == "GET":
        return 200, {"reminders": store.due(),
                     "badge_count": store.badge_count()}
    if path == f"{base}/settings" and method == "GET":
        return 200, {"settings": store.get_settings()}
    if path == f"{base}/settings" and method == "POST":
        return 200, {"settings": store.update_settings(body)}
    if path == f"{base}/sync-auto" and method == "POST":
        office = sidecar.office_store()
        billing = sidecar.billing_store()
        sources = {
            "meetings": office.list_meetings(),
            "tasks": office.list_tasks(),
            "goals": office.list_goals(),
            "invoices": billing.list_invoices().get("invoices", []),
            "quotations": billing.list_quotations().get("quotations", []),
        }
        result = store.sync_auto(sources)
        result["message"] = (
            f"Auto reminders synced: {result.get('created', 0)} new, "
            f"{result.get('updated', 0)} updated, "
            f"{result.get('removed', 0)} removed.")
        return 200, result
    return None



# -- drawings + CAD ---------------------------------------------------------

def _cad_shape_out(shape):
    out = dict(shape)
    points = out.get("points") or []
    if out.get("type") in ("line", "dimension") and len(points) >= 2:
        first, last = points[0], points[-1]
        if isinstance(first, (list, tuple)) and len(first) >= 2:
            out.setdefault("x", first[0])
            out.setdefault("y", first[1])
        if isinstance(last, (list, tuple)) and len(last) >= 2:
            out["x2"], out["y2"] = last[0], last[1]
    return out


def _cad_shape_in(shape):
    out = dict(shape)
    if "layerId" in out and "layer_id" not in out:
        out["layer_id"] = out.pop("layerId")
    if "stroke" in out and "color" not in out:
        out["color"] = out.pop("stroke")
    if out.get("type") in ("line", "dimension") \
            and out.get("x2") is not None and out.get("y2") is not None:
        x, y = out.get("x") or 0, out.get("y") or 0
        out["points"] = [[x, y], [out["x2"], out["y2"]]]
        out["w"] = out["x2"] - x
        out["h"] = out["y2"] - y
    return out


def _drawings_routes(sidecar, method, path, query, body):
    base = "/library/drawings"
    if path == f"{base}/cad" or path.startswith(f"{base}/cad/"):
        import cad as cad_mod

        if path == f"{base}/cad" and method == "GET":
            return 200, cad_mod.detect_converters()
        if path == f"{base}/cad/import" and method == "POST":
            result = cad_mod.import_cad(
                _s(body.get("filename")),
                content_base64=body.get("content_base64"))
            if isinstance(result.get("shapes"), list):
                result = {**result, "shapes": [
                    _cad_shape_out(s) if isinstance(s, dict) else s
                    for s in result["shapes"]]}
            return 200, result
        if path == f"{base}/cad/export" and method == "POST":
            shapes = [_cad_shape_in(s) if isinstance(s, dict) else s
                      for s in (body.get("shapes") or [])]
            return 200, cad_mod.export_cad(
                shapes, format=_s(body.get("format")).lower() or "dxf",
                layers=body.get("layers"),
                title=_s(body.get("title")) or "LocalBotz Drawing")
        return None
    store = sidecar.drawings_store()
    if path == base and method == "GET":
        if query.get("id"):
            return 200, {"drawing": store.get_drawing(query["id"])}
        return 200, {"drawings": store.list_drawings(
            q=query.get("q") or None,
            template=query.get("template") or None,
            space_id=query.get("space_id") or None,
            quotation_id=query.get("quotation_id") or None,
            project=query.get("project") or None,
            goal_id=query.get("goal_id") or None)}
    if path == base and method == "POST":
        return 200, {"drawing": store.create_drawing(body)}
    if path == f"{base}/update" and method == "POST":
        data = dict(body)
        drawing_id = _body_id(data)
        data.pop("id", None)
        return 200, {"drawing": store.update_drawing(drawing_id, data)}
    if path == f"{base}/delete" and method == "POST":
        return 200, store.delete_drawing(_body_id(body))
    if path == f"{base}/templates" and method == "GET":
        return 200, {"templates": store.templates()}
    if path == f"{base}/symbols" and method == "GET":
        return 200, {"symbols": store.symbols()}
    if path == f"{base}/export-svg" and method == "GET":
        return 200, {"svg": store.export_svg(query.get("id", ""))}
    if path == f"{base}/cctv-summary" and method == "GET":
        return 200, store.cctv_summary(query.get("id", ""))
    if path == f"{base}/ai-layout" and method == "POST":
        template = _s(body.get("template"))
        result = store.ai_layout(
            _s(body.get("description") or body.get("prompt")),
            template=None if template in ("", "blank") else template,
            title=_s(body.get("title")) or None)
        return 200, {"drawing": result}
    if path == f"{base}/explain" and method == "POST":
        return 200, store.explain(_body_id(body))
    if path == f"{base}/save-to-library" and method == "POST":
        result = store.save_to_library(_body_id(body))
        result.setdefault("message", "Drawing saved to your library.")
        return 200, result
    if path == f"{base}/add-to-quotation" and method == "POST":
        # No module method: compose it from the CCTV summary items +
        # billing's partial-merge quotation update.
        drawing_id = _body_id(body)
        quotation_id = _body_id(body, "quotation_id")
        if not quotation_id:
            raise _RouteError("Choose a quotation first.")
        summary = store.cctv_summary(drawing_id)
        new_items = [{
            "description": item.get("description", ""),
            "qty": item.get("qty", 1),
            "unit": item.get("unit", ""),
            "unit_price": item.get("unit_price", 0),
            "discount_percent": item.get("discount_percent", 0),
        } for item in summary.get("quotation_items") or []]
        if not new_items:
            raise _RouteError(
                "This drawing has no camera items to add yet. "
                "Place cameras/NVR/switch symbols first.")
        billing = sidecar.billing_store()
        existing = billing.get_quotation(quotation_id)
        quote = existing.get("quotation") or existing
        result = billing.update_quotation(quotation_id, {
            "items": list(quote.get("items") or []) + new_items})
        updated = result.get("quotation") or result
        return 200, {
            "ok": True,
            "message": f"Added {len(new_items)} item(s) from the "
                       "drawing to the quotation. Prices are 0 — "
                       "set them in Billing.",
            "items_added": len(new_items),
            "quotation": _quotation_out(updated),
        }
    if path.startswith(f"{base}/") and method == "GET":
        # Client fallback: GET /library/drawings/<id>
        return 200, {"drawing": store.get_drawing(path[len(base) + 1:])}
    return None


# -- office docs ------------------------------------------------------------

_DOC_KINDS = {"xlsx": "xlsx", "docx": "docx", "csv": "csv"}


def _doc_kind_from_filename(filename):
    ext = _s(filename).rsplit(".", 1)[-1].lower() \
        if "." in _s(filename) else ""
    return _DOC_KINDS.get(ext)


def _sheets_in(sheets):
    """Client sheets -> module workbook sheets (formula '=' stripped)."""
    out = []
    for sheet in sheets or []:
        if not isinstance(sheet, dict):
            continue
        rows = []
        for row in sheet.get("rows") or []:
            cells = []
            for cell in row or []:
                if isinstance(cell, dict):
                    cell = dict(cell)
                    formula = cell.get("formula")
                    if isinstance(formula, str) \
                            and formula.startswith("="):
                        cell["formula"] = formula[1:]
                    cells.append(cell)
                else:
                    cells.append(cell)
            rows.append(cells)
        out.append({"name": _s(sheet.get("name")) or "Sheet",
                    "rows": rows})
    return out or [{"name": "Sheet", "rows": []}]


def _plain_cell(cell):
    if isinstance(cell, dict):
        value = cell.get("value")
        return "" if value is None else value
    return "" if cell is None else cell


def _blocks_to_client(document):
    blocks = []
    pending_list = None

    def flush_list():
        nonlocal pending_list
        if pending_list is not None:
            blocks.append(pending_list)
            pending_list = None

    for block in (document or {}).get("blocks") or []:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "table":
            flush_list()
            rows = []
            for row in block.get("rows") or []:
                rows.append([
                    _s(cell.get("text")) if isinstance(cell, dict)
                    else _s(cell) for cell in row or []])
            blocks.append({"type": "table", "rows": rows, "text": ""})
            continue
        text = _s(block.get("text"))
        runs = [{"text": _s(r.get("text")),
                 "bold": bool(r.get("bold")),
                 "italic": bool(r.get("italic"))}
                for r in block.get("runs") or [] if isinstance(r, dict)]
        listing = block.get("list")
        if isinstance(listing, dict) and listing.get("kind"):
            ordered = listing.get("kind") == "number"
            if pending_list is None \
                    or pending_list["ordered"] != ordered:
                flush_list()
                pending_list = {"type": "list", "items": [],
                                "ordered": ordered, "text": ""}
            pending_list["items"].append(text)
            continue
        flush_list()
        level = block.get("heading_level")
        style = _s(block.get("style")).lower()
        if level in (1, 2, 3):
            kind = f"heading{level}"
        elif style.startswith("heading"):
            digit = style[-1:] if style[-1:].isdigit() else "1"
            kind = f"heading{min(3, max(1, int(digit)))}"
        elif style == "title":
            kind = "heading1"
        else:
            kind = "paragraph"
        blocks.append({"type": kind, "text": text, "runs": runs})
    flush_list()
    for image in (document or {}).get("images") or []:
        if isinstance(image, dict) and image.get("data_uri"):
            blocks.append({"type": "image", "src": image["data_uri"],
                           "alt": _s(image.get("alt")), "text": ""})
    return blocks


def _blocks_from_client(document):
    blocks = []
    for block in (document or {}).get("blocks") or []:
        if not isinstance(block, dict):
            continue
        kind = _s(block.get("type")).lower()
        text = _s(block.get("text"))
        runs = block.get("runs") if isinstance(
            block.get("runs"), list) else None
        if kind in ("heading1", "heading2", "heading3"):
            level = int(kind[-1])
            blocks.append({"type": "paragraph",
                           "style": f"Heading{level}",
                           "heading_level": level, "text": text,
                           "runs": runs or [{"text": text}],
                           "list": None})
        elif kind == "list":
            list_kind = "number" if block.get("ordered") else "bullet"
            for item in block.get("items") or []:
                item_text = _s(item.get("text")) \
                    if isinstance(item, dict) else _s(item)
                blocks.append({
                    "type": "paragraph", "style": "ListParagraph",
                    "heading_level": None, "text": item_text,
                    "runs": [{"text": item_text}],
                    "list": {"kind": list_kind, "level": 0}})
        elif kind == "table":
            rows = [[{"text": _s(cell)} if not isinstance(cell, dict)
                     else {"text": _s(cell.get("text"))}
                     for cell in row or []]
                    for row in block.get("rows") or []]
            blocks.append({"type": "table", "header": True,
                           "rows": rows})
        elif kind == "image":
            # write_docx cannot embed images; keep an honest
            # placeholder instead of silently dropping the block.
            alt = _s(block.get("alt")) or "image"
            placeholder = f"[Image: {alt}]"
            blocks.append({"type": "paragraph", "style": "Normal",
                           "heading_level": None,
                           "text": placeholder,
                           "runs": [{"text": placeholder}],
                           "list": None})
        else:
            blocks.append({"type": "paragraph", "style": "Normal",
                           "heading_level": None, "text": text,
                           "runs": runs or [{"text": text}],
                           "list": None})
    return {"blocks": blocks, "images": [], "hyperlinks": []}


def _parse_doc_bytes(kind, filename, data):
    import office_docs

    if kind == "csv":
        text = data.decode("utf-8-sig", "replace")
        sheet = office_docs.parse_csv(text)
        sheets = sheet.get("sheets") if isinstance(sheet, dict) else None
        if not sheets:
            rows = sheet.get("rows") if isinstance(sheet, dict) else sheet
            sheets = [{"name": "Sheet", "rows": rows or []}]
        return {"kind": "csv", "filename": filename, "sheets": sheets}
    suffix = f".{kind}"
    with _tempfile.NamedTemporaryFile(
            suffix=suffix, delete=False) as handle:
        handle.write(data)
        temp_path = handle.name
    try:
        if kind == "xlsx":
            workbook = office_docs.read_xlsx(temp_path)
            return {"kind": "xlsx", "filename": filename,
                    "sheets": workbook.get("sheets", [])}
        document = office_docs.read_docx(temp_path)
        return {"kind": "docx", "filename": filename,
                "document": {"blocks": _blocks_to_client(document)}}
    finally:
        try:
            Path(temp_path).unlink()
        except OSError:
            pass


def _build_doc_bytes(kind, body):
    import office_docs

    if kind == "csv":
        sheets = _sheets_in(body.get("sheets"))
        rows = [[_plain_cell(c) for c in row]
                for row in sheets[0]["rows"]]
        return office_docs.rows_to_csv(rows).encode("utf-8")
    suffix = f".{kind}"
    with _tempfile.NamedTemporaryFile(
            suffix=suffix, delete=False) as handle:
        temp_path = handle.name
    try:
        if kind == "xlsx":
            office_docs.write_xlsx(
                temp_path, {"sheets": _sheets_in(body.get("sheets"))})
        else:
            office_docs.write_docx(
                temp_path, _blocks_from_client(body.get("document")))
        return Path(temp_path).read_bytes()
    finally:
        try:
            Path(temp_path).unlink()
        except OSError:
            pass


def _doc_export_text(kind, fmt, body):
    import office_docs

    if body.get("document") is not None or kind == "docx":
        blocks = (body.get("document") or {}).get("blocks") or []
        if fmt == "csv":
            raise _RouteError(
                "CSV export needs a spreadsheet, not a document.")
        lines = []
        for block in blocks:
            if not isinstance(block, dict):
                continue
            btype = _s(block.get("type")).lower()
            text = _s(block.get("text"))
            if btype == "table":
                rows = [[_s(c.get("text")) if isinstance(c, dict)
                         else _s(c) for c in row or []]
                        for row in block.get("rows") or []]
                if fmt == "md":
                    for index, row in enumerate(rows):
                        lines.append("| " + " | ".join(row) + " |")
                        if index == 0:
                            lines.append("|" + " --- |" * len(row))
                else:
                    lines.append("<table>" + "".join(
                        "<tr>" + "".join(
                            f"<td>{_htmlmod.escape(cell)}</td>"
                            for cell in row) + "</tr>"
                        for row in rows) + "</table>")
            elif btype == "list":
                for number, item in enumerate(
                        block.get("items") or [], 1):
                    item_text = _s(item.get("text")) \
                        if isinstance(item, dict) else _s(item)
                    if fmt == "md":
                        marker = f"{number}." if block.get("ordered") \
                            else "-"
                        lines.append(f"{marker} {item_text}")
                    else:
                        lines.append(
                            f"<li>{_htmlmod.escape(item_text)}</li>")
            elif btype.startswith("heading"):
                level = int(btype[-1]) if btype[-1:].isdigit() else 1
                lines.append("#" * level + f" {text}" if fmt == "md"
                             else f"<h{level}>{_htmlmod.escape(text)}"
                                  f"</h{level}>")
            elif text:
                lines.append(text if fmt == "md"
                             else f"<p>{_htmlmod.escape(text)}</p>")
        separator = "\n\n" if fmt == "md" else "\n"
        return separator.join(lines)
    sheets = _sheets_in(body.get("sheets"))
    evaluated = office_docs.evaluate_workbook({"sheets": sheets})
    sheets = evaluated.get("sheets") or sheets
    if fmt == "csv":
        rows = [[_plain_cell(c) for c in row]
                for row in sheets[0]["rows"]]
        return office_docs.rows_to_csv(rows)
    parts = []
    for sheet in sheets:
        rows = [[_s(_plain_cell(c)) for c in row]
                for row in sheet.get("rows") or []]
        if fmt == "md":
            if len(sheets) > 1:
                parts.append(f"## {sheet.get('name') or 'Sheet'}")
            for index, row in enumerate(rows):
                parts.append("| " + " | ".join(row) + " |")
                if index == 0:
                    parts.append("|" + " --- |" * len(row))
        else:
            if len(sheets) > 1:
                parts.append(
                    f"<h2>{_htmlmod.escape(_s(sheet.get('name')))}</h2>")
            parts.append("<table>" + "".join(
                "<tr>" + "".join(
                    f"<td>{_htmlmod.escape(cell)}</td>" for cell in row)
                + "</tr>" for row in rows) + "</table>")
    return "\n".join(parts)


def _rows_from_objects(rows):
    headers = []
    for row in rows or []:
        if isinstance(row, dict):
            for key in row:
                if key not in headers:
                    headers.append(key)
    table = [headers]
    for row in rows or []:
        if isinstance(row, dict):
            table.append([row.get(h, "") for h in headers])
        elif isinstance(row, (list, tuple)):
            table.append(list(row))
    return table


def _office_docs_routes(sidecar, method, path, query, body):
    import office_docs

    base = "/library/docs"
    if path == f"{base}/open" and method == "POST":
        item_id = _body_id(body, "item_id", "id")
        if item_id:
            target = sidecar.file_library().file_target(item_id)
            filename = target.get("filename") or ""
            kind = _doc_kind_from_filename(filename)
            if not kind:
                raise _RouteError(
                    "Only .xlsx, .docx and .csv files can be opened "
                    "in the office editors.")
            data = target.get("data")
            if data is None:
                data = Path(target["path"]).read_bytes()
            result = _parse_doc_bytes(kind, filename, data)
            result["item_id"] = item_id
            return 200, result
        filename = _s(body.get("filename"))
        kind = _doc_kind_from_filename(filename)
        if not kind:
            raise _RouteError(
                "Only .xlsx, .docx and .csv files can be opened "
                "in the office editors.")
        encoded = body.get("content_base64") or ""
        if len(encoded) > 42 * 1024 * 1024:  # ~30 MB decoded cap
            raise _RouteError("That file is larger than 30 MB.")
        try:
            data = _b64mod.b64decode(encoded, validate=False)
        except Exception:
            raise _RouteError("That file upload was not valid base64.")
        return 200, _parse_doc_bytes(kind, filename, data)
    if path == f"{base}/save" and method == "POST":
        kind = _s(body.get("kind")).lower()
        if kind not in _DOC_KINDS:
            raise _RouteError("Save kind must be xlsx, docx or csv.")
        filename = _s(body.get("filename")) or f"document.{kind}"
        if _doc_kind_from_filename(filename) != kind:
            filename = filename.rsplit(".", 1)[0] + f".{kind}" \
                if "." in filename else f"{filename}.{kind}"
        data = _build_doc_bytes(kind, body)
        item_id = _body_id(body, "item_id", "id")
        library = sidecar.file_library()
        if item_id:
            try:
                target = library.file_target(item_id)
            except Exception:
                target = None
            if target and _doc_kind_from_filename(
                    target.get("filename") or "") == kind \
                    and target.get("path"):
                existing = Path(target["path"]).resolve()
                library_root = (sidecar.data_dir / "library").resolve()
                if library_root in existing.parents:
                    stem = Path(filename).stem
                    if stem and stem != Path(
                            target["filename"]).stem:
                        library.rename_item(
                            {"id": item_id, "title": stem})
                        target = library.file_target(item_id)
                        existing = Path(target["path"]).resolve()
                    # Atomic overwrite of the library-owned file.
                    temp = existing.with_suffix(
                        existing.suffix + ".tmp-save")
                    temp.write_bytes(data)
                    temp.replace(existing)
                    if body.get("space_id"):
                        library.update_item({
                            "id": item_id,
                            "space_id": body.get("space_id")})
                    return 200, {"item_id": item_id,
                                 "filename": existing.name,
                                 "message": "Saved."}
        result = library.add_item({
            "kind": "document", "filename": filename,
            "title": Path(filename).stem,
            "space_id": body.get("space_id") or "",
            "content_base64": _b64mod.b64encode(data).decode(),
        })
        item = result.get("item") or result
        return 200, {"item_id": item.get("id", ""),
                     "filename": item.get("filename") or filename,
                     "item": item, "message": "Saved to your library."}
    if path == f"{base}/export" and method == "POST":
        kind = _s(body.get("kind")).lower()
        fmt = _s(body.get("format")).lower() or "md"
        if fmt not in ("csv", "md", "html"):
            raise _RouteError("Export format must be csv, md or html.")
        text = _doc_export_text(kind, fmt, body)
        stem = Path(_s(body.get("filename")) or "document").stem
        return 200, {"content": text, "text": text,
                     "filename": f"{stem}.{fmt}"}
    if path == f"{base}/templates" and method == "GET":
        grouped = office_docs.list_templates()
        templates = []
        for entry in grouped.get("word", []):
            templates.append({**entry, "kind": "docx",
                              "description": "Word document template"})
        for entry in grouped.get("excel", []):
            templates.append({**entry, "kind": "xlsx",
                              "description": "Spreadsheet template"})
        return 200, {"templates": templates}
    if path == f"{base}/from-template" and method == "POST":
        template = _s(body.get("template") or body.get("template_id"))
        data = body.get("data") if isinstance(body.get("data"), dict) \
            else None
        grouped = office_docs.list_templates()
        if any(t["id"] == template for t in grouped.get("word", [])):
            document = office_docs.word_template(template, data)
            return 200, {"kind": "docx",
                         "filename": f"{template}.docx",
                         "document": {
                             "blocks": _blocks_to_client(document)}}
        if any(t["id"] == template for t in grouped.get("excel", [])):
            workbook = office_docs.excel_template(template, data)
            return 200, {"kind": "xlsx",
                         "filename": f"{template}.xlsx",
                         "sheets": workbook.get("sheets", [])}
        raise _RouteError(f"Unknown template: {template or '(none)'}")
    if path == f"{base}/agent" and method == "POST":
        action = _s(body.get("action")).lower()
        content = _s(body.get("content"))
        prompt = _s(body.get("prompt"))
        # Service-model routing: draft/rewrite are Writing,
        # summarize/clean are Summarization.
        task = "writing" if action in ("draft", "rewrite") \
            else "summarization"
        chat_fn = lambda prompt: sidecar._hub_chat_prompt(  # noqa: E731
            prompt, task=task)
        if action == "summarize":
            looks_sheet = "\t" in content or content.startswith("Sheet:")
            if looks_sheet:
                rows = [line.split("\t") for line in content.splitlines()
                        if line.strip()
                        and not line.startswith("Sheet:")]
                result = office_docs.summarize_sheet(
                    {"name": "Sheet", "rows": rows}, chat_fn=chat_fn)
                return 200, {"text": result.get("summary", ""),
                             "summary": result.get("summary", ""),
                             "stats": result.get("stats")}
            result = office_docs.summarize_document(
                content, chat_fn=chat_fn)
            return 200, {"text": result.get("summary", ""),
                         "summary": result.get("summary", "")}
        if action == "clean":
            rows = [line.split("\t") if "\t" in line
                    else line.split(",")
                    for line in content.splitlines()
                    if line.strip() and not line.startswith("Sheet:")]
            result = office_docs.clean_data(
                {"name": "Sheet", "rows": rows}, chat_fn=chat_fn)
            suggestions = list(result.get("suggestions") or [])
            if result.get("ai_suggestions"):
                suggestions.append(str(result["ai_suggestions"]))
            cleaned = result.get("cleaned_sheet")
            return 200, {"text": "\n".join(suggestions),
                         "suggestions": suggestions,
                         "sheets": [cleaned] if cleaned else [],
                         "stats": result.get("stats")}
        if action == "draft":
            result = office_docs.draft_document(
                prompt or content, chat_fn=chat_fn,
                kind=_s(body.get("kind") or body.get("template"))
                or "letter")
            document = result.get("document") or {}
            return 200, {"text": result.get("text", ""),
                         "document": {
                             "blocks": _blocks_to_client(document)}}
        if action == "rewrite":
            result = office_docs.rewrite_document(
                content, prompt or "Improve clarity and professionalism",
                chat_fn=chat_fn)
            return 200, {"text": result.get("text", ""),
                         "changed": result.get("changed", False)}
        raise _RouteError(
            "Agent action must be summarize, clean, draft or rewrite.")
    if path == f"{base}/import-items" and method == "POST":
        table = _rows_from_objects(body.get("rows") or [])
        items = office_docs.sheet_to_items(table)
        billing = sidecar.billing_store()
        imported, errors = 0, []
        for item in items:
            try:
                billing.create_catalog_item({
                    "name": item.get("description", ""),
                    "description": item.get("description", ""),
                    "unit": item.get("unit", ""),
                    "unit_price": item.get("unit_price", 0),
                    "category": item.get("category") or "General",
                })
                imported += 1
            except Exception as exc:
                errors.append(str(exc))
        return 200, {"ok": True, "imported": imported,
                     "count": imported, "errors": errors,
                     "message": f"Sent {imported} row(s) to "
                                "quotation items."}
    if path == f"{base}/import-sales" and method == "POST":
        table = _rows_from_objects(body.get("rows") or [])
        entries = office_docs.sheet_to_sales(table)
        office = sidecar.office_store()
        imported, errors = 0, []
        for entry in entries:
            try:
                office.create_sale(entry)
                imported += 1
            except Exception as exc:
                errors.append(str(exc))
        return 200, {"ok": True, "imported": imported,
                     "count": imported, "errors": errors,
                     "message": f"Imported {imported} sales row(s)."}
    return None



# -- integrations -----------------------------------------------------------

_EVENT_BASE_MAP = {"lead": "sales", "routine": "skill", "bot": "skill"}
_INBOUND_TARGET_MAP = {"create_task": "create_task",
                       "create_lead": "create_lead",
                       "create_reminder": "create_reminder",
                       "create_note": "create_note",
                       "notify": "create_note",
                       "run_routine": "create_task"}


def _connection_out(conn):
    out = dict(conn)
    health = out.get("health") if isinstance(out.get("health"), dict) \
        else {}
    out["status"] = health.get("status", "untested")
    out["provider_id"] = out.get("provider", "")
    has_secret = out.get("has_secret") or {}
    out["secrets_present"] = [k for k, v in has_secret.items() if v]
    out.pop("secret_names", None)  # secret-store names stay server-side
    config = out.get("config")
    if isinstance(config, dict):
        out["config"] = {k: v for k, v in config.items()
                         if not k.startswith("_")}
    return out


def _events_in(events):
    mapped = []
    for event in events or []:
        event = _s(event).lower()
        if not event or event == "ping":
            continue
        base, _, rest = event.partition(".")
        base = _EVENT_BASE_MAP.get(base, base)
        mapped.append(base + (f".{rest}" if rest else ""))
    if not mapped:
        raise _RouteError(
            "Choose at least one supported event (goal, task, "
            "meeting, quotation, invoice, sales, reminder, memory "
            "or skill).")
    return mapped


def _webhook_out_out(store, hook):
    out = dict(hook)
    out.pop("secret_name", None)
    out["secret_present"] = bool(out.get("has_secret"))
    out["secrets_present"] = ["secret"] if out.get("has_secret") else []
    try:
        deliveries = [d for d in store.list_deliveries(
            limit=200, direction="out")
            if d.get("webhook_id") == out.get("id")]
    except Exception:
        deliveries = []
    out["deliveries"] = deliveries
    if deliveries:
        latest = deliveries[-1]
        out["last_status"] = latest.get("status", "")
        out["last_delivery_at"] = latest.get("at", "")
        out["last_error"] = latest.get("error", "")
    return out


def _webhook_in_out(hook):
    out = dict(hook)
    token = out.pop("token", None)
    mapping = out.get("mapping") or {}
    out["mapping"] = {
        "target": out.get("action", "create_task"),
        "fields": {source: target for target, source in mapping.items()
                   if isinstance(source, str)},
    }
    out["target"] = out.get("action", "create_task")
    out["url"] = out.get("url_path", "")
    out["received_count"] = out.get("receive_count", 0)
    return out, token


def _webhook_in_payload(body):
    data = {"name": body.get("name") or "Inbound webhook",
            "enabled": body.get("enabled", True)}
    mapping = body.get("mapping") if isinstance(
        body.get("mapping"), dict) else {}
    target = _s(body.get("target") or mapping.get("target")
                or body.get("action") or "create_task").lower()
    if target not in _INBOUND_TARGET_MAP:
        raise _RouteError(
            "Webhook target must be create_task, create_lead, "
            "create_reminder or create_note.")
    data["action"] = _INBOUND_TARGET_MAP[target]
    fields = mapping.get("fields") if isinstance(
        mapping.get("fields"), dict) else None
    if fields is not None:
        # Client maps incoming -> local; the module maps local ->
        # incoming dotted path.
        data["mapping"] = {_s(local): _s(source)
                           for source, local in fields.items()
                           if _s(local) and _s(source)}
    elif mapping:
        data["mapping"] = {k: v for k, v in mapping.items()
                           if k != "target"}
    return data


def _custom_rest_test(body):
    import time as _time
    import urllib.error
    import urllib.parse
    import urllib.request

    method = _s(body.get("method")).upper() or "GET"
    if method not in ("GET", "POST", "PUT", "PATCH", "DELETE"):
        raise _RouteError("Method must be GET, POST, PUT, PATCH "
                          "or DELETE.")
    url = _s(body.get("url"))
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.netloc:
        raise _RouteError("Enter a full http(s) URL to test.")
    if parsed.username or parsed.password:
        raise _RouteError(
            "Do not embed credentials in the URL; use the auth fields.")
    query = body.get("query") or body.get("params") or {}
    if isinstance(query, dict) and query:
        separator = "&" if parsed.query else "?"
        url = url + separator + urllib.parse.urlencode(
            {k: v for k, v in query.items() if v not in (None, "")})
    headers = {}
    raw_headers = body.get("headers") or {}
    if isinstance(raw_headers, dict):
        for key, value in raw_headers.items():
            if _s(key) and value not in (None, ""):
                headers[_s(key)] = str(value)
    secrets_to_redact = []
    auth = body.get("auth") if isinstance(body.get("auth"), dict) else {}
    auth_type = _s(auth.get("type") or body.get("auth_type")).lower()
    token = _s(auth.get("token") or auth.get("api_key")
               or body.get("token") or body.get("api_key"))
    if auth_type == "bearer" and token:
        headers["Authorization"] = f"Bearer {token}"
        secrets_to_redact.append(token)
    elif auth_type in ("api_key", "apikey") and token:
        header_name = _s(auth.get("header_name")
                         or auth.get("header")) or "X-API-Key"
        headers[header_name] = token
        secrets_to_redact.append(token)
    elif auth_type == "basic":
        username = _s(auth.get("username"))
        password = str(auth.get("password") or "")
        if username:
            encoded = _b64mod.b64encode(
                f"{username}:{password}".encode()).decode()
            headers["Authorization"] = f"Basic {encoded}"
            secrets_to_redact.extend([password, encoded])
    payload = None
    raw_body = body.get("raw_body")
    if isinstance(raw_body, str) and raw_body:
        payload = raw_body.encode()
    elif body.get("body") not in (None, ""):
        value = body["body"]
        if isinstance(value, str):
            payload = value.encode()
        else:
            payload = json.dumps(value).encode()
            headers.setdefault("Content-Type", "application/json")
    request = urllib.request.Request(
        url, data=payload if method != "GET" else None,
        headers=headers, method=method)
    started = _time.monotonic()
    status, response_headers, raw = None, {}, b""
    error = ""
    try:
        with urllib.request.urlopen(request, timeout=20) as response:
            status = response.status
            response_headers = dict(response.headers.items())
            raw = response.read(64 * 1024)
    except urllib.error.HTTPError as exc:
        status = exc.code
        response_headers = dict(exc.headers.items()) \
            if exc.headers else {}
        raw = exc.read(64 * 1024)
    except Exception as exc:
        error = f"{exc.__class__.__name__}: {exc}"
    duration_ms = int((_time.monotonic() - started) * 1000)
    preview = raw.decode("utf-8", "replace")[:4000]
    safe_headers = {}
    for key, value in response_headers.items():
        if key.lower() in ("set-cookie", "authorization",
                           "www-authenticate"):
            safe_headers[key] = "[redacted]"
        else:
            safe_headers[key] = value
    for secret in secrets_to_redact:
        if secret:
            preview = preview.replace(secret, "[redacted]")
            error = error.replace(secret, "[redacted]")
    ok = status is not None and 200 <= status < 400
    return {"ok": ok, "status_code": status,
            "duration_ms": duration_ms, "headers": safe_headers,
            "body": preview, "preview": preview,
            "message": error or (f"HTTP {status}" if status
                                 else "Request failed."),
            "error": error}


def _integrations_routes(sidecar, method, path, query, body):
    store = sidecar.integrations()
    base = "/integrations"
    if path == f"{base}/catalog" and method == "GET":
        connections = store.list_connections()
        catalog = []
        for entry in store.catalog():
            item = dict(entry)
            item["fields"] = entry.get("auth_fields", [])
            item["auth_type"] = entry.get("auth_style", "")
            capabilities = entry.get("capabilities") or []
            item.setdefault("description",
                            "Supports " + ", ".join(capabilities)
                            if capabilities else "")
            item["connected_count"] = sum(
                1 for c in connections
                if c.get("provider") == entry.get("id"))
            catalog.append(item)
        return 200, {"catalog": catalog}
    if path == f"{base}/connections" and method == "GET":
        return 200, {"connections": [_connection_out(c)
                                     for c in store.list_connections()]}
    if path == f"{base}/connections" and method == "POST":
        return 200, {"connection": _connection_out(
            store.create_connection(body))}
    if path == f"{base}/connections/update" and method == "POST":
        data = dict(body)
        connection_id = _body_id(data)
        for key in ("id", "provider_id", "integration_id", "provider"):
            data.pop(key, None)
        return 200, {"connection": _connection_out(
            store.update_connection(connection_id, data))}
    if path == f"{base}/connections/delete" and method == "POST":
        return 200, store.delete_connection(_body_id(body))
    if path == f"{base}/connections/test" and method == "POST":
        result = store.test_connection(_body_id(body))
        result.setdefault("message",
                          "Connection works." if result.get("ok")
                          else _s(result.get("error"))
                          or "Connection test failed.")
        return 200, result
    if path == f"{base}/connections/sync" and method == "POST":
        connection_id = _body_id(body)
        connection = store.get_connection(connection_id)
        capabilities = connection.get("capabilities") or []
        provider = connection.get("provider", "")
        attempts = []
        if "contacts" in capabilities or not capabilities:
            attempts.append(("contacts", store.sync_contacts))
        if "deals" in capabilities or not capabilities:
            attempts.append(("deals", store.sync_deals))
        counts, errors = {}, []
        for kind, fn in attempts:
            try:
                result = fn(connection_id)
                counts[kind] = result.get("count", 0)
                if kind == "deals":
                    _import_synced_deals(
                        sidecar, provider, result.get("deals") or [])
            except Exception as exc:
                errors.append(f"{kind}: {exc}")
        total = sum(counts.values())
        if errors and not counts:
            return 200, {"ok": False, "count": 0,
                         "message": "Sync failed — " + "; ".join(errors),
                         "error": "; ".join(errors)}
        detail = ", ".join(f"{v} {k}" for k, v in counts.items())
        message = f"Synced {detail} from {provider}."
        if counts.get("deals"):
            message += " Deals were added to Office sales."
        if counts.get("contacts"):
            message += (" Contacts were fetched and mapped; "
                        "LocalBotz has no contacts store yet, so "
                        "they were not saved.")
        if errors:
            message += " Some parts failed: " + "; ".join(errors)
        return 200, {"ok": True, "count": total,
                     "contacts_count": counts.get("contacts", 0),
                     "deals_count": counts.get("deals", 0),
                     "message": message}
    if path == f"{base}/sync-log" and method == "GET":
        connection_id = query.get("connection_id", "")
        names = {c["id"]: c.get("name") or c.get("provider", "")
                 for c in store.list_connections()}
        entries = []
        for entry in store.list_sync_log(limit=200):
            if connection_id \
                    and entry.get("connection_id") != connection_id:
                continue
            entries.append({
                **entry,
                "action": entry.get("kind", ""),
                "status": "ok" if entry.get("ok") else "error",
                "message": entry.get("detail", ""),
                "connection_name": names.get(
                    entry.get("connection_id"),
                    entry.get("provider", "")),
            })
        return 200, {"log": entries, "entries": entries}
    if path == f"{base}/webhooks-out" and method == "GET":
        return 200, {"webhooks": [_webhook_out_out(store, h)
                                  for h in store.list_webhooks_out()]}
    if path == f"{base}/webhooks-out" and method == "POST":
        data = dict(body)
        data.pop("id", None)
        data["events"] = _events_in(data.get("events"))
        return 200, {"webhook": _webhook_out_out(
            store, store.create_webhook_out(data))}
    if path == f"{base}/webhooks-out/update" and method == "POST":
        data = dict(body)
        hook_id = _body_id(data)
        data.pop("id", None)
        if "events" in data:
            data["events"] = _events_in(data.get("events"))
        return 200, {"webhook": _webhook_out_out(
            store, store.update_webhook_out(hook_id, data))}
    if path == f"{base}/webhooks-out/delete" and method == "POST":
        return 200, store.delete_webhook_out(_body_id(body))
    if path == f"{base}/webhooks-out/test" and method == "POST":
        delivery = store.test_ping(_body_id(body))
        ok = delivery.get("status") == "delivered"
        return 200, {"ok": ok, "delivery": delivery,
                     "status_code": delivery.get("status_code"),
                     "message": "Test ping delivered." if ok
                     else _s(delivery.get("error"))
                     or "Test ping failed."}
    if path == f"{base}/webhooks-in" and method == "GET":
        return 200, {"webhooks": [_webhook_in_out(h)[0]
                                  for h in store.list_webhooks_in()]}
    if path == f"{base}/webhooks-in" and method == "POST":
        hook, token = _webhook_in_out(
            store.create_webhook_in(_webhook_in_payload(body)))
        # Token is returned exactly once, here.
        return 200, {"webhook": hook, "secret": token, "token": token}
    if path == f"{base}/webhooks-in/update" and method == "POST":
        data = _webhook_in_payload(body)
        return 200, {"webhook": _webhook_in_out(
            store.update_webhook_in(_body_id(body), data))[0]}
    if path == f"{base}/webhooks-in/delete" and method == "POST":
        return 200, store.delete_webhook_in(_body_id(body))
    if path == f"{base}/custom-rest/test" and method == "POST":
        return 200, _custom_rest_test(body)
    return None


def _import_synced_deals(sidecar, provider, deals):
    """Persist synced deals as office sales, deduped by external id
    kept in document_id. Best-effort: a bad row never fails sync."""
    office = sidecar.office_store()
    existing = {s.get("document_id") for s in office.list_sales()
                if s.get("document_id")}
    for deal in deals:
        if not isinstance(deal, dict):
            continue
        external = _s(deal.get("id") or deal.get("external_id"))
        marker = f"{provider}:{external}" if external else ""
        if marker and marker in existing:
            continue
        client = _s(deal.get("client") or deal.get("company")
                    or deal.get("name") or deal.get("title"))
        if not client:
            continue
        status = _s(deal.get("status")).lower()
        module_status = {"won": "won", "paid": "paid",
                         "lost": "lost", "closed won": "won",
                         "closed lost": "lost"}.get(status, "quote")
        try:
            office.create_sale({
                "client": client,
                "product": _s(deal.get("product")
                              or deal.get("title") or deal.get("name")),
                "amount": deal.get("amount") or deal.get("value") or 0,
                "currency": _s(deal.get("currency")) or "USD",
                "status": module_status,
                "date": _s(deal.get("date")
                           or deal.get("close_date"))[:10],
                "document_id": marker,
                "notes": f"Synced from {provider}.",
            })
            if marker:
                existing.add(marker)
        except Exception:
            continue


def _inbound_webhook(sidecar, hook_id, token, payload):
    """POST /webhooks/in/<id> — authenticated by the hook's own
    token, before the sidecar bearer check (like routine webhooks)."""
    from integrations import IntegrationError

    store = sidecar.integrations()
    try:
        result = store.handle_inbound(hook_id, token, payload)
    except IntegrationError as exc:
        message = str(exc)
        status = 404 if "not found" in message.lower() else 401
        return status, {"error": message}
    action, data = result.get("action"), result.get("data") or {}
    office = sidecar.office_store()
    created = {}
    try:
        if action == "create_task":
            created = office.create_task({
                "title": _s(data.get("title") or data.get("name"))
                or "Task from webhook",
                "description": _s(data.get("description")
                                  or data.get("notes")
                                  or data.get("body")),
                "due_date": _s(data.get("due_date")
                               or data.get("due"))[:10],
                "client": _s(data.get("client")
                             or data.get("company")),
            })
        elif action == "create_reminder":
            created = sidecar.reminders_store().create({
                "title": _s(data.get("title") or data.get("name"))
                or "Reminder from webhook",
                "remind_at": _s(data.get("remind_at")
                                or data.get("due_date")
                                or data.get("date")),
                "note": _s(data.get("note") or data.get("description")),
                "client": _s(data.get("client")),
            })
        elif action == "create_note":
            created = sidecar.multiagent().add_note(
                _s(data.get("title") or data.get("name"))
                or "Note from webhook",
                _s(data.get("body") or data.get("notes")
                   or data.get("description") or data.get("text")))
        elif action == "create_lead":
            name = _s(data.get("name") or data.get("client")
                      or data.get("company")) or "New lead"
            contact_bits = [f"{label}: {data[key]}"
                            for key, label in (
                                ("email", "Email"), ("phone", "Phone"),
                                ("company", "Company"))
                            if _s(data.get(key))]
            created = office.create_sale({
                "client": name,
                "product": _s(data.get("product")
                              or data.get("title")) or "Lead",
                "amount": data.get("amount") or 0,
                "status": "quote",
                "notes": " · ".join(contact_bits
                                    + [_s(data.get("notes"))]).strip(" ·"),
            })
    except Exception as exc:
        return 400, {"error": f"Webhook accepted but the "
                              f"{action} action failed: {exc}"}
    return 202, {"ok": True, "action": action, "data": data,
                 "result": created,
                 "webhook_id": result.get("webhook_id")}


# -- feed & ideas -----------------------------------------------------------

def _feed_context(sidecar, extra=None):
    office = sidecar.office_store()
    context = {
        "goals": office.list_goals(),
        "tasks": office.list_tasks(),
        "meetings": office.list_meetings(),
        "sales": office.list_sales(),
        "reminders": sidecar.reminders_store().list_reminders(),
        "memory": [],
        "skills": [],
    }
    if extra:
        context.update(extra)
    return context


def _feed_item_out(item):
    out = dict(item)
    if out.get("url") and out.get("source") not in (
            "Goals", "Tasks", "Meetings", "Sales", "Reminders",
            "Memory", "Skills"):
        out.setdefault("origin", "rss")
    elif out.get("ai"):
        out.setdefault("origin", "ai")
    else:
        out.setdefault("origin", "fallback")
    out.setdefault("published_at", out.get("time", ""))
    return out


def _feed_prefs_out(sidecar, prefs):
    out = dict(prefs)
    out["include_topics"] = prefs.get("topics_include", [])
    out["avoid_topics"] = prefs.get("topics_avoid", [])
    out["quiet_hours_enabled"] = bool(
        prefs.get("quiet_start") and prefs.get("quiet_end"))
    out["quiet_hours_start"] = prefs.get("quiet_start") or "22:00"
    out["quiet_hours_end"] = prefs.get("quiet_end") or "07:00"
    schedule = prefs.get("schedule") or {}
    out["schedule_enabled"] = bool(schedule.get("morning")
                                   or schedule.get("evening"))
    out["schedule_morning"] = bool(schedule.get("morning"))
    out["schedule_evening"] = bool(schedule.get("evening"))
    out["schedule_time"] = _extra_get(
        sidecar, "feedScheduleTime", "08:00") or "08:00"
    return out


def _rss_out(feed):
    out = dict(feed)
    out["name"] = out.get("title") or out.get("url", "")
    out["last_refreshed_at"] = out.get("last_fetched", "")
    out["error"] = out.get("last_error", "")
    return out


def _idea_out(idea):
    out = dict(idea)
    out.setdefault("origin", out.get("source", ""))
    out["saved"] = out.get("status") in ("saved", "running")
    return out


def _feed_ideas_routes(sidecar, method, path, query, body):
    store = sidecar.feed_ideas_store()
    if path == "/feed" and method == "GET":
        items = store.list_feed(
            status=query.get("status") or None,
            category=query.get("category") or None)
        return 200, {"items": [_feed_item_out(i) for i in items]}
    if path == "/feed/generate" and method == "POST":
        result = store.generate_feed(context=_feed_context(sidecar))
        result = {**result, "items": [_feed_item_out(i)
                                      for i in result.get("items", [])],
                  "generated_by": result.get("summary_source", "")}
        result.pop("cards", None)
        return 200, result
    if path == "/feed/dismiss" and method == "POST":
        card = store.dismiss_feed_item(_body_id(body))
        return 200, {"ok": True, "item": _feed_item_out(card),
                     "message": "Dismissed."}
    if path in ("/feed/save-task", "/feed/save-goal",
                "/feed/save-notebook") and method == "POST":
        card_id = _body_id(body)
        card = next((c for c in store.list_feed(
            include_dismissed=True, limit=500)
            if c.get("id") == card_id), None)
        if card is None:
            raise _RouteError("Feed item not found.", status=404)
        headline = _s(card.get("headline")) or "Feed item"
        detail = _s(card.get("summary"))
        source_bits = [b for b in (_s(card.get("source")),
                                   _s(card.get("url"))) if b]
        if source_bits:
            detail = (detail + "\nSource: "
                      + " · ".join(source_bits)).strip()
        office = sidecar.office_store()
        if path == "/feed/save-task":
            created = office.create_task({
                "title": headline, "description": detail})
            message = "Saved as a task."
            key = "task"
        elif path == "/feed/save-goal":
            category = _s(card.get("category"))
            created = office.create_goal({
                "title": headline, "status_note": detail,
                "category": category if category in (
                    "Sales", "Video", "Product", "Office", "Marketing")
                else "Something else"})
            message = "Saved as a goal."
            key = "goal"
        else:
            created = sidecar.multiagent().add_note(headline, detail)
            message = "Saved to your notebook."
            key = "note"
        store.save_feed_item(card_id)
        return 200, {"ok": True, "message": message, key: created}
    if path == "/feed/preferences" and method == "GET":
        return 200, {"preferences": _feed_prefs_out(
            sidecar, store.get_preferences())}
    if path == "/feed/preferences" and method == "POST":
        data = {}
        include = body.get("include_topics", body.get("topics_include"))
        avoid = body.get("avoid_topics", body.get("topics_avoid"))
        if include is not None:
            data["topics_include"] = include
        if avoid is not None:
            data["topics_avoid"] = avoid
        quiet_enabled = body.get("quiet_hours_enabled")
        if quiet_enabled is False:
            data["quiet_start"] = ""
            data["quiet_end"] = ""
        elif quiet_enabled or "quiet_hours_start" in body \
                or "quiet_start" in body:
            data["quiet_start"] = _s(body.get("quiet_hours_start")
                                     or body.get("quiet_start"))
            data["quiet_end"] = _s(body.get("quiet_hours_end")
                                   or body.get("quiet_end"))
        schedule_enabled = body.get("schedule_enabled",
                                    body.get("auto_generate"))
        if schedule_enabled is False:
            data["schedule"] = {"morning": False, "afternoon": False,
                                "evening": False}
        elif schedule_enabled or "schedule_morning" in body \
                or "schedule_evening" in body:
            data["schedule"] = {
                "morning": bool(body.get("schedule_morning", True)),
                "evening": bool(body.get("schedule_evening", False)),
            }
        if _s(body.get("schedule_time")):
            _extra_set(sidecar, "feedScheduleTime",
                       _s(body.get("schedule_time"))[:5])
        if "ai_summary" in body:
            data["ai_summary"] = bool(body["ai_summary"])
        return 200, {"preferences": _feed_prefs_out(
            sidecar, store.update_preferences(data))}
    if path == "/feed/rss" and method == "GET":
        return 200, {"rss": [_rss_out(f) for f in store.list_rss()],
                     "feeds": [_rss_out(f) for f in store.list_rss()]}
    if path == "/feed/rss" and method == "POST":
        feed = store.add_rss(
            _s(body.get("url")),
            title=_s(body.get("title") or body.get("name")),
            category=_s(body.get("category")))
        return 200, {"feed": _rss_out(feed),
                     "message": "RSS feed added."}
    if path == "/feed/rss/delete" and method == "POST":
        feed_id = _body_id(body)
        if not feed_id and _s(body.get("url")):
            match = next((f for f in store.list_rss()
                          if f.get("url") == _s(body.get("url"))), None)
            feed_id = match.get("id", "") if match else ""
        if not feed_id:
            raise _RouteError("RSS feed not found.", status=404)
        return 200, store.delete_rss(feed_id)
    if path == "/feed/rss/refresh" and method == "POST":
        result = store.refresh_rss(_body_id(body) or None)
        result = {**result,
                  "feeds": [_rss_out(f)
                            for f in result.get("feeds", [])],
                  "message": f"Refreshed {result.get('refreshed', 0)} "
                             f"feed(s); {result.get('added', 0)} "
                             "new item(s)."}
        return 200, result
    if path == "/ideas" and method == "GET":
        return 200, {"ideas": [_idea_out(i)
                               for i in store.list_ideas(
                                   status=query.get("status") or None,
                                   category=query.get("category")
                                   or None)]}
    if path == "/ideas/generate" and method == "POST":
        prompt = _s(body.get("prompt") or body.get("topic"))
        # The module has no prompt parameter; a category named in the
        # prompt selects that category, and the prompt itself rides
        # along as context for the AI path.
        category = next((c for c in ("Sales", "Video", "Product",
                                     "Office", "Marketing")
                         if c.lower() in prompt.lower()), None)
        context = _feed_context(sidecar, {
            "memory": [{"text": f"Idea request: {prompt}"}]
            if prompt else []})
        result = store.generate_ideas(context=context,
                                      category=category)
        return 200, {"ideas": [_idea_out(i)
                               for i in result.get("ideas", [])],
                     "count": result.get("count", 0),
                     "generated_by": "ai" if result.get("ai")
                     else "fallback"}
    if path == "/ideas/create" and method == "POST":
        idea = store.create_idea({
            "title": _s(body.get("title")),
            "category": _s(body.get("category")) or "Something else",
            "why": _s(body.get("why")),
        })
        return 200, {"idea": _idea_out(idea)}
    if path == "/ideas/save" and method == "POST":
        return 200, {"idea": _idea_out(store.save_idea(_body_id(body))),
                     "message": "Idea saved."}
    if path == "/ideas/dismiss" and method == "POST":
        return 200, {"idea": _idea_out(
            store.dismiss_idea(_body_id(body))),
            "message": "Idea dismissed."}
    if path == "/ideas/more" and method == "POST":
        result = store.more_like_this(
            _body_id(body), context=_feed_context(sidecar))
        return 200, {"ideas": [_idea_out(i)
                               for i in result.get("ideas", [])],
                     "count": result.get("count", 0),
                     "generated_by": "ai" if result.get("ai")
                     else "fallback"}
    if path == "/ideas/run" and method == "POST":
        result = store.run_idea(
            _body_id(body), office_store=sidecar.office_store())
        goal = result.get("goal") or {}
        return 200, {**result,
                     "idea": _idea_out(result.get("idea") or {}),
                     "message": "Idea turned into a goal with tasks: "
                                + _s(goal.get("title"))}
    return None



# -- credentials vault --------------------------------------------------------

def _vault_status_out(status):
    out = dict(status)
    out.pop("store_path", None)
    out["auto_lock_minutes"] = 5  # unlock TTL used by the routes below
    return out


def _vault_routes(sidecar, method, path, query, body):
    store = sidecar.vault_store()
    base = "/vault"
    if path == f"{base}/status" and method == "GET":
        return 200, _vault_status_out(store.status())
    if path == f"{base}/list" and method == "GET":
        return 200, {"entries": store.list_entries(
            query=query.get("q") or None,
            kind=query.get("kind") or None)}
    if path == f"{base}/create" and method == "POST":
        entry = store.create(
            site=_s(body.get("site")) or None,
            username=_s(body.get("username")),
            password=str(body.get("password") or ""),
            notes=_s(body.get("notes")),
            permission=_s(body.get("permission")) or "ask",
            kind=_s(body.get("kind")) or "password",
            provider=_s(body.get("provider")),
            expires_at=body.get("expires_at"))
        return 200, {"entry": entry}
    if path == f"{base}/update" and method == "POST":
        changes = {k: body.get(k) for k in
                   ("site", "username", "password", "notes",
                    "permission", "kind", "provider", "expires_at")
                   if k in body}
        return 200, {"entry": store.update(_body_id(body), **changes)}
    if path == f"{base}/delete" and method == "POST":
        return 200, store.delete(_body_id(body))
    if path == f"{base}/unlock" and method == "POST":
        passphrase = str(body.get("passphrase") or "")
        if not passphrase:
            raise _RouteError("Enter your vault passphrase.")
        # First unlock sets the admin passphrase (module semantics).
        # The reauth token itself is never sent to the UI; the
        # session lives server-side for its TTL.
        store.unlock(passphrase, ttl_seconds=300)
        sidecar._vault_passphrase = passphrase
        return 200, _vault_status_out(store.status())
    if path == f"{base}/lock" and method == "POST":
        store.lock()
        sidecar._vault_passphrase = None
        return 200, _vault_status_out(store.status())
    if path == f"{base}/reveal" and method == "POST":
        # Module refuses without a live unlock session.
        revealed = store.reveal(_body_id(body))
        return 200, {"password": revealed.get("password", "")}
    if path == f"{base}/generate" and method == "POST":
        try:
            length = int(body.get("length") or 20)
        except (TypeError, ValueError):
            length = 20
        return 200, {"password": store.generate_password(
            length=length, symbols=bool(body.get("symbols", True)))}
    if path == f"{base}/import-csv" and method == "POST":
        result = store.import_csv(str(body.get("content") or ""))
        result.setdefault(
            "message",
            f"Imported {result.get('imported', 0)} credential(s); "
            f"{result.get('duplicates', 0)} duplicate(s) and "
            f"{result.get('skipped', 0)} row(s) skipped.")
        return 200, result
    if path == f"{base}/export-encrypted" and method == "GET":
        # The backup is encrypted with the vault passphrase (as the
        # UI promises), which only exists server-side while unlocked.
        if not sidecar._vault_passphrase \
                or not store.status().get("reauth_active"):
            raise _RouteError(
                "Unlock the vault first, then export the encrypted "
                "backup.", status=423)
        envelope = store.export_backup(sidecar._vault_passphrase)
        return 200, {
            "filename": "localbotz-credentials-backup.json",
            "content": json.dumps(envelope, indent=2),
        }
    if path == f"{base}/import-encrypted" and method == "POST":
        passphrase = str(body.get("passphrase") or "") \
            or sidecar._vault_passphrase or ""
        if not passphrase:
            raise _RouteError(
                "Enter the passphrase this backup was made with, "
                "or unlock the vault first.")
        result = store.import_backup(
            str(body.get("content") or ""), passphrase)
        result.setdefault(
            "message",
            f"Imported {result.get('imported', 0)} credential(s).")
        return 200, result
    if path == f"{base}/audit" and method == "GET":
        return 200, {"entries": store.audit_log(limit=200)}
    return None


# -- permissions --------------------------------------------------------------

_PERMISSION_CATEGORY_MAP = {
    "connectors": "connectors", "websites": "websites",
    "spaces": "spaces", "scheduled_tasks": "scheduled",
    "scheduled": "scheduled",
    "direct_network_protocols": "protocols",
    "protocols": "protocols",
}
# Client protocol toggles the module does not model natively; their
# decisions are kept in sidecar settings so the toggles still work.
_PROTOCOL_CLIENT_ITEMS = (
    ("ssh", "SSH", "Sign in to another computer (port 22)."),
    ("ftp", "FTP", "Send and receive files the old way (port 21)."),
    ("telnet", "Telnet", "Old remote sign-in with no encryption "
     "(port 23)."),
    ("smtp", "SMTP", "Send email directly (ports 25, 465, 587)."),
    ("imap_pop3", "IMAP / POP3",
     "Read email directly (ports 143, 993, 110, 995)."),
    ("rdp", "Remote Desktop (RDP)",
     "Control a Windows desktop (port 3389)."),
    ("smb", "SMB file sharing",
     "Open shared folders on a network (port 445)."),
    ("database", "Databases",
     "Connect to MySQL, PostgreSQL and similar directly."),
    ("mqtt", "MQTT",
     "Talk to smart-home and sensor devices (port 1883)."),
)
_PROTOCOL_MODULE_NAME = {"imap_pop3": "imap"}
_PROTOCOL_EXTRA_ITEMS = {"telnet", "rdp", "smb", "database", "mqtt"}


def _permission_state_out(sidecar, store):
    summary = store.summary()
    grouped = summary.get("items") or {}
    items = {
        "connectors": grouped.get("connectors", []),
        "websites": grouped.get("websites", []),
        "spaces": grouped.get("spaces", []),
        "scheduled_tasks": [
            {**row, "category": "scheduled_tasks"}
            for row in grouped.get("scheduled", [])],
    }
    protocol_decisions = summary.get("protocols") or {}
    extras = _extra_get(sidecar, "permissionProtocolExtras", {}) or {}
    protocols = []
    for item, label, detail in _PROTOCOL_CLIENT_ITEMS:
        if item in _PROTOCOL_EXTRA_ITEMS:
            decision = extras.get(item, "ask")
        else:
            decision = protocol_decisions.get(
                _PROTOCOL_MODULE_NAME.get(item, item), "ask")
        protocols.append({
            "category": "direct_network_protocols", "item": item,
            "label": label, "detail": detail,
            "decision": decision, "last_used": None})
    items["direct_network_protocols"] = protocols
    return {
        "action_default": summary.get("action_default", "ask_some"),
        "web_default": summary.get("web_default", "ask_some"),
        "items": items,
        "counts": {key: len(value) for key, value in items.items()},
    }


def _permissions_routes(sidecar, method, path, query, body):
    store = sidecar.permissions()
    base = "/permissions"
    if path == base and method == "GET":
        return 200, _permission_state_out(sidecar, store)
    if path == f"{base}/defaults" and method == "POST":
        store.set_defaults(
            action_default=body.get("action_default"),
            web_default=body.get("web_default"))
        return 200, _permission_state_out(sidecar, store)
    if path in (f"{base}/item", f"{base}/revoke",
                f"{base}/decision") and method == "POST":
        category = _s(body.get("category")).lower()
        item = _s(body.get("item"))
        module_category = _PERMISSION_CATEGORY_MAP.get(category)
        if not module_category or not item:
            raise _RouteError("Choose a permission category and item.")
        if module_category == "protocols" \
                and item in _PROTOCOL_EXTRA_ITEMS:
            extras = _extra_get(
                sidecar, "permissionProtocolExtras", {}) or {}
            if path == f"{base}/item":
                decision = _s(body.get("decision")).lower()
                if decision not in ("allow", "ask", "deny"):
                    raise _RouteError(
                        "Decision must be allow, ask or deny.")
                extras[item] = decision
            elif path == f"{base}/revoke":
                extras.pop(item, None)
            else:  # decision: only "always" saves a standing rule
                if _s(body.get("choice")).lower() == "always":
                    extras[item] = "allow"
            _extra_set(sidecar, "permissionProtocolExtras", extras)
            return 200, _permission_state_out(sidecar, store)
        module_item = _PROTOCOL_MODULE_NAME.get(item, item) \
            if module_category == "protocols" else item
        if path == f"{base}/item":
            store.set_item(module_category, module_item,
                           _s(body.get("decision")).lower())
        elif path == f"{base}/revoke":
            store.revoke(module_category, module_item)
        else:
            store.record_decision(
                module_category, module_item,
                _s(body.get("choice")).lower(),
                risk=_s(body.get("risk")) or None,
                detail=_s(body.get("detail")))
        return 200, _permission_state_out(sidecar, store)
    if path == f"{base}/audit" and method == "GET":
        entries = []
        for entry in store.audit(limit=200):
            row = dict(entry)
            if row.get("category") == "scheduled":
                row["category"] = "scheduled_tasks"
            elif row.get("category") == "protocols":
                row["category"] = "direct_network_protocols"
                if row.get("item") == "imap":
                    row["item"] = "imap_pop3"
            entries.append(row)
        return 200, {"audit": entries, "entries": entries}
    return None


# -- data controls ------------------------------------------------------------

def _data_settings_out(sidecar, settings):
    retention = settings.get("retention") or {}
    memory_days = _extra_get(sidecar, "memoryRetentionDays", None)
    return {
        **settings,
        "chats_retention_days": retention.get("chat_days") or None,
        "memory_retention_days": memory_days,
        "logs_retention_days": retention.get("logs_days") or None,
        "retention": {
            **retention,
            "chats_days": retention.get("chat_days") or None,
            "memory_days": memory_days,
            "logs_days": retention.get("logs_days") or None,
        },
    }


def _data_status_out(sidecar, store):
    status = store.status()
    audit = store.audit_log(limit=200)
    last_export = next((e.get("ts") for e in reversed(audit)
                        if e.get("event") == "export"), None)
    last_import = next((e.get("ts") for e in reversed(audit)
                        if e.get("event") == "import_memory"), None)
    return {
        **status,
        "settings": _data_settings_out(sidecar, status["settings"]),
        "message": (status.get("telemetry") or {}).get("message", ""),
        "last_export_at": last_export,
        "last_import_at": last_import,
    }


def _data_controls_routes(sidecar, method, path, query, body):
    store = sidecar.data_controls_store()
    base = "/data-controls"
    if path == f"{base}/status" and method == "GET":
        return 200, _data_status_out(sidecar, store)
    if path == f"{base}/settings" and method == "POST":
        retention_in = body.get("retention") \
            if isinstance(body.get("retention"), dict) else {}

        def days(*values):
            for value in values:
                if value is None:
                    continue
                try:
                    return max(0, int(value))
                except (TypeError, ValueError):
                    raise _RouteError(
                        "Retention must be a whole number of days, "
                        "or empty to keep forever.")
            return 0

        chats_days = days(body.get("chats_retention_days"),
                          retention_in.get("chats_days"))
        logs_days = days(body.get("logs_retention_days"),
                         retention_in.get("logs_days"))
        memory_days = body.get("memory_retention_days",
                               retention_in.get("memory_days"))
        _extra_set(sidecar, "memoryRetentionDays",
                   days(memory_days) or None)
        store.update_settings({
            "share_anonymous_usage": bool(
                body.get("share_anonymous_usage")),
            "retention": {
                "chat_days": chats_days,
                "logs_days": logs_days,
                # Setting a limit in the UI means "delete after";
                # the module only prunes when auto_delete is on.
                "auto_delete": bool(chats_days or logs_days),
            },
        })
        return 200, _data_status_out(sidecar, store)
    if path == f"{base}/storage" and method == "GET":
        summary = store.storage_summary()
        categories = summary.get("categories") or {}
        items = []
        for key, value in categories.items():
            if not isinstance(value, dict) \
                    or value.get("bytes") is None:
                continue  # vault is count-only by design
            items.append({"id": key, "bytes": value.get("bytes", 0),
                          "count": value.get("files")})
        disk_free = disk_total = None
        try:
            usage = shutil.disk_usage(sidecar.data_dir)
            disk_free, disk_total = usage.free, usage.total
        except OSError:
            pass
        return 200, {"items": items,
                     "total_bytes": summary.get("total_bytes", 0),
                     "disk_free_bytes": disk_free,
                     "disk_total_bytes": disk_total,
                     "data_dir": summary.get("data_dir", "")}
    if path == f"{base}/export" and method == "POST":
        result = store.export_information(
            encrypted=bool(body.get("encrypted")),
            password=str(body.get("password") or "") or None)
        result.setdefault("message", "Export ready to download. "
                                     "Secrets are never included.")
        return 200, result
    if path == f"{base}/import-memory" and method == "POST":
        result = store.import_memory(
            _s(body.get("filename")) or "memory.txt",
            str(body.get("content") or ""))
        result["imported"] = result.get("queued", 0)
        result.setdefault(
            "message",
            f"{result.get('queued', 0)} memory candidate(s) queued "
            "for your review; nothing was saved directly.")
        result.pop("candidates", None)
        return 200, result
    if path == f"{base}/reset" and method == "POST":
        scope = _s(body.get("scope")).lower()
        confirm = _s(body.get("confirm_text"))
        backup_first = bool(body.get("backup_first"))
        if scope in ("chats", "memory"):
            result = store.reset(scope, confirm,
                                 backup_first=backup_first)
        elif scope == "all":
            # Client promise: chats, memory, files and settings.
            # The vault, keychain/license stay (module scope), which
            # is safer than a factory wipe the UI never described.
            result = store.reset(
                "everything_except_license_credentials", confirm,
                backup_first=backup_first)
            result["scope"] = "all"
            result["message"] = (
                "Reset complete. Chats, memory, files and settings "
                "were deleted; your credentials vault and license "
                "were kept.")
        elif scope in ("files", "settings"):
            result = _scoped_reset(sidecar, store, scope, confirm,
                                   backup_first)
        else:
            raise _RouteError(
                "Reset scope must be chats, memory, files, "
                "settings or all.")
        sidecar.reset_lazy_stores()
        return 200, result
    return None


def _scoped_reset(sidecar, store, scope, confirm, backup_first):
    """Files-only / settings-only resets, which the module does not
    model. Same type-to-confirm rule and optional backup first."""
    if confirm != "RESET":
        raise _RouteError(
            "Type RESET exactly to confirm this reset. "
            "Nothing was deleted.")
    backup = store.export_information() if backup_first else None
    deleted = []
    if scope == "files":
        for name in ("library", "drawings"):
            target = sidecar.data_dir / name
            if target.is_dir():
                shutil.rmtree(target)
                deleted.append(name + "/")
        message = ("Files and documents deleted. Chats, memory "
                   "and settings stayed.")
    else:
        with sidecar._db_lock, sidecar._connect() as conn:
            conn.execute("DELETE FROM settings")
        for name in ("permissions.json",):
            target = sidecar.data_dir / name
            if target.is_file():
                target.unlink()
                deleted.append(name)
        settings_file = sidecar.data_dir / "data-controls" \
            / "settings.json"
        if settings_file.is_file():
            settings_file.unlink()
            deleted.append("data-controls/settings.json")
        message = ("Settings put back to how they started. "
                   "Your data stayed.")
    return {"scope": scope, "deleted": deleted, "backup": backup,
            "message": message}



# -- connectors catalog -------------------------------------------------------

def _connector_view_out(view):
    out = dict(view)
    out.pop("secret_names", None)
    out["implemented"] = view.get("adapter_status") == "implemented"
    if not out["implemented"]:
        out.setdefault(
            "note",
            "Setup guide only — no live LocalBotz adapter for this "
            "service yet. You can save the setup, but LocalBotz will "
            "not claim a connection it has not checked.")
    fields = []
    for field in view.get("fields") or []:
        if isinstance(field, dict):
            field = dict(field)
            field.setdefault("key", field.get("name", ""))
            field.setdefault(
                "type", "password" if field.get("secret") else "text")
            fields.append(field)
    out["fields"] = fields
    out["permissions"] = [{
        "id": "use", "label": "Use this connector",
        "description": "Whether LocalBotz may use it without asking.",
        "mode": view.get("permission", "ask"),
    }]
    config = view.get("config") or {}
    out["account_label"] = _s(config.get("email")
                              or config.get("username")
                              or config.get("account_id"))
    return out


def _connected_out(view):
    out = _connector_view_out(view)
    return {
        "connector_id": out.get("id", ""),
        "name": out.get("name", ""),
        "account_label": out.get("account_label", ""),
        "status": out.get("status", "connected"),
        "connected_at": out.get("connected_at"),
        "last_test_at": out.get("last_test_at"),
        "last_error": out.get("last_error", ""),
        "scopes": out.get("scopes", []),
        "permissions": out.get("permissions", []),
        "implemented": out.get("implemented", False),
    }


def _connectors_catalog_routes(sidecar, method, path, query, body):
    store = sidecar.connectors_catalog_store()
    base = "/connectors-catalog"
    if path == f"{base}/catalog" and method == "GET":
        category = query.get("category") or None
        try:
            views = store.list_catalog(
                query=query.get("q") or None, category=category)
        except ValueError:
            # Unknown category spelling: fall back to full catalog
            # rather than failing the page.
            views = store.list_catalog(query=query.get("q") or None)
        categories = []
        for view in views:
            if view.get("category") not in categories:
                categories.append(view.get("category"))
        return 200, {"connectors": [_connector_view_out(v)
                                    for v in views],
                     "categories": categories}
    if path == f"{base}/connected" and method == "GET":
        views = store.list_catalog(connected=True)
        return 200, {"connected": [_connected_out(v) for v in views]}
    if path == f"{base}/connect" and method == "POST":
        connector_id = _body_id(body, "connector_id", "id")
        view = store.get(connector_id)
        field_names = [f.get("name") for f in view.get("fields") or []
                       if isinstance(f, dict)]
        fields = dict(body.get("fields") or {}) \
            if isinstance(body.get("fields"), dict) else {}
        # Generic client credential inputs -> this connector's field.
        if _s(body.get("code")):
            raise _RouteError(
                "OAuth code exchange is not built yet. Create an "
                "access token in the provider's developer settings "
                "and paste it into the token field instead.")
        for generic, candidates in (
                ("token", ("access_token", "bot_token",
                           "integration_token", "page_access_token",
                           "token")),
                ("api_key", ("api_key", "secret_key", "consumer_key"))):
            value = _s(body.get(generic))
            if value:
                target = next((c for c in candidates
                               if c in field_names), None)
                if target is None:
                    raise _RouteError(
                        f"{view.get('name', 'This connector')} has no "
                        f"{generic.replace('_', ' ')} field; use the "
                        "fields shown in its setup guide.")
                fields.setdefault(target, value)
        payload = {"fields": fields}
        permissions = body.get("permissions")
        if isinstance(permissions, dict) and permissions:
            payload["permission"] = next(iter(permissions.values()))
        elif _s(body.get("permission")):
            payload["permission"] = body["permission"]
        result = store.connect(connector_id, payload)
        implemented = result.get("adapter_status") == "implemented"
        return 200, {
            "ok": True,
            "message": "Saved. Run Test to verify the connection."
            if implemented else
            "Setup saved. There is no live adapter for this "
            "service yet, so it is not connected.",
            "connected": _connected_out(result),
        }
    if path == f"{base}/test" and method == "POST":
        result = store.test(_body_id(body, "connector_id", "id"))
        connector = result.get("connector") or {}
        return 200, {
            "ok": bool(result.get("ok")),
            "message": "Connection works." if result.get("ok")
            else _s(result.get("error")) or "Connection test failed.",
            "status_code": result.get("status_code"),
            "connected": _connected_out(connector) if connector else None,
        }
    if path == f"{base}/disconnect" and method == "POST":
        result = store.disconnect(_body_id(body, "connector_id", "id"))
        return 200, {"ok": True,
                     "message": "Disconnected. Saved secrets for "
                                "this connector were deleted."
                     if result.get("disconnected")
                     else "It was not connected.",
                     "disconnected": bool(result.get("disconnected"))}
    if path == f"{base}/permission" and method == "POST":
        connector_id = _body_id(body, "connector_id", "id")
        # One permission per connector in the module; the client's
        # permission_id ("use") names that single rule.
        store.set_permission(connector_id, _s(body.get("mode")).lower())
        return 200, {"ok": True, "message": "Permission saved.",
                     "connected": _connected_out(store.get(connector_id))}
    return None


# -- browser agent ------------------------------------------------------------

_BROWSER_PERMISSION_MAP = {
    "other_devices": "other_devices",
    "visit_websites": "visit", "visit": "visit",
    "fill_saved_credentials": "fill_credentials",
    "fill_credentials": "fill_credentials",
    "download": "download", "upload": "upload",
    "background_sync": "background_sync",
}
_BROWSER_PERMISSION_CLIENT = {
    "other_devices": "other_devices", "visit": "visit_websites",
    "fill_credentials": "fill_saved_credentials",
    "download": "download", "upload": "upload",
    "background_sync": "background_sync",
}


def _browser_permissions_out(settings):
    permissions = settings.get("permissions") or settings
    return {_BROWSER_PERMISSION_CLIENT.get(key, key): value
            for key, value in permissions.items()
            if key in _BROWSER_PERMISSION_CLIENT}


def _browser_task_out(task):
    out = dict(task)
    steps = []
    for index, step in enumerate(task.get("steps") or []):
        if not isinstance(step, dict):
            continue
        log_lines = [_s(entry.get("message"))
                     for entry in step.get("log") or []
                     if isinstance(entry, dict) and _s(entry.get("message"))]
        steps.append({
            "id": str(index), "index": index,
            "title": _s(step.get("description"))
            or _s(step.get("action")) or f"Step {index + 1}",
            "detail": "\n".join(log_lines),
            "status": step.get("status", ""),
            "url": step.get("url", ""),
            "risk": "high" if step.get("action") in (
                "sign_in", "submit", "payment") else "",
            "needs_approval": step.get("status") == "needs_approval",
            "action": step.get("action", ""),
        })
    approvals = []
    pending = task.get("pending_approval")
    if isinstance(pending, dict) and pending:
        approvals.append({
            "step": str(pending.get("step_index", 0)),
            "title": f"Allow: {_s(pending.get('action')).replace('_', ' ')}?",
            "detail": _s(pending.get("reason")),
            "risk": "high" if pending.get("action") in (
                "sign_in", "submit", "payment") else "",
            "url": pending.get("url", ""),
            "domain": pending.get("host", ""),
        })
    pages = task.get("pages") or []
    result = task.get("result")
    summary = ""
    if isinstance(result, dict):
        summary = _s(result.get("summary"))
    elif isinstance(result, str):
        summary = result
    first_url = ""
    for step in task.get("steps") or []:
        if isinstance(step, dict) and step.get("url"):
            first_url = step["url"]
            break
    out.update({
        "prompt": task.get("text", ""),
        "url": first_url,
        "current_url": pages[-1].get("url", first_url) if pages
        else first_url,
        "title": pages[-1].get("title", "") if pages else "",
        "steps": steps,
        "approvals": approvals,
        "downloads": task.get("downloads") or [],
        "result": summary,
        "error": _s(task.get("error")),
    })
    out.pop("pending_approval", None)
    out.pop("upload_path", None)
    return out


def _browser_routes(sidecar, method, path, query, body):
    store = sidecar.browser_agent_store()
    base = "/browser"
    if path == f"{base}/status" and method == "GET":
        status = store.status()
        browsers = status.get("browsers") or {}
        active = status.get("active_tasks") or []
        current = None
        if active:
            try:
                current = _browser_task_out(store.get_task(active[0]))
            except Exception:
                current = None
        return 200, {
            "available": True,
            "running": bool(active),
            "engine": "LocalBotz fetch engine",
            "message": "Pages are fetched and read over HTTP(S). "
                       "This build cannot click, type, submit, pay "
                       "or upload — steps needing that say so. "
                       + _s(browsers.get("note")),
            "current_task_id": active[0] if active else None,
            "current_url": (current or {}).get("current_url", ""),
            "downloads": [],
            "browsers": browsers,
            "task_count": status.get("task_count", 0),
            "history_count": status.get("history_count", 0),
        }
    if path == f"{base}/permissions" and method == "GET":
        return 200, {"permissions": _browser_permissions_out(
            store.get_settings())}
    if path == f"{base}/permissions" and method == "POST":
        incoming = {}
        nested = body.get("permissions")
        if isinstance(nested, dict):
            incoming.update(nested)
        for key, value in body.items():
            if key not in ("permissions", "key", "decision"):
                incoming[key] = value
        if _s(body.get("key")) and _s(body.get("decision")):
            incoming[_s(body["key"])] = body["decision"]
        patch = {}
        for key, value in incoming.items():
            module_key = _BROWSER_PERMISSION_MAP.get(
                _s(key).lower())
            if module_key:
                patch[module_key] = value
        settings = store.update_settings(patch)
        return 200, {"permissions": _browser_permissions_out(settings)}
    if path == f"{base}/task" and method == "POST":
        prompt = _s(body.get("prompt") or body.get("text"))
        url = _s(body.get("url"))
        if not prompt and not url:
            raise _RouteError("Describe the browser task first.")
        task = store.run_task(prompt or f"Open {url}",
                              urls=[url] if url else None)
        return 200, {"task": _browser_task_out(task)}
    if path == f"{base}/task" and method == "GET":
        return 200, {"task": _browser_task_out(
            store.get_task(query.get("id", "")))}
    if path == f"{base}/pause" and method == "POST":
        return 200, {"task": _browser_task_out(
            store.pause_task(_body_id(body)))}
    if path == f"{base}/resume" and method == "POST":
        return 200, {"task": _browser_task_out(
            store.resume_task(_body_id(body)))}
    if path == f"{base}/stop" and method == "POST":
        return 200, {"task": _browser_task_out(
            store.stop_task(_body_id(body)))}
    if path == f"{base}/approve" and method == "POST":
        task_id = _body_id(body)
        decision = _s(body.get("decision")).lower()
        approved = body.get("approved")
        if decision == "deny" or approved is False:
            # No per-step deny in the module: denying stops the task
            # rather than letting the gated step run.
            task = store.stop_task(task_id)
            return 200, {"ok": True,
                         "message": "Step denied; task stopped.",
                         "task": _browser_task_out(task)}
        task = store.get_task(task_id)
        pending = task.get("pending_approval") or {}
        action = pending.get("action")
        if not action:
            try:
                step = task["steps"][int(body.get("step"))]
                action = step.get("action")
            except Exception:
                action = None
        return 200, {"ok": True,
                     "task": _browser_task_out(
                         store.approve_task(task_id, action=action))}
    if path == f"{base}/history" and method == "GET":
        history = store.list_history(limit=100).get("history", [])
        entries = [{
            "id": entry.get("task_id") or entry.get("id", ""),
            "prompt": entry.get("title") or entry.get("url", ""),
            "url": entry.get("url", ""),
            "status": entry.get("status", ""),
            "result": entry.get("status", ""),
            "time": entry.get("ts"),
        } for entry in history]
        return 200, {"history": entries}
    if path == f"{base}/history/clear" and method == "POST":
        return 200, store.clear_history()
    if path == f"{base}/websites" and method == "GET":
        return 200, store.list_websites()
    if path == f"{base}/websites" and method == "POST":
        return 200, store.set_website_permission(
            _s(body.get("domain") or body.get("host")),
            _s(body.get("decision")).lower())
    # -- engine picker: builtin / Lightpanda / Chrome-Edge CDP --
    if path.startswith(f"{base}/engine"):
        engines = sidecar.browser_engines()
        if path == f"{base}/engine" and method == "GET":
            return 200, engines.detect()
        if path == f"{base}/engine/settings" and method == "POST":
            return 200, {"settings": engines.update_settings(body)}
        if path == f"{base}/engine/serve/start" and method == "POST":
            return 200, engines.start_serve()
        if path == f"{base}/engine/serve/stop" and method == "POST":
            return 200, engines.stop_serve()
        if path == f"{base}/engine/fetch" and method == "POST":
            return 200, engines.fetch_dump(
                _s(body.get("url")),
                _s(body.get("dump")) or "markdown")
        if path == f"{base}/engine/task" and method == "POST":
            return 200, engines.agent_task(
                body.get("steps") or [],
                engine=_s(body.get("engine")) or None,
                record_name=_s(body.get("record_name")))
        if path == f"{base}/engine/scripts" and method == "GET":
            return 200, {"scripts": engines.list_scripts()}
        if path == f"{base}/engine/scripts/save" and method == "POST":
            return 200, engines.save_script(
                _s(body.get("name")), body.get("steps") or [],
                _s(body.get("engine")) or "lightpanda")
        if path == f"{base}/engine/scripts/replay" and method == "POST":
            return 200, engines.replay_script(_s(body.get("name")))
        if path == f"{base}/engine/benchmark" and method == "POST":
            return 200, engines.benchmark(body.get("urls"))
    return None


# -- coding agent / app builder --------------------------------------------

_STAGE_LABELS = {"context": "Context finder", "planner": "Planner",
                 "implementer": "Implementer", "reviewer": "Reviewer",
                 "tester": "Tester"}


def _turn_out(turn):
    out = dict(turn or {})
    out["stages"] = [{
        "name": _STAGE_LABELS.get(stage.get("name"), stage.get("name")),
        "status": "error" if stage.get("error") else "done",
        "output": stage.get("text") or stage.get("error") or "",
        "model": stage.get("model"), "tokens": stage.get("tokens"),
        "cost_usd": stage.get("cost_usd"),
        "provider": stage.get("provider"),
        "context_files": stage.get("context_files"),
    } for stage in out.get("stages") or []]
    # Contents stay server-side in the stored turn; the UI needs diffs.
    out["changes"] = [{
        key: change.get(key) for key in
        ("path", "language", "is_new", "diff", "additions",
         "deletions", "status")
    } for change in out.get("changes") or []]
    return out


def _app_out(store, app):
    out = dict(app or {})
    try:
        out["files"] = store.app_files(out.get("slug"))
    except Exception:
        out["files"] = [{"path": f, "size": 0}
                        for f in out.get("files") or []
                        if isinstance(f, str)]
    return out


def _coding_routes(sidecar, method, path, query, body):
    store = sidecar.coding_store()
    project = _s(body.get("project") or body.get("path"))
    if path == "/coding/project/open" and method == "POST":
        opened = store.open_project(project)
        return 200, {"project": {key: opened.get(key) for key in
                                 ("path", "name", "is_git", "branch")},
                     "tree": opened.get("tree") or [],
                     "file_count": opened.get("file_count"),
                     "truncated": opened.get("truncated")}
    if path == "/coding/file/read" and method == "POST":
        return 200, store.read_file(project, _s(body.get("path")))
    if path == "/coding/file/write" and method == "POST":
        result = store.write_file(project, _s(body.get("path")),
                                  str(body.get("content") or ""))
        return 200, {"ok": True, **result}
    if path == "/coding/guidelines" and method == "GET":
        return 200, {"coding_guidelines":
                     store.guidelines_enabled()}
    if path == "/coding/guidelines" and method == "POST":
        return 200, store.set_guidelines(
            bool(body.get("enabled")))
    if path == "/coding/instructions/preview" and method == "POST":
        from coding_guidelines import (preview_instructions,
                                       public_preview)
        return 200, public_preview(preview_instructions(
            project, body.get("targets")))
    if path == "/coding/instructions/apply" and method == "POST":
        from coding_guidelines import apply_instructions
        return 200, apply_instructions(
            project, body.get("targets"),
            approved=body.get("approved") is True,
            expected_hashes=body.get("expected_hashes") or {})
    if path == "/coding/diff-check" and method == "POST":
        from coding_guidelines import check_diff
        return 200, {"warnings": check_diff(
            body.get("changes") or [],
            task=_s(body.get("task")),
            context_paths=body.get("context_paths") or [])}
    if path == "/coding/task" and method == "POST":
        turn = store.run_task(
            project, _s(body.get("task")),
            model=_s(body.get("model")) or "hub-fast",
            design_brief=_s(body.get("design_brief")))
        return 200, {"turn": _turn_out(turn)}
    if path in ("/coding/turn/accept", "/coding/turn/reject") \
            and method == "POST":
        turn_id = _s(body.get("turn_id") or body.get("id"))
        rel = _s(body.get("path"))
        accept = path.endswith("/accept")
        if rel:
            turn = (store.accept_file if accept
                    else store.reject_file)(turn_id, rel)
        else:
            turn = (store.accept_all if accept
                    else store.reject_all)(turn_id)
        return 200, {"turn": _turn_out(turn)}
    if path == "/coding/turn/undo" and method == "POST":
        turn = store.undo_turn(_s(body.get("turn_id") or body.get("id")))
        return 200, {"turn": _turn_out(turn)}
    if path == "/coding/command" and method == "POST":
        result = store.run_command(
            project, _s(body.get("command")),
            approved=body.get("approved") is True)
        return 200, {"exit_code": result.get("returncode"),
                     "output": result.get("output") or "", **result}
    if path == "/coding/git/status" and method == "POST":
        try:
            status = store.git_status(project)
        except Exception as exc:  # not a git repo yet: empty status
            return 200, {"branch": None, "files": [], "clean": True,
                         "diff": "", "note": str(exc)}
        diff = ""
        if status.get("is_git"):
            try:
                diff = store.git_diff(project).get("diff") or ""
            except Exception:
                diff = ""
        return 200, {"branch": status.get("branch"),
                     "files": status.get("changed") or [],
                     "clean": status.get("clean"), "diff": diff}
    if path == "/coding/git/commit" and method == "POST":
        result = store.git_commit(
            project, _s(body.get("message")),
            approved=body.get("approved") is True)
        return 200, {"ok": True, **result}
    if path == "/coding/worktrees/create" and method == "POST":
        return 200, {"worktree": store.create_worktree(
            project, _s(body.get("name")))}
    if path == "/coding/worktrees/list" and method == "POST":
        compared = {item.get("name"): item
                    for item in store.compare_worktrees(project)}
        worktrees = []
        for item in store.list_worktrees(project):
            extra = compared.get(item.get("name")) or {}
            worktrees.append({**item,
                              "changed_files": extra.get("changed_files"),
                              "diff_stat": extra.get("stat") or "",
                              "files": extra.get("files") or []})
        return 200, {"worktrees": worktrees}
    if path == "/coding/worktrees/remove" and method == "POST":
        result = store.remove_worktree(
            project, _s(body.get("name")),
            force=body.get("force") is True)
        return 200, {"ok": True, **result}
    if path == "/coding/worktrees/merge" and method == "POST":
        result = store.merge_worktree(
            project, _s(body.get("name")),
            approved=body.get("approved") is True)
        return 200, {"ok": True, "output": str(
            result.get("output") or ""), **result}
    if path == "/coding/app/generate" and method == "POST":
        app = store.generate_app(
            _s(body.get("name")), _s(body.get("description")),
            template=_s(body.get("template")) or "static",
            model=_s(body.get("model")) or None,
            design_brief=_s(body.get("design_brief")))
        return 200, {"app": _app_out(store, app)}
    if path == "/coding/app/list" and method == "GET":
        return 200, {"apps": [_app_out(store, app)
                              for app in store.list_apps()]}
    if path == "/coding/app/read" and method == "POST":
        return 200, store.read_app_file(_s(body.get("slug")),
                                        _s(body.get("path")))
    if path == "/coding/app/write" and method == "POST":
        result = store.write_app_file(_s(body.get("slug")),
                                      _s(body.get("path")),
                                      str(body.get("content") or ""))
        return 200, {"ok": True, **result}
    if path == "/coding/app/export" and method == "POST":
        result = store.export_app_zip(_s(body.get("slug")))
        return 200, {"zip_path": result.get("path"),
                     "filename": result.get("filename"), **result}
    if path == "/coding/app/deploy-guides" and method == "GET":
        guides = store.deploy_guides(_s(query.get("template"))
                                     or "static")
        targets = guides.get("targets") or {}
        return 200, {"note": guides.get("note"), "guides": [
            {"id": key, "title": value.get("name") or key,
             "best_for": value.get("best_for"),
             "docs_url": value.get("docs_url"),
             "publish_dir": value.get("publish_dir"),
             "steps": value.get("steps") or [],
             "commands": value.get("commands") or []}
            for key, value in targets.items()]}
    if path == "/coding/agents/save" and method == "POST":
        agent = store.save_custom_agent(body.get("agent") or body)
        return 200, {"ok": True, "agent": agent}
    if path == "/coding/agents/list" and method == "GET":
        return 200, {"ok": True, "agents": store.list_custom_agents()}
    if path == "/coding/agents/delete" and method == "POST":
        return 200, {"ok": store.delete_custom_agent(
            _s(body.get("name")))}
    if path == "/coding/agents/run" and method == "POST":
        result = store.run_custom_agent(
            _s(body.get("name")),
            str(body.get("input") or body.get("input_text") or ""))
        return 200, {"ok": True, "output": result.get("text") or "",
                     **result}
    return None


def _plugins_routes(sidecar, method, path, query, body):
    store = sidecar.plugins_store()
    if path == "/plugins/list" and method == "GET":
        return 200, {"plugins": store.list_plugins()}
    if path == "/plugins/scan" and method == "POST":
        return 200, store.preview_install(_s(body.get("source")))
    if path == "/plugins/install" and method == "POST":
        plugin = store.install(_s(body.get("source")),
                               approved=body.get("approved") is True,
                               overwrite=body.get("overwrite") is True)
        return 200, {"plugin": plugin,
                     "scan": (plugin or {}).get("scan")}
    if path == "/plugins/enable" and method == "POST":
        slug = _s(body.get("slug"))
        enabled = body.get("enabled") is not False
        return 200, {"plugin": store.set_enabled(slug, enabled)}
    if path == "/plugins/remove" and method == "POST":
        store.remove(_s(body.get("slug")),
                     confirm=body.get("confirm") is True)
        return 200, {"ok": True}
    if path == "/plugins/tool/run" and method == "POST":
        result = store.run_plugin_tool(
            _s(body.get("slug")), _s(body.get("tool")),
            args=body.get("args") if isinstance(body.get("args"), list)
            else [],
            approved=body.get("approved") is True)
        return 200, {"output": (result.get("stdout") or "")
                     + (result.get("stderr") or ""), **result}
    if path == "/plugins/page" and method == "POST":
        return 200, store.get_plugin_page(_s(body.get("slug")),
                                          _s(body.get("page_id")
                                             or body.get("page")))
    return None


def _feedback_routes(sidecar, method, path, query, body):
    store = sidecar.feedback_store()
    sheet_match = re.fullmatch(r"/feedback/sheets/([^/]+)", path)
    image_match = re.fullmatch(r"/feedback/pages/([^/]+)/image", path)
    if path == "/feedback/sheets" and method == "GET":
        return 200, {"sheets": store.list_sheets()}
    if path == "/feedback/sheets" and method == "POST":
        return 200, {"sheet": store.create_sheet(_s(body.get("title")))}
    if sheet_match and method == "GET":
        sheet = store.get_sheet(sheet_match.group(1),
                                include_pages=True)
        sheet = {**sheet, "pages": sheet.get("pages_detail") or []}
        return 200, {"sheet": sheet}
    if path == "/feedback/sheets/delete" and method == "POST":
        return 200, store.delete_sheet(_s(body.get("sheet_id")))
    if path == "/feedback/pages" and method == "POST":
        return 200, {"page": store.add_page(_s(body.get("sheet_id")),
                                            body)}
    if path == "/feedback/pages/delete" and method == "POST":
        return 200, store.delete_page(_s(body.get("page_id")))
    if path == "/feedback/pages/status" and method == "POST":
        return 200, {"page": store.set_page_status(
            _s(body.get("page_id")), _s(body.get("status")))}
    if path == "/feedback/pages/comment" and method == "POST":
        page = store.add_group_comment(
            _s(body.get("page_id")),
            {"author": _s(body.get("author")) or "You",
             "text": _s(body.get("text"))})
        return 200, {"page": page}
    if image_match and method == "GET":
        return 200, {"data_url": store.page_image_data_url(
            image_match.group(1))}
    if path == "/feedback/annotations" and method == "POST":
        page_id = _s(body.get("page_id"))
        annotation = store.add_annotation(
            page_id, body.get("annotation") or body)
        return 200, {"annotation": annotation,
                     "page": store.get_page(page_id)}
    if path == "/feedback/annotations/update" and method == "POST":
        page_id = _s(body.get("page_id"))
        store.update_annotation(page_id,
                                _s(body.get("annotation_id")),
                                body.get("changes") or body)
        return 200, {"page": store.get_page(page_id)}
    if path == "/feedback/annotations/delete" and method == "POST":
        page_id = _s(body.get("page_id"))
        store.delete_annotation(page_id,
                                _s(body.get("annotation_id")))
        return 200, {"page": store.get_page(page_id)}
    if path == "/feedback/change-list" and method == "POST":
        return 200, store.generate_change_list(
            sheet_id=_s(body.get("sheet_id")) or None,
            page_id=_s(body.get("page_id")) or None)
    if path == "/feedback/send-to-coding" and method == "POST":
        payload = store.coding_task_payload(
            sheet_id=_s(body.get("sheet_id")) or None,
            page_id=_s(body.get("page_id")) or None,
            project=_s(body.get("project")) or None)
        result = {"task_text": payload.get("task_text"),
                  "feedback_json": payload.get("feedback_json"),
                  "image_paths": payload.get("image_paths")}
        project = _s(body.get("project"))
        if project:
            task = (payload.get("task_text") or "") + (
                "\n\nStructured feedback JSON:\n"
                + json.dumps(payload.get("feedback_json"), indent=2))
            turn = sidecar.coding_store().run_task(
                project, task,
                model=_s(body.get("model")) or "hub-quality")
            result["turn"] = _turn_out(turn)
        return 200, result
    if path == "/feedback/export" and method == "POST":
        result = store.export_package(_s(body.get("sheet_id")))
        return 200, {"zip_path": result.get("path"),
                     "filename": result.get("filename"), **result}
    if path == "/feedback/import" and method == "POST":
        sheet = store.import_package(
            {"zip_base64": body.get("zip_base64")})
        return 200, {"sheet": sheet}
    if path == "/feedback/mcp" and method == "POST":
        tool = _s(body.get("tool"))
        args = body.get("args") or {}
        if tool == "feedback_list":
            return 200, {"sheets": store.list_feedback()}
        if tool == "feedback_get":
            return 200, store.get_feedback(
                _s(args.get("sheet_id") or args.get("id")))
        return 400, {"error": f"Unknown feedback tool: {tool}"}
    return None



def _outreach_routes(sidecar, method, path, query, body):
    store = sidecar.outreach_store()
    if path == "/outreach/today" and method == "GET":
        return 200, store.today()
    if path == "/outreach/settings" and method == "GET":
        return 200, {"settings": store.get_settings()}
    if path == "/outreach/settings" and method == "POST":
        # Verifier / paid-source keys go to the secret store only.
        for field, secret in (
                ("verifier_api_key", "outreach-verifier-api-key"),
                ("apollo_api_key", "outreach-apollo-api-key"),
                ("hunter_api_key", "outreach-hunter-api-key"),
                ("zoominfo_api_key", "outreach-zoominfo-api-key")):
            value = _s(body.pop(field, ""))
            if value:
                sidecar.store_secret(secret, value)
        return 200, {"settings": store.update_settings(body)}
    if path == "/outreach/pause" and method == "POST":
        return 200, {"settings": store.set_paused(
            body.get("paused") is not False)}
    if path == "/outreach/discover" and method == "POST":
        return 200, store.discover_osm(
            _s(body.get("category")), _s(body.get("city")),
            body.get("limit") or 50)
    if path == "/outreach/import-csv" and method == "POST":
        return 200, store.import_csv(body.get("csv") or "")
    if path == "/outreach/paid-quote" and method == "POST":
        return 200, store.paid_source_quote(
            _s(body.get("provider")), body.get("count") or 0)
    if path == "/outreach/paid-run" and method == "POST":
        return 200, store.paid_source_run(
            _s(body.get("provider")), _s(body.get("category")),
            _s(body.get("city")), body.get("count") or 0,
            confirmed=body.get("confirmed") is True)
    if path == "/outreach/companies" and method == "GET":
        return 200, {"companies": store.list_companies(
            q=query.get("q", ""), status=query.get("status", ""),
            category=query.get("category", ""))}
    if path == "/outreach/companies" and method == "POST":
        return 200, store.add_companies([body], source="manual")
    if path == "/outreach/companies/get" and method == "POST":
        return 200, {"company": store.get_company(
            _s(body.get("id")))}
    if path == "/outreach/companies/update" and method == "POST":
        return 200, {"company": store.update_company(
            _s(body.get("id")), body)}
    if path == "/outreach/companies/delete" and method == "POST":
        return 200, store.delete_company(_s(body.get("id")))
    if path == "/outreach/companies/research" and method == "POST":
        return 200, store.research_company(_s(body.get("id")))
    if path == "/outreach/companies/signal" and method == "POST":
        return 200, {"company": store.confirm_signal(
            _s(body.get("id")), _s(body.get("type")),
            confirmed=body.get("confirmed") is not False)}
    if path == "/outreach/people" and method == "GET":
        return 200, {"people": store.list_people(
            company_id=query.get("company_id", ""),
            email_status=query.get("email_status", ""))}
    if path == "/outreach/people" and method == "POST":
        return 200, {"person": store.add_person(body)}
    if path == "/outreach/people/update" and method == "POST":
        return 200, {"person": store.update_person(
            _s(body.get("id")), body)}
    if path == "/outreach/people/delete" and method == "POST":
        return 200, store.delete_person(_s(body.get("id")))
    if path == "/outreach/people/suggest-email" and method == "POST":
        return 200, store.suggest_email(_s(body.get("id")))
    if path == "/outreach/people/verify-email" and method == "POST":
        person_id = _s(body.get("id"))
        email = _s(body.get("email"))
        if person_id and not email:
            person = next((p for p in store.list_people()
                           if p["id"] == person_id), None)
            email = (person or {}).get("email", "")
        return 200, store.verify_email(email, person_id=person_id)
    if path == "/outreach/sequences" and method == "GET":
        return 200, {"sequences": store.list_sequences()}
    if path == "/outreach/sequences" and method == "POST":
        return 200, {"sequence": store.save_sequence(body)}
    if path == "/outreach/draft-sequence" and method == "POST":
        return 200, store.draft_sequence(
            _s(body.get("person_id")),
            sequence_id=_s(body.get("sequence_id")),
            offer=_s(body.get("offer")),
            use_model=body.get("use_model") is not False)
    if path == "/outreach/messages" and method == "GET":
        return 200, {"messages": store.list_messages(
            status=query.get("status", ""))}
    if path == "/outreach/messages/update" and method == "POST":
        return 200, {"message": store.update_message(
            _s(body.get("id")), body)}
    if path == "/outreach/messages/approve" and method == "POST":
        return 200, {"message": store.approve_message(
            _s(body.get("id")),
            scheduled_at=_s(body.get("scheduled_at")))}
    if path == "/outreach/messages/cancel" and method == "POST":
        return 200, {"message": store.cancel_message(
            _s(body.get("id")))}
    if path == "/outreach/messages/send" and method == "POST":
        return 200, {"message": store.send_message(
            _s(body.get("id")))}
    if path == "/outreach/messages/check" and method == "POST":
        return 200, {"checks": store.pre_send_check(body)}
    if path == "/outreach/run-due" and method == "POST":
        return 200, store.run_due()
    if path == "/outreach/replies" and method == "GET":
        return 200, {"replies": store.list_replies(
            classification=query.get("classification", ""))}
    if path == "/outreach/replies" and method == "POST":
        return 200, {"reply": store.add_reply(body)}
    if path == "/outreach/replies/import-inbox" and method == "POST":
        return 200, store.import_replies_from_inbox(
            limit=body.get("limit") or 30)
    if path == "/outreach/replies/draft" and method == "POST":
        return 200, {"reply": store.draft_reply_answer(
            _s(body.get("id")),
            use_model=body.get("use_model") is not False)}
    if path == "/outreach/replies/send" and method == "POST":
        return 200, {"reply": store.send_reply_answer(
            _s(body.get("id")),
            approved=body.get("approved") is True)}
    if path == "/outreach/meetings" and method == "POST":
        return 200, {"meeting": store.book_meeting(body)}
    if path == "/outreach/inbound" and method == "GET":
        return 200, {"leads": store.list_inbound()}
    if path == "/outreach/inbound/token" and method == "POST":
        return 200, store.generate_inbound_token()
    if path == "/outreach/inbound/update" and method == "POST":
        return 200, {"lead": store.update_inbound(
            _s(body.get("id")), _s(body.get("status")))}
    if path == "/outreach/inbound/to-company" and method == "POST":
        return 200, store.inbound_to_company(_s(body.get("id")))
    if path == "/outreach/suppression" and method == "GET":
        return 200, {"suppression": store.list_suppression()}
    if path == "/outreach/suppression" and method == "POST":
        return 200, {"entry": store.suppress(
            email=_s(body.get("email")),
            domain=_s(body.get("domain")),
            reason=_s(body.get("reason")) or "manual")}
    if path == "/outreach/suppression/delete" and method == "POST":
        return 200, store.unsuppress(_s(body.get("id")))
    if path == "/outreach/calendar" and method == "GET":
        return 200, {"events": store.calendar(
            days=int(query.get("days") or 30))}
    if path == "/outreach/numbers" and method == "GET":
        return 200, store.numbers(days=int(query.get("days") or 30))
    if path == "/outreach/export" and method == "GET":
        kind = query.get("kind") or "companies"
        return 200, {"csv": store.export_csv(kind),
                     "filename": f"outreach-{kind}.csv"}
    if path == "/outreach/guide" and method == "GET":
        return 200, store.legal_guide()
    return None



def _marketing_routes(sidecar, method, path, query, body):
    store = sidecar.marketing_store()
    if path == "/marketing/dna" and method == "GET":
        return 200, {"dna": store.list_dna(),
                     "choices": {"palettes": __import__(
                         "marketing").PALETTES}}
    if path == "/marketing/dna" and method == "POST":
        return 200, {"dna": store.save_dna(body)}
    if path == "/marketing/dna/delete" and method == "POST":
        return 200, store.delete_dna(_s(body.get("id")))
    if path == "/marketing/dna/scan" and method == "POST":
        return 200, store.scan_website(_s(body.get("url")))
    if path == "/marketing/dna/scratch" and method == "POST":
        return 200, store.build_from_scratch(body)
    if path == "/marketing/dna/upload" and method == "POST":
        return 200, store.dna_from_uploads(body)
    if path == "/marketing/templates" and method == "GET":
        return 200, {"templates": store.sample_templates()}
    if path == "/marketing/templates/use" and method == "POST":
        return 200, store.use_template(body.get("index"))
    if path == "/marketing/campaigns" and method == "GET":
        return 200, {"campaigns": store.list_campaigns()}
    if path == "/marketing/campaigns" and method == "POST":
        return 200, {"campaign": store.create_campaign(body)}
    if path == "/marketing/campaigns/asset/update" and method == "POST":
        return 200, {"asset": store.update_asset(
            _s(body.get("campaign_id")), _s(body.get("asset_id")),
            body)}
    if path == "/marketing/campaigns/asset/png" and method == "POST":
        return 200, store.asset_png(_s(body.get("campaign_id")),
                                    _s(body.get("asset_id")))
    if path == "/marketing/campaigns/asset/svg" and method == "POST":
        return 200, store.asset_svg(_s(body.get("campaign_id")),
                                    _s(body.get("asset_id")))
    if path == "/marketing/campaigns/asset/library" and method == "POST":
        return 200, store.save_asset_to_library(
            _s(body.get("campaign_id")), _s(body.get("asset_id")))
    if path == "/marketing/campaigns/schedule" and method == "POST":
        return 200, store.schedule_campaign(
            _s(body.get("campaign_id")), _s(body.get("when")))
    if path == "/marketing/photoshoot" and method == "POST":
        # Image provider keys go to the secret store only.
        for field, secret in (
                ("openai_api_key", "openai-image-api-key"),
                ("gemini_api_key", "gemini-image-api-key")):
            value = _s(body.pop(field, ""))
            if value:
                sidecar.store_secret(secret, value)
        return 200, store.photoshoot(body)
    if path == "/marketing/video/promo" and method == "POST":
        return 200, store.photos_to_video(body)
    if path == "/marketing/video/reel" and method == "POST":
        return 200, store.highlight_reel(body)
    if path == "/marketing/video/loop" and method == "POST":
        return 200, store.looping_animation(body)
    if path == "/marketing/website" and method == "POST":
        return 200, store.generate_website(_s(body.get("dna_id")))
    if path == "/marketing/brand-book" and method == "POST":
        return 200, store.generate_brand_book(_s(body.get("dna_id")))
    return None


def _track_routes(sidecar, method, path, query, body):
    store = sidecar.life_tracking_store()
    if path == "/track/dashboard" and method == "GET":
        return 200, store.dashboard(query.get("date") or None)
    if path == "/track/feed-card" and method == "GET":
        return 200, store.feed_card(query.get("date") or None)
    if path == "/track/trackers" and method == "GET":
        return 200, {"trackers": store.list_trackers()}
    if path == "/track/trackers" and method == "POST":
        return 200, {"tracker": store.create_tracker(body)}
    if path == "/track/trackers/update" and method == "POST":
        return 200, {"tracker": store.update_tracker(body)}
    if path == "/track/trackers/delete" and method == "POST":
        return 200, store.delete_tracker(
            _s(body.get("id")), bool(body.get("delete_entries")))
    if path == "/track/entries" and method == "GET":
        return 200, {"entries": store.entries(
            query.get("tracker_id") or None,
            query.get("from") or None, query.get("to") or None,
            int(query.get("limit") or 200))}
    if path == "/track/log" and method == "POST":
        return 200, {"entry": store.log(
            _s(body.get("tracker_id")), body.get("value"),
            fields=body.get("fields") or {},
            note=_s(body.get("note")), on_date=body.get("date"),
            source="manual")}
    if path == "/track/entries/update" and method == "POST":
        return 200, {"entry": store.update_entry(body)}
    if path == "/track/entries/delete" and method == "POST":
        return 200, store.delete_entry(_s(body.get("id")))
    if path == "/track/quick-parse" and method == "POST":
        return 200, {"proposal": store.quick_parse(
            _s(body.get("text")))}
    if path == "/track/quick-confirm" and method == "POST":
        return 200, {"entry": store.quick_confirm(
            body.get("proposal") or {}, bool(body.get("confirmed")))}
    if path == "/track/vision" and method == "POST":
        return 200, {"proposal": store.vision_parse(
            _s(body.get("image_base64")),
            _s(body.get("mime")) or "image/jpeg",
            _s(body.get("hint")))}
    if path == "/track/analytics" and method == "GET":
        return 200, store.analytics(int(query.get("days") or 30))
    if path == "/track/insights" and method == "POST":
        return 200, store.ai_insights(int(body.get("days") or 30))
    if path == "/track/ask" and method == "POST":
        return 200, store.ask(_s(body.get("question")))
    if path == "/track/query" and method == "POST":
        return 200, store.run_query(body)
    if path == "/track/export" and method == "GET":
        return 200, store.export_csv()
    if path == "/track/import" and method == "POST":
        return 200, store.import_csv(_s(body.get("csv")))
    if path == "/track/reminder" and method == "POST":
        return 200, store.create_reminder(
            _s(body.get("tracker_id")),
            _s(body.get("time")) or "09:00",
            _s(body.get("title")) or None)
    if path == "/track/goal-link" and method == "POST":
        return 200, store.link_goal(
            _s(body.get("tracker_id")),
            _s(body.get("title")) or None, body.get("target"),
            body.get("date"))
    if path == "/track/delete-all" and method == "POST":
        return 200, store.delete_all(_s(body.get("confirm")))
    if path == "/track/mcp" and method == "POST":
        return 200, store.mcp(_s(body.get("tool")),
                              body.get("args") or {})
    return None


def _employees_routes(sidecar, method, path, query, body):
    store = sidecar.employees_store()
    # ---- REST /v1 (per-agent key scopes) ----
    if path.startswith("/v1/"):
        if path == "/v1/openapi.json" and method == "GET":
            from employees import openapi_spec
            return 200, openapi_spec()
        key = _s(body.pop("_agent_key", "")) or _s(
            query.get("agent_key", ""))
        parts = [p for p in path.split("/") if p]
        if path == "/v1/employees" and method == "GET":
            store.check_key(key, "read")
            return 200, {"employees": store.list_employees(
                _s(query.get("department")))}
        if path == "/v1/employees" and method == "POST":
            actor = store.check_key(key, "staff")["name"]
            return 201, {"employee": store.create_employee(
                body, actor=actor)}
        if len(parts) == 3 and parts[1] == "employees" \
                and method == "GET":
            store.check_key(key, "read")
            return 200, {"employee": store.get_employee(parts[2])}
        if len(parts) == 4 and parts[1] == "employees" \
                and parts[3] == "model" and method == "POST":
            actor = store.check_key(key, "staff")["name"]
            return 200, {"employee": store.set_model(
                parts[2], _s(body.get("model")), actor=actor)}
        if path == "/v1/tasks" and method == "GET":
            store.check_key(key, "read")
            return 200, {"tasks": store.list_tasks(
                _s(query.get("employee")),
                _s(query.get("status")))}
        if path == "/v1/tasks" and method == "POST":
            actor = store.check_key(key, "generate")["name"]
            return 201, {"task": store.create_task(
                _s(body.get("employee")), _s(body.get("prompt")),
                task_type=_s(body.get("type")) or "general",
                title=_s(body.get("title")), actor=actor,
                background=bool(body.get("background")))}
        if len(parts) == 3 and parts[1] == "tasks" \
                and method == "GET":
            store.check_key(key, "read")
            if query.get("wait"):
                return 200, {"task": store.wait_task(
                    parts[2], float(query.get("wait") or 120))}
            return 200, {"task": store.get_task(parts[2])}
        if len(parts) == 4 and parts[1] == "tasks" \
                and parts[3] == "reply" and method == "POST":
            actor = store.check_key(key, "generate")["name"]
            return 200, {"task": store.reply_task(
                parts[2], _s(body.get("message")), actor=actor)}
        return None
    # ---- UI routes (sidecar token) ----
    if path == "/employees/list" and method == "GET":
        return 200, {"employees": store.list_employees(
            _s(query.get("department"))),
            "settings": store.settings()}
    if path == "/employees/create" and method == "POST":
        return 200, {"employee": store.create_employee(body)}
    if path == "/employees/update" and method == "POST":
        return 200, {"employee": store.update_employee(
            _s(body.get("handle")), body)}
    if path == "/employees/delete" and method == "POST":
        return 200, store.delete_employee(
            _s(body.get("handle")),
            keep_files=body.get("keep_files", True) is not False)
    if path == "/employees/set-model" and method == "POST":
        return 200, {"employee": store.set_model(
            _s(body.get("handle")), _s(body.get("model")))}
    if path == "/employees/device-status" and method == "GET":
        return 200, store.device_status(
            _s(query.get("handle")))
    if path == "/employees/team" and method == "POST":
        return 200, store.create_team(_s(body.get("department")))
    if path == "/employees/files" and method == "GET":
        return 200, {"employee": store.get_employee(
            _s(query.get("handle")))}
    if path == "/employees/file/read" and method == "POST":
        return 200, store.read_file(_s(body.get("handle")),
                                    _s(body.get("path")))
    if path == "/employees/file/write" and method == "POST":
        return 200, store.write_file(
            _s(body.get("handle")), _s(body.get("path")),
            body.get("content") or "")
    if path == "/employees/backup" and method == "POST":
        return 200, store.backup_employee(_s(body.get("handle")))
    if path == "/employees/backups" and method == "GET":
        return 200, {"backups": store.list_backups(
            _s(query.get("handle")))}
    if path == "/employees/restore" and method == "POST":
        return 200, store.restore_backup(
            _s(body.get("handle")), _s(body.get("snapshot")))
    if path == "/employees/export" and method == "POST":
        return 200, store.export_employee(_s(body.get("handle")))
    if path == "/employees/tasks" and method == "GET":
        return 200, {"tasks": store.list_tasks(
            _s(query.get("employee")), _s(query.get("status")))}
    if path == "/employees/task" and method == "GET":
        if query.get("wait"):
            return 200, {"task": store.wait_task(
                _s(query.get("code")),
                float(query.get("wait") or 120))}
        return 200, {"task": store.get_task(_s(query.get("code")))}
    if path == "/employees/task/create" and method == "POST":
        return 200, {"task": store.create_task(
            _s(body.get("employee")), _s(body.get("prompt")),
            task_type=_s(body.get("type")) or "general",
            title=_s(body.get("title")),
            background=bool(body.get("background")))}
    if path == "/employees/task/reply" and method == "POST":
        return 200, {"task": store.reply_task(
            _s(body.get("code")), _s(body.get("message")))}
    if path == "/employees/task/batch" and method == "POST":
        prompts = body.get("prompts")
        if isinstance(prompts, str):
            prompts = [line for line in prompts.splitlines()
                       if line.strip()]
        return 200, store.create_batch(
            _s(body.get("employee")), prompts or [],
            task_type=_s(body.get("type")) or "general")
    if path == "/employees/queue/run" and method == "POST":
        return 200, store.run_queue()
    if path == "/employees/studio" and method == "POST":
        marketing = None
        try:
            marketing = sidecar.marketing_store()
        except Exception:
            marketing = None
        return 200, store.studio_generate(
            _s(body.get("employee")), _s(body.get("kind")),
            _s(body.get("prompt")), marketing=marketing)
    if path == "/employees/settings" and method == "GET":
        return 200, {"settings": store.settings(),
                     "keys": store.list_agent_keys(),
                     "audit": store.list_audit()}
    if path == "/employees/pause" and method == "POST":
        return 200, {"settings": store.set_paused(
            bool(body.get("paused")))}
    if path == "/employees/guidelines" and method == "POST":
        return 200, {"settings": store.set_coding_guidelines(
            bool(body.get("enabled")))}
    if path == "/employees/keys/create" and method == "POST":
        return 200, store.create_agent_key(
            _s(body.get("name")), body.get("scopes") or [])
    if path == "/employees/keys/revoke" and method == "POST":
        return 200, store.revoke_agent_key(_s(body.get("id")))
    return None


# -- dispatch -----------------------------------------------------------------

_WIRED_PREFIXES = (
    "/office/", "/library/drawings", "/library/docs/",
    "/integrations/", "/feed", "/ideas", "/vault/", "/permissions",
    "/data-controls/", "/connectors-catalog/", "/browser/", "/coding/", "/plugins/", "/feedback/", "/outreach/", "/marketing/", "/employees/", "/v1/", "/track/", "/fleet/", "/superagents/", "/marketplace/", "/profile", "/service-models", "/labels/", "/workspaces/", "/builtin-tools/", "/skill-import/", "/agents-catalog", "/planner/", "/design-intelligence/", "/multi-agent-rag/",
)


def _wired_dispatch(sidecar, method, path, query, body):
    """Route one wired-feature request. Returns (status, payload)
    or None when the path is not a wired prefix at all."""
    if not any(path == prefix.rstrip("/") or path.startswith(prefix)
               for prefix in _WIRED_PREFIXES):
        return None
    try:
        if path.startswith("/office/billing"):
            result = _billing_routes(sidecar, method, path, query, body)
        elif path.startswith("/office/reminders"):
            result = _reminders_routes(sidecar, method, path, query, body)
        elif path.startswith("/office/"):
            result = _office_routes(sidecar, method, path, query, body)
        elif path.startswith("/library/drawings"):
            result = _drawings_routes(sidecar, method, path, query, body)
        elif path.startswith("/library/docs/"):
            result = _office_docs_routes(
                sidecar, method, path, query, body)
        elif path.startswith("/integrations/"):
            result = _integrations_routes(
                sidecar, method, path, query, body)
        elif path == "/feed" or path.startswith("/feed/") \
                or path == "/ideas" or path.startswith("/ideas/"):
            result = _feed_ideas_routes(
                sidecar, method, path, query, body)
        elif path.startswith("/vault/"):
            result = _vault_routes(sidecar, method, path, query, body)
        elif path == "/permissions" \
                or path.startswith("/permissions/"):
            result = _permissions_routes(
                sidecar, method, path, query, body)
        elif path.startswith("/data-controls/"):
            result = _data_controls_routes(
                sidecar, method, path, query, body)
        elif path.startswith("/connectors-catalog/"):
            result = _connectors_catalog_routes(
                sidecar, method, path, query, body)
        elif path.startswith("/browser/"):
            result = _browser_routes(sidecar, method, path, query, body)
        elif path.startswith("/coding/"):
            result = _coding_routes(sidecar, method, path, query, body)
        elif path.startswith("/plugins/"):
            result = _plugins_routes(sidecar, method, path, query, body)
        elif path.startswith("/feedback/"):
            result = _feedback_routes(sidecar, method, path, query, body)
        elif path.startswith("/outreach/"):
            result = _outreach_routes(sidecar, method, path, query, body)
        elif path.startswith("/marketing/"):
            result = _marketing_routes(sidecar, method, path, query, body)
        elif path.startswith("/track/"):
            result = _track_routes(sidecar, method, path, query, body)
        elif path.startswith("/superagents/"):
            from super_agents import superagents_routes

            result = superagents_routes(
                sidecar.super_agents_store(), method, path, query,
                body)
        elif path.startswith("/marketplace/"):
            from marketplace import marketplace_routes

            result = marketplace_routes(
                sidecar.marketplace_store(), method, path, query,
                body)
        elif path == "/profile" or path.startswith("/profile/"):
            from user_profile import profile_routes

            result = profile_routes(
                sidecar.profile_store(), method, path, query, body,
                sidecar=sidecar)
        elif path == "/service-models" \
                or path.startswith("/service-models/"):
            from service_models import service_models_routes

            result = service_models_routes(
                sidecar, method, path, query, body)
        elif path.startswith("/labels/"):
            from labels import labels_routes

            result = labels_routes(
                sidecar.labels_store(), method, path, query, body)
        elif path.startswith("/builtin-tools/"):
            from builtin_tools import builtin_tools_routes

            result = builtin_tools_routes(
                sidecar.builtin_tools_store(), method, path, query,
                body)
        elif path.startswith("/skill-import/"):
            from skill_import import skill_import_routes

            result = skill_import_routes(
                sidecar.skill_import_store(), method, path, query,
                body)
        elif path == "/agents-catalog" or \
                path.startswith("/agents-catalog/"):
            from agents_catalog import agents_catalog_routes

            result = agents_catalog_routes(
                sidecar.agents_catalog_store(), method, path,
                query, body)
        elif path.startswith("/planner/"):
            from planner import planner_routes
            result = planner_routes(sidecar.planner_store(), method, path, query, body)
        elif path.startswith("/design-intelligence/"):
            from design_intelligence import design_routes
            result = design_routes(
                sidecar.design_intelligence_store(), method, path,
                query, body)
        elif path.startswith("/multi-agent-rag/"):
            from multi_agent_rag import multi_agent_rag_routes
            result = multi_agent_rag_routes(
                sidecar.multi_agent_rag_store(), method, path,
                query, body)
        elif path.startswith("/workspaces/"):
            from workspaces import workspaces_routes

            result = workspaces_routes(
                sidecar.workspaces_store(), method, path, query, body)
        elif path == "/fleet" or path.startswith("/fleet/"):
            from fleet import _fleet_routes

            result = _fleet_routes(sidecar, method, path, query, body)
        elif path.startswith("/employees/") or path.startswith("/v1/"):
            result = _employees_routes(sidecar, method, path, query, body)
        else:
            result = None
    except _RouteError as exc:
        return exc.status, {"error": str(exc)}
    except KeyError as exc:
        return 404, {"error": str(exc.args[0]) if exc.args
                     else "Not found."}
    except Exception as exc:
        # Module error classes: billing/drawings carry .status;
        # vault subclasses carry a code; the rest are ValueError /
        # plain Exception with user-safe messages.
        name = exc.__class__.__name__
        if name in ("BillingError", "DrawingError", "LibraryError",
                    "FeedbackError"):
            return int(getattr(exc, "status", 400) or 400), \
                {"error": str(exc)}
        if name == "VaultLockedError":
            return 423, {"error": str(exc)}
        if name == "VaultAuthError":
            return 401, {"error": str(exc)}
        if name == "VaultPermissionError":
            return 403, {"error": str(exc)}
        if name == "VaultNotFoundError":
            return 404, {"error": str(exc)}
        if name == "EmployeesError" and "permission" in str(exc):
            return 403, {"error": str(exc)}
        if name in ("OfficeError", "IntegrationError", "PluginsError",
                    "FeedIdeasError", "OutreachError", "MarketingError",
                    "EmployeesError", "LightpandaError", "TrackError", "MarketplaceError", "SuperAgentsError", "ProfileError", "LabelsError", "WorkspacesError", "BuiltinToolsError", "SkillImportError",
                    "GuidelinesError", "PlannerError", "DesignError", "MultiAgentRagError"):
            return _not_found_status(str(exc)), {"error": str(exc)}
        if isinstance(exc, (ValueError, TypeError)):
            return 400, {"error": str(exc)}
        raise
    if result is None:
        return 404, {"error": f"Unknown sidecar route: {path}"}
    return result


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
            origin = allowed_cors_origin(self.headers.get("Origin", ""))
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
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
            origin = allowed_cors_origin(self.headers.get("Origin", ""))
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
            self.end_headers()
            self.wfile.write(data)

        def _cors_origin(self) -> None:
            origin = allowed_cors_origin(self.headers.get("Origin", ""))
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")

        def _send_bytes(self, data: bytes, content_type: str,
                        filename: str = "", headers: dict | None = None,
                        status: int = 200) -> None:
            """Binary content with a real content type (library file
            route). Served inline; the filename is sanitised here as
            well as in the library, so no header tricks."""
            safe = "".join(c for c in filename
                           if c.isalnum() or c in "-_.") or "file"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(data)))
            self.send_header("Content-Disposition",
                             f'inline; filename="{safe}"')
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self._cors_origin()
            self.end_headers()
            self.wfile.write(data)

        def _send_path_bytes(self, path: str, content_type: str,
                             filename: str = "",
                             headers: dict | None = None) -> None:
            """Stream a file from disk (library media can be large),
            honouring a single Range request for audio/video seek."""
            import os as _os
            size = _os.path.getsize(path)
            start, end, status = 0, size - 1, 200
            range_header = self.headers.get("Range", "")
            if range_header.startswith("bytes=") and size:
                try:
                    first, _, last = range_header[6:].partition("-")
                    if first:
                        start = int(first)
                        end = int(last) if last else size - 1
                    elif last:
                        start = max(0, size - int(last))
                    if start > end or start >= size:
                        raise ValueError
                    end = min(end, size - 1)
                    status = 206
                except ValueError:
                    start, end, status = 0, size - 1, 200
            safe = "".join(c for c in filename
                           if c.isalnum() or c in "-_.") or "file"
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(end - start + 1) if size else "0")
            self.send_header("Accept-Ranges", "bytes")
            if status == 206:
                self.send_header("Content-Range",
                                 f"bytes {start}-{end}/{size}")
            self.send_header("Content-Disposition",
                             f'inline; filename="{safe}"')
            for name, value in (headers or {}).items():
                self.send_header(name, value)
            self._cors_origin()
            self.end_headers()
            remaining = end - start + 1 if size else 0
            with open(path, "rb") as handle:
                handle.seek(start)
                while remaining > 0:
                    chunk = handle.read(min(256 * 1024, remaining))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    remaining -= len(chunk)

        def _auth_ok(self) -> bool:
            auth = self.headers.get("Authorization", "")
            return auth == f"Bearer {sidecar.token}"

        def _body(self) -> dict:
            try:
                length = int(self.headers.get("Content-Length") or 0)
                raw = self.rfile.read(length) if length else b"{}"
                self._raw_body = raw.decode("utf-8", "replace")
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
            origin = allowed_cors_origin(self.headers.get("Origin", ""))
            if origin:
                self.send_header("Access-Control-Allow-Origin", origin)
                self.send_header("Vary", "Origin")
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
                # Inbound integration webhook: authenticated by the
                # hook's own token, not the sidecar bearer token.
                if path.startswith("/webhooks/in/") \
                        and self.command == "POST":
                    from urllib.parse import parse_qs, urlparse

                    hook_id = path[len("/webhooks/in/"):]
                    token = (
                        self.headers.get("X-Webhook-Token")
                        or parse_qs(urlparse(self.path).query)
                        .get("token", [""])[0]
                        or self.headers.get("Authorization", "")
                        .removeprefix("Bearer ").strip()
                    )
                    status, payload = _inbound_webhook(
                        sidecar, hook_id, token, self._body())
                    return self._send(status, payload)
                # Outreach inbound form + unsubscribe link:
                # authenticated by their own tokens, before the
                # sidecar bearer token.
                if path == "/outreach/inbound" and self.command == "POST":
                    from urllib.parse import parse_qs, urlparse

                    body = self._body()
                    token = (
                        self.headers.get("X-LocalBotz-Token")
                        or body.get("token")
                        or parse_qs(urlparse(self.path).query)
                        .get("token", [""])[0])
                    try:
                        lead = sidecar.outreach_store().add_inbound(
                            body, token=token)
                    except Exception as exc:
                        return self._send(401, {"error": str(exc)})
                    return self._send(202, {"ok": True, "lead": lead})
                if path == "/outreach/unsubscribe" \
                        and self.command == "GET":
                    from urllib.parse import parse_qs, urlparse

                    query = {k: v[0] for k, v in parse_qs(
                        urlparse(self.path).query).items() if v}
                    try:
                        result = sidecar.outreach_store(
                        ).handle_unsubscribe(
                            query.get("email", ""),
                            query.get("token", ""))
                    except Exception as exc:
                        return self._send(400, {"error": str(exc)})
                    return self._send(200, result)
                # AI Employees REST API: per-agent key scopes
                # (read/generate/staff), not the sidecar token.
                if path.startswith("/v1/"):
                    from urllib.parse import parse_qs, urlparse

                    query = {k: v[0] for k, v in parse_qs(
                        urlparse(self.path).query).items() if v}
                    body = (self._body() if self.command in
                            ("POST", "PUT", "PATCH", "DELETE") else {})
                    body["_agent_key"] = self.headers.get(
                        "X-LocalBotz-Agent-Key", "")
                    status, payload = _wired_dispatch(
                        sidecar, self.command, path, query, body)
                    return self._send(status, payload)
                # Fleet pre-auth surface: mobile companion page +
                # pairing, inbound automation webhooks. Each carries
                # its own credential (pairing/device/webhook token),
                # checked inside fleet._fleet_routes — never the
                # sidecar bearer token.
                if path == "/fleet/mobile" and self.command == "GET":
                    from fleet import mobile_html

                    return self._send_bytes(
                        mobile_html().encode(),
                        "text/html; charset=utf-8")
                if self.command == "POST" and (
                        path.startswith("/fleet/webhook/")
                        or path.startswith("/fleet/mobile/")
                        or path == "/fleet/pair/redeem"):
                    from urllib.parse import parse_qs, urlparse

                    from fleet import _fleet_routes

                    query = {k: v[0] for k, v in parse_qs(
                        urlparse(self.path).query).items() if v}
                    body = self._body()
                    body["_fleet_token"] = (
                        self.headers.get("X-Fleet-Token", "")
                        or query.get("token", ""))
                    status, payload = _fleet_routes(
                        sidecar, self.command, path, query, body)
                    return self._send(status, payload)
                if (self.command == "POST" and
                        path == "/superagents/channels/webhook"):
                    from urllib.parse import parse_qs, urlparse

                    query = {k: v[0] for k, v in parse_qs(
                        urlparse(self.path).query).items() if v}
                    body = self._body()
                    body["_raw"] = getattr(self, "_raw_body", "")
                    body["_headers"] = dict(self.headers)
                    if query.get("channel_id"):
                        body.setdefault("channel_id",
                                        query["channel_id"])
                    status, payload = _wired_dispatch(
                        sidecar, self.command, path, query, body)
                    return self._send(status, payload)
                if not self._auth_ok():
                    return self._send(401, {"error": "Missing or wrong sidecar token."})
                # Wired feature routes (office, billing, reminders,
                # drawings/CAD, office docs, integrations, feed &
                # ideas, vault, permissions, data controls,
                # connectors catalog, browser agent).
                if any(path == prefix.rstrip("/")
                       or path.startswith(prefix)
                       for prefix in _WIRED_PREFIXES):
                    from urllib.parse import parse_qs, urlparse

                    query = {key: values[0] for key, values in
                             parse_qs(urlparse(self.path).query).items()
                             if values}
                    body = (self._body() if self.command in
                            ("POST", "PUT", "PATCH", "DELETE") else {})
                    if path == "/superagents/channels/webhook":
                        body["_raw"] = getattr(
                            self, "_raw_body", "")
                        body["_headers"] = dict(self.headers)
                    status, payload = _wired_dispatch(
                        sidecar, self.command, path, query, body)
                    return self._send(status, payload)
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
                        if path == "/connections/models" and self.command == "GET":
                            from urllib.parse import parse_qs, urlparse
                            agent = (parse_qs(urlparse(self.path).query)
                                     .get("agent") or [""])[0]
                            result = conn_mod.list_agent_models(agent)
                            result["current"] = result.get("current_model")
                            result["choices"] = [
                                item.get("id") for item in
                                result.get("available") or []]
                            return self._send(200, result)
                        if path == "/connections/model" and self.command == "POST":
                            agent = str(body.get("agent") or tool_id)
                            return self._send(200, conn_mod.set_agent_model(
                                agent, str(body.get("model") or "")))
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
                                include_archived=q("archived") == "1",
                                memory_type=q("type"),
                                session_id=q("session"),
                                agent=q("agent"), project=q("project"),
                                include_superseded=(
                                    q("superseded") == "1"),
                                as_of=q("as_of") or None)})
                        if path == "/memory/search" and self.command == "GET":
                            return self._send(200, mem.search(
                                q("q"), scope=q("scope"), kind=q("kind"),
                                memory_type=q("type"),
                                session_id=q("session"),
                                agent=q("agent"), project=q("project"),
                                as_of=q("as_of") or None,
                                include_superseded=(
                                    q("superseded") == "1"),
                                limit=int(q("limit") or 20)))
                        if path == "/memory/stats" and self.command == "GET":
                            # Nightly consolidation check (no-op
                            # unless enabled and due).
                            mem.maybe_run_scheduled_consolidation()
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
                        if path == "/memory/supersede" \
                                and self.command == "POST":
                            return self._send(200, mem.supersede(
                                str(body.get("id") or ""), body))
                        if path == "/memory/expire-working" \
                                and self.command == "POST":
                            return self._send(200, mem.expire_working())
                        if path == "/memory/graph" and self.command == "GET":
                            return self._send(200, mem.graph(
                                scope=q("scope"), agent=q("agent"),
                                project=q("project"),
                                limit=int(q("limit") or 200)))
                        if path == "/memory/graph/neighbors" \
                                and self.command == "GET":
                            return self._send(200, mem.neighbors(
                                q("entity"),
                                depth=int(q("depth") or 1),
                                agent=q("agent"),
                                project=q("project")))
                        if path == "/memory/graph/entity" \
                                and self.command == "GET":
                            return self._send(200, mem.entity_memories(
                                q("entity"), agent=q("agent"),
                                project=q("project")))
                        if path == "/memory/consolidate" \
                                and self.command == "POST":
                            return self._send(200, mem.consolidate(
                                dry_run=bool(body.get("dry_run", True))))
                        if path == "/memory/consolidation" \
                                and self.command == "GET":
                            return self._send(200, {
                                "last": mem.last_consolidation(),
                                "settings": mem.get_settings()})
                        if path == "/memory/benchmark" \
                                and self.command == "POST":
                            return self._send(200, mem.benchmark(
                                cases=body.get("cases") or None,
                                k=int(body.get("k") or 5),
                                seed=bool(body.get("seed", True))))
                        if path == "/memory/connectors" \
                                and self.command == "GET":
                            return self._send(
                                200, mem.connector_status())
                        if path == "/memory/connectors/configure" \
                                and self.command == "POST":
                            return self._send(200, mem.connector_configure(
                                str(body.get("provider") or ""), body))
                        if path == "/memory/connectors/test" \
                                and self.command == "POST":
                            return self._send(200, mem.connector_test(
                                str(body.get("provider") or "")))
                        if path == "/memory/connectors/sync" \
                                and self.command == "POST":
                            return self._send(200, mem.connector_sync(
                                str(body.get("provider") or ""),
                                str(body.get("direction") or "push"),
                                query=str(body.get("query") or ""),
                                scope=str(body.get("scope") or "")))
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

                # -- Files & Media Library (Spaces / documents / media) --
                # Specific paths only: the older /library/plan,
                # /library/connectors, /library/mcp, /library/skills
                # routes below keep working untouched.
                if path in ("/library/spaces", "/library/spaces/update",
                            "/library/spaces/delete", "/library/items",
                            "/library/items/add", "/library/items/update",
                            "/library/items/rename",
                            "/library/items/delete",
                            "/library/items/preview", "/library/file",
                            "/library/podcasts/generate"):
                    from file_library import LibraryError
                    from urllib.parse import parse_qs, urlparse

                    lib = sidecar.file_library()
                    try:
                        body = self._body() if self.command == "POST" else {}
                        query = parse_qs(urlparse(self.path).query)
                        q = lambda name: (query.get(name) or [""])[0]
                        if path == "/library/spaces" and self.command == "GET":
                            return self._send(200, lib.list_spaces())
                        if path == "/library/spaces" and self.command == "POST":
                            return self._send(200, lib.create_space(body))
                        if path == "/library/spaces/update" and self.command == "POST":
                            return self._send(200, lib.update_space(body))
                        if path == "/library/spaces/delete" and self.command == "POST":
                            return self._send(200, lib.delete_space(body))
                        if path == "/library/items" and self.command == "GET":
                            return self._send(200, lib.list_items(
                                kind=q("kind"), space=q("space"), q=q("q")))
                        if path == "/library/items/add" and self.command == "POST":
                            return self._send(200, lib.add_item(body))
                        if path == "/library/items/update" and self.command == "POST":
                            return self._send(200, lib.update_item(body))
                        if path == "/library/items/rename" and self.command == "POST":
                            return self._send(200, lib.rename_item(body))
                        if path == "/library/items/delete" and self.command == "POST":
                            return self._send(200, lib.delete_item(body))
                        if path == "/library/items/preview" and self.command == "GET":
                            return self._send(200, lib.preview_item(q("id")))
                        if path == "/library/file" and self.command == "GET":
                            target = lib.file_target(q("id"))
                            if target["data"] is not None:
                                return self._send_bytes(
                                    target["data"], target["content_type"],
                                    target["filename"], target["headers"])
                            return self._send_path_bytes(
                                target["path"], target["content_type"],
                                target["filename"], target["headers"])
                        if path == "/library/podcasts/generate" and self.command == "POST":
                            return self._send(200, lib.generate_podcast(body))
                    except LibraryError as e:
                        return self._send(e.status, {"error": str(e)})
                    return self._send(404, {
                        "error": f"Unknown library route: {path}"})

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

        def _fleet_tick():
            import time as _time

            while True:
                _time.sleep(60)
                try:
                    sidecar.fleet_store().run_due()
                except Exception as exc:
                    log(f"fleet scheduler: {exc}")

        threading.Thread(target=_fleet_tick, daemon=True).start()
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
    try:
        main()
    except Exception:
        # Windowed build has no console: the log file is the only
        # place this traceback can go.
        try:
            log("sidecar crashed on startup:\n" + traceback.format_exc())
        except Exception:
            pass
        raise
