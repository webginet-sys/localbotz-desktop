"""Creator Hub client — the merged provider engine inside LocalBotz.

The hub is a Node sidecar (hub/server.js) spawned by the Tauri shell
next to this Python sidecar, on 127.0.0.1:18722 by default
(LOCALBOTZ_HUB_URL overrides; LOCALBOTZ_HUB_TOKEN is the per-launch
local admin token the shell hands to both sidecars).

Sessions picked as ``hub:<alias>`` (hub-cheap / hub-fast / hub-quality)
or legacy ``cloud:<provider>`` route through the hub's
OpenAI-compatible POST /v1/chat/completions, so provider keys, load
balancing, failover, budgets and usage live in one place. Official
provider APIs only — the hub never pools consumer logins.

The app's own hub key is created once through the hub admin API
(local-token auth) and stored in the existing secret store
(OS keychain or 0600 file), never in settings or chat history.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

HUB_ALIASES = ("hub-cheap", "hub-fast", "hub-quality")
APP_KEY_SECRET = "creator-hub-key"


def hub_url() -> str:
    return (os.environ.get("LOCALBOTZ_HUB_URL") or "http://127.0.0.1:18722").rstrip("/")


def _local_token() -> str:
    return os.environ.get("LOCALBOTZ_HUB_TOKEN") or ""


class HubError(Exception):
    """Plain-words hub failure for the user."""


def _request(method: str, path: str, body: dict | None = None,
             token: str = "", timeout: int = 30) -> tuple[int, dict]:
    req = urllib.request.Request(
        hub_url() + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            return e.code, json.loads(e.read() or b"{}")
        except Exception:
            return e.code, {}
    except Exception as e:
        raise HubError(
            "Creator Hub is not running on this computer. In the desktop "
            "app it starts automatically; in dev start it with "
            f"`npm run hub`. ({e})")


def hub_status() -> dict:
    """Health + plan summary for the Hub page (no secrets)."""
    try:
        _, health = _request("GET", "/healthz", timeout=5)
        _, status = _request("GET", "/api/admin/status", timeout=5)
        return {"running": True, "url": hub_url(), **health, **status}
    except HubError as e:
        return {"running": False, "url": hub_url(), "error": str(e)}


def ensure_app_key(sidecar) -> str:
    """Return the LocalBotz app hub key, creating + storing it once."""
    existing = sidecar.get_secret(APP_KEY_SECRET)
    if existing:
        return existing
    token = _local_token()
    if not token:
        raise HubError(
            "Creator Hub needs its local token to create the app key. "
            "In the desktop app this is automatic; in dev set "
            "LOCALBOTZ_HUB_TOKEN to the same value for the hub "
            "(CREATOR_HUB_LOCAL_TOKEN) and this sidecar.")
    status, resp = _request("POST", "/api/admin/hub-keys", {
        "name": "LocalBotz App", "role": "admin",
        "monthlyRequestBudget": 0, "allowedAliases": [],
    }, token=token)
    if status >= 400 or not resp.get("key"):
        msg = (resp.get("error") or {}).get("message") or f"HTTP {status}"
        raise HubError(f"Creator Hub refused to create the app key: {msg}")
    sidecar.store_secret(APP_KEY_SECRET, resp["key"])
    return resp["key"]


def chat_stream(sidecar, alias: str, messages: list[dict],
                tools: list[dict] | None, on_text, should_stop):
    """Stream one hub chat turn. Returns (text, tool_calls, tokens).

    OpenAI-style SSE from the hub (it translates Anthropic streams).
    Tool calls are accumulated from delta.tool_calls fragments.
    """
    key = ensure_app_key(sidecar)
    body: dict = {"model": alias, "messages": messages, "stream": True}
    if tools:
        body["tools"] = tools
    req = urllib.request.Request(
        hub_url() + "/v1/chat/completions", method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"})
    try:
        upstream = urllib.request.urlopen(req, timeout=600)
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
        except Exception:
            detail = {}
        msg = (detail.get("error") or {}).get("message") or f"HTTP {e.code}"
        raise HubError(f"Creator Hub ({alias}): {msg}")
    except Exception as e:
        raise HubError(
            "Creator Hub is not running on this computer. In the desktop "
            f"app it starts automatically; in dev start it with `npm run hub`. ({e})")

    parts: list[str] = []
    calls: dict[int, dict] = {}
    tokens = 0
    try:
        for raw in upstream:
            if should_stop():
                break
            line = raw.decode("utf-8", "replace").strip()
            if not line.startswith("data:"):
                continue
            payload = line[len("data:"):].strip()
            if payload == "[DONE]":
                break
            try:
                event = json.loads(payload)
            except Exception:
                continue
            usage = event.get("usage") or {}
            if usage.get("total_tokens"):
                tokens = int(usage["total_tokens"])
            for choice in event.get("choices") or []:
                delta = choice.get("delta") or {}
                piece = delta.get("content") or ""
                if piece:
                    parts.append(piece)
                    on_text("".join(parts))
                for tc in delta.get("tool_calls") or []:
                    idx = int(tc.get("index") or 0)
                    slot = calls.setdefault(idx, {"name": "", "arguments": ""})
                    fn = tc.get("function") or {}
                    if fn.get("name"):
                        slot["name"] += fn["name"]
                    if fn.get("arguments"):
                        slot["arguments"] += fn["arguments"]
    finally:
        try:
            upstream.close()
        except Exception:
            pass
    tool_calls = []
    for slot in calls.values():
        if not slot["name"]:
            continue
        try:
            args = json.loads(slot["arguments"] or "{}")
        except Exception:
            args = {}
        tool_calls.append({"name": slot["name"],
                           "arguments": args if isinstance(args, dict) else {}})
    return "".join(parts), tool_calls, tokens


def chat_once(sidecar, alias: str, messages: list[dict],
              timeout: int = 300) -> dict:
    """One non-streaming hub chat turn.

    Returns {text, tokens, cost_usd, provider, model}. ``cost_usd`` is
    None unless the hub reports a cost in usage — we never invent a
    price. Provider/model come from the hub's X-Creator-Hub-* response
    headers when present, else the response body, else the alias.
    Official provider APIs only, via the hub; no consumer logins.
    """
    key = ensure_app_key(sidecar)
    body = {"model": alias, "messages": messages, "stream": False}
    req = urllib.request.Request(
        hub_url() + "/v1/chat/completions", method="POST",
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            headers = resp.headers
            raw = resp.read()
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
        except Exception:
            detail = {}
        msg = (detail.get("error") or {}).get("message") or f"HTTP {e.code}"
        raise HubError(f"Creator Hub ({alias}): {msg}")
    except Exception as e:
        raise HubError(
            "Creator Hub is not running on this computer. In the desktop "
            f"app it starts automatically; in dev start it with `npm run hub`. ({e})")
    try:
        data = json.loads(raw or b"{}")
    except Exception:
        raise HubError(f"Creator Hub ({alias}) sent a reply we could not read.")
    if isinstance(data.get("error"), dict) and data["error"].get("message"):
        raise HubError(f"Creator Hub ({alias}): {data['error']['message']}")
    text = ""
    choices = data.get("choices") or []
    if choices:
        content = (choices[0].get("message") or {}).get("content")
        if isinstance(content, str):
            text = content
        elif isinstance(content, list):
            text = "".join(str(part.get("text") or "")
                           for part in content if isinstance(part, dict))
    usage = data.get("usage") or {}
    try:
        tokens = int(usage.get("total_tokens") or 0)
    except (TypeError, ValueError):
        tokens = 0
    cost = usage.get("cost_usd", data.get("cost_usd"))
    try:
        cost_usd = float(cost) if cost is not None else None
    except (TypeError, ValueError):
        cost_usd = None
    provider = (headers.get("X-Creator-Hub-Provider")
                or data.get("provider") or "Creator Hub")
    model = (headers.get("X-Creator-Hub-Model")
             or data.get("model") or alias)
    return {"text": text, "tokens": tokens, "cost_usd": cost_usd,
            "provider": str(provider), "model": str(model)}


def embeddings(sidecar, model: str, texts: list[str],
               timeout: int = 120) -> list[list[float]]:
    """OpenAI-compatible embeddings via the hub (POST /v1/embeddings).

    Used by Agent Memory semantic search when the user configures an
    embedding model. Raises HubError when the hub/provider cannot
    embed — callers fall back to keyword search, never to a cloud
    service of our own.
    """
    key = ensure_app_key(sidecar)
    req = urllib.request.Request(
        hub_url() + "/v1/embeddings", method="POST",
        data=json.dumps({"model": model, "input": texts}).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            data = json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            detail = json.loads(e.read() or b"{}")
        except Exception:
            detail = {}
        msg = (detail.get("error") or {}).get("message") or f"HTTP {e.code}"
        raise HubError(f"Creator Hub embeddings ({model}): {msg}")
    except Exception as e:
        raise HubError(
            "Creator Hub is not running on this computer, so embeddings "
            f"are unavailable. ({e})")
    items = sorted(data.get("data") or [],
                   key=lambda d: int(d.get("index") or 0))
    vectors = [d.get("embedding") for d in items]
    if len(vectors) != len(texts) or not all(
            isinstance(v, list) and v for v in vectors):
        raise HubError(
            f"Creator Hub embeddings ({model}) returned no usable "
            "vectors.")
    return vectors
