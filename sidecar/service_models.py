"""Service models — which model does which job inside LocalBotz.

Four roles, following the Settings > Service model pattern:

- **Main model** — quality-sensitive tasks such as writing and
  reasoning. Also drives the hub's ``hub-quality`` alias.
- **Flash model** — frequent tasks such as naming, translation,
  compression and memory. Drives ``hub-fast`` and ``hub-cheap``.
- **Acceptance model** — task and goal acceptance. It reads
  screenshot evidence, so only vision models are offered.
- **Memory embedding model** — embeds memories for semantic search
  (not used for files or knowledge bases). Synced into Agent Memory
  and served through the hub's ``/v1/embeddings`` route.

A model value is either a hub alias (``hub-quality`` …), a direct
route ``<providerId>:<model>`` for a configured hub provider
(including local Ollama / LM Studio / Magnitude / LocalBotz Engine
providers), or ``""`` (off / not set). Advanced per-task overrides
can follow Main, follow Flash, be off, or name a specific model.

Config lives in sidecar settings under ``serviceModels`` so it
survives restarts and rides along in encrypted backups. Saving
pushes the role routes into the hub aliases (best effort — the hub
may be stopped in dev; the saved config still applies next launch
via :func:`apply_to_hub`).
"""

from __future__ import annotations

import json
import re

SETTINGS_KEY = "serviceModels"

ROLES = (
    {"id": "main", "label": "Main model",
     "hint": "Quality-sensitive tasks such as writing and reasoning",
     "alias": "hub-quality"},
    {"id": "flash", "label": "Flash model",
     "hint": "Frequent tasks such as naming, translation, "
             "compression and memory",
     "alias": "hub-fast"},
    {"id": "acceptance", "label": "Acceptance model",
     "hint": "Task and goal acceptance. It reads screenshot "
             "evidence, so only vision models are listed",
     "alias": "hub-acceptance"},
    {"id": "embedding", "label": "Memory embedding model",
     "hint": "Embeds memories for semantic search. Not used for "
             "files or knowledge bases",
     "alias": "hub-embedding"},
)

# Per-task defaults. Advanced overrides may re-point any of these.
# ``active`` is honest wiring status: only tasks with a real call site
# that routes through chat_for_task are active. The rest are saved
# preferences for when a call site exists — the UI must say
# "not yet active" for them instead of implying they already steer
# the app (chat/coding/research use their own explicit model pickers,
# which an override must not silently trump).
TASKS = (
    {"id": "writing", "label": "Writing", "role": "main",
     "active": True,
     "used_by": "Office draft and rewrite actions"},
    {"id": "reasoning", "label": "Reasoning", "role": "main",
     "active": False,
     "used_by": "Not yet active — chat uses the model you pick "
                "in the composer"},
    {"id": "coding", "label": "Coding", "role": "main",
     "active": False,
     "used_by": "Not yet active — Coding Agent uses its own "
                "model picker"},
    {"id": "research", "label": "Research", "role": "main",
     "active": False,
     "used_by": "Not yet active — research agents use the model "
                "set on the agent/employee"},
    {"id": "planning", "label": "Planning", "role": "main",
     "active": True,
     "used_by": "Browser Agent step planning"},
    {"id": "naming", "label": "Naming / titles", "role": "flash",
     "active": False,
     "used_by": "Not yet active — no automatic title/naming "
                "call site yet"},
    {"id": "translation", "label": "Translation", "role": "flash",
     "active": False,
     "used_by": "Not yet active — no built-in translation "
                "call site yet"},
    {"id": "compression", "label": "Compression", "role": "flash",
     "active": False,
     "used_by": "Not yet active — no context-compression "
                "call site yet"},
    {"id": "memory_extraction", "label": "Memory extraction",
     "role": "flash", "active": True,
     "used_by": "Agent Memory auto-capture"},
    {"id": "summarization", "label": "Summarization", "role": "flash",
     "active": True,
     "used_by": "Office summarize/clean and Browser Agent "
                "page summaries"},
    {"id": "classification", "label": "Classification", "role": "flash",
     "active": True,
     "used_by": "Life Tracking quick-log parsing"},
)

