"""Connections — one-click connect coding agents to Creator Hub.

Detects installed tools (PATH + config dirs), and on explicit user
click writes that tool's config to point at the Creator Hub local
OpenAI-compatible API with a dedicated agent hub key, plus an MCP
server entry where the tool supports MCP. Every write is preceded
by a timestamped backup; disconnect removes only our entries.

Never touches a tool's own login credentials/subscriptions — the
only secret written is the LocalBotz hub key the user just created.
Install links are the tools' official sites.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from pathlib import Path

MARKER = "localbotz-hub"


def _home() -> Path:
    return Path(os.environ.get("LOCALBOTZ_CONNECTIONS_HOME") or Path.home())


def _mcp_entry(hub_url: str, hub_key: str, mcp_path: str) -> dict:
    return {
        "command": "node",
        "args": [mcp_path],
        "env": {"CREATOR_HUB_URL": hub_url, "CREATOR_HUB_KEY": hub_key},
    }


# Each tool: detect commands/configs, config file (relative to home),
# format, and apply/remove functions over parsed config.
# apply(cfg, hub_url, hub_key, alias, mcp_path) -> cfg (mutated copy)
# remove(cfg) -> cfg with only our entries stripped.

def _json_mcp_apply(key="mcpServers"):
    def apply(cfg, hub_url, hub_key, alias, mcp_path):
        cfg.setdefault(key, {})[MARKER] = _mcp_entry(hub_url, hub_key, mcp_path)
        return cfg
    return apply


def _json_mcp_remove(key="mcpServers"):
    def remove(cfg):
        if isinstance(cfg.get(key), dict):
            cfg[key].pop(MARKER, None)
        return cfg
    return remove


def _opencode_apply(cfg, hub_url, hub_key, alias, mcp_path):
    cfg.setdefault("provider", {})[MARKER] = {
        "npm": "@ai-sdk/openai-compatible",
        "name": "LocalBotz Creator Hub",
        "options": {"baseURL": f"{hub_url}/v1", "apiKey": hub_key},
        "models": {alias: {"name": f"LocalBotz {alias}"}},
    }
    cfg.setdefault("mcp", {})[MARKER] = {
        "type": "local", "enabled": True,
        "command": ["node", mcp_path],
        "environment": {"CREATOR_HUB_URL": hub_url,
                        "CREATOR_HUB_KEY": hub_key},
    }
    return cfg


def _opencode_remove(cfg):
    if isinstance(cfg.get("provider"), dict):
        cfg["provider"].pop(MARKER, None)
    if isinstance(cfg.get("mcp"), dict):
        cfg["mcp"].pop(MARKER, None)
    return cfg


def _pi_apply(cfg, hub_url, hub_key, alias, mcp_path):
    cfg.setdefault("providers", {})[MARKER] = {
        "baseUrl": f"{hub_url}/v1", "apiKey": hub_key,
        "api": "openai-completions",
        "models": [{"id": alias, "name": f"LocalBotz {alias}"}],
    }
    return cfg


def _pi_remove(cfg):
    if isinstance(cfg.get("providers"), dict):
        cfg["providers"].pop(MARKER, None)
    return cfg


def _openclaw_apply(cfg, hub_url, hub_key, alias, mcp_path):
    models = cfg.setdefault("models", {})
    models.setdefault("providers", {})[MARKER] = {
        "baseUrl": f"{hub_url}/v1", "apiKey": hub_key,
        "api": "openai-completions",
        "models": [{"id": alias, "name": f"LocalBotz {alias}"}],
    }
    return cfg


def _openclaw_remove(cfg):
    providers = (cfg.get("models") or {}).get("providers")
    if isinstance(providers, dict):
        providers.pop(MARKER, None)
    return cfg


def _codex_apply(text, hub_url, hub_key, alias, mcp_path):
    text = _codex_remove(text)
    block = (
        f"\n# --- {MARKER} (added by LocalBotz; safe to delete) ---\n"
        f"[model_providers.{MARKER}]\n"
        f'name = "LocalBotz Creator Hub"\n'
        f'base_url = "{hub_url}/v1"\n'
        f'env_key = "LOCALBOTZ_HUB_KEY"\n'
        f'wire_api = "chat"\n'
        f"[mcp_servers.{MARKER}]\n"
        f'command = "node"\n'
        f'args = ["{mcp_path}"]\n'
        f"[mcp_servers.{MARKER}.env]\n"
        f'CREATOR_HUB_URL = "{hub_url}"\n'
        f'CREATOR_HUB_KEY = "{hub_key}"\n'
        f"# --- end {MARKER} ---\n"
    )
    return text.rstrip() + "\n" + block


def _codex_remove(text):
    return re.sub(
        rf"\n?# --- {MARKER}.*?# --- end {MARKER} ---\n?",
        "\n", text or "", flags=re.DOTALL)


TOOLS = [
    {"id": "pi", "name": "Pi", "commands": ["pi"],
     "config": ".pi/agent/models.json", "format": "json",
     "apply": _pi_apply, "remove": _pi_remove, "mcp": False,
     "install_url": "https://github.com/earendil-works/pi",
     "note": "OpenAI-compatible provider entry in Pi models.json."},
    {"id": "opencode", "name": "OpenCode", "commands": ["opencode"],
     "config": ".config/opencode/opencode.json", "format": "json",
     "apply": _opencode_apply, "remove": _opencode_remove, "mcp": True,
     "install_url": "https://opencode.ai",
     "note": "Provider + MCP entry in opencode.json."},
    {"id": "hermes", "name": "Hermes", "commands": ["hermes"],
     "config": ".hermes/config.json", "format": "json",
     "apply": _json_mcp_apply(), "remove": _json_mcp_remove(), "mcp": True,
     "install_url": "https://github.com/NousResearch/hermes-agent",
     "note": "MCP entry; set its model provider to the Hub URL shown after connecting."},
    {"id": "openclaw", "name": "OpenClaw", "commands": ["openclaw"],
     "config": ".openclaw/openclaw.json", "format": "json",
     "apply": _openclaw_apply, "remove": _openclaw_remove, "mcp": False,
     "install_url": "https://openclaw.ai",
     "note": "Model provider entry in openclaw.json."},
    {"id": "codex", "name": "Codex", "commands": ["codex"],
     "config": ".codex/config.toml", "format": "toml",
     "apply": _codex_apply, "remove": _codex_remove, "mcp": True,
     "install_url": "https://developers.openai.com/codex",
     "note": "Provider + MCP block in config.toml. Set LOCALBOTZ_HUB_KEY in your shell to the key shown."},
    {"id": "claude-code", "name": "Claude Code", "commands": ["claude"],
     "config": ".claude.json", "format": "json",
     "apply": _json_mcp_apply(), "remove": _json_mcp_remove(), "mcp": True,
     "install_url": "https://claude.com/product/claude-code",
     "note": "MCP entry only — Claude Code keeps its own Anthropic login; Hub tools appear inside it."},
    {"id": "oh-my-pi", "name": "Oh My Pi", "commands": ["omp", "oh-my-pi"],
     "config": ".pi/agent/models.json", "format": "json",
     "apply": _pi_apply, "remove": _pi_remove, "mcp": False,
     "install_url": "https://github.com/can1357/oh-my-pi",
     "note": "Shares Pi's models.json provider entry."},
    {"id": "cline", "name": "Cline", "commands": [],
     "config": ".config/Code/User/globalStorage/saoudrizwan.claude-dev/settings/cline_mcp_settings.json",
     "format": "json",
     "apply": _json_mcp_apply(), "remove": _json_mcp_remove(), "mcp": True,
     "install_url": "https://cline.bot",
     "note": "MCP entry in Cline settings; pick OpenAI Compatible in Cline with the Hub URL/key shown."},
    {"id": "generic", "name": "Generic OpenAI-compatible / MCP",
     "commands": [], "config": None, "format": None,
     "apply": None, "remove": None, "mcp": True,
     "install_url": "",
     "note": "Any tool that takes a base URL + API key, or an MCP server command."},
]


def _tool(tool_id: str) -> dict:
    for t in TOOLS:
        if t["id"] == tool_id:
            return t
    raise ValueError(f"Unknown tool '{tool_id}'.")


def _config_path(tool: dict) -> Path | None:
    return _home() / tool["config"] if tool["config"] else None


def _is_connected(tool: dict) -> bool:
    path = _config_path(tool)
    if not path or not path.exists():
        return False
    try:
        return MARKER in path.read_text(encoding="utf-8", errors="ignore")
    except Exception:
        return False


def detect_tools(which=shutil.which) -> list[dict]:
    out = []
    for tool in TOOLS:
        found_cmd = next((c for c in tool["commands"] if which(c)), None)
        path = _config_path(tool)
        config_exists = bool(path and path.exists())
        installed = bool(found_cmd) or config_exists or tool["id"] == "generic"
        connected = _is_connected(tool)
        out.append({
            "id": tool["id"], "name": tool["name"],
            "installed": installed,
            "status": ("connected" if connected
                       else "not_connected" if installed
                       else "not_installed"),
            "command": found_cmd,
            "config_path": str(path) if path else None,
            "config_exists": config_exists,
            "mcp": tool["mcp"], "note": tool["note"],
            "install_url": tool["install_url"],
        })
    return out


def preview(tool_id: str, hub_url: str, alias: str) -> dict:
    """What Connect will change — shown before the user confirms.
    Never includes the hub key (it is created at connect time)."""
    tool = _tool(tool_id)
    path = _config_path(tool)
    return {
        "tool": tool["name"],
        "config_path": str(path) if path else None,
        "changes": [
            f"Add '{MARKER}' provider pointing to {hub_url}/v1 (model {alias})"
            if tool["id"] not in ("claude-code", "cline", "hermes")
            else f"Add '{MARKER}' MCP server (Creator Hub tools)",
            "Create a dedicated agent hub key (role: coder) and store it in that config",
            (f"Back up the current config first "
             f"({path.name}.localbotz-backup-<time>)" if path
             else "No config file is written for the generic entry"),
            "Your existing settings and logins are not touched",
        ],
    }


def _backup(path: Path) -> str | None:
    if not path.exists():
        return None
    backup = path.with_name(
        f"{path.name}.localbotz-backup-{time.strftime('%Y%m%d-%H%M%S')}")
    backup.write_bytes(path.read_bytes())
    return str(backup)


def connect(tool_id: str, hub_url: str, hub_key: str, alias: str,
            mcp_path: str) -> dict:
    tool = _tool(tool_id)
    if tool["id"] == "generic":
        return {"ok": True, "tool": tool_id, "config_path": None,
                "base_url": f"{hub_url}/v1", "model": alias,
                "mcp_command": f"node {mcp_path}",
                "note": "Paste the base URL + hub key into your tool."}
    path = _config_path(tool)
    backup = _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    if tool["format"] == "toml":
        current = path.read_text(encoding="utf-8") if path.exists() else ""
        path.write_text(tool["apply"](current, hub_url, hub_key, alias,
                                      mcp_path), encoding="utf-8")
    else:
        cfg = {}
        if path.exists():
            try:
                cfg = json.loads(path.read_text(encoding="utf-8") or "{}")
            except Exception:
                raise ValueError(
                    f"{path} is not valid JSON — fix it or move it aside; "
                    "LocalBotz did not change it.")
            if not isinstance(cfg, dict):
                raise ValueError(f"{path} must contain a JSON object.")
        cfg = tool["apply"](cfg, hub_url, hub_key, alias, mcp_path)
        path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "tool": tool_id, "config_path": str(path),
            "backup": backup, "base_url": f"{hub_url}/v1", "model": alias}


def disconnect(tool_id: str) -> dict:
    tool = _tool(tool_id)
    if tool["id"] == "generic":
        return {"ok": True, "tool": tool_id,
                "note": "Remove the base URL/key from your tool; disable "
                        "its hub key in the Hub dashboard."}
    path = _config_path(tool)
    if not path.exists():
        return {"ok": True, "tool": tool_id, "removed": False}
    backup = _backup(path)
    if tool["format"] == "toml":
        path.write_text(tool["remove"](path.read_text(encoding="utf-8")),
                        encoding="utf-8")
    else:
        try:
            cfg = json.loads(path.read_text(encoding="utf-8") or "{}")
        except Exception:
            raise ValueError(f"{path} is not valid JSON; not changed.")
        cfg = tool["remove"](cfg if isinstance(cfg, dict) else {})
        path.write_text(json.dumps(cfg, indent=2) + "\n", encoding="utf-8")
    return {"ok": True, "tool": tool_id, "removed": True,
            "config_path": str(path), "backup": backup,
            "note": "Also disable this tool's hub key in the Hub dashboard."}
