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

import copy
import json
import os
import re
import shutil
import tempfile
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
    stamp = time.strftime('%Y%m%d-%H%M%S')
    backup = path.with_name(f"{path.name}.localbotz-backup-{stamp}")
    n = 2
    while backup.exists():  # two writes inside one second
        backup = path.with_name(
            f"{path.name}.localbotz-backup-{stamp}-{n}")
        n += 1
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


# ---------------------------------------------------------------------------
# Any model, any agent — read/rewrite the model an agent will use.
#
# Boundary: this only ever rewrites (a) the model inside LocalBotz's own
# ``localbotz-hub`` connection entry, or (b) a plain top-level ``model``
# field the user explicitly picked a new value for. Auth/token/login
# fields are never read for value, never rewritten: for JSON the result
# is verified to differ from the original config in the model field
# only before anything is written. Official API keys + local models
# only — no consumer-subscription pooling or credential reuse.
# ---------------------------------------------------------------------------

_MODEL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._\-/:@+]{0,199}$")


def _validate_model(model) -> str:
    model = str(model or "").strip()
    if not _MODEL_RE.match(model):
        raise ValueError(
            "Pick a model id (letters, numbers and . _ - / : @ + only).")
    return model


def _normalize_available(available) -> list[dict]:
    """Caller-supplied choices: hub aliases/groups/models.

    Accepts a list of strings or dicts ({id|alias|model|name, label?,
    group?}), or a dict {aliases: [...], groups: [...], models: [...]}.
    Returns [{id, label, group?}] de-duplicated, order preserved.
    """
    items: list = []
    if isinstance(available, dict):
        for key in ("aliases", "groups", "models"):
            value = available.get(key)
            if isinstance(value, list):
                for entry in value:
                    if isinstance(entry, dict) and not entry.get("group"):
                        entry = {**entry, "group": key.rstrip("s")}
                    items.append(entry)
    elif isinstance(available, (list, tuple)):
        items = list(available)
    out, seen = [], set()
    for entry in items:
        if isinstance(entry, dict):
            mid = (entry.get("id") or entry.get("alias")
                   or entry.get("model") or entry.get("name"))
            label = entry.get("label") or entry.get("name") or mid
            group = entry.get("group")
        else:
            mid = label = entry
            group = None
        mid = str(mid or "").strip()
        if not mid or mid in seen:
            continue
        seen.add(mid)
        row = {"id": mid, "label": str(label or mid)}
        if group:
            row["group"] = str(group)
        out.append(row)
    return out


def _resolve_config(agent_id: str, config_path=None):
    """(tool, Path|None, format|None). config_path overrides the tool's
    default location (user-picked file / tests); format then comes
    from the file suffix."""
    tool = _tool(agent_id)
    if config_path:
        path = Path(config_path).expanduser()
        suffix = path.suffix.lower()
        fmt = ("toml" if suffix == ".toml"
               else "yaml" if suffix in (".yaml", ".yml")
               else "json")
        return tool, path, fmt
    return tool, _config_path(tool), tool["format"]


def _strip_hub_prefix(value):
    if isinstance(value, str) and value.startswith(f"{MARKER}/"):
        return value[len(MARKER) + 1:]
    return value


# --- JSON model location ---------------------------------------------------
# A located target is (field_label, getter, setter) over the parsed dict.
# setter(cfg, stored_value) mutates a copy; previous may be None when the
# hub entry exists but carries no model yet (setter then adds it).

