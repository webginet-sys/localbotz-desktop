"""Built-in Tools for LocalBotz agents.

Nineteen built-in tools (Memory, Web browsing, Skill store,
Documents, Credentials, Works, Image generation, Video generation,
Agent management, Cards, Calculator, Message, Goal, Task tools,
Canvas, Planner, Design Intelligence, Multi-Agent RAG,
LocalBotz Agent), each
mapping onto an existing LocalBotz
module. Per agent each tool can be enabled/disabled with a
permission of ask / allow / deny:

- ``deny``  — the call is refused.
- ``ask``   — mutating or external actions wait for user approval
  (an approval record is created; approving runs the call).
- ``allow`` — the call runs straight away.

Two actions always need approval whatever the permission says,
because they leave the machine or hand out a secret handle:
``message.send`` and ``credentials.request_fill``. Credential
values are never returned to agents — only masked entries and
domain-matched fill handles, exactly like the vault itself.

Usage (calls, errors, last used) is counted per tool. Cards are
rich chat cards (title/body/fields/actions) validated and stored
so the chat UI can render them; Works lists/creates artifacts.

Stored under ``<data_dir>/builtin-tools/tools.json``.

Original Webginet Team implementation.
"""
from __future__ import annotations

import ast
import json
import math
import operator
import os
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

PERMISSIONS = ("ask", "allow", "deny")
DEFAULT_AGENT = "localbotz"


def _action(name, description, mutating=False, always_ask=False,
            args=None):
    return {"name": name, "description": description,
            "mutating": mutating, "always_ask": always_ask,
            "args": args or {}}


