"""Agent tools for LocalBotz — file, shell and artifact tools.

Everything here runs on the PC, inside the session's workspace folder
(see ``workspace_root``). Nothing is uploaded anywhere; every call is
written to the ``tool_log`` table so the user can see what ran.

Safety, in layers:
  1. Workspace guard — every file path must resolve inside the
     session's workspace folder. ``..`` escapes and absolute paths
     outside it are refused. The keychain directory and the SQLite
     database are never readable through tools.
  2. Shell denylist — a small, explicit list of refused commands
     (``rm -rf``, ``sudo``, piping a download into a shell, network
     transfer helpers, destructive commands). A refusal says why.
  3. Shell path scan — the literal command is scanned for absolute or
     ``..`` paths outside the workspace (``cat /etc/passwd`` is refused
     the same way a direct read would be). This is a heuristic over the
     literal text: a model that deliberately obfuscates a path (a
     variable, a constructed string) can get past it, which is exactly
     why shell use is approval-gated in Ask/Edit modes and fully logged.
  4. Permission modes — enforced by the agent loop (``agent.py``), not
     here: Ask each time, Edit files, Full access.

Tool results are plain data; the agent loop formats them for the model.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from pathlib import Path

READ_LIMIT_BYTES = 100_000
READ_LIMIT_LABEL = "100 KB"
LIST_LIMIT = 200
SEARCH_LIMIT = 50
SHELL_TIMEOUT_DEFAULT = 30
SHELL_TIMEOUT_MAX = 120
SHELL_OUTPUT_CAP = 8_000
TOOL_RESULT_CAP = 4_000

# ---------------------------------------------------------------- tools

TOOL_DEFS = [
    {
        "name": "read_file",
        "mutating": False,
        "kind": "read",
        "description": "Read a text file in the workspace. Returns the file contents (up to 100 KB).",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Path inside the workspace, e.g. notes.txt or docs/plan.md"}},
            "required": ["path"],
        },
    },
    {
        "name": "list_dir",
        "mutating": False,
        "kind": "read",
        "description": "List the files and folders in a workspace folder (default: the workspace root).",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Folder inside the workspace; omit for the workspace root"}},
            "required": [],
        },
    },
    {
        "name": "search_files",
        "mutating": False,
        "kind": "read",
        "description": "Search file contents in the workspace for a word or phrase. Returns matching lines.",
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "The text to search for"},
                "path": {"type": "string", "description": "Folder inside the workspace to search; omit for the whole workspace"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "write_file",
        "mutating": True,
        "kind": "file",
        "description": "Create or overwrite a text file in the workspace. Parent folders are created as needed.",
        "parameters": {
            "type": "object",
            "properties": {
                "path": {"type": "string", "description": "Path inside the workspace, e.g. notes.txt"},
                "content": {"type": "string", "description": "The full text to write"},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "delete_file",
        "mutating": True,
        "kind": "file",
        "description": "Delete one file in the workspace. Folders cannot be deleted with this tool.",
        "parameters": {
            "type": "object",
            "properties": {"path": {"type": "string", "description": "Path inside the workspace"}},
            "required": ["path"],
        },
    },
    {
        "name": "run_shell",
        "mutating": True,
        "kind": "shell",
        "description": "Run a shell command in the workspace folder and return its output and exit code. Refuses destructive or network-exfiltration commands (see the denylist).",
        "parameters": {
            "type": "object",
            "properties": {
                "command": {"type": "string", "description": "The command to run, e.g. python3 -m pytest -q"},
                "timeout": {"type": "integer", "description": "Seconds to wait before stopping it (default 30, max 120)"},
            },
            "required": ["command"],
        },
    },
    {
        "name": "create_artifact",
        "mutating": True,
        "kind": "file",
        "description": "Make an artifact the user can open, keep and download: a code file, a Markdown document, a table, or a simple bar chart. This is the only way artifacts are created — never by writing the file directly.",
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string", "description": "Short title, e.g. 'Q3 sales summary'"},
                "kind": {"type": "string", "enum": ["code", "document", "table", "chart"], "description": "code | document | table | chart"},
                "content": {"type": "string", "description": "code: the source code. document: Markdown text. table: a Markdown table, or JSON {\"columns\": [...], \"rows\": [[...], ...]}. chart: JSON {\"title\": ..., \"labels\": [...], \"values\": [...]}"},
                "language": {"type": "string", "description": "For code artifacts: the language, e.g. python, typescript, html"},
            },
            "required": ["title", "kind", "content"],
        },
    },
]

TOOL_BY_NAME = {t["name"]: t for t in TOOL_DEFS}

# High-risk desktop/MCP tools always need a fresh user approval —
# permission mode "full" and a previous "always" do not bypass them.
HIGH_RISK_TOOLS = frozenset({"run_shell", "delete_file"})


def tool_risk(tool: str) -> str:
    return "high" if tool in HIGH_RISK_TOOLS else "low"


def emergency_stopped(sidecar) -> dict:
    """Emergency-stop kill switch state (multiagent/safety.json,
    written by the Safety page). Missing/corrupt file = not stopped."""
    try:
        path = sidecar.data_dir / "multiagent" / "safety.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(data, dict) and data.get("stopped"):
            return {"stopped": True, "reason": str(data.get("reason") or ""),
                    "ts": data.get("ts")}
    except Exception:
        pass
    return {"stopped": False, "reason": "", "ts": None}

# ---------------------------------------------------------------- tool groups
#
# Design doc section 6 lists 12 tool groups with a default permission
# each. Three groups are real agent tools today (File operations,
# Terminal and processes, Documents — via create_artifact); only
# those are ``available`` (toggleable, offered to the model).
# Several other capabilities have since been built as their own
# pages/modules (Browser Agent, messaging, routines/cron, skills,
# connectors/MCP, team sub-agents) but are NOT tools the chat agent
# can call, so they are ``status="built"`` with a page link and no
# fake toggle. The rest stay honestly ``status="planned"``.

TOOL_GROUPS = [
    {"name": "File operations", "permission": "Workspace folder only",
     "available": True, "status": "agent", "page": None,
     "note": "Agent tools, controlled by this switch.",
     "tools": ["read_file", "list_dir", "search_files", "write_file", "delete_file"]},
    {"name": "Terminal and processes", "permission": "Ask each time",
     "available": True, "status": "agent", "page": None,
     "note": "Agent tool, controlled by this switch.",
     "tools": ["run_shell"]},
    {"name": "Browser automation", "permission": "Ask each time",
     "available": False, "status": "built", "page": "browseragent",
     "note": "Built as the Browser Agent page (plan, fetch and "
             "summarise pages; clicking/typing needs a connected "
             "browser engine). Not a chat-agent tool, so this "
             "switch does not control it.",
     "tools": ["navigate", "snapshot", "interact", "tabs"]},
    {"name": "Web search and scraping", "permission": "Allowed",
     "available": False, "status": "built", "page": "builtintools",
     "note": "Built: page fetch/read in Built-in Tools and web "
             "tasks in Browser Agent. Not a chat-agent tool, so "
             "this switch does not control it.",
     "tools": ["search", "fetch_page"]},
    {"name": "Connectors and MCP", "permission": "Per connector",
     "available": False, "status": "built", "page": "connectors",
     "note": "Built as the Connectors page and Library MCP tab. "
             "Each connector keeps its own permission; this switch "
             "does not control them.",
     "tools": ["connect", "disconnect", "call_server_tool"]},
    {"name": "Messaging", "permission": "Off until connected",
     "available": False, "status": "built", "page": "library",
     "note": "Built in Library → Messaging (Telegram/Discord "
             "checks; WhatsApp setup guidance) and Bots. Not a "
             "chat-agent tool, so this switch does not control it.",
     "tools": ["send_message", "read_messages"]},
    {"name": "Cron jobs", "permission": "Allowed",
     "available": False, "status": "built", "page": "routines",
     "note": "Built as Routines (scheduled runs). Not a chat-agent "
             "tool, so this switch does not control it.",
     "tools": ["create_routine", "list_routines", "pause_routine"]},
    {"name": "Task delegation", "permission": "Allowed",
     "available": False, "status": "built", "page": "teamchat",
     "note": "Built as Team Chat / Fleet / Super-Agents sub-agents. "
             "The chat agent cannot start a sub-agent itself yet.",
     "tools": ["start_subagent"]},
    {"name": "Task planning and session search", "permission": "Allowed",
     "available": False, "status": "planned", "page": "tasks",
     "note": "Tasks and Goals pages exist, but agent todo-list and "
             "session-search tools are not built yet.",
     "tools": ["todo_list", "search_sessions"]},
    {"name": "Skills", "permission": "Allowed",
     "available": False, "status": "built", "page": "skills",
     "note": "Built as the Skills page (install, import and manage "
             "skills). Not a chat-agent tool, so this switch does "
             "not control it.",
     "tools": ["list_skills", "view_skill", "add_skill", "manage_skills"]},
    {"name": "Documents, slide decks, design", "permission": "Workspace folder only",
     "available": True, "status": "agent", "page": None,
     "note": "Agent tool, controlled by this switch.",
     "tools": ["create_artifact"]},
    {"name": "Devices", "permission": "Off",
     "available": False, "status": "planned", "page": None,
     "note": "Not built yet — no device/simulator tools.",
     "tools": ["ios_simulator", "android_adb"]},
]

_GROUP_BY_NAME = {g["name"]: g for g in TOOL_GROUPS}

# Plain descriptions for tools that live outside the chat agent
# (built pages/modules) or are still planned. Real agent tools use
# their TOOL_DEFS description instead.
_GROUP_TOOL_DESCRIPTIONS = {
    "navigate": "Browser Agent: plan and fetch a page (real clicking needs a connected browser engine).",
    "snapshot": "Browser Agent: read the fetched page text.",
    "interact": "Browser Agent: click/type steps need a connected browser engine (CDP).",
    "tabs": "Browser Agent runs one task at a time; no tab list tool yet.",
    "search": "Browser Agent web tasks and Built-in Tools page fetch.",
    "fetch_page": "Built-in Tools / Browser Agent: fetch a page and read its text.",
    "connect": "Connectors page: connect a connector with its own permission.",
    "disconnect": "Connectors page: disconnect a connector.",
    "call_server_tool": "Library → MCP: call tools on a configured MCP server.",
    "send_message": "Library → Messaging / Bots: send via a connected bot (approval rules apply there).",
    "read_messages": "Library → Messaging: connection checks and bot status.",
    "create_routine": "Routines page: create a scheduled routine.",
    "list_routines": "Routines page: list scheduled routines.",
    "pause_routine": "Routines page: pause a scheduled routine.",
    "start_subagent": "Team Chat / Fleet / Super-Agents run sub-agents; the chat agent cannot start one itself yet.",
    "todo_list": "Planned: keep a todo list for the task. Not built yet.",
    "search_sessions": "Planned: search past sessions. Not built yet.",
    "list_skills": "Skills page: list installed skills.",
    "view_skill": "Skills page: show one skill's instructions.",
    "add_skill": "Skills page / Add from link: install a skill.",
    "manage_skills": "Skills page: edit or remove a skill.",
    "ios_simulator": "Planned: drive an iOS simulator. Not built yet.",
    "android_adb": "Planned: drive an Android device with adb. Not built yet.",
}
# Back-compat alias (older imports/tests may use the old name).
_PLANNED_TOOL_DESCRIPTIONS = _GROUP_TOOL_DESCRIPTIONS

TOOL_GROUP_SETTINGS_KEY = "tool_groups"


def _stored_tool_groups(sidecar) -> dict:
    """The persisted {group_name: bool} map, or {} when unset/broken."""
    try:
        raw = sidecar.get_settings().get(TOOL_GROUP_SETTINGS_KEY) or {}
    except Exception:
        return {}
    return raw if isinstance(raw, dict) else {}


def _group_enabled(sidecar, group: dict, stored: dict | None = None) -> bool:
    """Effective on/off for one group. A group with no real tools is
    never enabled. Otherwise the stored toggle wins; the default is on
    for every group except Devices, which the doc lists as Off."""
    if not group["available"]:
        return False
    if stored is None:
        stored = _stored_tool_groups(sidecar)
    value = stored.get(group["name"])
    if isinstance(value, bool):
        return value
    return group["name"] != "Devices"


def _group_view(sidecar, group: dict, stored: dict | None = None) -> dict:
    return {
        "name": group["name"],
        "permission": group["permission"],
        "available": group["available"],
        "status": group.get("status",
                            "agent" if group["available"] else "planned"),
        "page": group.get("page"),
        "note": group.get("note", ""),
        "enabled": _group_enabled(sidecar, group, stored),
        "tools": list(group["tools"]),
        "descriptions": {
            name: (TOOL_BY_NAME[name]["description"]
                   if name in TOOL_BY_NAME
                   else _GROUP_TOOL_DESCRIPTIONS.get(
                       name, "Planned — not built yet."))
            for name in group["tools"]},
    }


def list_tool_groups(sidecar) -> list[dict]:
    stored = _stored_tool_groups(sidecar)
    return [_group_view(sidecar, g, stored) for g in TOOL_GROUPS]


def set_tool_group(sidecar, body: dict) -> dict:
    """Persist one group's toggle. Raises ValueError on an unknown
    group name. Returns the updated group view."""
    name = str((body or {}).get("group") or "").strip()
    group = _GROUP_BY_NAME.get(name)
    if group is None:
        raise ValueError(f"No tool group named '{name}'.")
    stored = _stored_tool_groups(sidecar)
    stored[name] = bool((body or {}).get("enabled"))
    sidecar.put_settings({TOOL_GROUP_SETTINGS_KEY: stored})
    return _group_view(sidecar, group, stored)


def group_of_tool(tool: str) -> str | None:
    """The group a tool belongs to, or None when it is in no group."""
    for group in TOOL_GROUPS:
        if tool in group["tools"]:
            return group["name"]
    return None


def enabled_tool_names(sidecar) -> set[str]:
    """Real tool names in groups that are switched on right now.
    The agent loop uses this to build the tool list it sends the
    model, and to refuse direct calls from a disabled group."""
    stored = _stored_tool_groups(sidecar)
    out: set[str] = set()
    for group in TOOL_GROUPS:
        if _group_enabled(sidecar, group, stored):
            out.update(t for t in group["tools"] if t in TOOL_BY_NAME)
    return out


ARTIFACT_KINDS = {
    "code": {"label": "Code", "ext": ".txt"},
    "document": {"label": "Document", "ext": ".md"},
    "table": {"label": "Table", "ext": ".md"},
    "chart": {"label": "Chart", "ext": ".json"},
}

_CODE_EXTS = {
    "python": ".py", "py": ".py", "javascript": ".js", "js": ".js",
    "typescript": ".ts", "ts": ".ts", "html": ".html", "css": ".css",
    "json": ".json", "bash": ".sh", "shell": ".sh", "sql": ".sql",
    "markdown": ".md", "md": ".md", "rust": ".rs", "go": ".go",
    "java": ".java", "c": ".c", "cpp": ".cpp", "ruby": ".rb",
}

# ---------------------------------------------------------------- errors


class ToolError(Exception):
    """A tool call that was refused or failed. The message is plain
    words, safe to show to the user and to feed back to the model."""


# ---------------------------------------------------------------- workspace guard


def workspace_root(sidecar, session: dict | None) -> Path:
    """The session's workspace folder: the session folder when it is a
    real directory, else the user's chosen folder in Settings, else a
    `workspace` folder under the app data dir (created on demand)."""
    candidates = []
    if session:
        candidates.append((session.get("folder") or "").strip())
    try:
        candidates.append(str(sidecar.get_settings().get("lastUsedFolder") or "").strip())
    except Exception:
        pass
    for raw in candidates:
        if not raw:
            continue
        p = Path(raw).expanduser()
        try:
            if p.is_dir():
                return p.resolve()
        except Exception:
            continue
    root = sidecar.data_dir / "workspace"
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def allowed_roots(sidecar, session: dict | None) -> list[Path]:
    """The only root tools may touch: the session's workspace folder.
    (The app data dir is NOT a second root — a `..` escape out of the
    workspace must be refused even when it lands in app data. The
    workspace itself may live under the data dir as a fallback; the
    keychain and database exclusions below still apply.)"""
    return [workspace_root(sidecar, session)]


def _excluded_paths(sidecar) -> list[Path]:
    """Never readable through tools: the keychain (license token +
    provider keys) and the SQLite database itself."""
    data = sidecar.data_dir.resolve()
    return [data / "keychain", data / "localbotz.db"]


def resolve_inside(sidecar, session: dict | None, raw_path: str) -> Path:
    """Resolve a user/model-supplied path inside the allowed roots.
    Raises ToolError with a plain reason when it escapes."""
    raw = (raw_path or "").strip()
    if not raw:
        raise ToolError("No path given.")
    if raw.startswith("~"):
        raise ToolError(f"'{raw}' is outside the workspace — tools only work inside the workspace folder.")
    roots = allowed_roots(sidecar, session)
    candidate = Path(raw).expanduser()
    if not candidate.is_absolute():
        candidate = roots[0] / candidate
    try:
        resolved = candidate.resolve()
    except Exception:
        raise ToolError(f"'{raw}' is not a valid path.")
    for excluded in _excluded_paths(sidecar):
        if resolved == excluded or excluded in resolved.parents:
            raise ToolError(f"'{raw}' is not available to tools.")
    for root in roots:
        if resolved == root or root in resolved.parents:
            return resolved
    raise ToolError(
        f"'{raw}' is outside the workspace — tools only work inside "
        f"the workspace folder ({roots[0]})."
    )


def display_path(sidecar, session: dict | None, path: Path) -> str:
    """A path shown to the user/model: relative to the workspace when
    possible, so absolute machine paths never leak into chat."""
    try:
        return str(path.relative_to(workspace_root(sidecar, session)))
    except Exception:
        return path.name


# ---------------------------------------------------------------- shell denylist


DENYLIST: list[tuple[re.Pattern, str]] = [
    (re.compile(r"\brm\b[^|;&\n]*-[a-zA-Z]*r", re.I),
     "rm with -r/--recursive is blocked — delete single files with the delete_file tool."),
    (re.compile(r"\bsudo\b", re.I),
     "sudo is blocked — the agent never runs as root."),
    (re.compile(r"(^|[;&\n]\s*)su\b", re.I),
     "Switching users is blocked."),
    (re.compile(r"\|\s*(sh|bash|zsh|fish)\b", re.I),
     "Piping a download into a shell is blocked — nothing is installed that way."),
    (re.compile(r"\b(mkfs|mkfs\.[a-z]+|fdisk|dd|shutdown|reboot|poweroff|halt)\b", re.I),
     "Destructive system commands are blocked."),
    (re.compile(r":\(\)\s*\{", re.I),
     "That command looks like a fork bomb and is blocked."),
    (re.compile(r"\b(nc|ncat|scp|sftp)\b", re.I),
     "Network transfer tools are blocked — nothing leaves this PC through the shell."),
    (re.compile(r">\s*/dev/tcp/", re.I),
     "Opening a raw network connection from the shell is blocked."),
    (re.compile(r"\bcurl\b[^|;&\n]*\s(--upload-file|-T|--data|-d)\b", re.I),
     "Uploading data with curl is blocked — nothing leaves this PC through the shell."),
    (re.compile(r"\bwget\b[^|;&\n]*--post-(data|file)\b", re.I),
     "Uploading data with wget is blocked — nothing leaves this PC through the shell."),
]


def check_shell_denylist(command: str) -> None:
    for pattern, reason in DENYLIST:
        if pattern.search(command):
            raise ToolError(reason)


def check_shell_paths(sidecar, session: dict | None, command: str) -> None:
    """Scan the literal command for absolute or `..` paths outside the
    workspace (e.g. `cat /etc/passwd`). Heuristic, over the literal
    text only — see the module docstring for the limits."""
    import shlex

    try:
        tokens = shlex.split(command)
    except Exception:
        tokens = command.split()
    roots = allowed_roots(sidecar, session)
    for token in tokens:
        if token.startswith("-") or "=" in token.split("/", 1)[0]:
            continue
        if token.startswith("~"):
            raise ToolError(
                "That command reaches outside the workspace (home directory) — "
                "tools only work inside the workspace folder.")
        if "/" not in token and ".." not in token:
            continue
        candidate = Path(token)
        if not candidate.is_absolute() and ".." not in token:
            continue
        base = roots[0] if not candidate.is_absolute() else Path("/")
        try:
            resolved = (base / candidate).resolve() if not candidate.is_absolute() else candidate.resolve()
        except Exception:
            continue
        for excluded in _excluded_paths(sidecar):
            if resolved == excluded or excluded in resolved.parents:
                raise ToolError(f"That command reaches '{token}', which is not available to tools.")
        if not any(resolved == r or r in resolved.parents for r in roots):
            raise ToolError(
                f"That command reaches '{token}', outside the workspace — "
                "tools only work inside the workspace folder.")


# ---------------------------------------------------------------- tool log + approvals


def log_tool(sidecar, session_id: str, run_id: str, tool: str, target: str,
             allowed: bool, reason: str, duration_ms: int) -> None:
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute(
            "INSERT INTO tool_log (ts, session_id, run_id, tool, target, "
            "allowed, reason, duration_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (int(time.time()), session_id[:64], run_id[:64], tool[:64],
             (target or "")[:512], 1 if allowed else 0, (reason or "")[:512],
             int(duration_ms)))


def list_tool_log(sidecar, limit: int = 100, session_id: str | None = None) -> list[dict]:
    limit = max(1, min(int(limit or 100), 500))
    with sidecar._db_lock, sidecar._connect() as conn:
        if session_id:
            rows = conn.execute(
                "SELECT * FROM tool_log WHERE session_id = ? ORDER BY id DESC LIMIT ?",
                (session_id, limit)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM tool_log ORDER BY id DESC LIMIT ?", (limit,)).fetchall()
    return [dict(r) for r in rows]


def is_always_allowed(sidecar, session_id: str, tool: str, scope: str) -> bool:
    with sidecar._db_lock, sidecar._connect() as conn:
        row = conn.execute(
            "SELECT 1 FROM session_approvals WHERE session_id = ? AND tool = ? AND scope = ?",
            (session_id, tool, scope or "")).fetchone()
    return row is not None


def allow_always(sidecar, session_id: str, tool: str, scope: str) -> None:
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute(
            "INSERT OR IGNORE INTO session_approvals "
            "(session_id, tool, scope, created_at) VALUES (?, ?, ?, ?)",
            (session_id, tool, scope or "", int(time.time())))


# ---------------------------------------------------------------- file tools


def _read_text(path: Path, limit: int = READ_LIMIT_BYTES) -> str:
    size = path.stat().st_size
    if size > limit:
        raise ToolError(
            f"'{path.name}' is {size // 1024} KB — over the {READ_LIMIT_LABEL} read cap. "
            "Ask for a smaller file, or search it for the part you need.")
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except IsADirectoryError:
        raise ToolError(f"'{path.name}' is a folder, not a file — use list_dir to see inside it.")
    except Exception as e:
        raise ToolError(f"Could not read '{path.name}': {e}")


def tool_read_file(sidecar, session, args: dict) -> dict:
    path = resolve_inside(sidecar, session, str(args.get("path") or ""))
    if not path.exists():
        raise ToolError(f"'{display_path(sidecar, session, path)}' does not exist in the workspace.")
    if path.is_dir():
        raise ToolError(f"'{display_path(sidecar, session, path)}' is a folder — use list_dir to see inside it.")
    return {"path": display_path(sidecar, session, path),
            "content": _read_text(path)}


def tool_list_dir(sidecar, session, args: dict) -> dict:
    raw = str(args.get("path") or "").strip()
    path = resolve_inside(sidecar, session, raw) if raw else workspace_root(sidecar, session)
    if not path.exists():
        raise ToolError(f"'{raw or '.'}' does not exist in the workspace.")
    if not path.is_dir():
        raise ToolError(f"'{display_path(sidecar, session, path)}' is a file, not a folder.")
    entries = []
    try:
        children = sorted(path.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower()))
    except Exception as e:
        raise ToolError(f"Could not list that folder: {e}")
    for child in children[:LIST_LIMIT]:
        try:
            entries.append({
                "name": child.name,
                "type": "dir" if child.is_dir() else "file",
                "size": child.stat().st_size if child.is_file() else 0,
            })
        except Exception:
            continue
    return {"path": display_path(sidecar, session, path) or ".",
            "entries": entries,
            "truncated": len(children) > LIST_LIMIT}


def tool_search_files(sidecar, session, args: dict) -> dict:
    query = str(args.get("query") or "").strip()
    if not query:
        raise ToolError("Search for what? Give a word or phrase.")
    raw = str(args.get("path") or "").strip()
    base = resolve_inside(sidecar, session, raw) if raw else workspace_root(sidecar, session)
    if not base.exists():
        raise ToolError(f"'{raw or '.'}' does not exist in the workspace.")
    matches: list[dict] = []

    def _add(path: Path, line_no: int, line: str) -> None:
        if len(matches) >= SEARCH_LIMIT:
            return
        matches.append({"path": display_path(sidecar, session, path),
                        "line": line_no, "text": line.strip()[:300]})

    rg = shutil.which("rg")
    if rg:
        try:
            proc = subprocess.run(
                [rg, "-n", "--no-heading", "-i", "--max-count", "10",
                 "--hidden", "--glob", "!.git/*", query, str(base)],
                capture_output=True, text=True, timeout=15)
            for line in (proc.stdout or "").splitlines():
                parts = line.split(":", 2)
                if len(parts) < 3:
                    continue
                try:
                    _add(Path(parts[0]), int(parts[1]), parts[2])
                except Exception:
                    continue
            return {"query": query, "matches": matches,
                    "truncated": len(matches) >= SEARCH_LIMIT}
        except Exception:
            pass  # fall through to the Python search below
    # Python fallback: walk text files and grep them line by line.
    skip_dirs = {".git", "__pycache__", "node_modules", ".venv", "venv"}
    needle = query.lower()
    for root, dirs, files in os.walk(base):
        dirs[:] = [d for d in dirs if d not in skip_dirs and not d.startswith(".")]
        for name in sorted(files):
            if len(matches) >= SEARCH_LIMIT:
                break
            p = Path(root) / name
            if p.stat().st_size > READ_LIMIT_BYTES:
                continue
            try:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception:
                continue
            for i, line in enumerate(text.splitlines(), 1):
                if needle in line.lower():
                    _add(p, i, line)
                    if len(matches) >= SEARCH_LIMIT:
                        break
    return {"query": query, "matches": matches,
            "truncated": len(matches) >= SEARCH_LIMIT}


def tool_write_file(sidecar, session, args: dict) -> dict:
    path = resolve_inside(sidecar, session, str(args.get("path") or ""))
    content = args.get("content")
    if content is None:
        raise ToolError("Write what? Give the file content.")
    content = str(content)
    if path.is_dir():
        raise ToolError(f"'{display_path(sidecar, session, path)}' is a folder — pick a file path.")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")
    return {"path": display_path(sidecar, session, path),
            "bytes": len(content.encode("utf-8"))}


def tool_delete_file(sidecar, session, args: dict) -> dict:
    path = resolve_inside(sidecar, session, str(args.get("path") or ""))
    if not path.exists():
        raise ToolError(f"'{display_path(sidecar, session, path)}' does not exist.")
    if path.is_dir():
        raise ToolError(f"'{display_path(sidecar, session, path)}' is a folder — this tool only deletes single files.")
    path.unlink()
    return {"path": display_path(sidecar, session, path), "deleted": True}


# ---------------------------------------------------------------- shell tool


def tool_run_shell(sidecar, session, args: dict) -> dict:
    command = str(args.get("command") or "").strip()
    if not command:
        raise ToolError("Run what? Give a command.")
    check_shell_denylist(command)
    check_shell_paths(sidecar, session, command)
    try:
        timeout = int(args.get("timeout") or SHELL_TIMEOUT_DEFAULT)
    except Exception:
        timeout = SHELL_TIMEOUT_DEFAULT
    timeout = max(1, min(timeout, SHELL_TIMEOUT_MAX))
    root = workspace_root(sidecar, session)
    argv = (["cmd", "/c", command] if sys.platform.startswith("win")
            else ["bash", "-c", command])
    try:
        proc = subprocess.run(argv, cwd=str(root), capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        raise ToolError(f"The command ran for {timeout}s without finishing — stopped. Use a longer timeout if it needs more time.")
    except FileNotFoundError:
        raise ToolError("No shell is available on this computer.")
    out = (proc.stdout or "") + (proc.stderr or "")
    truncated = len(out) > SHELL_OUTPUT_CAP
    return {"command": command,
            "exit_code": proc.returncode,
            "output": out[:SHELL_OUTPUT_CAP],
            "truncated": truncated}


# ---------------------------------------------------------------- artifacts


def _slug(title: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (title or "artifact").lower()).strip("-")
    return slug[:60] or "artifact"


def _table_from_json(content: str) -> str:
    """A table given as JSON {columns, rows} becomes a Markdown table.
    A Markdown table passes through unchanged."""
    text = content.strip()
    if text.startswith("|"):
        return text
    try:
        obj = json.loads(text)
    except Exception:
        raise ToolError(
            "A table artifact needs a Markdown table, or JSON like "
            "{\"columns\": [\"Name\", \"Price\"], \"rows\": [[\"Cable\", 12]]}.")
    if not isinstance(obj, dict) or "columns" not in obj or "rows" not in obj:
        raise ToolError(
            "A table artifact needs JSON like "
            "{\"columns\": [\"Name\", \"Price\"], \"rows\": [[\"Cable\", 12]]}, "
            "or a Markdown table.")
    columns = [str(c) for c in obj["columns"]]
    rows = [[str(c) for c in row] for row in obj["rows"]]
    lines = ["| " + " | ".join(columns) + " |",
             "| " + " | ".join("---" for _ in columns) + " |"]
    lines += ["| " + " | ".join(row) + " |" for row in rows]
    return "\n".join(lines)


def _chart_from_json(content: str) -> dict:
    """A chart given as JSON {title?, labels, values} — validated, and
    returned as the canonical stored form."""
    try:
        obj = json.loads(content.strip())
    except Exception:
        raise ToolError(
            "A chart artifact needs JSON like "
            "{\"title\": \"Sales\", \"labels\": [\"Jan\", \"Feb\"], \"values\": [12, 19]}.")
    if not isinstance(obj, dict) or not obj.get("labels") or not obj.get("values"):
        raise ToolError(
            "A chart artifact needs JSON like "
            "{\"title\": \"Sales\", \"labels\": [\"Jan\", \"Feb\"], \"values\": [12, 19]}.")
    labels = [str(x) for x in obj["labels"]]
    try:
        values = [float(x) for x in obj["values"]]
    except Exception:
        raise ToolError("Chart values must be numbers.")
    if len(labels) != len(values) or not labels:
        raise ToolError("Chart labels and values must be the same length, and not empty.")
    if len(labels) > 30:
        raise ToolError("A chart holds at most 30 bars.")
    return {"title": str(obj.get("title") or "Chart"),
            "labels": labels, "values": values}


def tool_create_artifact(sidecar, session, args: dict) -> dict:
    title = str(args.get("title") or "").strip()
    kind = str(args.get("kind") or "").strip()
    content = args.get("content")
    if not title:
        raise ToolError("An artifact needs a title.")
    if kind not in ARTIFACT_KINDS:
        raise ToolError(f"Unknown artifact kind '{kind}' — use code, document, table or chart.")
    if content is None or str(content).strip() == "":
        raise ToolError("An artifact needs content.")
    content = str(content)
    language = str(args.get("language") or "").strip().lower()

    if kind == "table":
        stored = _table_from_json(content)
        ext = ".md"
    elif kind == "chart":
        stored = json.dumps(_chart_from_json(content), indent=2)
        ext = ".json"
    elif kind == "code":
        stored = content
        ext = _CODE_EXTS.get(language, ".txt")
    else:
        stored = content
        ext = ".md"

    import secrets as _secrets
    artifact_id = "art_" + _secrets.token_hex(8)
    filename = f"{_slug(title)}-{artifact_id[-6:]}{ext}"
    art_dir = workspace_root(sidecar, session) / "artifacts"
    art_dir.mkdir(parents=True, exist_ok=True)
    path = art_dir / filename
    path.write_text(stored, encoding="utf-8")
    now = int(time.time())
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute(
            "INSERT INTO artifacts (id, session_id, title, kind, filename, "
            "path, created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (artifact_id, (session or {}).get("id", ""), title[:200], kind,
             filename, str(path), now, now))
    return {"artifact_id": artifact_id, "title": title, "kind": kind,
            "filename": filename}


def list_artifacts(sidecar, session_id: str | None = None,
                   query: str | None = None) -> list[dict]:
    with sidecar._db_lock, sidecar._connect() as conn:
        if session_id:
            rows = conn.execute(
                "SELECT * FROM artifacts WHERE session_id = ? ORDER BY created_at DESC",
                (session_id,)).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM artifacts ORDER BY created_at DESC").fetchall()
    out = [dict(r) for r in rows]
    if query:
        needle = query.strip().lower()
        out = [a for a in out
               if needle in a["title"].lower() or needle in a["kind"].lower()
               or needle in a["filename"].lower()]
    return out


def get_artifact(sidecar, artifact_id: str) -> dict | None:
    with sidecar._db_lock, sidecar._connect() as conn:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
    if not row:
        return None
    out = dict(row)
    try:
        out["content"] = Path(out["path"]).read_text(encoding="utf-8", errors="replace")
    except Exception:
        out["content"] = ""
    return out


def rename_artifact(sidecar, artifact_id: str, title: str) -> dict | None:
    title = (title or "").strip()[:200]
    if not title:
        raise ToolError("An artifact needs a title.")
    with sidecar._db_lock, sidecar._connect() as conn:
        cur = conn.execute(
            "UPDATE artifacts SET title = ?, updated_at = ? WHERE id = ?",
            (title, int(time.time()), artifact_id))
        if cur.rowcount == 0:
            return None
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
    return dict(row)


def delete_artifact(sidecar, artifact_id: str) -> bool:
    with sidecar._db_lock, sidecar._connect() as conn:
        row = conn.execute(
            "SELECT * FROM artifacts WHERE id = ?", (artifact_id,)).fetchone()
        if not row:
            return False
        conn.execute("DELETE FROM artifacts WHERE id = ?", (artifact_id,))
    try:
        Path(row["path"]).unlink(missing_ok=True)
    except Exception:
        pass
    return True


# ---------------------------------------------------------------- dispatch


def execute_tool(sidecar, session: dict | None, tool: str, args: dict,
                 session_id: str, run_id: str) -> dict:
    """Run one tool and return its result dict. Raises ToolError when
    refused or failed. Every call is logged."""
    started = time.time()
    if emergency_stopped(sidecar)["stopped"] and \
            TOOL_BY_NAME.get(tool, {}).get("mutating"):
        raise ToolError(
            "Emergency stop is on — mutating tools are blocked. "
            "Resume from the Backup & Safety page to continue.")
    target = ""
    if isinstance(args, dict):
        target = str(args.get("path") or args.get("command") or args.get("title") or "")[:512]
    try:
        if tool == "read_file":
            result = tool_read_file(sidecar, session, args)
        elif tool == "list_dir":
            result = tool_list_dir(sidecar, session, args)
        elif tool == "search_files":
            result = tool_search_files(sidecar, session, args)
        elif tool == "write_file":
            result = tool_write_file(sidecar, session, args)
        elif tool == "delete_file":
            result = tool_delete_file(sidecar, session, args)
        elif tool == "run_shell":
            result = tool_run_shell(sidecar, session, args)
        elif tool == "create_artifact":
            result = tool_create_artifact(sidecar, session, args)
        else:
            raise ToolError(
                f"No tool named '{tool}'. Available tools: "
                + ", ".join(sorted(TOOL_BY_NAME)))
    except ToolError as e:
        log_tool(sidecar, session_id, run_id, tool, target, False, str(e),
                 int((time.time() - started) * 1000))
        raise
    log_tool(sidecar, session_id, run_id, tool, target, True, "",
             int((time.time() - started) * 1000))
    return result


def format_tool_result(tool: str, result: dict) -> str:
    """The text fed back to the model after a tool ran — capped, so a
    big file cannot blow up the context."""
    if tool == "read_file":
        text = f"File {result['path']}:\n{result['content']}"
    elif tool == "list_dir":
        lines = [f"{e['type']}: {e['name']}" + (f" ({e['size']} bytes)" if e['type'] == 'file' else '')
                 for e in result["entries"]]
        text = f"Folder {result['path']}:\n" + ("\n".join(lines) if lines else "(empty)")
        if result.get("truncated"):
            text += "\n(only the first 200 entries are shown)"
    elif tool == "search_files":
        if not result["matches"]:
            text = f"No matches for '{result['query']}' in the workspace."
        else:
            lines = [f"{m['path']}:{m['line']}: {m['text']}" for m in result["matches"]]
            text = f"Matches for '{result['query']}':\n" + "\n".join(lines)
            if result.get("truncated"):
                text += "\n(only the first 50 matches are shown)"
    elif tool == "write_file":
        text = f"Wrote {result['path']} ({result['bytes']} bytes)."
    elif tool == "delete_file":
        text = f"Deleted {result['path']}."
    elif tool == "run_shell":
        text = (f"Command exited with code {result['exit_code']}.\n"
                f"Output:\n{result['output']}")
        if result.get("truncated"):
            text += "\n(output truncated to 8000 characters)"
    elif tool == "create_artifact":
        text = (f"Created artifact '{result['title']}' ({result['kind']}) "
                f"as {result['filename']} — it is listed on the Artifacts page.")
    else:
        text = json.dumps(result)[:TOOL_RESULT_CAP]
    return text[:TOOL_RESULT_CAP]


def ollama_tool_schemas(enabled: set[str] | None = None) -> list[dict]:
    """OpenAI-style function schemas for Ollama's native tool calling.
    When ``enabled`` is given, only those tools are listed — the agent
    passes enabled_tool_names() so a switched-off group stays hidden."""
    defs = TOOL_DEFS if enabled is None else [t for t in TOOL_DEFS if t["name"] in enabled]
    return [{"type": "function", "function": {
        "name": t["name"], "description": t["description"],
        "parameters": t["parameters"]}} for t in defs]


def airllm_tool_prompt(enabled: set[str] | None = None) -> str:
    """The tool list for models without native tool calling (AirLLM):
    plain words + one JSON format, so the model can ask for a tool.
    When ``enabled`` is given, only those tools are listed."""
    defs = TOOL_DEFS if enabled is None else [t for t in TOOL_DEFS if t["name"] in enabled]
    lines = [
        "You have these tools. Use them when the task needs a file, a command, or an artifact — never guess file contents, and never claim you did something you did not.",
        "To use a tool, reply with ONLY this fenced JSON block (no other text):",
        "```json",
        '{"tool": "<name>", "arguments": {...}}',
        "```",
        "After the tool runs you will get its result and can continue. When no tool is needed, answer in plain words instead.",
        "",
    ]
    for t in defs:
        props = ", ".join(
            f"{k} ({v.get('type', 'string')})"
            for k, v in t["parameters"]["properties"].items())
        req = ", ".join(t["parameters"].get("required", []))
        lines.append(f"- {t['name']}({props}) — {t['description']} Required: {req or 'none'}.")
    return "\n".join(lines)
