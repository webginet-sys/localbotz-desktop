"""Optional external memory connectors for LocalBotz Agent Memory.

Local SQLite is always the default and the source of truth. These
connectors are opt-in mirrors/importers for people who already run
(or pay for) Cognee, Mem0, Zep, Letta, Qdrant, Chroma or Neo4j —
self-hosted endpoints work the same way, just point ``base_url`` at
your own server. API keys live ONLY in the LocalBotz secret store
(names ``memory-connector-<provider>-key``); the config file on disk
holds base URLs and collection names, never keys.

Every call goes through one injectable ``http_fn`` so tests mock the
network completely. Failures are reported honestly (status + the
provider's own error text, truncated) — a connector never pretends
a sync worked.
"""

from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.request

# provider -> catalog entry. ``health``/``push``/``pull`` are paths on
# the provider's documented REST API; ``auth`` says how the user's
# key is presented. Qdrant/Chroma store vectors, so they need an
# embedding model configured in Memory settings before push works.
PROVIDERS = {
    "cognee": {
        "label": "Cognee", "default_base_url": "http://127.0.0.1:8000",
        "auth": "bearer", "health": "/health",
        "push": "/api/v1/add", "pull": "/api/v1/search",
        "needs_vectors": False, "self_hosted": True,
        "note": "Knowledge-graph memory; self-host or Cognee Cloud.",
    },
    "mem0": {
        "label": "Mem0", "default_base_url": "https://api.mem0.ai",
        "auth": "bearer", "health": "/v1/ping/",
        "push": "/v1/memories/", "pull": "/v2/memories/search/",
        "needs_vectors": False, "self_hosted": True,
        "note": "Hosted Mem0 Platform or your own Mem0 server.",
    },
    "zep": {
        "label": "Zep", "default_base_url": "https://api.getzep.com",
        "auth": "bearer", "health": "/healthz",
        "push": "/api/v2/graph/episode", "pull": "/api/v2/graph/search",
        "needs_vectors": False, "self_hosted": True,
        "note": "Temporal knowledge graph (Graphiti episodes).",
    },
    "letta": {
        "label": "Letta", "default_base_url": "http://127.0.0.1:8283",
        "auth": "bearer", "health": "/v1/health/",
        "push": "/v1/agents/{agent_id}/archival-memory",
        "pull": "/v1/agents/{agent_id}/archival-memory/search",
        "needs_vectors": False, "self_hosted": True,
        "note": "Agent archival memory; set agent_id in config.",
    },
    "qdrant": {
        "label": "Qdrant", "default_base_url": "http://127.0.0.1:6333",
        "auth": "api-key", "health": "/collections",
        "push": "/collections/{collection}/points",
        "pull": "/collections/{collection}/points/scroll",
        "needs_vectors": True, "self_hosted": True,
        "note": "Vector database; needs an embedding model set.",
    },
    "chroma": {
        "label": "Chroma", "default_base_url": "http://127.0.0.1:8000",
        "auth": "chroma-token", "health": "/api/v2/heartbeat",
        "push": "/api/v2/tenants/default_tenant/databases/"
                "default_database/collections/{collection_id}/add",
        "pull": "/api/v2/tenants/default_tenant/databases/"
                "default_database/collections/{collection_id}/get",
        "needs_vectors": True, "self_hosted": True,
        "note": "Vector database; set collection_id, needs embeddings.",
    },
    "neo4j": {
        "label": "Neo4j", "default_base_url": "http://127.0.0.1:7474",
        "auth": "basic-or-bearer", "health": "/",
        "push": "/db/{database}/tx/commit",
        "pull": "/db/{database}/tx/commit",
        "needs_vectors": False, "self_hosted": True,
        "note": "Graph database via the HTTP Cypher endpoint; key as "
                "user:password for basic auth.",
    },
}


class ConnectorError(ValueError):
    """Plain-words connector failure for the user."""


def secret_name(provider: str) -> str:
    return f"memory-connector-{provider}-key"


def default_http(method: str, url: str, headers: dict,
                 body: dict | None):
    """(status, parsed_json_or_text). Never raises for HTTP errors."""
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(url, data=data, method=method)
    for name, value in (headers or {}).items():
        req.add_header(name, value)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=20) as resp:
            raw = resp.read().decode("utf-8", "replace")
            return resp.status, _parse(raw)
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8", "replace") if exc.fp else ""
        return exc.code, _parse(raw)
    except Exception as exc:  # DNS, refused, timeout…
        raise ConnectorError(f"Could not reach {url}: {exc}") from exc


def _parse(raw: str):
    try:
        return json.loads(raw) if raw.strip() else {}
    except Exception:
        return {"raw": raw[:500]}


