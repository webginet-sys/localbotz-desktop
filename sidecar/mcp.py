"""MCP servers — Library tab (Milestone 6).

A server is a row in the local ``mcp_servers`` table plus a
``mcp_logs`` table (capped at 100 lines per server). Env values are
never stored in the database: each value goes to the keychain via
``store_secret`` and the row only keeps the secret *name*
(``mcp-<id>-<KEY>``). Secrets are never returned to the frontend, but
the sidecar itself reads them back for a probe — the same internal
read-back ``connectors.py`` uses for live checks — so a server that
needs a secret env var can start. The values only ever travel from
the keychain into the child process's environment, never into a
response, a log, or the database.

No long-lived MCP process is kept running in this milestone. Enable
and Restart run one short synchronous probe (subprocess, 10s
timeout): JSON-RPC ``initialize`` then ``tools/list`` on stdin/stdout.
A good probe records the discovered tool names and sets status
``running`` (meaning "probed OK, ready"); any spawn failure, bad
JSON-RPC answer or non-zero exit sets status ``error`` and keeps the
real stderr text — never a fake "connected".
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
import time

try:
    from bots import LimitError
    from library_limits import library_limits
except ImportError:  # bots.py missing: free defaults, same as routines.py
    class LimitError(Exception):
        """Raised when a plan limit (or read-only) blocks a server."""

    def library_limits(sidecar) -> dict:
        return {"mcp_servers": 1, "read_only": False, "reason": ""}


PROBE_TIMEOUT_S = 10
MAX_LOG_LINES = 100
_SHELL_CHARS = set("|&;$`<>\"'\n\r")


def _secret_name(server_id: str, key: str) -> str:
    return f"mcp-{server_id}-{key}"


def _read_secret(sidecar, name: str) -> str | None:
    """A stored secret value, for a probe's child process only. Same
    name mapping as Sidecar.store_secret (sanitised, 64 chars, OS
    keyring first, keychain-dir file as fallback). Never returned to
    any caller — only passed into the subprocess environment."""
    safe = "".join(c for c in name if c.isalnum() or c in "-_")[:64]
    kr = sidecar._keyring_backend() if hasattr(
        sidecar, "_keyring_backend") else None
    if kr is not None:
        try:
            value = kr.get_password("localbotz", f"secret:{safe}")
            if value:
                return value
        except Exception:
            pass
    try:
        path = sidecar.keychain_dir / f"secret-{safe}"
        if path.exists():
            return path.read_text(encoding="utf-8")
    except Exception:
        return None
    return None


class McpStore:
    """MCP servers on top of a Sidecar (duck-typed: only _connect,
    _db_lock, store_secret, secret_present and delete_secret are
    used, plus read_token via library_limits)."""

    def __init__(self, sidecar):
        self.sidecar = sidecar
        self._ready = False

    def init(self) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_servers (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    command TEXT NOT NULL,
                    args TEXT NOT NULL DEFAULT '[]',
                    env TEXT NOT NULL DEFAULT '{}',
                    enabled INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'stopped',
                    tools TEXT NOT NULL DEFAULT '[]',
                    error TEXT NOT NULL DEFAULT '',
                    created_at INTEGER NOT NULL,
                    updated_at INTEGER NOT NULL
                )
                """)
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS mcp_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    server_id TEXT NOT NULL,
                    ts INTEGER NOT NULL,
                    line TEXT NOT NULL
                )
                """)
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
                raise ValueError("Give the server a name.")
            if len(name) > 80:
                raise ValueError("The server name must be 80 characters or less.")
            out["name"] = name
        if "command" in fields:
            command = str(fields["command"] or "").strip()
            if not command:
                raise ValueError("Give the server a command to run.")
            if any(c in _SHELL_CHARS for c in command):
                raise ValueError(
                    "The command must be a plain executable path or name — "
                    "no pipes, redirects or other shell characters. "
                    "Put extra words in args.")
            out["command"] = command
        if "args" in fields:
            args = fields["args"]
            if not isinstance(args, list) or any(
                    not isinstance(a, str) for a in args):
                raise ValueError("args must be a list of strings.")
            out["args"] = list(args)
        if "env" in fields:
            env = fields["env"]
            if not isinstance(env, dict) or any(
                    not isinstance(k, str) or not isinstance(v, str)
                    for k, v in env.items()):
                raise ValueError("env must be an object of string values.")
            out["env"] = dict(env)
        if "enabled" in fields:
            out["enabled"] = bool(fields["enabled"])
        return out

    @staticmethod
    def _row_to_server(sidecar, row) -> dict:
        sid = row["id"]
        return {
            "id": sid,
            "name": row["name"],
            "command": row["command"],
            "args": json.loads(row["args"]),
            "env": json.loads(row["env"]),
            "enabled": bool(row["enabled"]),
            "status": row["status"],
            "tools": json.loads(row["tools"]),
            "error": row["error"],
            "signed_in": sidecar.secret_present(_secret_name(sid, "token")),
            "created_at": int(row["created_at"]),
            "updated_at": int(row["updated_at"]),
        }

    def _count(self) -> int:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            return conn.execute("SELECT COUNT(*) FROM mcp_servers").fetchone()[0]

    def _check_limit(self) -> None:
        limits = library_limits(self.sidecar)
        if limits.get("read_only"):
            raise LimitError(limits.get("reason") or "LocalBotz is read-only.")
        limit = limits.get("mcp_servers")
        if limit is not None and self._count() >= limit:
            raise LimitError(
                f"The Free plan allows {limit} MCP server. "
                "Upgrade to add more.")

    # -- logs ------------------------------------------------------------
    def _log(self, server_id: str, line: str) -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "INSERT INTO mcp_logs (server_id, ts, line) VALUES (?, ?, ?)",
                (server_id, int(time.time()), line))
            conn.execute(
                "DELETE FROM mcp_logs WHERE server_id = ? AND id NOT IN "
                "(SELECT id FROM mcp_logs WHERE server_id = ? "
                "ORDER BY id DESC LIMIT ?)",
                (server_id, server_id, MAX_LOG_LINES))

    def logs(self, server_id: str) -> list:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            rows = conn.execute(
                "SELECT ts, line FROM mcp_logs WHERE server_id = ? "
                "ORDER BY id DESC LIMIT ?",
                (server_id, MAX_LOG_LINES)).fetchall()
        return [{"ts": int(r["ts"]), "line": r["line"]} for r in rows]

    # -- secrets ---------------------------------------------------------
    def _store_env(self, server_id: str, env: dict) -> dict:
        """Store each env value in the keychain; return {key: name}."""
        names = {}
        for key, value in env.items():
            name = _secret_name(server_id, key)
            if value:
                self.sidecar.store_secret(name, value)
            names[key] = name
        return names

    def _delete_env_secrets(self, server_id: str, env_names: dict) -> None:
        for name in env_names.values():
            self.sidecar.delete_secret(name)
        self.sidecar.delete_secret(_secret_name(server_id, "token"))

    # -- probe -----------------------------------------------------------
    def _probe(self, server: dict) -> tuple[list, str]:
        """One synchronous probe: spawn, initialize, tools/list.
        Returns (tool names, error text). Error text is real stderr
        (last 500 chars) or a plain description of what went wrong."""
        argv = [server["command"], *server["args"]]
        # Resolve the server's own env secrets into the child process.
        # Missing secrets stay unset — the server then fails honestly
        # with its own stderr, the same as a bad key in real use.
        env = dict(os.environ)
        for key, secret_name in (server.get("env") or {}).items():
            value = _read_secret(self.sidecar, secret_name)
            if value:
                env[key] = value
        reqs = "\n".join(json.dumps(m) for m in (
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2024-11-05", "capabilities": {},
                        "clientInfo": {"name": "LocalBotz", "version": "2.0"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
        )) + "\n"
        try:
            proc = subprocess.Popen(
                argv, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.PIPE, text=True, env=env)
        except (OSError, ValueError) as e:
            return [], str(e)
        try:
            out, err = proc.communicate(input=reqs, timeout=PROBE_TIMEOUT_S)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            return [], f"Timed out after {PROBE_TIMEOUT_S}s waiting for the server to answer."
        if proc.returncode != 0:
            return [], (err or out or f"Exited with code {proc.returncode}.")[-500:]
        tools = None
        for line in out.splitlines():
            try:
                msg = json.loads(line)
            except ValueError:
                continue
            if msg.get("id") == 2:
                if "error" in msg:
                    return [], str(msg["error"].get(
                        "message", msg["error"]))[-500:]
                tools = [t.get("name", "") for t in
                         msg.get("result", {}).get("tools", [])]
        if tools is None:
            detail = (err or out or "No answer to tools/list.").strip()
            return [], f"Not an MCP server: {detail}"[-500:]
        return [t for t in tools if t], ""

    def _set_status(self, server_id: str, status: str, tools=None,
                    error: str = "") -> None:
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            if tools is None:
                conn.execute(
                    "UPDATE mcp_servers SET status = ?, error = ?, "
                    "updated_at = ? WHERE id = ?",
                    (status, error, int(time.time()), server_id))
            else:
                conn.execute(
                    "UPDATE mcp_servers SET status = ?, tools = ?, error = ?, "
                    "updated_at = ? WHERE id = ?",
                    (status, json.dumps(tools), error, int(time.time()),
                     server_id))

    def _run_probe(self, server: dict) -> dict:
        """Probe a server, persist the outcome, log it, return the row."""
        self._log(server["id"], f"Probing {server['command']} …")
        tools, error = self._probe(server)
        if error:
            self._set_status(server["id"], "error", tools=[], error=error)
            self._log(server["id"], f"Probe failed: {error}")
        else:
            self._set_status(server["id"], "running", tools=tools)
            self._log(server["id"],
                      f"Probe OK — {len(tools)} tool(s): "
                      + (", ".join(tools) if tools else "none"))
        return self.get(server["id"])

    # -- CRUD ------------------------------------------------------------
    def _insert(self, fields: dict) -> dict:
        """Insert a stopped server (limit already checked by caller)."""
        self._check_limit()
        now = int(time.time())
        server = {
            "id": "mcp_" + secrets.token_hex(8),
            "name": fields["name"],
            "command": fields["command"],
            "args": fields.get("args", []),
            "env": fields.get("env", {}),
            "enabled": False,
            "status": "stopped",
            "tools": [],
            "error": "",
            "created_at": now,
            "updated_at": now,
        }
        env_names = self._store_env(server["id"], server["env"])
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "INSERT INTO mcp_servers (id, name, command, args, env, "
                "enabled, status, tools, error, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (server["id"], server["name"], server["command"],
                 json.dumps(server["args"]), json.dumps(env_names),
                 0, "stopped", "[]", "", now, now))
        self._log(server["id"], f"Added server '{server['name']}'.")
        return self.get(server["id"])

    def create(self, body: dict) -> dict:
        self._ensure_init()
        if not isinstance(body, dict):
            raise ValueError("Give the server a name and a command.")
        clean = self._validate(body)
        if "name" not in clean:
            raise ValueError("Give the server a name.")
        if "command" not in clean:
            raise ValueError("Give the server a command to run.")
        return self._insert(clean)

    def list(self) -> list:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM mcp_servers ORDER BY created_at, name").fetchall()
        return [self._row_to_server(self.sidecar, r) for r in rows]

    def get(self, server_id: str) -> dict | None:
        self._ensure_init()
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            row = conn.execute("SELECT * FROM mcp_servers WHERE id = ?",
                               (server_id,)).fetchone()
        return self._row_to_server(self.sidecar, row) if row else None

    def update(self, server_id: str, patch: dict) -> dict | None:
        self._ensure_init()
        server = self.get(server_id)
        if not server:
            return None
        if not isinstance(patch, dict):
            raise ValueError("Nothing to update.")
        clean = self._validate(patch)
        if not clean:
            return server
        was_enabled = server["enabled"]
        new_enabled = clean.get("enabled", was_enabled)
        if "env" in clean:
            old_names = server["env"]
            new_names = self._store_env(server_id, clean["env"])
            for key, name in old_names.items():
                if key not in new_names:
                    self.sidecar.delete_secret(name)
            clean["env"] = new_names
        if "args" in clean:
            clean["args"] = json.dumps(clean["args"])
        if "env" in clean:
            clean["env"] = json.dumps(clean["env"])
        clean["enabled"] = 1 if new_enabled else 0
        clean["updated_at"] = int(time.time())
        if not new_enabled and was_enabled:
            clean["status"] = "stopped"
            clean["error"] = ""
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "UPDATE mcp_servers SET " + ", ".join(f"{k} = ?" for k in clean) +
                " WHERE id = ?", (*clean.values(), server_id))
        updated = self.get(server_id)
        if new_enabled and not was_enabled:
            self._log(server_id, "Enabled.")
            return self._run_probe(updated)
        if new_enabled and ("command" in patch or "args" in patch):
            self._log(server_id, "Command changed — probing again.")
            return self._run_probe(updated)
        if not new_enabled and was_enabled:
            self._log(server_id, "Disabled.")
        return updated

    def delete(self, server_id: str) -> bool:
        self._ensure_init()
        server = self.get(server_id)
        if not server:
            return False
        self._delete_env_secrets(server_id, server["env"])
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute("DELETE FROM mcp_servers WHERE id = ?", (server_id,))
            conn.execute("DELETE FROM mcp_logs WHERE server_id = ?",
                         (server_id,))
        return True

    def restart(self, server_id: str) -> dict:
        self._ensure_init()
        server = self.get(server_id)
        if not server:
            raise ValueError("No such server.")
        self._log(server_id, "Restarting.")
        with self.sidecar._db_lock, self.sidecar._connect() as conn:
            conn.execute(
                "UPDATE mcp_servers SET enabled = 1, updated_at = ? WHERE id = ?",
                (int(time.time()), server_id))
        return self._run_probe(self.get(server_id))

    def sign_in(self, server_id: str, body: dict) -> dict:
        self._ensure_init()
        server = self.get(server_id)
        if not server:
            raise ValueError("No such server.")
        if not isinstance(body, dict) or not str(body.get("token") or "").strip():
            raise ValueError("Paste a token to sign in.")
        self.sidecar.store_secret(
            _secret_name(server_id, "token"), str(body["token"]))
        self._log(server_id, "Signed in.")
        return self.get(server_id)


# -- module-level API (what the sidecar routes call) --------------------

def _store(sidecar) -> McpStore:
    store = McpStore(sidecar)
    store.init()
    return store


def list_servers(sidecar) -> list:
    return _store(sidecar).list()


def create_server(sidecar, body) -> dict:
    return _store(sidecar).create(body)


def get_server(sidecar, sid) -> dict | None:
    return _store(sidecar).get(sid)


def update_server(sidecar, sid, body) -> dict | None:
    return _store(sidecar).update(sid, body)


def delete_server(sidecar, sid) -> bool:
    return _store(sidecar).delete(sid)


def restart_server(sidecar, sid) -> dict:
    return _store(sidecar).restart(sid)


def server_logs(sidecar, sid) -> list:
    return _store(sidecar).logs(sid)


def sign_in(sidecar, sid, body) -> dict:
    return _store(sidecar).sign_in(sid, body)


def import_servers(sidecar, body) -> list:
    """Import from Claude, Cursor, a file, or pasted JSON.

    body: {"source": "claude"|"cursor"|"file"|"json", "data": <text or obj>}.
    Claude/Cursor/file configs are JSON with an "mcpServers" object
    {name: {command, args, env}}; "json" is one pasted server object.
    Servers are created stopped; enabling probes them. The Free limit
    stops the import part-way: servers already imported stay, the
    rest are refused with a plain message.
    """
    store = _store(sidecar)
    if not isinstance(body, dict):
        raise ValueError("Nothing to import.")
    source = body.get("source")
    if source not in ("claude", "cursor", "file", "json"):
        raise ValueError(
            "Unknown import source — use claude, cursor, file or json.")
    data = body.get("data")
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except ValueError:
            raise ValueError("That is not valid JSON.")
    if source == "json":
        if not isinstance(data, dict) or "mcpServers" in data:
            raise ValueError(
                "Pasted JSON must be one server object "
                "with a name and a command.")
        return [store.create(data)]
    if not isinstance(data, dict) or not isinstance(
            data.get("mcpServers"), dict):
        raise ValueError(
            "No servers found — expected an \"mcpServers\" object "
            "mapping names to {command, args, env}.")
    entries = data["mcpServers"]
    if not entries:
        raise ValueError("No servers found — the \"mcpServers\" object is empty.")
    imported = []
    for name, cfg in entries.items():
        if not isinstance(cfg, dict):
            raise ValueError(f"Server '{name}' is not an object.")
        try:
            imported.append(store.create({"name": name, **cfg}))
        except LimitError as e:
            if imported:
                raise LimitError(
                    f"Imported {len(imported)} server(s). {e} "
                    "The rest were not imported.")
            raise
    return imported