TASK_IDS = tuple(t["id"] for t in TASKS)
OVERRIDE_MODES = ("follow-main", "follow-flash", "off", "specific")

HUB_ALIASES = ("hub-cheap", "hub-fast", "hub-quality",
               "hub-acceptance", "hub-embedding")

_VISION_HINTS = (
    "vision", "vl", "gpt-4o", "gpt-4.1", "gpt-5", "gemini",
    "claude", "llava", "moondream", "qwen2-vl", "qwen2.5-vl",
    "qwen3-vl", "pixtral", "llama-3.2-vision", "llama-4",
    "minicpm-v", "internvl", "glm-4v", "kimi-vl", "mllama",
    "bakllava", "cogvlm", "deepseek-vl", "grok-4", "grok-2-vision",
)
_EMBEDDING_HINTS = (
    "embedding", "embed", "text-embedding", "voyage", "bge-",
    "e5-", "nomic-embed", "mxbai-embed", "all-minilm", "gte-",
    "jina-embeddings", "snowflake-arctic-embed",
)
# Names that look vision-ish by family but are text-only variants.
_VISION_EXCLUDES = ("embedding", "embed", "whisper", "tts",
                    "dall-e", "imagen", "stable-diffusion")


def default_config() -> dict:
    return {
        "main": "hub-quality",
        "flash": "hub-fast",
        "acceptance": "hub-quality",
        "embedding": "",
        "overrides": {},
    }


def _clean_model(value) -> str:
    return str(value or "").strip()[:300]


def clean_config(patch, base=None) -> dict:
    """Validate a (partial) config patch over ``base``."""
    out = {**default_config(), **(base or {})}
    out["overrides"] = dict(out.get("overrides") or {})
    if not isinstance(patch, dict):
        return out
    for role in ("main", "flash", "acceptance", "embedding"):
        if role in patch:
            out[role] = _clean_model(patch[role])
    if isinstance(patch.get("overrides"), dict):
        for task, override in patch["overrides"].items():
            if task not in TASK_IDS:
                continue
            if override is None:
                out["overrides"].pop(task, None)
                continue
            if not isinstance(override, dict):
                continue
            mode = str(override.get("mode") or "").strip()
            if mode not in OVERRIDE_MODES:
                continue
            entry = {"mode": mode}
            if mode == "specific":
                model = _clean_model(override.get("model"))
                if not model:
                    continue
                entry["model"] = model
            out["overrides"][task] = entry
    return out


def get_config(sidecar) -> dict:
    try:
        stored = sidecar.get_settings().get(SETTINGS_KEY)
    except Exception:
        stored = None
    return clean_config(stored if isinstance(stored, dict) else {})


def save_config(sidecar, patch) -> dict:
    config = clean_config(patch, base=get_config(sidecar))
    sidecar.put_settings({SETTINGS_KEY: config})
    return config


def model_name(value: str) -> str:
    """Bare model id from a route value (``prov_x:gpt-5`` -> gpt-5)."""
    value = _clean_model(value)
    if value in HUB_ALIASES or ":" not in value:
        return value
    return value.split(":", 1)[1]


def is_vision_model(value: str) -> bool:
    """Heuristic vision capability from the model id.

    Hub aliases are allowed (the alias route decides; the UI labels
    them as following your alias routing). Known text-only families
    (embeddings, whisper, image generation) are excluded.
    """
    value = _clean_model(value)
    if not value:
        return False
    if value in HUB_ALIASES:
        return True
    name = model_name(value).lower()
    if any(hint in name for hint in _VISION_EXCLUDES):
        return False
    return any(hint in name for hint in _VISION_HINTS)


def is_embedding_model(value: str) -> bool:
    value = _clean_model(value)
    if not value:
        return False
    if value == "hub-embedding":
        return True
    name = model_name(value).lower()
    return any(hint in name for hint in _EMBEDDING_HINTS)