def validate_base_url(url: str) -> str:
    url = str(url or "").strip().rstrip("/")
    if not re.match(r"^https?://[^/@\s]+(:\d+)?(/[^\s]*)?$", url):
        raise ConnectorError(
            "Base URL must be http(s)://host[:port] with no "
            "credentials in it — keys belong in the secret store.")
    return url


class MemoryConnectors:
    """Config + sync for the optional external memory providers.

    ``store`` is the MemoryStore (for local memories / review queue).
    ``secret_getter(name)`` / ``secret_setter(name, value)`` talk to
    the LocalBotz secret store. ``http_fn`` is the test seam.
    """

    def __init__(self, root, store, secret_getter=None,
                 secret_setter=None, http_fn=None):
        self.root = root
        self.store = store
        self.secret_getter = secret_getter
        self.secret_setter = secret_setter
        self.http_fn = http_fn or default_http
        self.config_path = self.root / "connectors.json"

    # -- config --------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads(self.config_path.read_text(
                encoding="utf-8"))
        except Exception:
            data = {}
        return data if isinstance(data, dict) else {}

    def _save(self, data: dict) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.config_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=1), encoding="utf-8")
        tmp.replace(self.config_path)

    def _key(self, provider: str) -> str:
        if self.secret_getter is None:
            return ""
        try:
            return str(self.secret_getter(secret_name(provider)) or "")
        except Exception:
            return ""

    def status(self) -> dict:
        """Catalog + per-provider config. Keys are never returned —
        only whether one is saved in the secret store."""
        saved = self._load()
        providers = []
        for pid, meta in PROVIDERS.items():
            cfg = saved.get(pid) or {}
            providers.append({
                "id": pid, "label": meta["label"], "note": meta["note"],
                "default_base_url": meta["default_base_url"],
                "needs_vectors": meta["needs_vectors"],
                "self_hosted": meta["self_hosted"],
                "enabled": bool(cfg.get("enabled")),
                "base_url": cfg.get("base_url")
                            or meta["default_base_url"],
                "collection": cfg.get("collection") or "localbotz-memory",
                "collection_id": cfg.get("collection_id") or "",
                "agent_id": cfg.get("agent_id") or "",
                "database": cfg.get("database") or "neo4j",
                "user_id": cfg.get("user_id") or "localbotz",
                "key_saved": bool(self._key(pid)),
                "last_sync": cfg.get("last_sync"),
                "last_status": cfg.get("last_status") or "",
            })
        return {"local_default": True, "providers": providers}

    def configure(self, provider: str, patch: dict) -> dict:
        if provider not in PROVIDERS:
            raise ConnectorError(f"Unknown memory connector: {provider}")
        patch = patch or {}
        saved = self._load()
        cfg = dict(saved.get(provider) or {})
        if "base_url" in patch:
            cfg["base_url"] = validate_base_url(patch["base_url"])
        for field in ("collection", "collection_id", "agent_id",
                      "database", "user_id"):
            if field in patch:
                cfg[field] = str(patch[field] or "").strip()[:120]
        if "enabled" in patch:
            cfg["enabled"] = bool(patch["enabled"])
        api_key = str(patch.get("api_key") or "")
        if api_key:
            if self.secret_setter is None:
                raise ConnectorError(
                    "The secret store is not available here, so the "
                    "key was NOT saved anywhere. Open LocalBotz and "
                    "save it there — keys never go in config files.")
            self.secret_setter(secret_name(provider), api_key)
        saved[provider] = cfg
        self._save(saved)
        return {"configured": provider,
                "key_saved": bool(self._key(provider)),
                "status": self.status()}

    # -- HTTP plumbing ---------------------------------------------------
    def _cfg(self, provider: str) -> dict:
        if provider not in PROVIDERS:
            raise ConnectorError(f"Unknown memory connector: {provider}")
        entry = next(p for p in self.status()["providers"]
                     if p["id"] == provider)
        return entry

    def _headers(self, provider: str) -> dict:
        key = self._key(provider)
        headers = {"Accept": "application/json"}
        if not key:
            return headers
        auth = PROVIDERS[provider]["auth"]
        if auth == "api-key":
            headers["api-key"] = key
        elif auth == "chroma-token":
            headers["X-Chroma-Token"] = key
        elif auth == "basic-or-bearer" and ":" in key:
            token = base64.b64encode(key.encode()).decode()
            headers["Authorization"] = f"Basic {token}"
        else:
            headers["Authorization"] = f"Bearer {key}"
        return headers

    def _url(self, provider: str, cfg: dict, kind: str) -> str:
        path = PROVIDERS[provider][kind]
        try:
            path = path.format(
                collection=cfg["collection"],
                collection_id=cfg["collection_id"] or cfg["collection"],
                agent_id=cfg["agent_id"], database=cfg["database"])
        except (KeyError, IndexError):
            pass
        return cfg["base_url"] + path

    def _call(self, provider, cfg, method, kind, body=None):
        url = self._url(provider, cfg, kind)
        status, payload = self.http_fn(
            method, url, self._headers(provider), body)
        if not (200 <= int(status) < 300):
            detail = ""
            if isinstance(payload, dict):
                detail = str(payload.get("error")
                             or payload.get("message")
                             or payload.get("raw") or "")[:300]
            raise ConnectorError(
                f"{PROVIDERS[provider]['label']} answered HTTP "
                f"{status} for {method} {url}"
                + (f": {detail}" if detail else "")
                + ". Check the base URL, key and collection.")
        return payload

    def _record(self, provider: str, ok: bool, note: str) -> None:
        from agent_memory import _now_iso
        saved = self._load()
        cfg = dict(saved.get(provider) or {})
        cfg["last_sync"] = _now_iso()
        cfg["last_status"] = ("ok: " if ok else "error: ") + note[:200]
        saved[provider] = cfg
        self._save(saved)

    # -- operations --------------------------------------------------------
    def test(self, provider: str) -> dict:
        cfg = self._cfg(provider)
        try:
            self._call(provider, cfg, "GET", "health")
        except ConnectorError as exc:
            self._record(provider, False, str(exc))
            return {"provider": provider, "ok": False,
                    "error": str(exc)}
        self._record(provider, True, "connection test passed")
        return {"provider": provider, "ok": True,
                "base_url": cfg["base_url"],
                "key_saved": cfg["key_saved"]}

    def _push_payload(self, provider, cfg, memories, vectors):
        texts = [f"{m['title']}\n{m['content']}" for m in memories]
        if provider == "mem0":
            return {"messages": [{"role": "user", "content": t}
                                 for t in texts],
                    "user_id": cfg["user_id"]}
        if provider == "cognee":
            return {"data": texts, "datasetName": cfg["collection"]}
        if provider == "zep":
            return {"episodes": [{"data": t, "source_description":
                                  "LocalBotz Agent Memory"}
                                 for t in texts],
                    "user_id": cfg["user_id"]}
        if provider == "letta":
            if not cfg["agent_id"]:
                raise ConnectorError(
                    "Letta needs an agent_id in the connector config "
                    "before memories can be pushed.")
            return {"text": texts}
        if provider == "qdrant":
            return {"points": [{
                "id": abs(hash(m["id"])) % (2 ** 63),
                "vector": vectors[m["id"]],
                "payload": {"title": m["title"],
                            "content": m["content"],
                            "scope": m["scope"], "kind": m["kind"],
                            "localbotz_id": m["id"]},
            } for m in memories]}
        if provider == "chroma":
            return {"ids": [m["id"] for m in memories],
                    "documents": texts,
                    "embeddings": [vectors[m["id"]] for m in memories],
                    "metadatas": [{"title": m["title"],
                                   "scope": m["scope"],
                                   "kind": m["kind"]}
                                  for m in memories]}
        if provider == "neo4j":
            return {"statements": [{
                "statement": (
                    "UNWIND $rows AS row MERGE (m:Memory "
                    "{localbotz_id: row.id}) SET m.title = row.title, "
                    "m.content = row.content, m.scope = row.scope, "
                    "m.kind = row.kind RETURN count(m)"),
                "parameters": {"rows": [{
                    "id": m["id"], "title": m["title"],
                    "content": m["content"], "scope": m["scope"],
                    "kind": m["kind"]} for m in memories]},
            }]}
        raise ConnectorError(f"Unknown memory connector: {provider}")

    def push(self, provider: str, scope: str = "") -> dict:
        """Mirror local memories out. Local stays the source of truth."""
        cfg = self._cfg(provider)
        memories = self.store.list(scope=scope, limit=1000)
        if not memories:
            return {"provider": provider, "pushed": 0,
                    "note": "No local memories to push."}
        vectors = {}
        if PROVIDERS[provider]["needs_vectors"]:
            vectors = self.store.embedding_vectors(
                [m["id"] for m in memories])
            missing = [m for m in memories if m["id"] not in vectors]
            if missing:
                raise ConnectorError(
                    f"{PROVIDERS[provider]['label']} stores vectors, "
                    f"but {len(missing)} memories have no embedding. "
                    "Set an embedding model in Memory settings and "
                    "re-save them, or use a text connector instead.")
        body = self._push_payload(provider, cfg, memories, vectors)
        method = "PUT" if provider == "qdrant" else "POST"
        try:
            self._call(provider, cfg, method, "push", body)
        except ConnectorError as exc:
            self._record(provider, False, str(exc))
            raise
        self._record(provider, True, f"pushed {len(memories)} memories")
        return {"provider": provider, "pushed": len(memories)}

    def _pull_payload(self, provider, cfg, query):
        if provider == "mem0":
            return {"query": query or "memory",
                    "user_id": cfg["user_id"]}
        if provider == "cognee":
            return {"query": query or "memory",
                    "datasets": [cfg["collection"]]}
        if provider == "zep":
            return {"query": query or "memory",
                    "user_id": cfg["user_id"]}
        if provider == "letta":
            if not cfg["agent_id"]:
                raise ConnectorError(
                    "Letta needs an agent_id in the connector config.")
            return {"query": query or "memory", "limit": 50}
        if provider == "qdrant":
            return {"limit": 100, "with_payload": True}
        if provider == "chroma":
            return {"limit": 100, "include": ["documents", "metadatas"]}
        if provider == "neo4j":
            return {"statements": [{
                "statement": "MATCH (m:Memory) RETURN m.title, "
                             "m.content, m.scope, m.kind LIMIT 200"}]}
        return {}

    @staticmethod
    def _extract_items(provider, payload) -> list[dict]:
        """Best-effort parse of each provider's list shape into
        {title, content, scope, kind} candidates. Unknown shapes
        yield [] and the caller says so honestly."""
        items = []

        def add(title, content, scope="user", kind="fact"):
            content = str(content or "").strip()
            if content:
                items.append({
                    "title": str(title or content.split("\n")[0])[:200],
                    "content": content, "scope": scope or "user",
                    "kind": kind if kind in (
                        "fact", "preference", "decision", "person",
                        "project", "task", "lesson") else "fact"})

        if provider == "neo4j" and isinstance(payload, dict):
            for result in payload.get("results") or []:
                for row in result.get("data") or []:
                    vals = row.get("row") or []
                    if len(vals) >= 2:
                        add(vals[0], vals[1],
                            vals[2] if len(vals) > 2 else "user",
                            vals[3] if len(vals) > 3 else "fact")
            return items
        if provider == "chroma" and isinstance(payload, dict):
            docs = payload.get("documents") or []
            metas = payload.get("metadatas") or [{}] * len(docs)
            for doc, meta in zip(docs, metas):
                meta = meta or {}
                add(meta.get("title"), doc, meta.get("scope"),
                    meta.get("kind"))
            return items
        rows = payload
        if isinstance(payload, dict):
            for key in ("results", "memories", "data", "points",
                        "episodes", "items"):
                if isinstance(payload.get(key), list):
                    rows = payload[key]
                    break
            else:
                rows = []
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, str):
                add("", row)
                continue
            if not isinstance(row, dict):
                continue
            payload_meta = row.get("payload") or {}
            add(row.get("title") or payload_meta.get("title"),
                row.get("memory") or row.get("content")
                or row.get("text") or row.get("data")
                or payload_meta.get("content"),
                row.get("scope") or payload_meta.get("scope"),
                row.get("kind") or payload_meta.get("kind"))
        return items

    def pull(self, provider: str, query: str = "",
             direct: bool = False) -> dict:
        """Import remote memories. Default: Review queue (nothing is
        saved silently); ``direct`` merges immediately, deduped."""
        cfg = self._cfg(provider)
        body = self._pull_payload(provider, cfg, query)
        try:
            payload = self._call(provider, cfg, "POST", "pull", body)
        except ConnectorError as exc:
            self._record(provider, False, str(exc))
            raise
        items = self._extract_items(provider, payload)
        if not items:
            self._record(provider, True, "pull returned no memories")
            return {"provider": provider, "pulled": 0, "queued": 0,
                    "note": "The provider answered but returned no "
                            "memories we could read."}
        queued = imported = duplicates = skipped = 0
        for item in items:
            candidate = {**item, "source": "import",
                         "trust_level": "external",
                         "tags": [f"connector:{provider}"]}
            try:
                if direct:
                    result = self.store.add(candidate)
                    if result.get("saved"):
                        imported += 1
                    else:
                        duplicates += 1
                else:
                    result = self.store.enqueue_candidate(candidate)
                    if result.get("queued"):
                        queued += 1
                    else:
                        duplicates += 1
            except Exception:
                skipped += 1
        self._record(provider, True,
                     f"pulled {len(items)} (queued {queued}, "
                     f"imported {imported})")
        return {"provider": provider, "pulled": len(items),
                "queued": queued, "imported": imported,
                "duplicates": duplicates, "skipped": skipped}

    def sync(self, provider: str, direction: str = "push",
             query: str = "", scope: str = "") -> dict:
        direction = str(direction or "push").lower()
        if direction == "push":
            return {"direction": direction, **self.push(provider, scope)}
        if direction == "pull":
            return {"direction": direction,
                    **self.pull(provider, query)}
        if direction == "both":
            return {"direction": direction,
                    "push": self.push(provider, scope),
                    "pull": self.pull(provider, query)}
        raise ConnectorError(
            "Direction must be push, pull or both.")