def _json_model_target(tool_id: str, cfg: dict):
    provider = cfg.get("provider")
    hub = provider.get(MARKER) if isinstance(provider, dict) else None
    if isinstance(hub, dict) and isinstance(hub.get("models"), dict) \
            and (hub["models"] or not isinstance(cfg.get("model"), str)):
        models = hub["models"]  # OpenCode: models is {model_id: {...}}
        previous = next(iter(models), None)

        def set_opencode(c, value):
            m = c["provider"][MARKER].setdefault("models", {})
            entry = m.pop(previous, {"name": f"LocalBotz {value}"}) \
                if previous else {"name": f"LocalBotz {value}"}
            m.clear()
            m[value] = entry
        return (f"provider.{MARKER}.models", previous, set_opencode)

    for container_key in ("providers", None):  # Pi/Oh My Pi, OpenClaw
        if container_key:
            container = cfg.get(container_key)
        else:
            container = (cfg.get("models") or {}).get("providers") \
                if isinstance(cfg.get("models"), dict) else None
        hub = container.get(MARKER) if isinstance(container, dict) \
            else None
        if isinstance(hub, dict):
            models = hub.get("models")
            previous = None
            if isinstance(models, list) and models \
                    and isinstance(models[0], dict):
                previous = models[0].get("id")
            label = (f"{container_key}.{MARKER}.models[0].id"
                     if container_key
                     else f"models.providers.{MARKER}.models[0].id")

            def set_list_model(c, value, _key=container_key):
                cont = c[_key] if _key else c["models"]["providers"]
                entry = cont[MARKER]
                models = entry.get("models")
                if isinstance(models, list) and models \
                        and isinstance(models[0], dict):
                    models[0]["id"] = value
                else:
                    entry["models"] = [{"id": value,
                                        "name": f"LocalBotz {value}"}]
            return label, previous, set_list_model

    if isinstance(cfg.get("model"), str):
        def set_top(c, value):
            c["model"] = value
        return "model", cfg["model"], set_top
    for key in ("default_model", "model_name"):
        if isinstance(cfg.get(key), str):
            def set_key(c, value, _key=key):
                c[_key] = value
            return key, cfg[key], set_key
    model_obj = cfg.get("model")
    if isinstance(model_obj, dict):
        for key in ("id", "name"):
            if isinstance(model_obj.get(key), str):
                def set_obj(c, value, _key=key):
                    c["model"][_key] = value
                return f"model.{key}", model_obj[key], set_obj
    agent_obj = cfg.get("agent")
    if isinstance(agent_obj, dict) and isinstance(agent_obj.get("model"), str):
        def set_agent(c, value):
            c["agent"]["model"] = value
        return "agent.model", agent_obj["model"], set_agent
    return None


def _stored_value(tool_id: str, field: str, previous, model: str,
                  cfg: dict) -> str:
    """What actually goes in the file. OpenCode's top-level model is
    ``provider/model``: when the hub entry exists (or the old value
    already pointed at the hub) store ``localbotz-hub/<model>``."""
    if field == "model" and tool_id == "opencode":
        provider = cfg.get("provider")
        hub_present = isinstance(provider, dict) and MARKER in provider
        if hub_present or (isinstance(previous, str)
                           and previous.startswith(f"{MARKER}/")):
            return f"{MARKER}/{model}" \
                if not model.startswith(f"{MARKER}/") else model
    return model


def _detect_indent(text: str) -> int:
    for line in text.splitlines():
        m = re.match(r"^(\s+)\S", line)
        if m:
            return len(m.group(1).expandtabs(4))
    return 2


def _json_targeted_replace(text: str, field: str, previous,
                           stored: str) -> str | None:
    """Replace only the model value string in the raw text, preserving
    formatting/comments (JSONC). Returns None when no safe single
    occurrence is found; the caller verifies the parsed result."""
    if previous is None:
        return None
    prev_q, new_q = json.dumps(previous), json.dumps(stored)
    if field.endswith(".models") and MARKER in field:
        # OpenCode hub models key: first "<previous>" after the marker.
        start = text.find(json.dumps(MARKER))
        if start < 0:
            return None
        idx = text.find(prev_q, start)
        return None if idx < 0 else text[:idx] + new_q + text[idx + len(prev_q):]
    if MARKER in field and field.endswith("models[0].id"):
        start = text.find(json.dumps(MARKER))
        if start < 0:
            return None
        m = re.search(r'"id"\s*:\s*' + re.escape(prev_q), text[start:])
        if not m:
            return None
        idx = start + m.start() + m.group(0).rfind(prev_q)
        return text[:idx] + new_q + text[idx + len(prev_q):]
    key = field.rsplit(".", 1)[-1]
    pattern = re.compile(
        r'(?m)^([ \t]*)(' + re.escape(json.dumps(key))
        + r'\s*:\s*)' + re.escape(prev_q))
    matches = list(pattern.finditer(text))
    if not matches:
        return None
    # Top-level fields sit at the shallowest indent; take the first of
    # those. The caller parses and diffs, so a wrong pick falls back.
    shallowest = min(len(m.group(1)) for m in matches)
    m = next(m for m in matches if len(m.group(1)) == shallowest)
    return text[:m.start()] + m.group(1) + m.group(2) + new_q \
        + text[m.end():]