def filter_for_role(catalog: list[dict], role: str) -> list[dict]:
    """Catalog entries offerable for a role.

    Acceptance lists vision models only; embedding lists embedding
    models only; main/flash list chat models (embeddings excluded).
    """
    out = []
    for entry in catalog or []:
        value = _clean_model(entry.get("value"))
        if not value:
            continue
        if role == "acceptance" and not is_vision_model(value):
            continue
        if role == "embedding" and not is_embedding_model(value):
            continue
        if role in ("main", "flash") and is_embedding_model(value) \
                and value not in HUB_ALIASES:
            continue
        out.append(entry)
    return out


def _score(name: str, hints) -> int:
    return sum(10 - i for i, hint in enumerate(hints) if hint in name)


def recommend(catalog: list[dict], role: str) -> str:
    """System-recommended pick for a role from the live catalog."""
    candidates = filter_for_role(catalog, role)
    # Prefer concrete provider models over bare aliases when present.
    concrete = [c for c in candidates
                if _clean_model(c.get("value")) not in HUB_ALIASES]
    pool = concrete or candidates
    if not pool:
        return ""
    hints = {
        "main": ("opus", "gpt-5", "pro", "sonnet", "large", "70b",
                 "32b", "max", "ultra"),
        "flash": ("flash", "mini", "haiku", "luna", "nano", "small",
                  "lite", "fast", "8b", "4b"),
        "acceptance": ("flash", "mini", "haiku", "vision", "vl",
                       "gemini", "gpt-4o", "claude"),
        "embedding": ("text-embedding-3-small", "voyage", "nomic",
                      "bge", "embedding"),
    }.get(role, ())
    best = max(pool, key=lambda c: _score(
        model_name(_clean_model(c.get("value"))).lower(), hints))
    return _clean_model(best.get("value"))


def cost_note(value: str, provider_type: str = "") -> str:
    """Honest cost guidance — estimates labelled, never invented
    as exact prices."""
    value = _clean_model(value)
    if not value:
        return "Off — no model calls, no cost."
    if value in HUB_ALIASES:
        return ("Follows your hub alias routing; cost depends on "
                "the provider route behind the alias. Set price "
                "per 1M tokens in Models & providers to track it.")
    if provider_type in ("ollama", "lmstudio", "magnitude",
                         "localbotz-engine", "local"):
        return "Local model — no per-token cost, uses your hardware."
    name = model_name(value).lower()
    if any(h in name for h in ("flash", "mini", "haiku", "nano",
                               "lite", "small")):
        return ("Usually the low-cost tier of its provider "
                "(estimate only — check the provider price list).")
    return ("Provider pricing applies (estimate only — set price "
            "per 1M tokens in Models & providers to track actuals).")


def resolve_role(config: dict, role: str) -> dict:
    model = _clean_model((config or {}).get(role))
    return {"role": role, "model": model, "enabled": bool(model),
            "source": f"role:{role}"}


def resolve_task(config: dict, task: str) -> dict:
    """Effective model for a task, honouring advanced overrides."""
    config = clean_config(config or {})
    task_def = next((t for t in TASKS if t["id"] == task), None)
    default_role = task_def["role"] if task_def else "main"
    override = (config.get("overrides") or {}).get(task) or {}
    activity = {"active": bool(task_def and task_def.get("active")),
                "used_by": (task_def or {}).get("used_by", "")}
    mode = override.get("mode") or f"follow-{default_role}"
    if mode == "off":
        return {"task": task, "enabled": False, "model": "",
                "role": default_role, "source": "override:off",
                **activity}
    if mode == "specific":
        model = _clean_model(override.get("model"))
        return {"task": task, "enabled": bool(model), "model": model,
                "role": default_role, "source": "override:specific",
                **activity}
    role = "flash" if mode == "follow-flash" else "main"
    resolved = resolve_role(config, role)
    return {"task": task, "enabled": resolved["enabled"],
            "model": resolved["model"], "role": role,
            "source": f"override:{mode}" if override
            else f"default:{role}", **activity}


