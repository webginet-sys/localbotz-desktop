#!/usr/bin/env python3
"""LocalBotz Data Controls — Webginet Team original.

One backend core for the Data Controls page: privacy settings,
storage accounting, a secret-free export of the user's information,
memory import into the review queue, retention pruning and scoped
resets. Everything is local; this module never sends anything
anywhere.

Honest telemetry: ``share_anonymous_usage`` defaults to False and
``telemetry_endpoint`` defaults to empty. There is no telemetry
sender in this build at all, so ``status()`` always reports
``sending: False`` — even if the user turns sharing on and sets an
endpoint, nothing is sent until a sender exists and says so.

Storage layout it understands (all under ``<data_dir>``)::

    localbotz.db     sessions/messages/settings/tool_log/meta (sidecar)
    memory/          Agent Memory SQLite store + settings.json
    office/          goals/tasks/meetings/sales/... JSON stores
    library/         spaces.json + index.json + owned files
    multiagent/      team-chat transcripts, notebook, workflows
    vault/           credentials vault (counted, never exported)
    keychain/        license token + provider secrets (never exported)
    data-controls/   this module's settings.json + audit.jsonl

Export is a whitelist, not a directory dump: chats, memory,
goals/office JSON, the library index/spaces and settings go in;
the vault, credentials, license token and keychain never do.
Secret-looking keys are dropped recursively and secret-looking
values (API keys, bearer tokens, ``password=...`` assignments,
private keys, JWTs) are redacted from strings. Encrypted export
reuses the existing backup pattern: scrypt KDF + the pure-Python
AES-256-GCM from ``multiagent`` (NIST-vector verified there).

Resets are type-to-confirm (``RESET``) and scoped:

- ``chats``    sessions/messages/artifacts/approvals + team transcripts
- ``memory``   Agent Memory rows + review queue + memory settings
- ``everything_except_license_credentials``
               everything else, but the vault, keychain (license
               token + provider secrets) and the install id in
               ``meta`` (the license device hash depends on it) stay
- ``factory``  all of the above plus vault, keychain and license;
               the OS-keyring license token is cleared via the
               sidecar hook when wired

When a sidecar is wired, database tables are cleared in place
instead of deleting ``localbotz.db`` under the running app (the
empty schema stays, and the result says so). Without a sidecar,
factory deletes the database file too. Every action is audited to
``data-controls/audit.jsonl`` — except factory reset, which
deletes the audit log with everything else and returns its audit
entry to the caller instead of recreating files.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import secrets as _secrets
import shutil
import sqlite3
import threading
import time
import zipfile
from datetime import datetime, timezone
from pathlib import Path

CONFIRM_TEXT = "RESET"
SCOPES = ("chats", "memory",
          "everything_except_license_credentials", "factory")
MEMORY_KINDS = ("fact", "preference", "decision", "person",
                "project", "task", "lesson")
_SCOPE_RE = re.compile(r"^(user|team|agent:.{1,60}|project:.{1,80})$")
_MAX_CANDIDATES = 200
_EXPORT_AAD = b"localbotz-data-export-v1"
_SCRYPT = {"n": 16384, "r": 8, "p": 1}
# Provider secret names the sidecar may hold in the OS keyring.
# The keyring is not enumerable, so factory reset can only clear
# the names the app is known to use (plus the license token).
_KNOWN_SECRET_NAMES = ("elevenlabs-api-key", "ai33-api-key",
                       "xi-api-key", "youtube-api-key",
                       "network-api-key")

_SECRET_KEY_RE = re.compile(
    r"(api[_-]?key|secret|password|passwd|cookie|credential|"
    r"private[_-]?key|access[_-]?token|refresh[_-]?token|"
    r"auth[_-]?token|license|vault|^token$|_token$|authorization)",
    re.IGNORECASE)
_SECRET_VALUE_RES = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END "
               r"[A-Z ]*PRIVATE KEY-----", re.DOTALL),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\bsk-(ant-)?[A-Za-z0-9_-]{16,}"),
    re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"),
    re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}", re.IGNORECASE),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\."
               r"[A-Za-z0-9_-]{5,}"),  # JWT (license tokens)
    re.compile(r"\b(api[_-]?key|secret|password|passwd|"
               r"access[_-]?token|refresh[_-]?token|auth[_-]?token|"
               r"license[_-]?token|license[_-]?key)\s*[:=]\s*\S+",
               re.IGNORECASE),
]

_CHAT_TABLES = ("sessions", "messages", "artifacts",
                "session_approvals")
# Tables cleared by everything/factory. ``meta`` (install id) is
# only cleared by factory — the license device hash depends on it.
_DATA_TABLES = _CHAT_TABLES + (
    "settings", "usage_events", "tool_log",
    "bots", "routines", "run_log", "notifications",
    "connectors", "messaging", "mcp_servers", "mcp_logs", "skills")
_KEEP_EVERYTHING = ("vault", "keychain")


class DataControlsError(ValueError):
    """Plain-words data-controls failure for the user."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _scrub(value, counter: list) -> object:
    """Recursively drop secret keys and redact secret values."""
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            if _SECRET_KEY_RE.search(str(k)):
                counter[0] += 1
                continue
            out[k] = _scrub(v, counter)
        return out
    if isinstance(value, list):
        return [_scrub(v, counter) for v in value]
    if isinstance(value, str):
        text = value
        for pattern in _SECRET_VALUE_RES:
            text, n = pattern.subn("[redacted]", text)
            counter[0] += n
        return text
    return value