# Registry order follows the Built-in tools list in the UI.
TOOLS = [
    {"id": "memory", "name": "Memory", "icon": "🧠",
     "description": "Search, list and save agent memories. New "
                    "memories go to the review queue first.",
     "module": "Agent Memory", "view": "memory",
     "default_permission": "allow",
     "actions": [
         _action("search", "Search memories by meaning/keywords",
                 args={"query": "string"}),
         _action("list", "List recent memories"),
         _action("add", "Propose a memory (review queue)",
                 mutating=True,
                 args={"title": "string", "content": "string"})]},
    {"id": "web-browsing", "name": "Web browsing", "icon": "🌐",
     "description": "Fetch and read web pages through the Browser "
                    "Agent (site permissions still apply).",
     "module": "Browser Agent", "view": "browseragent",
     "default_permission": "ask",
     "actions": [
         _action("status", "Browser engine/permission status"),
         _action("fetch", "Fetch a page and return its text",
                 mutating=True, args={"url": "string"})]},
    {"id": "skill-store", "name": "Skill store", "icon": "🧩",
     "description": "Browse the marketplace and installed skills; "
                    "installs are checksum/safety validated and "
                    "scripts never auto-run.",
     "module": "Marketplace + Skills Manager", "view": "marketplace",
     "default_permission": "ask",
     "actions": [
         _action("installed", "List installed skills"),
         _action("browse", "Browse skill-store entries",
                 args={"query": "string (optional)"}),
         _action("install", "Install a skill by name", mutating=True,
                 args={"name": "string"})]},
    {"id": "documents", "name": "Documents", "icon": "📄",
     "description": "Find and read documents in the Library and "
                    "resource library (with citations where "
                    "available).",
     "module": "File Library + Resource Library", "view": "documents",
     "default_permission": "allow",
     "actions": [
         _action("list", "List documents",
                 args={"query": "string (optional)"}),
         _action("search", "Search document contents",
                 args={"query": "string"})]},
    {"id": "credentials", "name": "Credentials", "icon": "🔐",
     "description": "See masked credential entries and request a "
                    "domain-matched fill handle. Secret values are "
                    "never shown to agents.",
     "module": "Secure Credentials Vault", "view": "settings",
     "default_permission": "ask",
     "actions": [
         _action("list", "List masked credential entries"),
         _action("request_fill",
                 "Request a fill handle for a domain (approval "
                 "always required)", mutating=True,
                 always_ask=True, args={"domain": "string"})]},
    {"id": "works", "name": "Works", "icon": "🗂️",
     "description": "Artifacts and files the agent has produced — "
                    "list them or create a new document/table/"
                    "chart/code artifact.",
     "module": "Artifacts", "view": "artifacts",
     "default_permission": "allow",
     "actions": [
         _action("list", "List produced works/artifacts"),
         _action("create", "Create an artifact", mutating=True,
                 args={"title": "string", "kind": "document|table|"
                       "chart|code", "content": "string"})]},
    {"id": "image-generation", "name": "Image generation",
     "icon": "🎨",
     "description": "Generate images with your configured image "
                    "provider (needs a provider key; honest error "
                    "without one).",
     "module": "AI Employees Studio / Marketing Studio",
     "view": "marketing", "default_permission": "ask",
     "actions": [
         _action("generate", "Generate an image from a prompt",
                 mutating=True,
                 args={"prompt": "string",
                       "handle": "employee handle (optional)"})]},
    {"id": "video-generation", "name": "Video generation",
     "icon": "🎬",
     "description": "Create Video Kit projects from a script and "
                    "list existing video projects.",
     "module": "Video Kit", "view": "videokit",
     "default_permission": "ask",
     "actions": [
         _action("list", "List video projects"),
         _action("create", "Create a video project from a script",
                 mutating=True,
                 args={"title": "string", "script": "string"})]},
    {"id": "agent-management", "name": "Agent management",
     "icon": "🤖",
     "description": "List AI employees, assign them tasks and "
                    "check task status.",
     "module": "AI Employees", "view": "employees",
     "default_permission": "ask",
     "actions": [
         _action("list", "List AI employees"),
         _action("assign", "Assign a task to an employee",
                 mutating=True,
                 args={"handle": "string", "prompt": "string"}),
         _action("task_status", "Check an employee task",
                 args={"code": "string"})]},
    {"id": "cards", "name": "Cards", "icon": "🃏",
     "description": "Render rich cards in chat — title, body, "
                    "fields, table rows and action buttons.",
     "module": "Built-in card renderer", "view": "builtintools",
     "default_permission": "allow",
     "actions": [
         _action("render", "Render/store a rich card",
                 mutating=True,
                 args={"title": "string", "body": "string",
                       "fields": "object (optional)",
                       "rows": "array (optional)",
                       "actions": "array (optional)"}),
         _action("list", "List recently rendered cards")]},
    {"id": "calculator", "name": "Calculator", "icon": "🧮",
     "description": "Safe arithmetic evaluator — numbers, "
                    "+ - * / % **, parentheses, sqrt/abs/round/"
                    "min/max and pi/e. No code execution.",
     "module": "Built-in safe evaluator", "view": "builtintools",
     "default_permission": "allow",
     "actions": [
         _action("calculate", "Evaluate an expression",
                 args={"expression": "string"})]},
    {"id": "message", "name": "Message", "icon": "💬",
     "description": "Send a message through a connected channel "
                    "(Discord/Slack/Telegram/WhatsApp/LINE/Feishu). "
                    "Sending always needs your approval.",
     "module": "Super-Agents Channels", "view": "superagents",
     "default_permission": "ask",
     "actions": [
         _action("channels", "List connected channels"),
         _action("send", "Send a channel message (approval always "
                 "required)", mutating=True, always_ask=True,
                 args={"channel_id": "string", "text": "string"})]},
    {"id": "goal", "name": "Goal", "icon": "🎯",
     "description": "List, create and complete office goals.",
     "module": "Office Goals", "view": "goals",
     "default_permission": "ask",
     "actions": [
         _action("list", "List goals"),
         _action("create", "Create a goal", mutating=True,
                 args={"title": "string"}),
         _action("complete", "Complete a goal", mutating=True,
                 args={"goal_id": "string"})]},
    {"id": "task-tools", "name": "Task tools", "icon": "✅",
     "description": "List, create and update office tasks.",
     "module": "Office Tasks", "view": "tasks",
     "default_permission": "ask",
     "actions": [
         _action("list", "List tasks"),
         _action("create", "Create a task", mutating=True,
                 args={"title": "string"}),
         _action("complete", "Mark a task done", mutating=True,
                 args={"task_id": "string"})]},
    {"id": "canvas", "name": "Canvas", "icon": "🧩",
     "description": "List and run canvas workflows (node graphs "
                    "of prompts, models and tools).",
     "module": "Canvas Workflows", "view": "canvas",
     "default_permission": "ask",
     "actions": [
         _action("list", "List canvas workflows"),
         _action("run", "Run a canvas workflow", mutating=True,
                 args={"workflow_id": "string",
                       "input": "string (optional)"})]},
    {"id": "planner", "name": "Planner", "icon": "📒",
     "description": "Search and read Planner pages and databases "
                    "(Content plan, Clients, This week); create "
                    "pages, append notes and add database rows. "
                    "Changes ask for approval first; agents "
                    "cannot delete Planner pages.",
     "module": "Planner", "view": "planner",
     "default_permission": "ask",
     "actions": [
         _action("overview", "List Planner pages, favorites and recent"),
         _action("search", "Search Planner pages by title/text",
                 args={"query": "string"}),
         _action("page", "Open one Planner page or database",
                 args={"page_id": "string"}),
         _action("create_page", "Create a Planner page or database",
                 mutating=True,
                 args={"title": "string",
                       "kind": "page|database (optional)"}),
         _action("append", "Append a text/to-do block to a page",
                 mutating=True,
                 args={"page_id": "string", "text": "string",
                       "type": "text|todo (optional)"}),
         _action("add_row", "Add a row to a Planner database",
                 mutating=True,
                 args={"database_id": "string", "title": "string"})]},
    {"id": "design-intelligence", "name": "Design Intelligence",
     "icon": "🎨",
     "description": "Search the design memory, analyze a website "
                    "or HTML for layout/palette/components/"
                    "accessibility, build a design strategy and "
                    "brief, evaluate an implementation with a "
                    "measurable rubric, and save what worked. "
                    "Writes ask for approval; agents cannot delete "
                    "design patterns.",
     "module": "Design Intelligence", "view": "designintelligence",
     "default_permission": "ask",
     "actions": [
         _action("overview", "Design memory stats and tokens"),
         _action("search", "Search design patterns",
                 args={"query": "string",
                       "module": "string (optional)"}),
         _action("analyze", "Analyze a public URL or pasted HTML",
                 mutating=True,
                 args={"url": "string (optional)",
                       "html": "string (optional)",
                       "save_candidate": "bool (optional)"}),
         _action("strategy", "Design strategy + coding brief",
                 args={"request": "string",
                       "module": "string (optional)",
                       "style": "string (optional)"}),
         _action("evaluate", "Score HTML against the rubric",
                 mutating=True,
                 args={"html": "string",
                       "outcome": "successful|failed|approved|"
                                  "rejected (optional)"}),
         _action("save_learning", "Save a design pattern/learning",
                 mutating=True,
                 args={"title": "string", "guidance": "string",
                       "module": "string (optional)",
                       "status": "candidate|approved|rejected|"
                                 "failed|successful (optional)"})]},
    {"id": "multi-agent-rag", "name": "Multi-Agent RAG",
     "icon": "🕸️",
     "description": "Research one question across memory, local "
                    "files, Planner, design memory, supplied web "
                    "pages and configured cloud connectors. "
                    "Simple questions stay on a cheap single "
                    "retriever; complex ones split across "
                    "specialist agents and answer only from "
                    "cited evidence. Web/cloud runs ask for "
                    "approval; agents cannot delete runs.",
     "module": "Multi-Agent RAG", "view": "multiagentrag",
     "default_permission": "ask",
     "actions": [
         _action("overview", "Sources, availability and status"),
         _action("plan", "Cost gate decision + research plan",
                 args={"query": "string",
                       "mode": "auto|single|multi (optional)"}),
         _action("search", "Evidence search across sources",
                 mutating=True,
                 args={"query": "string",
                       "sources": "list (optional)",
                       "urls": "list (optional)"}),
         _action("ask", "Grounded answer with citations",
                 mutating=True,
                 args={"query": "string",
                       "mode": "auto|single|multi (optional)",
                       "sources": "list (optional)",
                       "urls": "list (optional)"}),
         _action("history", "Past research runs")]},
    {"id": "localbotz-agent", "name": "LocalBotz Agent",
     "icon": "🦾",
     "description": "The built-in LocalBotz agent itself — status, "
                    "team overview and assigning work.",
     "module": "LocalBotz core", "view": "home",
     "default_permission": "allow",
     "actions": [
         _action("status", "Agent/team status overview"),
         _action("assign", "Assign work to an employee by handle",
                 mutating=True,
                 args={"handle": "string", "prompt": "string"})]},
]