def advanced_summary(config: dict, role: str) -> str:
    """Screenshot-style line: "5 tasks, 1 off, the rest follow …"."""
    config = clean_config(config or {})
    mine = [t for t in TASKS if t["role"] == role]
    overrides = config.get("overrides") or {}
    changed = [t for t in mine if t["id"] in overrides]
    off = [t for t in changed
           if overrides[t["id"]].get("mode") == "off"]
    label = "Main model" if role == "main" else "Flash model"
    if not changed:
        return f"{len(mine)} tasks follow {label}"
    parts = [f"{len(mine)} tasks"]
    if off:
        parts.append(f"{len(off)} off")
    specific = [t for t in changed
                if overrides[t["id"]].get("mode") == "specific"]
    if specific:
        parts.append(f"{len(specific)} specific")
    parts.append(f"the rest follow {label}")
    return ", ".join(parts)


def _route_of(value: str):
    """(providerId, model) for a direct route value, else None."""
    value = _clean_model(value)
    if not value or value in HUB_ALIASES or ":" not in value:
        return None
    provider_id, model = value.split(":", 1)
    if not provider_id or not model:
        return None
    return {"providerId": provider_id, "model": model}


def apply_to_hub(sidecar, config: dict) -> dict:
    """Push role selections into hub aliases (best effort).

    hub-quality <- Main, hub-fast + hub-cheap <- Flash,
    hub-acceptance <- Acceptance, hub-embedding <- Embedding.
    Alias-valued selections are left as-is (they already point at
    the user's routing). Returns {applied, errors} — never raises.
    """
    result = {"applied": [], "errors": []}
    try:
        import hub_client
    except ImportError:  # pragma: no cover - package import path
        from . import hub_client  # type: ignore
    token = hub_client._local_token()
    if not token:
        result["errors"].append(
            "Hub local token unavailable; alias routing will apply "
            "on next desktop launch.")
        return result
    try:
        status, resp = hub_client._request(
            "GET", "/api/admin/aliases", token=token, timeout=5)
        if status >= 400:
            raise hub_client.HubError(f"HTTP {status}")
        aliases = dict(resp.get("aliases") or {})
    except Exception as exc:
        result["errors"].append(f"Hub not reachable: {exc}")
        return result
    plan = (("hub-quality", config.get("main")),
            ("hub-fast", config.get("flash")),
            ("hub-cheap", config.get("flash")),
            ("hub-acceptance", config.get("acceptance")),
            ("hub-embedding", config.get("embedding")))
    changed = False
    for alias, value in plan:
        route = _route_of(value or "")
        if route is None:
            continue
        if aliases.get(alias) != [route]:
            aliases[alias] = [route]
            changed = True
        result["applied"].append(alias)
    if changed:
        try:
            status, _ = hub_client._request(
                "PUT", "/api/admin/aliases", {"aliases": aliases},
                token=token, timeout=5)
            if status >= 400:
                result["errors"].append(
                    f"Hub refused alias update (HTTP {status}).")
        except Exception as exc:
            result["errors"].append(f"Hub alias update failed: {exc}")
    return result


def sync_memory_embedding(sidecar, config: dict) -> None:
    """Point Agent Memory at the embedding selection (best effort)."""
    try:
        sidecar.agent_memory().update_settings(
            {"embedding_model": _clean_model(config.get("embedding"))})
    except Exception:
        pass


def browser_task_for_messages(messages: list[dict]) -> str:
    """Which service task a Browser Agent chat call is.

    Browser Agent injects one chat_fn for both step planning and
    page summarising; its planning prompt is the stable marker
    ("You plan browser tasks" / "Plan a web task as JSON only").
    Everything else from that module is a page summary.
    """
    for message in messages or []:
        if not isinstance(message, dict):
            continue
        content = str(message.get("content") or "")
        if content.startswith("You plan browser tasks") or \
                content.startswith("Plan a web task as JSON only"):
            return "planning"
    return "summarization"