def scrub_secrets(value):
    """Public scrubber: secret keys dropped, secret values redacted.

    ``max_tokens``-style settings survive: only a trailing
    ``_token`` (or a bare ``token``) counts, not ``_tokens``.
    """
    return _scrub(value, [0])


def contains_secret(text: str) -> bool:
    return any(p.search(str(text or "")) for p in _SECRET_VALUE_RES)


def _aes():
    try:
        from multiagent import aes_gcm_decrypt, aes_gcm_encrypt
    except ImportError:  # package-style import
        from .multiagent import aes_gcm_decrypt, aes_gcm_encrypt
    return aes_gcm_encrypt, aes_gcm_decrypt


def decrypt_export(envelope, password: str) -> bytes:
    """Decrypt an encrypted export envelope back to zip bytes."""
    if isinstance(envelope, (bytes, str)):
        try:
            envelope = json.loads(envelope)
        except Exception:
            raise DataControlsError(
                "That is not a LocalBotz encrypted export file.")
    if not isinstance(envelope, dict) \
            or envelope.get("format") != "localbotz-data-export" \
            or envelope.get("version") != 1:
        raise DataControlsError(
            "That is not a LocalBotz encrypted export file.")
    _, aes_gcm_decrypt = _aes()
    try:
        salt = base64.b64decode(envelope["salt"])
        iv = base64.b64decode(envelope["iv"])
        tag = base64.b64decode(envelope["tag"])
        ciphertext = base64.b64decode(envelope["data"])
    except Exception:
        raise DataControlsError(
            "This export file is damaged and cannot be read.")
    key = hashlib.scrypt(str(password or "").encode("utf-8"),
                         salt=salt, dklen=32, **_SCRYPT)
    try:
        return aes_gcm_decrypt(key, iv, ciphertext, tag, _EXPORT_AAD)
    except Exception:
        raise DataControlsError(
            "Wrong export password, or this file is damaged.")