def _parse_json_maybe_jsonc(text: str):
    """json.loads, tolerating JSONC comments/trailing commas (some
    tools, e.g. OpenCode, write those). Raises ValueError."""
    try:
        return json.loads(text or "{}")
    except Exception:
        pass
    out, i, in_string = [], 0, False
    while i < len(text):
        ch = text[i]
        if in_string:
            out.append(ch)
            if ch == "\\" and i + 1 < len(text):
                out.append(text[i + 1])
                i += 2
                continue
            if ch == '"':
                in_string = False
            i += 1
        elif ch == '"':
            in_string = True
            out.append(ch)
            i += 1
        elif text.startswith("//", i):
            end = text.find("\n", i)
            i = len(text) if end < 0 else end
        elif text.startswith("/*", i):
            end = text.find("*/", i + 2)
            if end < 0:
                raise ValueError("unterminated comment")
            i = end + 2
        else:
            out.append(ch)
            i += 1
    cleaned = re.sub(r",(\s*[}\]])", r"\1", "".join(out))
    return json.loads(cleaned or "{}")


def _read_json_config(path: Path):
    text = path.read_text(encoding="utf-8")
    try:
        cfg = _parse_json_maybe_jsonc(text)
    except Exception:
        raise ValueError(
            f"{path} is not valid JSON — fix it or move it aside; "
            "LocalBotz did not change it.")
    if not isinstance(cfg, dict):
        raise ValueError(f"{path} must contain a JSON object.")
    return text, cfg


# --- TOML / YAML-ish model location ----------------------------------------

def _toml_model_line(lines: list[str]):
    """(index, previous) of the top-level ``model = "..."`` line
    (before any [section]), else (None, None)."""
    for i, line in enumerate(lines):
        if re.match(r"\s*\[", line):
            break
        m = re.match(r"""\s*model\s*=\s*(["'])(.*?)\1""", line)
        if m:
            return i, m.group(2)
    return None, None


def _yaml_model_line(lines: list[str]):
    for i, line in enumerate(lines):
        m = re.match(r"""^(\s*)model\s*:\s*(["']?)([^"'\s#]+)\2\s*(#.*)?$""",
                     line)
        if m:
            return i, m.group(3)
    return None, None