def chat_for_task(sidecar, task: str, messages: list[dict],
                  chat_fn=None) -> dict | None:
    """Run a sidecar task on its resolved service model.

    Returns the hub chat dict, or None when the task is switched
    off in Advanced (callers then use their offline fallback).
    """
    resolved = resolve_task(get_config(sidecar), task)
    if not resolved["enabled"]:
        return None
    if chat_fn is not None:
        return chat_fn(resolved["model"], messages)
    import hub_client
    return hub_client.chat_once(sidecar, resolved["model"], messages)


def verify_acceptance(sidecar, goal: str, evidence: str = "",
                      screenshot_data_url: str = "",
                      chat_fn=None) -> dict:
    """Acceptance model checks task/goal completion.

    Screenshot evidence (data URL) is attached as an image part —
    the acceptance picker only lists vision models for this reason.
    Returns {verdict: pass|fail|uncertain|skipped, reasons, model}.
    """
    config = get_config(sidecar)
    resolved = resolve_role(config, "acceptance")
    if not resolved["enabled"]:
        return {"verdict": "skipped", "model": "",
                "reasons": ["Acceptance model is off."]}
    prompt = (
        "You are the acceptance checker for a software task. "
        "Decide from the evidence whether the goal is complete.\n"
        f"Goal: {str(goal or '')[:2000]}\n"
        f"Evidence: {str(evidence or '')[:6000]}\n"
        "Reply with strict JSON only: "
        '{"verdict": "pass"|"fail"|"uncertain", '
        '"reasons": ["..."]}')
    content: list[dict] = [{"type": "text", "text": prompt}]
    shot = str(screenshot_data_url or "").strip()
    if shot.startswith("data:image/"):
        content.append({"type": "image_url",
                        "image_url": {"url": shot[:2_000_000]}})
    messages = [{"role": "user", "content": content}]
    if chat_fn is not None:
        reply = chat_fn(resolved["model"], messages)
    else:
        import hub_client
        reply = hub_client.chat_once(
            sidecar, resolved["model"], messages)
    text = reply.get("text") if isinstance(reply, dict) else str(reply)
    verdict, reasons = "uncertain", []
    match = re.search(r"\{.*\}", text or "", re.S)
    if match:
        try:
            parsed = json.loads(match.group(0))
            if parsed.get("verdict") in ("pass", "fail", "uncertain"):
                verdict = parsed["verdict"]
            reasons = [str(r)[:300] for r in
                       (parsed.get("reasons") or [])][:6]
        except Exception:
            pass
    if not reasons:
        reasons = [(text or "No readable verdict.").strip()[:300]]
    return {"verdict": verdict, "reasons": reasons,
            "model": resolved["model"],
            "screenshot_checked": bool(shot.startswith("data:image/"))}


def public_state(sidecar) -> dict:
    config = get_config(sidecar)
    return {
        "config": config,
        "roles": [dict(r) for r in ROLES],
        "tasks": [dict(t) for t in TASKS],
        "resolved": {t["id"]: resolve_task(config, t["id"])
                     for t in TASKS},
        "advanced": {role: advanced_summary(config, role)
                     for role in ("main", "flash")},
        "cost_notes": {role: cost_note(config.get(role) or "")
                       for role in
                       ("main", "flash", "acceptance", "embedding")},
    }


def service_models_routes(sidecar, method, path, query, body):
    """Dispatch helper for /service-models/* (wired in sidecar)."""
    body = body if isinstance(body, dict) else {}
    if path == "/service-models" and method == "GET":
        return 200, public_state(sidecar)
    if path == "/service-models" and method == "POST":
        config = save_config(sidecar, body.get("config") or body)
        hub_result = apply_to_hub(sidecar, config)
        sync_memory_embedding(sidecar, config)
        return 200, {**public_state(sidecar), "hub": hub_result}
    if path == "/service-models/resolve" and method == "GET":
        raw_task = (query or {}).get("task")
        task = str(raw_task[0] if isinstance(raw_task, list)
                   and raw_task else raw_task or "")
        return 200, resolve_task(get_config(sidecar), task)
    if path == "/service-models/verify" and method == "POST":
        return 200, verify_acceptance(
            sidecar, body.get("goal") or "",
            evidence=body.get("evidence") or "",
            screenshot_data_url=body.get("screenshot") or "")
    return None