class DataControls:
    """Data Controls core over one app data directory.

    ``sidecar`` (optional) is the running sidecar object; when
    present its hooks are used where they matter — session export,
    settings, the Agent Memory review queue, clearing the license
    token. Every hook is guarded: a missing or failing hook falls
    back to reading/clearing the on-disk stores directly, and the
    result says what actually happened.
    """

    _DEFAULT_SETTINGS = {
        "share_anonymous_usage": False,
        "telemetry_endpoint": "",
        # 0 days = keep forever. Nothing is pruned unless
        # auto_delete is on (see apply_retention).
        "retention": {"chat_days": 0, "logs_days": 0,
                      "auto_delete": False},
    }

    def __init__(self, data_dir, sidecar=None):
        self.data_dir = Path(data_dir)
        self.sidecar = sidecar
        self.root = self.data_dir / "data-controls"
        self.settings_path = self.root / "settings.json"
        self.audit_path = self.root / "audit.jsonl"
        self._lock = threading.RLock()

    # -- settings ------------------------------------------------------
    def get_settings(self) -> dict:
        data = {}
        try:
            data = json.loads(
                self.settings_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        retention = data.get("retention")
        if not isinstance(retention, dict):
            retention = {}
        return {
            "share_anonymous_usage": bool(
                data.get("share_anonymous_usage", False)),
            "telemetry_endpoint": str(
                data.get("telemetry_endpoint") or ""),
            "retention": {
                "chat_days": self._days(retention.get("chat_days")),
                "logs_days": self._days(retention.get("logs_days")),
                "auto_delete": bool(retention.get("auto_delete")),
            },
        }

    @staticmethod
    def _days(value) -> int:
        try:
            return max(0, min(3650, int(value or 0)))
        except (TypeError, ValueError):
            return 0

    def update_settings(self, patch: dict | None = None,
                        **kwargs) -> dict:
        patch = {**(patch or {}), **kwargs}
        current = self.get_settings()
        if "share_anonymous_usage" in patch:
            current["share_anonymous_usage"] = bool(
                patch["share_anonymous_usage"])
        if "telemetry_endpoint" in patch:
            endpoint = str(patch["telemetry_endpoint"] or "").strip()
            if endpoint and not (
                    endpoint.startswith("https://")
                    or endpoint.startswith("http://127.0.0.1")
                    or endpoint.startswith("http://localhost")):
                raise DataControlsError(
                    "Telemetry endpoint must be an https:// URL "
                    "(or empty). Nothing is sent either way in "
                    "this build.")
            current["telemetry_endpoint"] = endpoint[:500]
        if "retention" in patch:
            retention = patch["retention"]
            if not isinstance(retention, dict):
                raise DataControlsError(
                    "Retention must be {chat_days, logs_days, "
                    "auto_delete}.")
            for key in ("chat_days", "logs_days"):
                if key in retention:
                    try:
                        days = int(retention[key])
                    except (TypeError, ValueError):
                        raise DataControlsError(
                            f"{key} must be a whole number of days "
                            "(0 = keep forever).")
                    if days < 0 or days > 3650:
                        raise DataControlsError(
                            f"{key} must be between 0 and 3650 days "
                            "(0 = keep forever).")
                    current["retention"][key] = days
            if "auto_delete" in retention:
                current["retention"]["auto_delete"] = bool(
                    retention["auto_delete"])
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.root / f"settings.json.tmp{os.getpid()}"
            tmp.write_text(json.dumps(current, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.settings_path)
        self._audit("settings_updated", detail=(
            f"share_anonymous_usage="
            f"{current['share_anonymous_usage']} "
            f"endpoint_set={bool(current['telemetry_endpoint'])} "
            f"auto_delete={current['retention']['auto_delete']}"))
        return self.get_settings()

    def telemetry_status(self) -> dict:
        settings = self.get_settings()
        share = settings["share_anonymous_usage"]
        endpoint = settings["telemetry_endpoint"]
        if not share:
            message = ("Anonymous usage sharing is off. "
                       "Nothing is sent.")
        elif not endpoint:
            message = ("Anonymous usage sharing is on, but no "
                       "telemetry endpoint is set, so nothing "
                       "is sent.")
        else:
            message = ("Anonymous usage sharing is on and an "
                       "endpoint is set, but this build has no "
                       "telemetry sender, so nothing is sent yet.")
        return {"share_anonymous_usage": share,
                "telemetry_endpoint": endpoint,
                "endpoint_configured": bool(endpoint),
                "sending": False, "message": message}

    def status(self) -> dict:
        return {"settings": self.get_settings(),
                "telemetry": self.telemetry_status(),
                "storage": self.storage_summary(),
                "reset_scopes": list(SCOPES),
                "confirm_text": CONFIRM_TEXT}

    # -- audit -----------------------------------------------------------
    def _audit(self, event: str, result: str = "ok",
               detail: str = "") -> dict:
        record = {"id": _secrets.token_hex(6), "ts": _now_iso(),
                  "event": event, "result": result,
                  "ok": result == "ok"}
        if detail:
            record["detail"] = detail[:300]
        try:
            self.root.mkdir(parents=True, exist_ok=True)
            with open(self.audit_path, "a", encoding="utf-8") as fh:
                fh.write(json.dumps(record) + "\n")
            os.chmod(self.audit_path, 0o600)
        except OSError:
            pass  # auditing must never break the operation itself
        return record

    def audit_log(self, limit: int = 100) -> list[dict]:
        try:
            lines = self.audit_path.read_text(
                encoding="utf-8", errors="replace").splitlines()
        except OSError:
            return []
        out = []
        for line in lines[-max(1, int(limit)):]:
            try:
                out.append(json.loads(line))
            except ValueError:
                continue
        return out

    # -- storage ---------------------------------------------------------
    def _path_bytes(self, path: Path) -> tuple[int, int]:
        """(bytes, files) under path; symlinks counted, not followed."""
        if path.is_symlink() or path.is_file():
            try:
                return path.lstat().st_size, 1
            except OSError:
                return 0, 0
        if not path.is_dir():
            return 0, 0
        total = files = 0
        for dirpath, dirnames, filenames in os.walk(path):
            dirnames[:] = [d for d in dirnames
                           if not (Path(dirpath) / d).is_symlink()]
            for name in filenames:
                try:
                    total += (Path(dirpath) / name).lstat().st_size
                    files += 1
                except OSError:
                    continue
        return total, files

    def _vault_count(self) -> int:
        """Credential entries in the vault — count only, never bytes
        or contents. Falls back to counting vault files."""
        store = self.data_dir / "vault" / "credentials.json"
        try:
            data = json.loads(store.read_text(encoding="utf-8"))
            if isinstance(data, dict) \
                    and isinstance(data.get("entries"), list):
                return len(data["entries"])
        except Exception:
            pass
        vault_dir = self.data_dir / "vault"
        if vault_dir.is_dir():
            return sum(1 for p in vault_dir.iterdir() if p.is_file())
        return 0

    def storage_summary(self) -> dict:
        """Bytes by category. ``localbotz.db`` is attributed to
        chats (its main content); the vault is count-only."""
        d = self.data_dir
        mapping = {
            "chats": [d / "localbotz.db", d / "localbotz.db-wal",
                      d / "localbotz.db-shm", d / "multiagent"],
            "memory": [d / "memory"],
            "office": [d / "office"],
            "library": [d / "library"],
            "logs": [d / "logs"],
            "settings": [self.root, d / "permissions.json",
                         d / "git-profiles.json"],
        }
        # Root-level *.log files and non-vault audit logs are logs;
        # root-level *settings*.json files are settings.
        if d.is_dir():
            for path in d.iterdir():
                if path.is_file() and path.suffix == ".log":
                    mapping["logs"].append(path)
                elif path.is_file() and "settings" in path.name \
                        and path.suffix == ".json":
                    mapping["settings"].append(path)
        categories = {}
        for name, paths in mapping.items():
            total = files = 0
            for path in paths:
                b, f = self._path_bytes(path)
                total += b
                files += f
            categories[name] = {"bytes": total, "files": files}
        categories["vault"] = {
            "count": self._vault_count(), "bytes": None,
            "note": "Count only — vault contents and size are "
                    "never reported or exported here."}
        return {
            "categories": categories,
            "total_bytes": sum(c["bytes"] for c in categories.values()
                               if c["bytes"] is not None),
            "data_dir": str(self.data_dir),
            "note": "localbotz.db is counted under chats; the "
                    "vault is excluded from total_bytes.",
        }

    # -- export ------------------------------------------------------------
    def _db_path(self) -> Path:
        sidecar_db = getattr(self.sidecar, "db_path", None)
        return Path(sidecar_db) if sidecar_db \
            else self.data_dir / "localbotz.db"

    def _read_db(self, sql: str, params=()) -> list[dict]:
        path = self._db_path()
        if not path.exists():
            return []
        try:
            conn = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            try:
                return [dict(r) for r in conn.execute(sql, params)]
            finally:
                conn.close()
        except sqlite3.Error:
            return []

    def _export_chats(self, warnings: list) -> dict:
        sessions = None
        if self.sidecar is not None:
            try:
                listed = self.sidecar.list_sessions()
                sessions = []
                for entry in listed or []:
                    full = None
                    try:
                        full = self.sidecar.get_session(entry["id"])
                    except Exception:
                        full = None
                    sessions.append(full or entry)
            except Exception as e:
                warnings.append(
                    f"Sessions could not be read via the sidecar "
                    f"({e}); read the database directly instead.")
                sessions = None
        if sessions is None:
            rows = self._read_db(
                "SELECT * FROM sessions ORDER BY updated_at DESC")
            sessions = []
            for row in rows:
                row = dict(row)
                row["messages"] = self._read_db(
                    "SELECT id, role, content, model, tokens, "
                    "stopped, created_at FROM messages "
                    "WHERE session_id = ? ORDER BY id", (row["id"],))
                sessions.append(row)
        return {"format": "localbotz-chats", "version": 1,
                "exported_at": _now_iso(), "sessions": sessions}

    def _memory_store(self, create: bool = False):
        """The Agent Memory store via the sidecar, or None.

        With ``create=False`` an un-instantiated lazy store is not
        created just to read it (the DB file is read directly)."""
        if self.sidecar is None:
            return None
        existing = getattr(self.sidecar, "_agent_memory", None)
        if existing is not None:
            return existing
        hook = getattr(self.sidecar, "agent_memory", None)
        if hook is None:
            return None
        if not callable(hook):
            return hook
        if not create:
            return None
        try:
            return hook()
        except Exception:
            return None

    def _export_memory(self, warnings: list) -> dict:
        store = self._memory_store(create=False)
        if store is not None:
            try:
                payload = store.export_json()
                try:
                    payload["review_candidates"] = store.list_review()
                except Exception:
                    pass
                return payload
            except Exception as e:
                warnings.append(
                    f"Memory could not be read via Agent Memory "
                    f"({e}); read the database directly instead.")
        db = self.data_dir / "memory" / "memory.db"
        memories = []
        if db.exists():
            try:
                conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
                conn.row_factory = sqlite3.Row
                try:
                    rows = conn.execute(
                        "SELECT scope, kind, title, content, tags, "
                        "source, confidence, pinned, archived, "
                        "content_hash, created_at, updated_at "
                        "FROM memories ORDER BY created_at").fetchall()
                    for row in rows:
                        item = dict(row)
                        try:
                            item["tags"] = json.loads(item["tags"])
                        except Exception:
                            item["tags"] = []
                        memories.append(item)
                finally:
                    conn.close()
            except sqlite3.Error as e:
                warnings.append(f"Memory database unreadable ({e}).")
        return {"format": "localbotz-agent-memory", "version": 1,
                "exported_at": _now_iso(), "memories": memories}

    def _read_json_file(self, path: Path, warnings: list,
                        label: str):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except Exception:
            warnings.append(
                f"{label} could not be read as JSON and was "
                "left out of the export.")
            return None

    def _export_settings(self, warnings: list) -> dict:
        app_settings = None
        if self.sidecar is not None:
            try:
                app_settings = self.sidecar.get_settings()
            except Exception as e:
                warnings.append(
                    f"App settings could not be read via the "
                    f"sidecar ({e}); read the database directly.")
        if not isinstance(app_settings, dict):
            app_settings = {}
            for row in self._read_db("SELECT key, value FROM settings"):
                try:
                    app_settings[row["key"]] = json.loads(row["value"])
                except Exception:
                    app_settings[row["key"]] = row["value"]
        return {"app": app_settings,
                "data_controls": self.get_settings()}

    def export_information(self, encrypted: bool = False,
                           password: str | None = None) -> dict:
        """Export the user's information as a zip (or an encrypted
        envelope around that zip). Returns ``filename``,
        ``content_b64``, ``manifest``, ``checksum_sha256``,
        ``encrypted`` and ``warning`` — the same shape as the
        multi-agent backup export, so HTTP wiring is identical.

        Secrets are excluded by whitelist + scrubbing: no vault,
        no credentials, no license token, no keychain, and
        secret-looking keys/values anywhere else are dropped or
        redacted (counted in the manifest)."""
        if encrypted and len(str(password or "")) < 8:
            raise DataControlsError(
                "Choose an export password of at least 8 characters.")
        warnings: list[str] = []
        counter = [0]

        chats = _scrub(self._export_chats(warnings), counter)
        memory = _scrub(self._export_memory(warnings), counter)
        settings = _scrub(self._export_settings(warnings), counter)

        office: dict[str, object] = {}
        office_dir = self.data_dir / "office"
        if office_dir.is_dir():
            for path in sorted(office_dir.glob("*.json")):
                data = self._read_json_file(
                    path, warnings, f"Office file {path.name}")
                if data is not None:
                    office[path.name] = _scrub(data, counter)

        library: dict[str, object] = {}
        for name in ("index.json", "spaces.json"):
            data = self._read_json_file(
                self.data_dir / "library" / name, warnings,
                f"Library {name}")
            if data is not None:
                library[name] = _scrub(data, counter)

        sessions = chats.get("sessions") or []
        goals = office.get("goals.json")
        counts = {
            "sessions": len(sessions),
            "messages": sum(len(s.get("messages") or [])
                            for s in sessions
                            if isinstance(s, dict)),
            "memories": len(memory.get("memories") or []),
            "goals": len(goals) if isinstance(goals, list) else 0,
            "office_files": len(office),
            "library_items": len(
                (library.get("index.json") or {}).get("items") or [])
            if isinstance(library.get("index.json"), dict)
            else len(library.get("index.json") or []),
        }
        manifest = {
            "format": "localbotz-data-export", "version": 1,
            "exported_at": _now_iso(), "encrypted": bool(encrypted),
            "counts": counts, "redactions": counter[0],
            "excluded": ["credentials vault", "license token",
                         "keychain / provider secrets",
                         "secret-looking keys and values"],
            "warnings": warnings,
        }
        entries: dict[str, bytes] = {}

        def add(name: str, payload) -> None:
            entries[name] = json.dumps(
                payload, ensure_ascii=False, indent=1).encode("utf-8")

        add("chats.json", chats)
        add("memory.json", memory)
        add("settings.json", settings)
        for name, data in office.items():
            add(f"office/{name}", data)
        for name, data in library.items():
            add(f"library/{name}", data)
        entries["README.txt"] = (
            "LocalBotz data export\n"
            f"Exported: {manifest['exported_at']}\n\n"
            "Contains your chats, memories, goals/office data, "
            "library index and settings.\n"
            "It never contains your credentials vault, license "
            "token, keychain or provider API keys; secret-looking "
            "values found in the data above were redacted "
            f"({counter[0]} redaction(s)).\n").encode("utf-8")
        manifest["files"] = [
            {"name": name, "bytes": len(raw),
             "sha256": hashlib.sha256(raw).hexdigest()}
            for name, raw in sorted(entries.items())]
        add("manifest.json", manifest)

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w",
                             zipfile.ZIP_DEFLATED) as zf:
            for name, raw in sorted(entries.items()):
                info = zipfile.ZipInfo(name, (1980, 1, 1, 0, 0, 0))
                info.compress_type = zipfile.ZIP_DEFLATED
                info.external_attr = 0o600 << 16
                zf.writestr(info, raw)
        zip_bytes = buffer.getvalue()

        stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
        if encrypted:
            aes_gcm_encrypt, _ = _aes()
            salt = _secrets.token_bytes(16)
            iv = _secrets.token_bytes(12)
            key = hashlib.scrypt(str(password).encode("utf-8"),
                                 salt=salt, dklen=32, **_SCRYPT)
            ciphertext, tag = aes_gcm_encrypt(
                key, iv, zip_bytes, _EXPORT_AAD)
            envelope = {
                "format": "localbotz-data-export", "version": 1,
                "kdf": {"name": "scrypt", **_SCRYPT},
                "salt": base64.b64encode(salt).decode(),
                "iv": base64.b64encode(iv).decode(),
                "tag": base64.b64encode(tag).decode(),
                "data": base64.b64encode(ciphertext).decode(),
                "created_at": manifest["exported_at"],
            }
            content = json.dumps(envelope).encode("utf-8")
            filename = f"localbotz-export-{stamp}.lbexport"
            content_type = "application/json"
        else:
            content = zip_bytes
            filename = f"localbotz-export-{stamp}.zip"
            content_type = "application/zip"
        content_b64 = base64.b64encode(content).decode()
        self._audit("export", detail=(
            f"encrypted={bool(encrypted)} "
            f"sessions={counts['sessions']} "
            f"memories={counts['memories']} "
            f"redactions={counter[0]}"))
        return {"filename": filename, "content_b64": content_b64,
                "content_type": content_type,
                "encrypted": bool(encrypted),
                "manifest": manifest,
                "checksum_sha256": hashlib.sha256(
                    content).hexdigest(),
                "warning": " ".join(warnings)}

    # -- memory import -----------------------------------------------------
    @staticmethod
    def _candidate(title, content, kind="fact", scope="user",
                   tags=None, confidence=0.7) -> dict:
        title = re.sub(r"\s+", " ", str(title or "")).strip()[:200]
        content = str(content or "").strip()[:4000]
        if not content:
            content = title
        if not title:
            title = re.split(r"(?<=[.!?])\s|\n", content)[0][:80] \
                or "Imported memory"
        kind = str(kind or "fact").strip().lower()
        if kind not in MEMORY_KINDS:
            kind = "fact"
        scope = str(scope or "user").strip()
        if not _SCOPE_RE.match(scope):
            scope = "user"
        clean_tags = [str(t).strip()[:40] for t in (tags or [])
                      if str(t).strip()][:10]
        try:
            confidence = max(0.0, min(1.0, float(confidence)))
        except (TypeError, ValueError):
            confidence = 0.7
        return {"title": title, "content": content, "kind": kind,
                "scope": scope, "tags": clean_tags,
                "source": "import", "confidence": confidence}

    def _parse_import(self, filename: str,
                      text: str) -> tuple[str, list[dict]]:
        ext = Path(str(filename or "")).suffix.lower()
        stripped = text.strip()
        if ext == ".json" or stripped[:1] in ("{", "["):
            try:
                payload = json.loads(text)
            except Exception:
                if ext == ".json":
                    raise DataControlsError(
                        "That JSON file could not be read.")
                payload = None
            if payload is not None:
                items = None
                if isinstance(payload, dict):
                    for key in ("memories", "candidates", "items"):
                        if isinstance(payload.get(key), list):
                            items = payload[key]
                            break
                    if items is None and (payload.get("content")
                                          or payload.get("title")):
                        items = [payload]
                elif isinstance(payload, list):
                    items = payload
                if items is None:
                    raise DataControlsError(
                        "That JSON does not look like a LocalBotz "
                        "memory export (no memories list).")
                candidates = []
                for item in items:
                    if isinstance(item, dict):
                        candidates.append(self._candidate(
                            item.get("title"), item.get("content"),
                            item.get("kind"), item.get("scope"),
                            item.get("tags"),
                            item.get("confidence", 0.7)))
                    elif isinstance(item, str) and item.strip():
                        candidates.append(
                            self._candidate("", item))
                return "json", candidates

        # Markdown / plain text.
        body = re.sub(r"\A---\n.*?\n---\n", "", text,
                      flags=re.DOTALL)
        sections = re.split(r"(?m)^(#{1,3})\s+(.+?)\s*$", body)
        candidates = []
        if len(sections) > 3:
            # [pre, hashes, title, body, hashes, title, body, ...]
            for i in range(1, len(sections) - 2, 3):
                title = sections[i + 1].strip()
                content = sections[i + 2].strip()
                content = re.sub(r"(?m)^\s*[-*+]\s+", "", content)
                if content:
                    candidates.append(
                        self._candidate(title, content))
            if candidates:
                return "markdown", candidates
        bullets = [re.sub(r"^\s*[-*+]\s+", "", line).strip()
                   for line in body.splitlines()
                   if re.match(r"^\s*[-*+]\s+\S", line)]
        if bullets:
            return "markdown" if ext in (".md", ".markdown") \
                else "text", [self._candidate("", b)
                              for b in bullets if len(b) >= 3]
        paragraphs = [p.strip() for p in re.split(r"\n\s*\n", body)
                      if len(p.strip()) >= 3]
        return "markdown" if ext in (".md", ".markdown") else "text", \
            [self._candidate("", p) for p in paragraphs]

    def import_memory(self, filename: str, content) -> dict:
        """Parse a LocalBotz JSON / markdown / text file into memory
        candidates. Candidates go to the Agent Memory review queue
        via ``sidecar.agent_memory`` when wired — never saved
        directly. Without a sidecar they are returned for the
        caller. Secret-looking candidates are skipped, counted,
        and never queued or returned."""
        if isinstance(content, bytes):
            try:
                text = content.decode("utf-8")
            except UnicodeDecodeError:
                raise DataControlsError(
                    "That file is not UTF-8 text, JSON or markdown.")
        else:
            text = str(content or "")
        if not text.strip():
            raise DataControlsError("That file is empty.")
        fmt, parsed = self._parse_import(filename, text)

        candidates, seen = [], set()
        duplicates = skipped_secrets = 0
        for candidate in parsed[:_MAX_CANDIDATES]:
            if contains_secret(candidate["title"]) or \
                    contains_secret(candidate["content"]):
                skipped_secrets += 1
                continue
            digest = hashlib.sha256(
                re.sub(r"\s+", " ",
                       candidate["content"].strip().lower())
                .encode("utf-8")).hexdigest()
            if digest in seen:
                duplicates += 1
                continue
            seen.add(digest)
            candidates.append(candidate)
        skipped = max(0, len(parsed) - _MAX_CANDIDATES)

        store = self._memory_store(create=True)
        queued: list[dict] = []
        warning = ""
        if store is not None:
            for candidate in candidates:
                try:
                    result = store.enqueue_candidate(candidate)
                except Exception:
                    skipped += 1
                    continue
                if result.get("queued"):
                    queued.append(result.get("candidate")
                                  or candidate)
                elif result.get("duplicate"):
                    duplicates += 1
                else:
                    skipped += 1
        else:
            warning = ("Agent Memory is not wired here, so the "
                       "candidates are returned instead of queued "
                       "for review.")
        self._audit("import_memory", detail=(
            f"file={Path(str(filename or '')).name[:80]} "
            f"format={fmt} queued={len(queued)} "
            f"candidates={len(candidates)} "
            f"skipped_secrets={skipped_secrets}"))
        return {"filename": str(filename or ""), "format": fmt,
                "candidates": queued if store is not None
                else candidates,
                "queued": len(queued), "duplicates": duplicates,
                "skipped": skipped,
                "skipped_secrets": skipped_secrets,
                "review_queue": store is not None,
                "warning": warning}

    # -- retention ---------------------------------------------------------
    def apply_retention(self) -> dict:
        """Prune chats/logs older than the retention settings.
        No-op (and says so) unless auto_delete is on and a day
        limit is set. 0 days = keep forever."""
        retention = self.get_settings()["retention"]
        if not retention["auto_delete"]:
            return {"applied": False,
                    "message": "Auto-delete is off; nothing "
                               "was pruned."}
        now = int(time.time())
        deleted = {"sessions": 0, "messages": 0, "tool_log": 0,
                   "log_files": 0}
        db = self._db_path()
        if db.exists() and (retention["chat_days"]
                            or retention["logs_days"]):
            lock = getattr(self.sidecar, "_db_lock", None)
            if lock is not None:
                lock.acquire()
            try:
                conn = sqlite3.connect(db)
                try:
                    tables = {r[0] for r in conn.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table'")}
                    if retention["chat_days"] \
                            and "sessions" in tables:
                        cutoff = now - retention["chat_days"] * 86400
                        ids = [r[0] for r in conn.execute(
                            "SELECT id FROM sessions "
                            "WHERE updated_at < ?", (cutoff,))]
                        if ids and "messages" in tables:
                            marks = ",".join("?" * len(ids))
                            cur = conn.execute(
                                f"DELETE FROM messages WHERE "
                                f"session_id IN ({marks})", ids)
                            deleted["messages"] = cur.rowcount
                        cur = conn.execute(
                            "DELETE FROM sessions "
                            "WHERE updated_at < ?", (cutoff,))
                        deleted["sessions"] = cur.rowcount
                    if retention["logs_days"] \
                            and "tool_log" in tables:
                        cutoff = now - retention["logs_days"] * 86400
                        cur = conn.execute(
                            "DELETE FROM tool_log WHERE ts < ?",
                            (cutoff,))
                        deleted["tool_log"] = cur.rowcount
                    conn.commit()
                finally:
                    conn.close()
            except sqlite3.Error as e:
                raise DataControlsError(
                    f"Retention pruning failed ({e}); nothing "
                    "else was changed.")
            finally:
                if lock is not None:
                    lock.release()
        if retention["logs_days"]:
            cutoff = now - retention["logs_days"] * 86400
            logs_dir = self.data_dir / "logs"
            if logs_dir.is_dir():
                for path in logs_dir.rglob("*.log"):
                    try:
                        if path.stat().st_mtime < cutoff:
                            path.unlink()
                            deleted["log_files"] += 1
                    except OSError:
                        continue
        self._audit("apply_retention", detail=str(deleted))
        return {"applied": True, "deleted": deleted,
                "retention": retention}

    # -- reset ---------------------------------------------------------------
    def _check_data_dir(self) -> Path:
        resolved = self.data_dir.resolve()
        if resolved == Path(resolved.anchor) \
                or resolved == Path.home().resolve() \
                or len(resolved.parts) < 3:
            raise DataControlsError(
                "Refusing to reset a data directory that looks "
                f"like a system or home folder ({resolved}).")
        return resolved

    def _delete_entry(self, path: Path, deleted: list) -> None:
        """Delete one top-level entry inside data_dir. Symlinks are
        unlinked, never followed."""
        if path.parent.resolve() != self._check_data_dir():
            raise DataControlsError(
                f"Refusing to delete outside the data directory: "
                f"{path}")
        if path.is_symlink() or path.is_file():
            path.unlink()
            deleted.append(path.name)
        elif path.is_dir():
            shutil.rmtree(path)
            deleted.append(path.name + "/")

    def _clear_tables(self, tables) -> dict:
        db = self._db_path()
        cleared = {}
        if not db.exists():
            return cleared
        lock = getattr(self.sidecar, "_db_lock", None)
        if lock is not None:
            lock.acquire()
        try:
            conn = sqlite3.connect(db)
            try:
                existing = {r[0] for r in conn.execute(
                    "SELECT name FROM sqlite_master "
                    "WHERE type='table'")}
                for table in tables:  # whitelist constants only
                    if table in existing:
                        count = conn.execute(
                            f"SELECT COUNT(*) FROM {table}"
                        ).fetchone()[0]
                        conn.execute(f"DELETE FROM {table}")
                        cleared[table] = int(count)
                conn.commit()
            finally:
                conn.close()
        finally:
            if lock is not None:
                lock.release()
        return cleared

    def _clear_memory(self, deleted: list, warnings: list) -> None:
        store = self._memory_store(create=False)
        if store is not None and hasattr(store, "_conn"):
            try:
                with store._conn() as conn:
                    for table in ("memories", "review_queue",
                                  "memories_fts"):
                        try:
                            conn.execute(f"DELETE FROM {table}")
                        except sqlite3.Error:
                            pass
                deleted.append("memory rows + review queue")
            except Exception as e:
                warnings.append(
                    f"Memory rows could not be cleared via Agent "
                    f"Memory ({e}).")
            settings = self.data_dir / "memory" / "settings.json"
            if settings.exists():
                settings.unlink()
                deleted.append("memory/settings.json")
        elif (self.data_dir / "memory").exists():
            self._delete_entry(self.data_dir / "memory", deleted)

    def reset(self, scope: str, confirm_text: str,
              backup_first: bool = False,
              backup_password: str | None = None) -> dict:
        """Scoped reset. ``confirm_text`` must be exactly
        ``"RESET"``. With ``backup_first`` a secret-free export is
        taken first (encrypted when ``backup_password`` is given)
        and returned in the result; if the backup fails the reset
        does not happen."""
        if scope not in SCOPES:
            raise DataControlsError(
                f"Unknown reset scope {scope!r}. Choose one of: "
                + ", ".join(SCOPES) + ".")
        self._check_data_dir()
        if str(confirm_text or "").strip() != CONFIRM_TEXT:
            self._audit("reset", result="denied",
                        detail=f"scope={scope} confirm mismatch")
            raise DataControlsError(
                f'Type {CONFIRM_TEXT} exactly to confirm this '
                "reset. Nothing was deleted.")

        backup = None
        if backup_first:
            backup = self.export_information(
                encrypted=bool(backup_password),
                password=backup_password)

        deleted: list[str] = []
        warnings: list[str] = []
        tables: dict = {}
        kept: list[str] = []

        with self._lock:
            if scope == "chats":
                tables = self._clear_tables(_CHAT_TABLES)
                transcripts = (self.data_dir / "multiagent"
                               / "transcripts.json")
                if transcripts.exists():
                    transcripts.unlink()
                    deleted.append("multiagent/transcripts.json")
                kept = ["memory", "office", "library", "settings",
                        "vault", "keychain (license + credentials)"]
            elif scope == "memory":
                self._clear_memory(deleted, warnings)
                kept = ["chats", "office", "library", "settings",
                        "vault", "keychain (license + credentials)"]
            else:
                factory = scope == "factory"
                if factory and self.sidecar is not None:
                    for hook, args in (
                            ("clear_token", ()),
                            *[("delete_secret", (name,))
                              for name in _KNOWN_SECRET_NAMES]):
                        fn = getattr(self.sidecar, hook, None)
                        if callable(fn):
                            try:
                                fn(*args)
                            except Exception:
                                warnings.append(
                                    f"Sidecar hook {hook} failed; "
                                    "check the OS keyring manually.")
                    warnings.append(
                        "Provider secrets held only in the OS "
                        "keyring under names this build does not "
                        "know cannot be enumerated or cleared "
                        "here; remove them in your OS credential "
                        "manager if needed.")
                tables = self._clear_tables(
                    _DATA_TABLES + (("meta",) if factory else ()))
                memory_store_live = \
                    self._memory_store(create=False) is not None
                if memory_store_live:
                    self._clear_memory(deleted, warnings)
                if self.data_dir.is_dir():
                    for entry in sorted(self.data_dir.iterdir()):
                        if not factory and entry.name in \
                                _KEEP_EVERYTHING:
                            continue
                        if entry.name == "localbotz.db":
                            # Tables already cleared; keep the file
                            # (empty schema) while a sidecar may be
                            # running. Without one, factory removes
                            # it; everything-else keeps meta/install
                            # id for the license device hash.
                            if factory and self.sidecar is None:
                                self._delete_entry(entry, deleted)
                            continue
                        if entry.name == "memory" \
                                and memory_store_live:
                            continue  # rows cleared in place above
                        self._delete_entry(entry, deleted)
                if factory:
                    kept = (["localbotz.db (empty schema — sidecar "
                             "still running)"]
                            if self.sidecar is not None
                            and self._db_path().exists() else [])
                else:
                    kept = ["vault/",
                            "keychain/ (license token + provider "
                            "credentials)",
                            "meta.install_id (license device hash)"]
                    if memory_store_live:
                        kept.append("memory/memory.db (empty — "
                                    "Agent Memory still running)")

        audit_record = {"id": _secrets.token_hex(6), "ts": _now_iso(),
                        "event": "reset", "result": "ok", "ok": True,
                        "detail": f"scope={scope} "
                                  f"deleted={len(deleted)} "
                                  f"backup={bool(backup)}"}
        if scope == "factory":
            # The audit log was deleted with everything else; do
            # not recreate files after a factory reset.
            warnings.append(
                "The audit log was deleted by the factory reset; "
                "this result carries the audit entry instead.")
        else:
            try:
                self.root.mkdir(parents=True, exist_ok=True)
                with open(self.audit_path, "a",
                          encoding="utf-8") as fh:
                    fh.write(json.dumps(audit_record) + "\n")
                os.chmod(self.audit_path, 0o600)
            except OSError:
                pass
        return {"scope": scope, "deleted": deleted,
                "tables_cleared": tables, "kept": kept,
                "backup": backup, "warnings": warnings,
                "audit": audit_record,
                "message": f"Reset complete ({scope})."}