TOOL_BY_ID = {t["id"]: t for t in TOOLS}
MAX_CARDS = 200
MAX_APPROVALS = 200


class BuiltinToolsError(ValueError):
    """User-facing built-in-tools error."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace(
        "+00:00", "Z")


def _clean(value, limit=500) -> str:
    return str(value or "").strip()[:limit]


# ------------------------------------------------------------- calculator
_BIN_OPS = {ast.Add: operator.add, ast.Sub: operator.sub,
            ast.Mult: operator.mul, ast.Div: operator.truediv,
            ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod,
            ast.Pow: operator.pow}
_UNARY_OPS = {ast.UAdd: operator.pos, ast.USub: operator.neg}
_FUNCTIONS = {"sqrt": math.sqrt, "abs": abs, "round": round,
              "min": min, "max": max, "floor": math.floor,
              "ceil": math.ceil, "log": math.log, "exp": math.exp}
_CONSTANTS = {"pi": math.pi, "e": math.e, "tau": math.tau}
_MAX_EXPONENT = 1000
_MAX_ABS_RESULT = 1e308


def calculate(expression) -> dict:
    """Evaluate arithmetic safely via the AST. Anything that is
    not a number, a known constant/function or a basic operator
    is refused — names, attributes, subscripts, strings, calls to
    unknown functions and huge powers never execute."""
    expr = _clean(expression, 500)
    if not expr:
        raise BuiltinToolsError("Give the calculator an expression.")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError:
        raise BuiltinToolsError(
            f"That is not a valid calculation: {expr!r}")

    def ev(node):
        if isinstance(node, ast.Expression):
            return ev(node.body)
        if isinstance(node, ast.Constant):
            if isinstance(node.value, bool) or not isinstance(
                    node.value, (int, float)):
                raise BuiltinToolsError(
                    "Only numbers are allowed in calculations.")
            return node.value
        if isinstance(node, ast.Name):
            if node.id in _CONSTANTS:
                return _CONSTANTS[node.id]
            raise BuiltinToolsError(
                f"Unknown name in calculation: {node.id}")
        if isinstance(node, ast.BinOp) and type(node.op) in _BIN_OPS:
            left, right = ev(node.left), ev(node.right)
            if isinstance(node.op, ast.Pow) and (
                    abs(right) > _MAX_EXPONENT
                    or (abs(left) > 1 and right > 0
                        and right * math.log10(abs(left)) > 300)):
                raise BuiltinToolsError(
                    "That power is too large to calculate safely.")
            try:
                return _BIN_OPS[type(node.op)](left, right)
            except ZeroDivisionError:
                raise BuiltinToolsError("Division by zero.")
            except (OverflowError, ValueError) as exc:
                raise BuiltinToolsError(f"Cannot calculate: {exc}")
        if isinstance(node, ast.UnaryOp) \
                and type(node.op) in _UNARY_OPS:
            return _UNARY_OPS[type(node.op)](ev(node.operand))
        if isinstance(node, ast.Call) and isinstance(
                node.func, ast.Name) \
                and node.func.id in _FUNCTIONS and not node.keywords:
            args = [ev(a) for a in node.args]
            if not args or len(args) > 10:
                raise BuiltinToolsError(
                    f"{node.func.id} needs 1–10 numbers.")
            try:
                return _FUNCTIONS[node.func.id](*args)
            except (ValueError, OverflowError, TypeError) as exc:
                raise BuiltinToolsError(f"Cannot calculate: {exc}")
        raise BuiltinToolsError(
            "Only numbers, + - * / % **, parentheses and "
            "sqrt/abs/round/min/max/floor/ceil/log/exp are allowed.")

    result = ev(tree)
    if isinstance(result, float) and (
            math.isnan(result) or math.isinf(result)
            or abs(result) > _MAX_ABS_RESULT):
        raise BuiltinToolsError("That result is too large.")
    if isinstance(result, float) and result.is_integer() \
            and abs(result) < 1e15:
        result = int(result)
    return {"expression": expr, "result": result}


def validate_card(data) -> dict:
    data = data or {}
    title = _clean(data.get("title"), 160)
    if not title:
        raise BuiltinToolsError("Give the card a title.")
    fields = data.get("fields") or {}
    if not isinstance(fields, dict) or len(fields) > 20:
        raise BuiltinToolsError(
            "Card fields must be an object of up to 20 entries.")
    rows = data.get("rows") or []
    if not isinstance(rows, list) or len(rows) > 50 or any(
            not isinstance(r, (list, dict)) for r in rows):
        raise BuiltinToolsError(
            "Card rows must be a list of up to 50 rows.")
    actions = data.get("actions") or []
    if not isinstance(actions, list) or len(actions) > 6:
        raise BuiltinToolsError(
            "A card can have up to 6 action buttons.")
    clean_actions = []
    for a in actions:
        if isinstance(a, str):
            clean_actions.append({"label": _clean(a, 60),
                                  "value": _clean(a, 120)})
        elif isinstance(a, dict) and _clean(a.get("label"), 60):
            clean_actions.append({
                "label": _clean(a.get("label"), 60),
                "value": _clean(a.get("value") or a.get("label"),
                                200)})
        else:
            raise BuiltinToolsError(
                "Each card action needs a label.")
    return {
        "id": "card_" + secrets.token_hex(6),
        "kind": "card", "title": title,
        "body": _clean(data.get("body"), 4000),
        "fields": {_clean(k, 80): _clean(v, 500)
                   for k, v in fields.items()},
        "rows": rows, "actions": clean_actions,
        "created_at": _now_iso(),
    }


class BuiltinToolsStore:
    """Registry + per-agent settings + usage + approvals.

    ``sidecar`` is duck-typed: module accessors are looked up by
    name only when a tool runs, so a missing module gives an
    honest 'not available' instead of breaking the registry.
    ``providers`` lets tests inject fakes keyed by tool id:
    {tool_id: {action: callable(args) -> result}}.
    """

    def __init__(self, data_dir, sidecar=None, providers=None):
        self.root = Path(data_dir) / "builtin-tools"
        self.root.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self.providers = providers or {}
        self._lock = threading.RLock()

    # -- persistence ---------------------------------------------------
    def _state(self) -> dict:
        base = {"agents": {}, "usage": {}, "approvals": [],
                "cards": []}
        path = self.root / "tools.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in base:
                        if isinstance(data.get(key),
                                      type(base[key])):
                            base[key] = data[key]
            except (ValueError, OSError):
                pass
        return base

    def _save(self, state) -> None:
        path = self.root / "tools.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    # -- agents ---------------------------------------------------------
    def list_agents(self) -> list:
        agents = [{"id": DEFAULT_AGENT, "name": "LocalBotz Agent",
                   "kind": "built-in"}]
        employees = self._module("employees_store")
        if employees is not None:
            try:
                for emp in employees.list_employees():
                    handle = emp.get("handle") or emp.get("id") or ""
                    if handle:
                        agents.append({
                            "id": handle,
                            "name": emp.get("name") or handle,
                            "kind": "employee"})
            except Exception:
                pass
        return agents

    def _agent_id(self, agent) -> str:
        return _clean(agent, 120) or DEFAULT_AGENT

    def _setting(self, state, agent, tool) -> dict:
        saved = (state["agents"].get(agent) or {}).get(tool["id"]) \
            or {}
        permission = saved.get("permission")
        if permission not in PERMISSIONS:
            permission = tool["default_permission"]
        return {"enabled": bool(saved.get("enabled", True)),
                "permission": permission}

    def set_agent_tool(self, agent, tool_id, patch) -> dict:
        tool = self._tool(tool_id)
        agent = self._agent_id(agent)
        patch = patch or {}
        with self._lock:
            state = self._state()
            current = self._setting(state, agent, tool)
            if "enabled" in patch:
                current["enabled"] = bool(patch["enabled"])
            if "permission" in patch:
                permission = _clean(patch["permission"], 16).lower()
                if permission not in PERMISSIONS:
                    raise BuiltinToolsError(
                        "Permission must be ask, allow or deny.")
                current["permission"] = permission
            state["agents"].setdefault(agent, {})[tool["id"]] = \
                current
            self._save(state)
            return {"agent": agent, "tool": tool["id"], **current}

    # -- registry views ---------------------------------------------------
    def _tool(self, tool_id) -> dict:
        tool = TOOL_BY_ID.get(_clean(tool_id, 60))
        if tool is None:
            raise BuiltinToolsError(
                f"No built-in tool called {tool_id!r}.")
        return tool

    def _action(self, tool, action_name) -> dict:
        for action in tool["actions"]:
            if action["name"] == _clean(action_name, 60):
                return action
        names = ", ".join(a["name"] for a in tool["actions"])
        raise BuiltinToolsError(
            f"{tool['name']} has no action {action_name!r}. "
            f"Actions: {names}.")

    def list_tools(self, agent="") -> dict:
        agent = self._agent_id(agent)
        state = self._state()
        tools = []
        for tool in TOOLS:
            usage = state["usage"].get(tool["id"]) or {}
            tools.append({
                **{k: tool[k] for k in
                   ("id", "name", "icon", "description", "module",
                    "view", "default_permission")},
                "actions": tool["actions"],
                **self._setting(state, agent, tool),
                "usage_count": int(usage.get("count") or 0),
                "error_count": int(usage.get("errors") or 0),
                "last_used": usage.get("last_used"),
            })
        return {"agent": agent, "agents": self.list_agents(),
                "tools": tools, "count": len(tools),
                "approvals": [a for a in state["approvals"]
                              if a.get("status") == "pending"]}

    def mcp_tools(self, agent="") -> list:
        """MCP-style tool definitions for enabled tools, so agents
        (hub MCP server / CLI agents) can discover them."""
        agent = self._agent_id(agent)
        state = self._state()
        out = []
        for tool in TOOLS:
            if not self._setting(state, agent, tool)["enabled"]:
                continue
            for action in tool["actions"]:
                out.append({
                    "name": f"builtin_{tool['id'].replace('-', '_')}"
                            f"_{action['name']}",
                    "description": f"{tool['name']}: "
                                   f"{action['description']}",
                    "inputSchema": {
                        "type": "object",
                        "properties": {
                            k: {"type": "string",
                                "description": v}
                            for k, v in action["args"].items()},
                    },
                    "tool": tool["id"], "action": action["name"],
                })
        return out

    # -- calling ----------------------------------------------------------
    def _module(self, accessor):
        sidecar = self.sidecar
        if sidecar is None:
            return None
        fn = getattr(sidecar, accessor, None)
        if not callable(fn):
            return None
        try:
            return fn()
        except Exception:
            return None

    def _unavailable(self, tool):
        raise BuiltinToolsError(
            f"{tool['name']} is not available right now — the "
            f"{tool['module']} module could not be opened.")

    def _record_usage(self, tool_id, ok=True):
        with self._lock:
            state = self._state()
            usage = state["usage"].setdefault(
                tool_id, {"count": 0, "errors": 0})
            usage["count"] = int(usage.get("count") or 0) + 1
            if not ok:
                usage["errors"] = int(usage.get("errors") or 0) + 1
            usage["last_used"] = _now_iso()
            self._save(state)
            return usage["count"]

    def call(self, agent, tool_id, action_name, args=None,
             approved=False) -> dict:
        tool = self._tool(tool_id)
        action = self._action(tool, action_name)
        agent = self._agent_id(agent)
        args = args if isinstance(args, dict) else {}
        state = self._state()
        setting = self._setting(state, agent, tool)
        if not setting["enabled"]:
            raise BuiltinToolsError(
                f"{tool['name']} is switched off for {agent}. "
                "Enable it on the Built-in Tools page.")
        if setting["permission"] == "deny":
            raise BuiltinToolsError(
                f"{tool['name']} is set to Deny for {agent}.")
        needs_approval = action["always_ask"] or (
            setting["permission"] == "ask" and action["mutating"])
        if needs_approval and not approved:
            approval = {
                "id": "apr_" + secrets.token_hex(6),
                "agent": agent, "tool": tool["id"],
                "tool_name": tool["name"], "action": action["name"],
                "args": args, "status": "pending",
                "created_at": _now_iso(),
            }
            with self._lock:
                state = self._state()
                state["approvals"] = (
                    state["approvals"] + [approval])[-MAX_APPROVALS:]
                self._save(state)
            return {"status": "needs_approval",
                    "approval_id": approval["id"],
                    "message": f"{tool['name']}.{action['name']} "
                               "needs your approval before it runs."}
        try:
            result = self._execute(agent, tool, action, args)
        except BuiltinToolsError:
            self._record_usage(tool["id"], ok=False)
            raise
        except Exception as exc:
            self._record_usage(tool["id"], ok=False)
            raise BuiltinToolsError(
                f"{tool['name']}.{action['name']} failed: {exc}")
        count = self._record_usage(tool["id"], ok=True)
        return {"status": "ok", "tool": tool["id"],
                "action": action["name"], "result": result,
                "usage_count": count}

    def decide_approval(self, approval_id, decision) -> dict:
        decision = _clean(decision, 16).lower()
        if decision not in ("approve", "deny"):
            raise BuiltinToolsError(
                "Decision must be approve or deny.")
        with self._lock:
            state = self._state()
            approval = next(
                (a for a in state["approvals"]
                 if a["id"] == _clean(approval_id, 64)), None)
            if approval is None:
                raise BuiltinToolsError(
                    "That approval no longer exists.")
            if approval["status"] != "pending":
                raise BuiltinToolsError(
                    f"That approval was already "
                    f"{approval['status']}.")
            approval["status"] = "approved" if decision == "approve" \
                else "denied"
            approval["decided_at"] = _now_iso()
            self._save(state)
            snapshot = dict(approval)
        if decision == "deny":
            return {"status": "denied", "approval": snapshot}
        result = self.call(snapshot["agent"], snapshot["tool"],
                           snapshot["action"], snapshot["args"],
                           approved=True)
        return {"status": "approved", "approval": snapshot,
                "call": result}

    def list_approvals(self, status="pending") -> list:
        rows = self._state()["approvals"]
        if status:
            rows = [a for a in rows if a.get("status") == status]
        return list(reversed(rows))

    # -- test button --------------------------------------------------------
    def test_tool(self, agent, tool_id) -> dict:
        """User-pressed Test: a safe read-only probe per tool.
        Runs as the user, so approval is implicit, but a Deny or
        disabled tool still reports honestly."""
        tool = self._tool(tool_id)
        agent = self._agent_id(agent)
        state = self._state()
        setting = self._setting(state, agent, tool)
        if not setting["enabled"]:
            return {"ok": False, "tool": tool["id"],
                    "message": f"{tool['name']} is switched off "
                               f"for {agent}."}
        if setting["permission"] == "deny":
            return {"ok": False, "tool": tool["id"],
                    "message": f"{tool['name']} is set to Deny "
                               f"for {agent}."}
        if tool["id"] == "image-generation":
            # Generating would spend provider credits, so the test
            # only confirms the tool is on and explains the setup.
            return {"ok": False, "tool": tool["id"],
                    "message": "Image generation is on. Test does "
                               "not generate (that would use "
                               "provider credits) — generation "
                               "needs an AI employee with a "
                               "configured image provider key."}
        probes = {
            "calculator": ("calculate", {"expression": "2 + 3 * 4"}),
            "cards": ("list", {}),
            "memory": ("list", {}),
        }
        action_name, args = probes.get(
            tool["id"], (tool["actions"][0]["name"], {}))
        try:
            out = self.call(agent, tool["id"], action_name, args,
                            approved=True)
            return {"ok": True, "tool": tool["id"],
                    "action": action_name, "result": out["result"],
                    "message": f"{tool['name']} works."}
        except BuiltinToolsError as exc:
            return {"ok": False, "tool": tool["id"],
                    "action": action_name, "message": str(exc)}

    # -- execution mapping ---------------------------------------------------
    def _execute(self, agent, tool, action, args):
        fake = (self.providers.get(tool["id"]) or {}).get(
            action["name"])
        if callable(fake):
            return fake(args)
        handler = getattr(self, f"_do_{tool['id'].replace('-', '_')}",
                          None)
        if handler is None:
            self._unavailable(tool)
        return handler(agent, tool, action["name"], args)

    def _do_calculator(self, agent, tool, action, args):
        return calculate(args.get("expression"))

    def _do_cards(self, agent, tool, action, args):
        if action == "render":
            card = validate_card(args)
            card["agent"] = agent
            with self._lock:
                state = self._state()
                state["cards"] = (state["cards"] + [card])[-MAX_CARDS:]
                self._save(state)
            return card
        return {"cards": list(reversed(self._state()["cards"]))[:50]}

    def _do_memory(self, agent, tool, action, args):
        memory = self._module("agent_memory")
        if memory is None:
            self._unavailable(tool)
        if action == "search":
            query = _clean(args.get("query"), 500)
            if not query:
                raise BuiltinToolsError("Search memory for what?")
            return {"memories": memory.search(query)}
        if action == "list":
            return {"memories": memory.list()}
        title = _clean(args.get("title"), 200)
        content = _clean(args.get("content"), 4000)
        if not content:
            raise BuiltinToolsError("Give the memory some content.")
        data = {"title": title or content[:80], "content": content,
                "scope": "agent", "agent": agent,
                "source": "builtin-tools"}
        if hasattr(memory, "enqueue_candidate"):
            return {"review": memory.enqueue_candidate(data),
                    "note": "Saved to the memory review queue."}
        return {"memory": memory.add(data)}

    def _do_web_browsing(self, agent, tool, action, args):
        browser = self._module("browser_agent_store")
        if browser is None:
            self._unavailable(tool)
        if action == "status":
            return browser.status()
        url = _clean(args.get("url"), 2000)
        if not url:
            raise BuiltinToolsError("Give me a page URL to fetch.")
        # approved=True: the built-in-tools permission/approval
        # gate above is the user's decision for this fetch.
        return browser.fetch_page(url, approved=True)

    def _do_skill_store(self, agent, tool, action, args):
        if action == "installed":
            skills = self._module("skills_manager")
            if skills is None:
                self._unavailable(tool)
            return {"skills": skills.list_installed()}
        if action == "browse":
            market = self._module("marketplace_store")
            if market is None:
                self._unavailable(tool)
            return market.catalog(query=_clean(args.get("query"), 200),
                                  kind="skill")
        name = _clean(args.get("name"), 120)
        if not name:
            raise BuiltinToolsError("Which skill should I install?")
        skills = self._module("skills_manager")
        if skills is None:
            self._unavailable(tool)
        return {"installed": skills.install(name)}

    def _do_documents(self, agent, tool, action, args):
        query = _clean(args.get("query"), 300)
        if action == "search" and query:
            super_agents = self._module("super_agents_store")
            if super_agents is not None and hasattr(
                    super_agents, "library_ask"):
                return super_agents.library_ask(query)
        library = self._module("file_library")
        if library is None:
            self._unavailable(tool)
        items = library.list_items(kind="document")
        if query and isinstance(items, dict):
            rows = items.get("items") or []
            needle = query.lower()
            items = {**items, "items": [
                r for r in rows
                if needle in json.dumps(r).lower()]}
        return items

    def _do_credentials(self, agent, tool, action, args):
        vault = self._module("vault_store")
        if vault is None:
            self._unavailable(tool)
        if action == "list":
            # Masked entries only — the vault never returns values.
            return {"entries": vault.list_entries()}
        domain = _clean(args.get("domain"), 300)
        if not domain:
            raise BuiltinToolsError(
                "Which site/domain is the credential for?")
        return vault.agent_request(domain)

    def _do_works(self, agent, tool, action, args):
        import tools as agent_tools
        if action == "list":
            return {"works": agent_tools.list_artifacts(self.sidecar)}
        title = _clean(args.get("title"), 200)
        content = str(args.get("content") or "")
        if not title or not content:
            raise BuiltinToolsError(
                "Give the work a title and content.")
        kind = _clean(args.get("kind"), 20).lower() or "document"
        if kind not in ("code", "document", "table", "chart"):
            raise BuiltinToolsError(
                "Work kind must be code, document, table or chart.")
        return agent_tools.tool_create_artifact(
            self.sidecar, None,
            {"title": title, "kind": kind, "content": content,
             "language": _clean(args.get("language"), 40)})

    def _do_image_generation(self, agent, tool, action, args):
        prompt = _clean(args.get("prompt"), 2000)
        if not prompt:
            raise BuiltinToolsError("Describe the image to generate.")
        employees = self._module("employees_store")
        handle = _clean(args.get("handle"), 120) or (
            agent if agent != DEFAULT_AGENT else "")
        if employees is not None and handle:
            return employees.studio_generate(
                handle, "image", prompt,
                marketing=self._module("marketing_store"))
        raise BuiltinToolsError(
            "Image generation needs an AI employee with a configured "
            "image provider. Pick an employee agent (or pass a "
            "handle) and add an image provider key first — no image "
            "was faked.")

    def _do_video_generation(self, agent, tool, action, args):
        kit = self._module("videokit")
        if kit is None:
            self._unavailable(tool)
        if action == "list":
            return {"projects": kit.list_projects()}
        title = _clean(args.get("title"), 200)
        script = str(args.get("script") or "")
        if not title or not script.strip():
            raise BuiltinToolsError(
                "Give the video a title and a script.")
        return {"project": kit.create_project(title, script)}

    def _employees(self, tool):
        employees = self._module("employees_store")
        if employees is None:
            self._unavailable(tool)
        return employees

    def _do_agent_management(self, agent, tool, action, args):
        employees = self._employees(tool)
        if action == "list":
            return {"employees": employees.list_employees()}
        if action == "task_status":
            code = _clean(args.get("code"), 60)
            if not code:
                raise BuiltinToolsError("Which task code?")
            return {"task": employees.get_task(code)}
        handle = _clean(args.get("handle"), 120)
        prompt = _clean(args.get("prompt"), 4000)
        if not handle or not prompt:
            raise BuiltinToolsError(
                "Pick an employee handle and write the task.")
        return {"task": employees.create_task(handle, prompt)}

    def _do_message(self, agent, tool, action, args):
        super_agents = self._module("super_agents_store")
        if super_agents is None:
            self._unavailable(tool)
        if action == "channels":
            return {"channels": super_agents.list_channels()}
        channel_id = _clean(args.get("channel_id"), 120)
        text = _clean(args.get("text"), 4000)
        if not channel_id or not text:
            raise BuiltinToolsError(
                "Pick a channel and write the message.")
        return super_agents.send_reply(channel_id, text)

    def _office(self, tool):
        office = self._module("office_store")
        if office is None:
            self._unavailable(tool)
        return office

    def _do_goal(self, agent, tool, action, args):
        office = self._office(tool)
        if action == "list":
            return {"goals": office.list_goals()}
        if action == "create":
            title = _clean(args.get("title"), 300)
            if not title:
                raise BuiltinToolsError("Give the goal a title.")
            return {"goal": office.create_goal({"title": title})}
        goal_id = _clean(args.get("goal_id"), 120)
        if not goal_id:
            raise BuiltinToolsError("Which goal?")
        return {"goal": office.complete_goal(goal_id)}

    def _do_task_tools(self, agent, tool, action, args):
        office = self._office(tool)
        if action == "list":
            return {"tasks": office.list_tasks()}
        if action == "create":
            title = _clean(args.get("title"), 300)
            if not title:
                raise BuiltinToolsError("Give the task a title.")
            return {"task": office.create_task({"title": title})}
        task_id = _clean(args.get("task_id"), 120)
        if not task_id:
            raise BuiltinToolsError("Which task?")
        return {"task": office.update_task(
            task_id, {"status": "done"})}

    def _do_canvas(self, agent, tool, action, args):
        multi = self._module("multiagent")
        if multi is None:
            self._unavailable(tool)
        if action == "list":
            return {"workflows": multi.list_workflows()}
        workflow_id = _clean(args.get("workflow_id"), 120)
        if not workflow_id:
            raise BuiltinToolsError("Which canvas workflow?")
        return multi.run_workflow(
            workflow_id, _clean(args.get("input"), 4000))

    def _do_planner(self, agent, tool, action, args):
        planner = self._module("planner_store")
        if planner is None:
            self._unavailable(tool)
        try:
            if action == "overview":
                return planner.overview()
            if action == "search":
                query = _clean(args.get("query"), 300)
                if not query:
                    raise BuiltinToolsError("Search Planner for what?")
                return {"pages": planner.search(query)}
            if action == "page":
                page_id = _clean(args.get("page_id"), 120)
                if not page_id:
                    raise BuiltinToolsError("Which Planner page?")
                page = planner.get(page_id)
                if page.get("kind") == "database":
                    return {"page": page,
                            "database": planner.query_db(page_id)}
                return {"page": page}
            if action == "create_page":
                title = _clean(args.get("title"), 200)
                if not title:
                    raise BuiltinToolsError("Give the page a title.")
                kind = _clean(args.get("kind"), 20).lower() or "page"
                if kind not in ("page", "database"):
                    raise BuiltinToolsError(
                        "Planner kind must be page or database.")
                return {"page": planner.create_page(
                    title, icon="📒", kind=kind)}
            if action == "append":
                page_id = _clean(args.get("page_id"), 120)
                text = _clean(args.get("text"), 4000)
                if not page_id or not text:
                    raise BuiltinToolsError(
                        "Pick a Planner page and write the note.")
                block_type = _clean(args.get("type"), 20).lower()
                if block_type not in ("text", "todo"):
                    block_type = "text"
                block = planner.block_op(
                    page_id, "add",
                    block={"type": block_type, "text": text})
                return {"page_id": page_id, "block": block}
            database_id = _clean(
                args.get("database_id") or args.get("page_id"), 120)
            title = _clean(args.get("title"), 200)
            if not database_id or not title:
                raise BuiltinToolsError(
                    "Pick a Planner database and give the row a title.")
            props = args.get("props")
            return {"row": planner.add_row(
                database_id, title,
                props=props if isinstance(props, dict) else None)}
        except BuiltinToolsError:
            raise
        except Exception as exc:
            raise BuiltinToolsError(f"Planner: {exc}")

    def _do_design_intelligence(self, agent, tool, action, args):
        design = self._module("design_intelligence_store")
        if design is None:
            self._unavailable(tool)
        try:
            if action == "overview":
                return design.overview()
            if action == "search":
                return design.search(
                    _clean(args.get("query"), 500),
                    module=_clean(args.get("module"), 60),
                    visual_style=_clean(args.get("style"), 60))
            if action == "analyze":
                if args.get("url"):
                    return design.analyze_url(
                        _clean(args.get("url"), 1000),
                        approved=True,
                        save_candidate=bool(
                            args.get("save_candidate")),
                        module=_clean(args.get("module"), 60)
                        or "general")
                from design_intelligence import analyze_html
                analysis = analyze_html(
                    str(args.get("html") or "")[:500000])
                out = {"ok": True, "analysis": analysis}
                if args.get("save_candidate"):
                    out["candidate"] = \
                        design.save_analysis_candidate(
                            analysis,
                            module=_clean(args.get("module"), 60)
                            or "general")
                return out
            if action == "strategy":
                return {"strategy": design.strategy(
                    _clean(args.get("request"), 2000),
                    module=_clean(args.get("module"), 60)
                    or "general",
                    style=_clean(args.get("style"), 60)
                    or "modern-saas")}
            if action == "evaluate":
                return {"evaluation": design.evaluate(
                    html=str(args.get("html") or "")[:500000],
                    target=_clean(args.get("target"), 200) or "page",
                    pattern_ids=args.get("pattern_ids")
                    if isinstance(args.get("pattern_ids"), list)
                    else None,
                    outcome=_clean(args.get("outcome"), 30))}
            return {"pattern": design.add_pattern({
                "title": _clean(args.get("title"), 200),
                "guidance": _clean(args.get("guidance"), 4000),
                "module": _clean(args.get("module"), 60)
                or "general",
                "category": _clean(args.get("category"), 30)
                or "learning",
                "status": _clean(args.get("status"), 30)
                or "candidate",
                "quality": args.get("quality", 0.6),
                "source": f"agent:{agent}"})}
        except BuiltinToolsError:
            raise
        except Exception as exc:
            raise BuiltinToolsError(f"Design Intelligence: {exc}")

    def _do_multi_agent_rag(self, agent, tool, action, args):
        rag = self._module("multi_agent_rag_store")
        if rag is None:
            self._unavailable(tool)
        try:
            sources = args.get("sources") \
                if isinstance(args.get("sources"), list) else None
            urls = args.get("urls") \
                if isinstance(args.get("urls"), list) else None
            if action == "overview":
                return rag.overview()
            if action == "plan":
                return {"plan": rag.plan(
                    _clean(args.get("query"), 2000),
                    mode=_clean(args.get("mode"), 20) or "auto",
                    sources=sources, urls=urls)}
            if action == "search":
                return rag.search(
                    _clean(args.get("query"), 2000),
                    sources=sources, urls=urls, approved=True)
            if action == "ask":
                return {"run": rag.ask(
                    _clean(args.get("query"), 2000),
                    mode=_clean(args.get("mode"), 20) or "auto",
                    sources=sources, urls=urls, approved=True)}
            if action == "history":
                return {"runs": rag.history()}
            raise BuiltinToolsError(
                f"Unknown Multi-Agent RAG action: {action}")
        except BuiltinToolsError:
            raise
        except Exception as exc:
            raise BuiltinToolsError(f"Multi-Agent RAG: {exc}")

    def _do_localbotz_agent(self, agent, tool, action, args):
        if action == "status":
            employees = self._module("employees_store")
            team = []
            if employees is not None:
                try:
                    team = employees.list_employees()
                except Exception:
                    team = []
            state = self._state()
            return {"agent": DEFAULT_AGENT, "status": "ready",
                    "employees": len(team),
                    "tools": len(TOOLS),
                    "pending_approvals": len([
                        a for a in state["approvals"]
                        if a.get("status") == "pending"])}
        return self._do_agent_management(
            agent, tool, "assign", args)


def builtin_tools_routes(store, method, path, query, body):
    body = body or {}
    query = query or {}
    if path == "/builtin-tools/list" and method == "GET":
        return 200, store.list_tools(query.get("agent", ""))
    if path == "/builtin-tools/mcp" and method == "GET":
        return 200, {"tools": store.mcp_tools(
            query.get("agent", ""))}
    if path == "/builtin-tools/set" and method == "POST":
        return 200, store.set_agent_tool(
            body.get("agent", ""), body.get("tool", ""), body)
    if path == "/builtin-tools/call" and method == "POST":
        return 200, store.call(
            body.get("agent", ""), body.get("tool", ""),
            body.get("action", ""), body.get("args") or {},
            approved=bool(body.get("approved")))
    if path == "/builtin-tools/test" and method == "POST":
        return 200, store.test_tool(
            body.get("agent", ""), body.get("tool", ""))
    if path == "/builtin-tools/approvals" and method == "GET":
        return 200, {"approvals": store.list_approvals(
            query.get("status", "pending"))}
    if path == "/builtin-tools/decide" and method == "POST":
        return 200, store.decide_approval(
            body.get("approval_id", ""), body.get("decision", ""))
    return None