def _atomic_write(path: Path, text: str) -> None:
    fd, tmp = tempfile.mkstemp(dir=str(path.parent),
                               prefix=f".{path.name}.localbotz-",
                               suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(text)
            fh.flush()
            os.fsync(fh.fileno())
        try:
            shutil.copymode(path, tmp)
        except Exception:
            pass
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _not_found(tool: dict, path) -> ValueError:
    return ValueError(
        f"No model field found in {tool['name']}'s config ({path}). "
        f"Connect {tool['name']} to the Hub first (Connections page), "
        "then pick a model here.")


def list_agent_models(agent_id: str, available=None,
                      config_path=None) -> dict:
    """Current model for an agent + the caller's available choices.

    ``available`` is supplied by the caller (hub aliases/groups/models:
    list of ids/dicts or {aliases, groups, models}); this never invents
    choices or reads any tool's credentials. ``config_path`` overrides
    the agent's default config location.
    """
    tool, path, fmt = _resolve_config(agent_id, config_path)
    choices = _normalize_available(available)
    result = {
        "agent": agent_id, "name": tool["name"],
        "config_path": str(path) if path else None,
        "config_exists": bool(path and path.exists()),
        "format": fmt, "connected": False,
        "current_model": None, "stored_model": None,
        "model_field": None, "can_set": False,
        "available": choices,
        "note": tool["note"],
    }
    if not path:
        result["note"] = ("The generic entry has no config file — paste "
                          "the Hub base URL and pick the model in your "
                          "tool itself.")
        return result
    if not path.exists():
        result["note"] = (f"{tool['name']} config not found at {path} — "
                          "install it or connect it to the Hub first.")
        return result
    text = path.read_text(encoding="utf-8", errors="ignore")
    result["connected"] = MARKER in text
    if fmt == "json":
        _, cfg = _read_json_config(path)
        target = _json_model_target(agent_id, cfg)
        if target:
            field, previous, _ = target
            result.update(model_field=field, can_set=True,
                          stored_model=previous,
                          current_model=_strip_hub_prefix(previous))
    elif fmt == "toml":
        idx, previous = _toml_model_line(text.splitlines())
        if idx is not None:
            result.update(model_field="model", can_set=True,
                          stored_model=previous, current_model=previous)
        elif result["connected"]:
            result.update(model_field="model", can_set=True)
    elif fmt == "yaml":
        idx, previous = _yaml_model_line(text.splitlines())
        if idx is not None:
            result.update(model_field="model", can_set=True,
                          stored_model=previous, current_model=previous)
    if not result["can_set"]:
        result["note"] = str(_not_found(tool, path))
    return result


def set_agent_model(agent_id: str, model: str,
                    config_path=None) -> dict:
    """Set the model an agent uses, rewriting only its model field /
    ``localbotz-hub`` entry model. Timestamped backup first, atomic
    replace, formatting/comments preserved where feasible, auth/token
    fields untouched. Plain ValueError when the agent/config/model
    field is missing (connect first)."""
    model = _validate_model(model)
    tool, path, fmt = _resolve_config(agent_id, config_path)
    if not path:
        raise ValueError(
            "The generic entry has no config file to rewrite — pick "
            "the model inside your tool, using the Hub base URL.")
    if not path.exists():
        raise ValueError(
            f"{tool['name']} config not found at {path}. Install "
            f"{tool['name']} or connect it to the Hub first "
            "(Connections page), then pick a model.")

    if fmt == "json":
        text, cfg = _read_json_config(path)
        target = _json_model_target(agent_id, cfg)
        if not target:
            raise _not_found(tool, path)
        field, previous, setter = target
        stored = _stored_value(agent_id, field, previous, model, cfg)
        expected = copy.deepcopy(cfg)
        setter(expected, stored)
        new_text = _json_targeted_replace(text, field, previous, stored)
        if new_text is not None:
            try:
                # Safety: targeted edit must change the model field
                # and nothing else (auth fields included).
                if _parse_json_maybe_jsonc(new_text) != expected:
                    new_text = None
            except Exception:
                new_text = None
        if new_text is None:
            new_text = json.dumps(expected, indent=_detect_indent(text)) \
                + "\n"
    elif fmt in ("toml", "yaml"):
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines(keepends=True)
        bare = [ln.rstrip("\r\n") for ln in lines]
        finder = _toml_model_line if fmt == "toml" else _yaml_model_line
        idx, previous = finder(bare)
        field, stored = "model", model
        if idx is None:
            if fmt == "toml" and MARKER in text:
                # Connected to the Hub but no model line yet: add the
                # model field at the top (still only the model field).
                lines.insert(0, f'model = "{model}"\n')
                new_text = "".join(lines)
            else:
                raise _not_found(tool, path)
        elif fmt == "toml":
            lines[idx] = re.sub(
                r"""^(\s*model\s*=\s*)(["']).*?\2""",
                lambda m: f"{m.group(1)}{m.group(2)}{model}{m.group(2)}",
                lines[idx], count=1)
            new_text = "".join(lines)
        else:
            lines[idx] = re.sub(
                r"""^(\s*model\s*:\s*)(["']?)[^"'\s#]+\2""",
                lambda m: f"{m.group(1)}{m.group(2)}{model}{m.group(2)}",
                lines[idx], count=1)
            new_text = "".join(lines)
    else:  # pragma: no cover - _resolve_config bounds fmt
        raise ValueError(f"Unsupported config format '{fmt}'.")

    backup = _backup(path)
    _atomic_write(path, new_text)
    return {
        "ok": True, "agent": agent_id, "model": model,
        "stored_model": stored,
        "previous": _strip_hub_prefix(previous),
        "previous_stored": previous,
        "backup_path": backup, "config_path": str(path),
        "format": fmt, "model_field": field,
    }
