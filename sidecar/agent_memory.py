"""LocalBotz Agent Memory — Webginet Team original.

Our own local-first memory system: agents remember facts, preferences,
decisions, people, projects, tasks and lessons across sessions, and
recall the relevant ones before a run. Everything lives on this
machine in ``<data_dir>/memory/memory.db`` (SQLite, FTS5 full-text
search with a LIKE fallback). No cloud service is required, ever.

How memories get in:
- Manual add/edit in the Memory page.
- Auto-capture from Team Chat / Sessions transcripts: a cheap model
  extracts candidates as strict JSON, and every candidate waits in a
  Review queue until the user approves, edits or rejects it. Nothing
  is saved silently.
- MCP ``memory_add`` from an agent also lands in the Review queue.
- JSON import (merge, deduped by content hash).

Recall: before agent/team runs the top relevant memories can be
injected into the system prompt (toggle in settings and per agent);
the run records which memories were used.

Semantic search is optional: when an embedding model is configured,
vectors come from the hub/engine OpenAI-compatible ``/v1/embeddings``
endpoint and are compared with cosine similarity in Python. When no
embedding model is configured (or the call fails), search falls back
to FTS5/keyword ranking and the result says which method was used.

Privacy: a secrets scrubber refuses to save API keys, passwords and
tokens. Memories are included in the encrypted backup payload.

Phase 2 (Advanced Agent Memory) adds, on top of the same store:
- Memory types episodic / semantic / procedural / working (session
  scoped, TTL expiry), mapped from kinds when not set explicitly.
- Hybrid retrieval: embeddings + FTS5 BM25 + keyword + knowledge
  graph boost, reranked by recency / pin / use / trust, with a
  per-result score explanation.
- A knowledge graph (entities + edges extracted on save, rule-based
  with an optional hub-model pass) and neighbor traversal.
- Temporal validity (valid_from / valid_until, supersede, as-of
  search) so old facts stay queryable as history, not as truth.
- A consolidation job (dedupe, merge near-dupes, episodic ->
  semantic summary proposals, decay/archive, conflict detection
  into the Review queue) with dry-run and a nightly flag.
- Security: source trust levels, a per-memory integrity hash
  verified on read (tampered rows are quarantined, never recalled),
  and mandatory scope isolation when an agent/project context is
  given.
- Optional external connectors (Cognee, Mem0, Zep, Letta, Qdrant,
  Chroma, Neo4j — see memory_connectors.py) with keys in the secret
  store; local SQLite stays the default and source of truth.
- A built-in recall benchmark (hit rate@k + latency).
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

KINDS = ("fact", "preference", "decision", "person", "project",
         "task", "lesson")
SOURCES = ("manual", "chat", "import", "agent")
MEMORY_TYPES = ("episodic", "semantic", "procedural", "working")
# Default type per kind when the caller does not choose one:
# events/decisions/tasks are episodic, lessons are know-how
# (procedural), the rest are durable knowledge (semantic). Working
# memory is always explicit — it needs a session and a TTL.
KIND_MEMORY_TYPE = {
    "fact": "semantic", "preference": "semantic", "person": "semantic",
    "project": "semantic", "decision": "episodic", "task": "episodic",
    "lesson": "procedural",
}
TRUST_LEVELS = {"user": 1.0, "verified": 0.9, "team": 0.8,
                "agent": 0.6, "import": 0.5, "external": 0.4,
                "untrusted": 0.2}
SOURCE_TRUST = {"manual": "user", "chat": "agent", "agent": "agent",
                "import": "import"}
_SCOPE_RE = re.compile(r"^(user|team|agent:.{1,60}|project:.{1,80})$")
MAX_TITLE = 200
MAX_CONTENT = 4000
NEAR_DUP_OVERLAP = 0.85

_SECRET_PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"), "a private key"),
    (re.compile(r"\bsk-(ant-)?[A-Za-z0-9_-]{16,}"), "an API key"),
    (re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}"),
     "a GitHub token"),
    (re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}"), "a GitHub token"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "an AWS access key"),
    (re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"), "a Slack token"),
    (re.compile(r"\bAIza[0-9A-Za-z_-]{20,}"), "a Google API key"),
    (re.compile(r"\bBearer\s+[A-Za-z0-9._-]{20,}", re.IGNORECASE),
     "a bearer token"),
    (re.compile(r"\b(api[_-]?key|secret|password|passwd|access[_-]?token|"
                r"refresh[_-]?token|auth[_-]?token)\s*[:=]\s*\S+",
                re.IGNORECASE), "a credential"),
]


class MemoryError(ValueError):
    """Plain-words memory failure for the user."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def detect_secret(text: str) -> str | None:
    """Name of the secret-looking pattern in ``text``, else None."""
    for pattern, label in _SECRET_PATTERNS:
        if pattern.search(str(text or "")):
            return label
    return None


def normalize(text: str) -> str:
    return re.sub(r"\s+", " ", str(text or "").strip().lower())


def content_hash(content: str) -> str:
    return hashlib.sha256(normalize(content).encode("utf-8")).hexdigest()


def _tokens(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9]{2,}", normalize(text)))


def overlap(a: str, b: str) -> float:
    """Jaccard overlap of word sets — near-duplicate signal."""
    ta, tb = _tokens(a), _tokens(b)
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def cosine(a, b) -> float:
    """Cosine similarity of two vectors (0.0 when undefined)."""
    try:
        va = [float(x) for x in a]
        vb = [float(x) for x in b]
    except (TypeError, ValueError):
        return 0.0
    if not va or len(va) != len(vb):
        return 0.0
    dot = sum(x * y for x, y in zip(va, vb))
    na = math.sqrt(sum(x * x for x in va))
    nb = math.sqrt(sum(y * y for y in vb))
    if na == 0 or nb == 0:
        return 0.0
    return dot / (na * nb)


def format_recall(memories: list[dict]) -> str:
    """System-prompt block for recalled memories ('' when none)."""
    if not memories:
        return ""
    lines = ["Relevant memories from LocalBotz Agent Memory "
             "(things the user asked you to remember; use them, and "
             "say so when one changes your answer):"]
    for m in memories:
        tags = ", ".join(m.get("tags") or [])
        line = (f"- [{m.get('kind')}/{m.get('scope')}] "
                f"{m.get('title')}: {m.get('content')}")
        if tags:
            line += f" (tags: {tags})"
        lines.append(line)
    return "\n".join(lines)

def parse_iso(value) -> str | None:
    """Normalize an ISO date/datetime to ``...Z`` (None if empty).

    Accepts ``YYYY-MM-DD`` (midnight UTC) and datetimes with Z or an
    offset. Raises MemoryError on garbage so bad validity windows
    fail loudly instead of silently never matching.
    """
    text = str(value or "").strip()
    if not text:
        return None
    try:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", text):
            dt = datetime.fromisoformat(text).replace(
                tzinfo=timezone.utc)
        else:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt = dt.astimezone(timezone.utc)
    except ValueError:
        raise MemoryError(f"Not a date I understand: {text!r}. "
                          "Use YYYY-MM-DD or an ISO datetime.")
    return dt.strftime("%Y-%m-%dT%H:%M:%SZ")


def _iso_to_dt(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(
            str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def integrity_hash(memory: dict) -> str:
    """Tamper-evidence hash over a memory's meaningful fields.

    Recomputed on every legitimate write; verified on read. A row
    edited behind LocalBotz's back (or corrupted) fails the check
    and is quarantined instead of recalled.
    """
    tags = memory.get("tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except Exception:
            tags = [tags]
    canonical = "|".join([
        str(memory.get("id") or ""), str(memory.get("scope") or ""),
        str(memory.get("kind") or ""),
        str(memory.get("memory_type") or ""),
        str(memory.get("title") or ""),
        str(memory.get("content") or ""),
        ",".join(sorted(str(t) for t in tags)),
        str(memory.get("source") or ""),
        str(memory.get("trust_level") or ""),
        str(memory.get("valid_from") or ""),
        str(memory.get("valid_until") or ""),
        str(memory.get("superseded_by") or ""),
        str(memory.get("session_id") or ""),
        str(memory.get("expires_at") or ""),
    ])
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# -- knowledge-graph extraction (rule-based) ---------------------------
_ENTITY_STOP = {
    "The", "This", "That", "It", "In", "On", "At", "For", "With",
    "When", "After", "Before", "Always", "Never", "Use", "Uses",
    "Keep", "Make", "Add", "Set", "Note", "Remember",
    "User", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday",
    "Saturday", "Sunday", "January", "February", "March", "April",
    "May", "June", "July", "August", "September", "October",
    "November", "December",
}
_CAP_PHRASE = re.compile(
    r"\b([A-Z][A-Za-z0-9&'-]*(?:\s+(?:[A-Z][A-Za-z0-9&'-]*|"
    r"of|the|and|for)){0,3})\b")
_RELATION_RE = re.compile(
    r"\b(works at|works for|located in|based in|lives in|owns|uses|"
    r"prefers|manages|leads|depends on|part of|member of|created|"
    r"built|reports to|married to|friend of|supplier for|client of)\b",
    re.IGNORECASE)


def extract_entities(title: str, content: str, kind: str = "",
                     tags=None, scope: str = "") -> dict:
    """Rule-based entities + relations from one memory.

    Capitalized phrases, quoted names, tags (topics), the scope's
    agent/project, and the title of person/project memories become
    entities. A relation verb between two entities in the text makes
    a typed edge; other co-occurring pairs get ``related_to``.
    Returns {"entities": [{name, type}], "edges": [{src, dst,
    relation}]} with names as written (first-seen casing).
    """
    text = f"{title}. {content}"
    found: dict[str, dict] = {}

    def add(name, etype="entity"):
        name = re.sub(r"\s+", " ", str(name or "")).strip(" .,;:'\"")
        # Trim trailing connector words from capitalized phrases.
        name = re.sub(r"\s+(of|the|and|for)$", "", name,
                      flags=re.IGNORECASE)
        if len(name) < 2 or name in _ENTITY_STOP:
            return None
        key = name.lower()
        if key not in found:
            found[key] = {"name": name, "type": etype}
        elif etype != "entity" and found[key]["type"] == "entity":
            found[key]["type"] = etype
        return found[key]["name"]

    for quoted in re.findall(r"[\"“]([^\"”]{2,60})[\"”]", text):
        add(quoted)
    for phrase in _CAP_PHRASE.findall(text):
        words = phrase.split()
        if len(words) == 1 and words[0] in _ENTITY_STOP:
            continue
        add(phrase)
    for tag in tags or []:
        if ":" not in str(tag):
            add(str(tag).replace("-", " ").title(), "topic")
    if scope.startswith("agent:"):
        add(scope.split(":", 1)[1], "agent")
    if scope.startswith("project:"):
        add(scope.split(":", 1)[1].replace("-", " ").title(), "project")
    if kind in ("person", "project") and title and \
            len(title.split()) <= 3 and all(
                word[:1].isupper() for word in title.split()):
        add(title, kind)

    entities = list(found.values())[:24]
    names = [e["name"] for e in entities]
    edges = []
    seen_edges = set()
    # Typed edges: entity ... relation verb ... entity, in order.
    lowered = text.lower()
    positions = []
    for name in names:
        idx = lowered.find(name.lower())
        if idx >= 0:
            positions.append((idx, name))
    positions.sort()
    for match in _RELATION_RE.finditer(text):
        before = [n for i, n in positions if i < match.start()]
        after = [n for i, n in positions if i > match.end()]
        if before and after and before[-1] != after[0]:
            key = (before[-1], after[0], match.group(1).lower())
            # One typed edge per (src, relation): repeated mentions
            # in title+content otherwise invent spurious edges.
            if key not in seen_edges and not any(
                    e[0] == key[0] and e[2] == key[2]
                    for e in seen_edges):
                seen_edges.add(key)
                edges.append({"src": key[0], "dst": key[1],
                              "relation": key[2].replace(" ", "_")})
    # Co-occurrence edges for the rest (capped, undirected once).
    typed_pairs = {(e["src"], e["dst"]) for e in edges}
    for i, a in enumerate(names[:10]):
        for b in names[i + 1:10]:
            if (a, b) in typed_pairs or (b, a) in typed_pairs:
                continue
            edges.append({"src": a, "dst": b,
                          "relation": "related_to"})
            if len(edges) >= 40:
                break
    return {"entities": entities, "edges": edges}


def subject_value(title: str, content: str):
    """(subject, value) for conflict detection, or (None, None).

    "Office wifi password policy is rotate monthly" -> subject
    "office wifi password policy". Falls back to a title of the
    form "Subject: value".
    """
    for text in (content, title):
        first = str(text or "").strip().split("\n")[0]
        match = re.match(
            r"^(.{3,70}?)\s+(?:is|are|was|were|:|=)\s+(.{2,200})$",
            first, re.IGNORECASE)
        if match:
            subject = normalize(match.group(1)).strip(" .")
            subject = re.sub(r"^(the|a|an)\s+", "", subject)
            if len(subject.split()) <= 8:
                return subject, normalize(match.group(2)).strip(" .")
    return None, None


class MemoryStore:
    """Agent memory over one app data directory.

    ``chat_fn(messages) -> str | {text}`` extracts auto-capture
    candidates (default: hub-cheap via Creator Hub). ``embed_fn(texts)
    -> list[list[float]]`` provides embeddings (default: hub/engine
    ``/v1/embeddings``). Both are injection points for tests; neither
    is required — memory works fully offline with FTS search.
    """

    def __init__(self, data_dir: Path, sidecar=None, chat_fn=None,
                 embed_fn=None, http_fn=None, secret_getter=None,
                 secret_setter=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "memory"
        self.db_path = self.root / "memory.db"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self.embed_fn = embed_fn
        # Connector seams: HTTP + the LocalBotz secret store. When
        # a sidecar is wired, its get_secret/store_secret are used
        # unless explicit callables were injected (tests).
        self.http_fn = http_fn
        self.secret_getter = secret_getter or (
            (lambda name: sidecar.get_secret(name))
            if sidecar is not None
            and hasattr(sidecar, "get_secret") else None)
        self.secret_setter = secret_setter or (
            (lambda name, value: sidecar.store_secret(name, value))
            if sidecar is not None
            and hasattr(sidecar, "store_secret") else None)
        self._connectors = None
        self._lock = threading.RLock()
        self._fts = False
        self._init_db()

    # -- storage -------------------------------------------------------
    def _conn(self) -> sqlite3.Connection:
        self.root.mkdir(parents=True, exist_ok=True)
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self) -> None:
        with self._lock, self._conn() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS memories (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'user',
                    kind TEXT NOT NULL DEFAULT 'fact',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    source TEXT NOT NULL DEFAULT 'manual',
                    confidence REAL NOT NULL DEFAULT 1.0,
                    content_hash TEXT NOT NULL,
                    embedding TEXT,
                    embedding_model TEXT NOT NULL DEFAULT '',
                    pinned INTEGER NOT NULL DEFAULT 0,
                    archived INTEGER NOT NULL DEFAULT 0,
                    use_count INTEGER NOT NULL DEFAULT 0,
                    last_used TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_memories_scope
                    ON memories(scope, archived);
                CREATE INDEX IF NOT EXISTS idx_memories_hash
                    ON memories(content_hash);
                CREATE TABLE IF NOT EXISTS review_queue (
                    id TEXT PRIMARY KEY,
                    scope TEXT NOT NULL DEFAULT 'user',
                    kind TEXT NOT NULL DEFAULT 'fact',
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    tags TEXT NOT NULL DEFAULT '[]',
                    source TEXT NOT NULL DEFAULT 'chat',
                    confidence REAL NOT NULL DEFAULT 0.7,
                    content_hash TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """)
            try:
                conn.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts "
                    "USING fts5(id UNINDEXED, title, content, tags)")
                self._fts = True
            except sqlite3.Error:
                self._fts = False  # LIKE fallback in search()
            self._migrate(conn)

    # Phase 2 columns/tables. Added with ALTER TABLE so existing
    # databases upgrade in place; backfill fills type/trust/validity/
    # integrity/graph for rows saved before Phase 2.
    _NEW_MEMORY_COLUMNS = {
        "memory_type": "TEXT NOT NULL DEFAULT 'semantic'",
        "session_id": "TEXT NOT NULL DEFAULT ''",
        "expires_at": "TEXT",
        "valid_from": "TEXT",
        "valid_until": "TEXT",
        "superseded_by": "TEXT",
        "trust_level": "TEXT NOT NULL DEFAULT 'user'",
        "integrity_hash": "TEXT NOT NULL DEFAULT ''",
        "quarantined": "INTEGER NOT NULL DEFAULT 0",
    }
    _NEW_REVIEW_COLUMNS = {
        "memory_type": "TEXT NOT NULL DEFAULT 'semantic'",
        "session_id": "TEXT NOT NULL DEFAULT ''",
        "expires_at": "TEXT",
        "valid_from": "TEXT",
        "valid_until": "TEXT",
        "trust_level": "TEXT NOT NULL DEFAULT 'agent'",
        "reason": "TEXT NOT NULL DEFAULT ''",
    }

    def _migrate(self, conn) -> None:
        for table, columns in (("memories", self._NEW_MEMORY_COLUMNS),
                               ("review_queue",
                                self._NEW_REVIEW_COLUMNS)):
            existing = {r[1] for r in conn.execute(
                f"PRAGMA table_info({table})")}
            for name, decl in columns.items():
                if name not in existing:
                    conn.execute(
                        f"ALTER TABLE {table} ADD COLUMN {name} {decl}")
        conn.executescript(
            """
            CREATE TABLE IF NOT EXISTS entities (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                normalized TEXT NOT NULL,
                type TEXT NOT NULL DEFAULT 'entity',
                scope TEXT NOT NULL DEFAULT 'user',
                mention_count INTEGER NOT NULL DEFAULT 0,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                UNIQUE(normalized, scope)
            );
            CREATE TABLE IF NOT EXISTS memory_entities (
                memory_id TEXT NOT NULL,
                entity_id TEXT NOT NULL,
                PRIMARY KEY (memory_id, entity_id)
            );
            CREATE TABLE IF NOT EXISTS edges (
                id TEXT PRIMARY KEY,
                src_entity_id TEXT NOT NULL,
                dst_entity_id TEXT NOT NULL,
                relation TEXT NOT NULL DEFAULT 'related_to',
                memory_id TEXT NOT NULL,
                scope TEXT NOT NULL DEFAULT 'user',
                created_at TEXT NOT NULL,
                UNIQUE(src_entity_id, dst_entity_id, relation,
                       memory_id)
            );
            CREATE TABLE IF NOT EXISTS consolidation_runs (
                id TEXT PRIMARY KEY,
                created_at TEXT NOT NULL,
                dry_run INTEGER NOT NULL DEFAULT 1,
                report TEXT NOT NULL DEFAULT '{}'
            );
            CREATE INDEX IF NOT EXISTS idx_memories_type
                ON memories(memory_type, archived);
            CREATE INDEX IF NOT EXISTS idx_edges_src
                ON edges(src_entity_id);
            CREATE INDEX IF NOT EXISTS idx_edges_dst
                ON edges(dst_entity_id);
            """)
        # Backfill pre-Phase-2 rows (idempotent: only blank hashes).
        rows = conn.execute(
            "SELECT * FROM memories WHERE integrity_hash = ''"
        ).fetchall()
        for row in rows:
            memory = dict(row)
            memory["memory_type"] = KIND_MEMORY_TYPE.get(
                memory["kind"], "semantic")
            memory["trust_level"] = SOURCE_TRUST.get(
                memory["source"], "user")
            memory["valid_from"] = memory.get("valid_from") or \
                memory["created_at"]
            try:
                memory["tags"] = json.loads(memory.get("tags") or "[]")
            except Exception:
                memory["tags"] = []
            conn.execute(
                "UPDATE memories SET memory_type=?, trust_level=?,"
                " valid_from=?, integrity_hash=? WHERE id=?",
                (memory["memory_type"], memory["trust_level"],
                 memory["valid_from"], integrity_hash(memory),
                 memory["id"]))
            self._graph_sync(conn, memory)

    def _fts_sync(self, conn, memory: dict) -> None:
        if not self._fts:
            return
        conn.execute("DELETE FROM memories_fts WHERE id = ?",
                     (memory["id"],))
        conn.execute(
            "INSERT INTO memories_fts (id, title, content, tags) "
            "VALUES (?, ?, ?, ?)",
            (memory["id"], memory["title"], memory["content"],
             " ".join(memory["tags"])))

    @staticmethod
    def _row(row) -> dict:
        d = dict(row)
        try:
            d["tags"] = json.loads(d.get("tags") or "[]")
        except Exception:
            d["tags"] = []
        d["pinned"] = bool(d.get("pinned"))
        d["archived"] = bool(d.get("archived"))
        d["quarantined"] = bool(d.get("quarantined"))
        d.setdefault("memory_type", KIND_MEMORY_TYPE.get(
            d.get("kind"), "semantic"))
        d.setdefault("trust_level", SOURCE_TRUST.get(
            d.get("source"), "user"))
        d["trust_score"] = TRUST_LEVELS.get(d["trust_level"], 0.5)
        # Integrity: verified here, enforced by callers (search and
        # recall exclude failures; list/get flag them). Review-queue
        # rows have no hash and are not checked.
        stored = d.pop("integrity_hash", "") or ""
        if stored:
            d["integrity_ok"] = stored == integrity_hash(d)
            if not d["integrity_ok"]:
                d["quarantined"] = True
        else:
            d["integrity_ok"] = True
        d.pop("embedding", None)  # vectors never leave the store
        return d

    def _quarantine_tampered(self, memories: list[dict]) -> None:
        """Persist quarantine for rows whose integrity hash failed."""
        bad = [m["id"] for m in memories if not m.get("integrity_ok")]
        if not bad:
            return
        try:
            with self._lock, self._conn() as conn:
                conn.executemany(
                    "UPDATE memories SET quarantined = 1 WHERE id = ?",
                    [(mid,) for mid in bad])
        except sqlite3.Error:
            pass

    # -- knowledge graph storage --------------------------------------
    def _graph_sync(self, conn, memory: dict) -> None:
        """(Re)extract entities/edges for one memory inside ``conn``."""
        conn.execute("DELETE FROM memory_entities WHERE memory_id = ?",
                     (memory["id"],))
        conn.execute("DELETE FROM edges WHERE memory_id = ?",
                     (memory["id"],))
        extracted = self._extract_graph(memory)
        now = _now_iso()
        ids = {}
        for entity in extracted["entities"]:
            normalized = normalize(entity["name"])
            row = conn.execute(
                "SELECT id FROM entities WHERE normalized = ?"
                " AND scope = ?", (normalized, memory["scope"])
            ).fetchone()
            if row:
                entity_id = row[0]
                conn.execute(
                    "UPDATE entities SET type = CASE WHEN type ="
                    " 'entity' THEN ? ELSE type END, updated_at = ?"
                    " WHERE id = ?",
                    (entity["type"], now, entity_id))
            else:
                entity_id = f"ent_{uuid.uuid4().hex[:12]}"
                conn.execute(
                    "INSERT INTO entities (id, name, normalized,"
                    " type, scope, mention_count, created_at,"
                    " updated_at) VALUES (?, ?, ?, ?, ?, 0, ?, ?)",
                    (entity_id, entity["name"], normalized,
                     entity["type"], memory["scope"], now, now))
            ids[entity["name"]] = entity_id
            conn.execute(
                "INSERT OR IGNORE INTO memory_entities"
                " (memory_id, entity_id) VALUES (?, ?)",
                (memory["id"], entity_id))
        for edge in extracted["edges"]:
            src, dst = ids.get(edge["src"]), ids.get(edge["dst"])
            if not src or not dst or src == dst:
                continue
            conn.execute(
                "INSERT OR IGNORE INTO edges (id, src_entity_id,"
                " dst_entity_id, relation, memory_id, scope,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (f"edge_{uuid.uuid4().hex[:12]}", src, dst,
                 edge["relation"], memory["id"], memory["scope"], now))
        conn.execute(
            "UPDATE entities SET mention_count = (SELECT COUNT(*) FROM"
            " memory_entities WHERE entity_id = entities.id)")

    def _extract_graph(self, memory: dict) -> dict:
        """Rule-based extraction, optionally enriched by the hub
        model when the user turned that on. Model failure or bad
        JSON falls back to rules — saving never blocks on it."""
        rules = extract_entities(
            memory["title"], memory["content"], memory.get("kind", ""),
            memory.get("tags") or [], memory.get("scope", ""))
        if not self.get_settings().get("graph_model_extraction"):
            return rules
        try:
            text = self._extract_chat([
                {"role": "system", "content":
                 "You extract a knowledge graph as strict JSON only."},
                {"role": "user", "content":
                 "Extract entities and relations from this memory. "
                 "Reply ONLY with JSON: {\"entities\": [{\"name\": "
                 "\"...\", \"type\": \"person|project|org|place|"
                 "topic|entity\"}], \"edges\": [{\"src\": \"...\", "
                 "\"dst\": \"...\", \"relation\": \"verb_phrase\"}]}."
                 f"\n\n{memory['title']}\n{memory['content']}"}])
            start, end = text.find("{"), text.rfind("}")
            parsed = json.loads(text[start:end + 1])
            entities = {normalize(e["name"]): e
                        for e in rules["entities"]}
            for item in parsed.get("entities") or []:
                name = str(item.get("name") or "").strip()[:80]
                if name and normalize(name) not in entities:
                    entities[normalize(name)] = {
                        "name": name,
                        "type": str(item.get("type") or "entity")[:30]}
            edges = list(rules["edges"])
            known = {e["name"] for e in entities.values()}
            for item in parsed.get("edges") or []:
                src = str(item.get("src") or "").strip()
                dst = str(item.get("dst") or "").strip()
                if src in known and dst in known and src != dst:
                    edges.append({
                        "src": src, "dst": dst,
                        "relation": re.sub(
                            r"[^a-z0-9_]+", "_",
                            str(item.get("relation")
                                or "related_to").lower())[:40]})
            return {"entities": list(entities.values())[:24],
                    "edges": edges[:40]}
        except Exception:
            return rules

    # -- settings --------------------------------------------------------
    _DEFAULT_SETTINGS = {"auto_capture": False, "recall": True,
                         "embedding_model": "", "recall_limit": 5,
                         "consolidation_nightly": False,
                         "consolidation_hour": 3,
                         "graph_model_extraction": False,
                         "working_ttl_hours": 24}

    def get_settings(self) -> dict:
        path = self.root / "settings.json"
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        return {**self._DEFAULT_SETTINGS, **data,
                "fts5": self._fts}

    def update_settings(self, patch: dict) -> dict:
        current = {k: v for k, v in self.get_settings().items()
                   if k != "fts5"}
        for key in ("auto_capture", "recall",
                    "consolidation_nightly", "graph_model_extraction"):
            if key in (patch or {}):
                current[key] = bool(patch[key])
        if "consolidation_hour" in (patch or {}):
            try:
                current["consolidation_hour"] = max(
                    0, min(23, int(patch["consolidation_hour"])))
            except (TypeError, ValueError):
                raise MemoryError("Consolidation hour must be 0-23.")
        if "working_ttl_hours" in (patch or {}):
            try:
                current["working_ttl_hours"] = max(
                    1, min(24 * 30, int(patch["working_ttl_hours"])))
            except (TypeError, ValueError):
                raise MemoryError("Working TTL must be hours, 1-720.")
        if "embedding_model" in (patch or {}):
            current["embedding_model"] = str(
                patch["embedding_model"] or "").strip()[:200]
        if "recall_limit" in (patch or {}):
            try:
                current["recall_limit"] = max(
                    1, min(20, int(patch["recall_limit"])))
            except (TypeError, ValueError):
                raise MemoryError("Recall limit must be a number 1-20.")
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.root / f"settings.json.tmp{os.getpid()}"
            tmp.write_text(json.dumps(current, indent=1),
                           encoding="utf-8")
            os.replace(tmp, self.root / "settings.json")
        return self.get_settings()

    # -- validation ------------------------------------------------------
    def _validate(self, data: dict, base: dict | None = None) -> dict:
        base = base or {}
        title = str(data.get("title", base.get("title", "")) or "")
        title = title.strip()[:MAX_TITLE]
        content = str(data.get("content", base.get("content", "")) or "")
        content = content.strip()[:MAX_CONTENT]
        if not title and content:
            title = content.split("\n")[0][:80]
        if not title or not content:
            raise MemoryError("A memory needs a title and some content.")
        scope = str(data.get("scope", base.get("scope", "user"))
                    or "user").strip()
        if not _SCOPE_RE.match(scope):
            raise MemoryError(
                "Scope must be user, team, agent:<name> or "
                "project:<name>.")
        kind = str(data.get("kind", base.get("kind", "fact"))
                   or "fact").strip().lower()
        if kind not in KINDS:
            raise MemoryError(
                f"Kind must be one of: {', '.join(KINDS)}.")
        raw_tags = data.get("tags", base.get("tags", []))
        if isinstance(raw_tags, str):
            raw_tags = [t.strip() for t in raw_tags.split(",")]
        tags = []
        for tag in raw_tags or []:
            tag = str(tag).strip().lower()[:40]
            if tag and tag not in tags:
                tags.append(tag)
        tags = tags[:12]
        source = str(data.get("source", base.get("source", "manual"))
                     or "manual").strip().lower()
        if source not in SOURCES:
            source = "manual"
        try:
            confidence = float(data.get(
                "confidence", base.get("confidence", 1.0)))
        except (TypeError, ValueError):
            confidence = 1.0
        confidence = max(0.0, min(1.0, confidence))
        memory_type = str(data.get(
            "memory_type", base.get("memory_type", "")) or ""
        ).strip().lower()
        if not memory_type:
            memory_type = KIND_MEMORY_TYPE.get(kind, "semantic")
        if memory_type not in MEMORY_TYPES:
            raise MemoryError(
                f"Memory type must be one of: {', '.join(MEMORY_TYPES)}.")
        session_id = str(data.get(
            "session_id", base.get("session_id", "")) or ""
        ).strip()[:80]
        expires_at = parse_iso(data.get(
            "expires_at", base.get("expires_at")))
        if memory_type == "working":
            if not session_id:
                raise MemoryError(
                    "Working memory needs a session_id — it is "
                    "short-lived scratch space for one session.")
            if not expires_at:
                ttl = data.get("ttl_seconds")
                try:
                    seconds = int(ttl) if ttl else int(
                        self.get_settings()["working_ttl_hours"]) * 3600
                except (TypeError, ValueError):
                    raise MemoryError("ttl_seconds must be a number.")
                expires_at = (datetime.now(timezone.utc)
                              + timedelta(seconds=max(1, seconds))
                              ).strftime("%Y-%m-%dT%H:%M:%SZ")
        trust_level = str(data.get(
            "trust_level", base.get("trust_level", "")) or ""
        ).strip().lower()
        if not trust_level:
            trust_level = SOURCE_TRUST.get(source, "user")
        if trust_level not in TRUST_LEVELS:
            raise MemoryError(
                "Trust level must be one of: "
                + ", ".join(TRUST_LEVELS) + ".")
        valid_from = parse_iso(data.get(
            "valid_from", base.get("valid_from")))
        valid_until = parse_iso(data.get(
            "valid_until", base.get("valid_until")))
        if valid_from and valid_until and valid_until <= valid_from:
            raise MemoryError(
                "valid_until must be after valid_from.")
        secret = detect_secret(f"{title}\n{content}\n{' '.join(tags)}")
        if secret:
            raise MemoryError(
                f"That looks like it contains {secret}. Memories are "
                "for facts and preferences — keys and passwords belong "
                "in the secret store, never in memory.")
        return {"title": title, "content": content, "scope": scope,
                "kind": kind, "tags": tags, "source": source,
                "confidence": confidence, "memory_type": memory_type,
                "session_id": session_id, "expires_at": expires_at,
                "trust_level": trust_level,
                "valid_from": valid_from, "valid_until": valid_until,
                "pinned": bool(data.get("pinned",
                                        base.get("pinned", False))),
                "archived": bool(data.get("archived",
                                          base.get("archived", False)))}

    # -- embeddings ------------------------------------------------------
    def _embed(self, texts: list[str]) -> list[list[float]] | None:
        """Vectors for texts, or None when unavailable (never raises)."""
        model = self.get_settings()["embedding_model"]
        if not model and self.sidecar is not None:
            # Fall back to Settings > Service model embedding pick.
            try:
                import service_models
                model = service_models.get_config(
                    self.sidecar).get("embedding") or ""
            except Exception:
                model = ""
        if not model or not texts:
            return None
        try:
            if self.embed_fn is not None:
                vectors = self.embed_fn(texts)
            elif self.sidecar is not None:
                try:
                    import hub_client
                except ImportError:
                    from . import hub_client  # type: ignore
                vectors = hub_client.embeddings(self.sidecar, model, texts)
            else:
                return None
            vectors = [[float(x) for x in v] for v in vectors]
            if len(vectors) != len(texts) or not all(vectors):
                return None
            return vectors
        except Exception:
            return None

    def _embed_one(self, title: str, content: str):
        vectors = self._embed([f"{title}\n{content}"])
        if not vectors:
            return None, ""
        return json.dumps(vectors[0]), \
            self.get_settings()["embedding_model"]

    # -- CRUD ------------------------------------------------------------
    def _find_duplicate(self, conn, clean: dict,
                        exclude_id: str = "") -> dict | None:
        """Exact-hash or near-duplicate active memory, if any."""
        rows = conn.execute(
            "SELECT * FROM memories WHERE archived = 0 AND id != ?",
            (exclude_id,)).fetchall()
        digest = content_hash(clean["content"])
        near = None
        for row in rows:
            if row["content_hash"] == digest:
                return {"memory": self._row(row), "exact": True,
                        "overlap": 1.0}
            score = overlap(clean["content"], row["content"])
            if score >= NEAR_DUP_OVERLAP and (
                    near is None or score > near["overlap"]):
                near = {"memory": self._row(row), "exact": False,
                        "overlap": round(score, 3)}
        return near

    def add(self, data: dict, allow_duplicate: bool = False) -> dict:
        """Save a memory. Duplicates are reported, not silently saved:
        the caller can update the existing memory or force with
        ``allow_duplicate=True``."""
        clean = self._validate(data or {})
        with self._lock, self._conn() as conn:
            dup = self._find_duplicate(conn, clean)
            if dup and not allow_duplicate:
                existing = dup["memory"]
                return {
                    "saved": False, "duplicate": True,
                    "exact": dup["exact"], "overlap": dup["overlap"],
                    "memory": existing,
                    "suggestion": (
                        f"This is already remembered as "
                        f"“{existing['title']}”. Update that memory "
                        "instead, or save anyway to keep both."),
                }
            embedding, embedding_model = self._embed_one(
                clean["title"], clean["content"])
            now = _now_iso()
            clean["valid_from"] = clean["valid_from"] or now
            memory = {
                "id": f"mem_{uuid.uuid4().hex[:12]}",
                **clean,
                "content_hash": content_hash(clean["content"]),
                "use_count": 0, "last_used": None,
                "superseded_by": None, "quarantined": False,
                "integrity_ok": True,
                "trust_score": TRUST_LEVELS[clean["trust_level"]],
                "created_at": now, "updated_at": now,
            }
            conn.execute(
                "INSERT INTO memories (id, scope, kind, title, content,"
                " tags, source, confidence, content_hash, embedding,"
                " embedding_model, pinned, archived, use_count,"
                " last_used, created_at, updated_at, memory_type,"
                " session_id, expires_at, valid_from, valid_until,"
                " superseded_by, trust_level, integrity_hash,"
                " quarantined) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL,"
                " ?, ?, ?, ?, ?, ?, ?, NULL, ?, ?, 0)",
                (memory["id"], clean["scope"], clean["kind"],
                 clean["title"], clean["content"],
                 json.dumps(clean["tags"]), clean["source"],
                 clean["confidence"], memory["content_hash"],
                 embedding, embedding_model,
                 int(clean["pinned"]), int(clean["archived"]),
                 now, now, clean["memory_type"], clean["session_id"],
                 clean["expires_at"], clean["valid_from"],
                 clean["valid_until"], clean["trust_level"],
                 integrity_hash(memory)))
            self._fts_sync(conn, memory)
            self._graph_sync(conn, memory)
            return {"saved": True, "duplicate": False, "memory": memory}

    def get(self, memory_id: str) -> dict | None:
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?",
                               (str(memory_id or ""),)).fetchone()
            memory = self._row(row) if row else None
        if memory:
            self._quarantine_tampered([memory])
        return memory

    def update(self, memory_id: str, patch: dict) -> dict:
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?",
                               (str(memory_id or ""),)).fetchone()
            if not row:
                raise MemoryError("No such memory.")
            base = self._row(row)
            clean = self._validate(patch or {}, base=base)
            content_changed = clean["content"] != base["content"] or \
                clean["title"] != base["title"]
            if content_changed:
                embedding, embedding_model = self._embed_one(
                    clean["title"], clean["content"])
            else:
                embedding = row["embedding"]
                embedding_model = row["embedding_model"]
            now = _now_iso()
            clean["valid_from"] = clean["valid_from"] or \
                base.get("created_at") or now
            memory = {**base, **clean,
                      "content_hash": content_hash(clean["content"]),
                      "updated_at": now, "quarantined": False,
                      "integrity_ok": True,
                      "trust_score": TRUST_LEVELS[clean["trust_level"]]}
            conn.execute(
                "UPDATE memories SET scope=?, kind=?, title=?,"
                " content=?, tags=?, source=?, confidence=?,"
                " content_hash=?, embedding=?, embedding_model=?,"
                " pinned=?, archived=?, updated_at=?, memory_type=?,"
                " session_id=?, expires_at=?, valid_from=?,"
                " valid_until=?, trust_level=?, integrity_hash=?,"
                " quarantined=0 WHERE id=?",
                (clean["scope"], clean["kind"], clean["title"],
                 clean["content"], json.dumps(clean["tags"]),
                 clean["source"], clean["confidence"],
                 content_hash(clean["content"]), embedding,
                 embedding_model, int(clean["pinned"]),
                 int(clean["archived"]), now, clean["memory_type"],
                 clean["session_id"], clean["expires_at"],
                 clean["valid_from"], clean["valid_until"],
                 clean["trust_level"], integrity_hash(memory),
                 base["id"]))
            self._fts_sync(conn, memory)
            self._graph_sync(conn, memory)
            return {"saved": True, "memory": memory}

    def forget(self, memory_id: str) -> dict:
        """Hard delete — the memory is gone, not archived."""
        with self._lock, self._conn() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?",
                               (str(memory_id or ""),))
            conn.execute(
                "DELETE FROM memory_entities WHERE memory_id = ?",
                (str(memory_id or ""),))
            conn.execute("DELETE FROM edges WHERE memory_id = ?",
                         (str(memory_id or ""),))
            conn.execute(
                "DELETE FROM entities WHERE id NOT IN"
                " (SELECT entity_id FROM memory_entities)")
            conn.execute(
                "UPDATE entities SET mention_count = (SELECT COUNT(*)"
                " FROM memory_entities"
                " WHERE entity_id = entities.id)")
            if self._fts:
                conn.execute("DELETE FROM memories_fts WHERE id = ?",
                             (str(memory_id or ""),))
            return {"deleted": cur.rowcount > 0,
                    "id": str(memory_id or "")}

    @staticmethod
    def allowed_scopes(agent: str = "", project: str = "",
                       scopes: list[str] | None = None):
        """Scope isolation. With an agent and/or project context,
        only user + team + that agent/project are visible — other
        agents' and projects' memories can never leak in, even if
        the caller also passes a wider ``scopes`` list. Returns None
        when unrestricted (the user's own Memory page)."""
        if not agent and not project:
            return list(scopes) if scopes else None
        allowed = {"user", "team"}
        if agent:
            allowed.add(f"agent:{agent}")
        if project:
            allowed.add(f"project:{project}")
        if scopes:
            allowed &= set(scopes)
        return sorted(allowed)

    def expire_working(self, now: str | None = None) -> dict:
        """Delete working memories past their TTL. Returns count."""
        now = parse_iso(now) or _now_iso()
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT id FROM memories WHERE memory_type = 'working'"
                " AND expires_at IS NOT NULL AND expires_at <= ?",
                (now,)).fetchall()
            for (memory_id,) in rows:
                conn.execute("DELETE FROM memories WHERE id = ?",
                             (memory_id,))
                conn.execute(
                    "DELETE FROM memory_entities WHERE memory_id = ?",
                    (memory_id,))
                conn.execute("DELETE FROM edges WHERE memory_id = ?",
                             (memory_id,))
                if self._fts:
                    conn.execute(
                        "DELETE FROM memories_fts WHERE id = ?",
                        (memory_id,))
            if rows:
                conn.execute(
                    "DELETE FROM entities WHERE id NOT IN"
                    " (SELECT entity_id FROM memory_entities)")
        return {"expired": len(rows), "at": now}

    def list(self, scope: str = "", kind: str = "", tag: str = "",
             pinned_only: bool = False, include_archived: bool = False,
             limit: int = 200, memory_type: str = "",
             session_id: str = "", agent: str = "", project: str = "",
             scopes: list[str] | None = None,
             include_superseded: bool = False,
             as_of: str | None = None) -> list[dict]:
        self.expire_working()
        allowed = self.allowed_scopes(agent, project, scopes)
        if scope and allowed is not None and scope not in allowed:
            return []  # fail closed: outside the caller's context
        clauses, params = [], []
        if not include_archived:
            clauses.append("archived = 0")
        if allowed is not None:
            if not allowed:
                return []
            clauses.append(
                f"scope IN ({', '.join('?' for _ in allowed)})")
            params.extend(allowed)
        elif scope:
            clauses.append("scope = ?")
            params.append(scope)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if memory_type:
            clauses.append("memory_type = ?")
            params.append(memory_type)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        if pinned_only:
            clauses.append("pinned = 1")
        moment = parse_iso(as_of)
        if moment:
            clauses.append("(valid_from IS NULL OR valid_from <= ?)")
            params.append(moment)
            clauses.append("(valid_until IS NULL OR valid_until > ?)")
            params.append(moment)
        elif not include_superseded:
            clauses.append("superseded_by IS NULL")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit = max(1, min(1000, int(limit or 200)))
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM memories {where} "
                "ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                (*params, limit)).fetchall()
        memories = [self._row(r) for r in rows]
        self._quarantine_tampered(memories)
        if tag:
            memories = [m for m in memories
                        if tag.lower() in m["tags"]]
        return memories

    def stats(self) -> dict:
        with self._lock, self._conn() as conn:
            total = conn.execute(
                "SELECT COUNT(*) FROM memories").fetchone()[0]
            archived = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE archived = 1"
            ).fetchone()[0]
            pinned = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE pinned = 1"
            ).fetchone()[0]
            by_kind = dict(conn.execute(
                "SELECT kind, COUNT(*) FROM memories GROUP BY kind"
            ).fetchall())
            by_scope = dict(conn.execute(
                "SELECT scope, COUNT(*) FROM memories GROUP BY scope"
            ).fetchall())
            review = conn.execute(
                "SELECT COUNT(*) FROM review_queue").fetchone()[0]
            embedded = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE embedding IS NOT NULL"
            ).fetchone()[0]
            by_type = dict(conn.execute(
                "SELECT memory_type, COUNT(*) FROM memories"
                " GROUP BY memory_type").fetchall())
            entities = conn.execute(
                "SELECT COUNT(*) FROM entities").fetchone()[0]
            edges = conn.execute(
                "SELECT COUNT(*) FROM edges").fetchone()[0]
            quarantined = conn.execute(
                "SELECT COUNT(*) FROM memories WHERE quarantined = 1"
            ).fetchone()[0]
            superseded = conn.execute(
                "SELECT COUNT(*) FROM memories"
                " WHERE superseded_by IS NOT NULL").fetchone()[0]
            last_run = conn.execute(
                "SELECT created_at, dry_run FROM consolidation_runs"
                " ORDER BY created_at DESC LIMIT 1").fetchone()
        return {"total": total, "active": total - archived,
                "archived": archived, "pinned": pinned,
                "by_kind": by_kind, "by_scope": by_scope,
                "by_type": by_type, "entities": entities,
                "edges": edges, "quarantined": quarantined,
                "superseded": superseded,
                "last_consolidation": (
                    {"at": last_run[0], "dry_run": bool(last_run[1])}
                    if last_run else None),
                "review_pending": review, "embedded": embedded,
                "fts5": self._fts}

    # -- search ------------------------------------------------------------
    def _candidate_rows(self, scope="", kind="", scopes=None,
                        memory_type="", session_id="", agent="",
                        project="", as_of=None,
                        include_superseded=False):
        """Filtered, integrity-checked candidate memories (dicts,
        embeddings kept under ``_embedding`` for scoring only)."""
        allowed = self.allowed_scopes(agent, project, scopes)
        if scope and allowed is not None and scope not in allowed:
            return []
        clauses, params = ["archived = 0", "quarantined = 0"], []
        if allowed is not None:
            if not allowed:
                return []
            clauses.append(
                f"scope IN ({', '.join('?' for _ in allowed)})")
            params.extend(allowed)
        elif scope:
            clauses.append("scope = ?")
            params.append(scope)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if memory_type:
            clauses.append("memory_type = ?")
            params.append(memory_type)
        if session_id:
            clauses.append("session_id = ?")
            params.append(session_id)
        moment = parse_iso(as_of) or _now_iso()
        clauses.append("(valid_from IS NULL OR valid_from <= ?)")
        params.append(moment)
        clauses.append("(valid_until IS NULL OR valid_until > ?)")
        params.append(moment)
        if not include_superseded and not as_of:
            clauses.append("superseded_by IS NULL")
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM memories WHERE "
                + " AND ".join(clauses), params).fetchall()
        memories = []
        for row in rows:
            memory = self._row(row)
            memory["_embedding"] = row["embedding"]
            memory["_embedding_model"] = row["embedding_model"]
            memories.append(memory)
        self._quarantine_tampered(memories)
        return [m for m in memories if m.get("integrity_ok")]

    def _fts_scores(self, query: str) -> dict:
        """id -> 0..1 BM25-ish score from FTS5 ({} when unavailable)."""
        if not self._fts:
            return {}
        tokens = sorted(_tokens(query))
        if not tokens:
            return {}
        match = " OR ".join(f'"{t}"*' for t in tokens)
        try:
            with self._lock, self._conn() as conn:
                rows = conn.execute(
                    "SELECT id, bm25(memories_fts) AS rank"
                    " FROM memories_fts WHERE memories_fts MATCH ?",
                    (match,)).fetchall()
        except sqlite3.Error:
            return {}
        if not rows:
            return {}
        # bm25: more negative = better. Normalize best -> 1.
        best = min(r["rank"] for r in rows)
        worst = max(r["rank"] for r in rows)
        span = (worst - best) or 1.0
        return {r["id"]: round(0.35 + 0.65 * (worst - r["rank"]) / span, 4)
                if len(rows) > 1 else 1.0 for r in rows}

    def _graph_scores(self, query: str, candidate_ids: set,
                      allowed) -> dict:
        """id -> graph boost. Entities named in the query boost their
        memories directly (1.0); memories of neighbor entities (one
        edge away) get 0.5. Scope isolation applies to the graph."""
        tokens = _tokens(query)
        if not tokens:
            return {}
        with self._lock, self._conn() as conn:
            entities = conn.execute(
                "SELECT id, name, normalized, scope FROM entities"
            ).fetchall()
            matched = []
            for entity in entities:
                if allowed is not None and \
                        entity["scope"] not in allowed:
                    continue
                name_tokens = _tokens(entity["name"])
                if name_tokens and name_tokens <= tokens:
                    matched.append(entity["id"])
            if not matched:
                return {}
            marks = ", ".join("?" for _ in matched)
            direct = {r[0] for r in conn.execute(
                f"SELECT memory_id FROM memory_entities"
                f" WHERE entity_id IN ({marks})", matched)}
            neighbor_entities = {r[0] for r in conn.execute(
                f"SELECT dst_entity_id FROM edges"
                f" WHERE src_entity_id IN ({marks})"
                f" UNION SELECT src_entity_id FROM edges"
                f" WHERE dst_entity_id IN ({marks})",
                (*matched, *matched))}
            neighbor = set()
            if neighbor_entities:
                nmarks = ", ".join("?" for _ in neighbor_entities)
                neighbor = {r[0] for r in conn.execute(
                    f"SELECT memory_id FROM memory_entities"
                    f" WHERE entity_id IN ({nmarks})",
                    tuple(neighbor_entities))}
        scores = {}
        for memory_id in neighbor & candidate_ids:
            scores[memory_id] = 0.5
        for memory_id in direct & candidate_ids:
            scores[memory_id] = 1.0
        return scores

    def search(self, query: str, scope: str = "", kind: str = "",
               scopes: list[str] | None = None, limit: int = 10,
               semantic: bool = True, memory_type: str = "",
               session_id: str = "", agent: str = "",
               project: str = "", as_of: str | None = None,
               include_superseded: bool = False) -> dict:
        """Hybrid ranked search with explained scores.

        Signals (weighted, renormalized over those available):
        vector embeddings, FTS5 BM25, keyword overlap, knowledge
        graph boost. Rerank adds recency, pin, use-count and trust.
        ``method`` names the strongest signal family (semantic /
        fts / keyword / graph / recent) for compatibility, and each
        result carries ``explain`` with every component. Agent /
        project context makes scope isolation mandatory; ``as_of``
        searches history as it was valid then.
        """
        query = str(query or "").strip()
        limit = max(1, min(100, int(limit or 10)))
        self.expire_working()
        candidates = self._candidate_rows(
            scope=scope, kind=kind, scopes=scopes,
            memory_type=memory_type, session_id=session_id,
            agent=agent, project=project, as_of=as_of,
            include_superseded=include_superseded)
        if not query:
            candidates.sort(
                key=lambda m: (m["pinned"], m["updated_at"]),
                reverse=True)
            results = []
            for memory in candidates[:limit]:
                memory.pop("_embedding", None)
                memory.pop("_embedding_model", None)
                results.append({**memory, "score": 0.0,
                                "match": "recent",
                                "explain": {"total": 0.0,
                                            "reasons": ["recent"]}})
            return {"method": "recent", "hybrid": False,
                    "results": results}

        allowed = self.allowed_scopes(agent, project, scopes)
        candidate_ids = {m["id"] for m in candidates}
        fts = {k: v for k, v in self._fts_scores(query).items()
               if k in candidate_ids}
        graph = self._graph_scores(query, candidate_ids, allowed)
        vectors = {}
        model = self.get_settings()["embedding_model"]
        if semantic and model:
            query_vectors = self._embed([query])
            if query_vectors:
                for memory in candidates:
                    if memory.get("_embedding") and \
                            memory.get("_embedding_model") == model:
                        try:
                            vector = json.loads(memory["_embedding"])
                        except Exception:
                            continue
                        score = cosine(query_vectors[0], vector)
                        if score > 0.2:
                            vectors[memory["id"]] = round(score, 4)
        tokens = sorted(_tokens(query))
        keyword = {}
        for memory in candidates:
            title_hits = sum(1 for t in tokens
                             if t in normalize(memory["title"]))
            haystack = normalize(
                f"{memory['title']} {memory['content']} "
                f"{' '.join(memory['tags'])}")
            hits = sum(1 for t in tokens if t in haystack)
            if hits:
                keyword[memory["id"]] = round(
                    min(1.0, hits / max(1, len(tokens))
                        + 0.15 * title_hits / max(1, len(tokens))), 4)

        weights = {"vector": 0.45, "fts": 0.35, "keyword": 0.20,
                   "graph": 0.25}
        available = {"vector": bool(vectors), "fts": bool(fts),
                     "keyword": bool(keyword), "graph": bool(graph)}
        total_weight = sum(w for name, w in weights.items()
                           if available[name]) or 1.0
        now = datetime.now(timezone.utc)
        scored = []
        for memory in candidates:
            signals = {"vector": vectors.get(memory["id"], 0.0),
                       "fts": fts.get(memory["id"], 0.0),
                       "keyword": keyword.get(memory["id"], 0.0),
                       "graph": graph.get(memory["id"], 0.0)}
            if not any(signals.values()):
                continue
            relevance = sum(weights[name] * signals[name]
                            for name in weights) / total_weight
            updated = _iso_to_dt(memory["updated_at"]) or now
            age_days = max(0.0, (now - updated).total_seconds()
                           / 86400)
            recency = round(math.exp(-age_days / 180.0) * 0.05, 4)
            pin = 0.08 if memory["pinned"] else 0.0
            use = round(min(0.06, math.log1p(
                memory.get("use_count") or 0) * 0.02), 4)
            trust = round(memory["trust_score"] * 0.05, 4)
            confidence = round(
                float(memory.get("confidence") or 0) * 0.03, 4)
            total = round(relevance + recency + pin + use + trust
                          + confidence, 4)
            reasons = [name for name, value in signals.items()
                       if value > 0]
            if pin:
                reasons.append("pinned")
            memory.pop("_embedding", None)
            memory.pop("_embedding_model", None)
            scored.append({**memory, "score": total,
                           "match": "+".join(reasons) or "hybrid",
                           "explain": {
                               **signals, "relevance": round(
                                   relevance, 4),
                               "recency": recency, "pinned": pin,
                               "use_count": use, "trust": trust,
                               "confidence": confidence,
                               "total": total, "reasons": reasons}})
        scored.sort(key=lambda m: (-m["score"], m["updated_at"]))
        if vectors:
            method = "semantic"
        elif fts:
            method = "fts"
        elif keyword:
            method = "keyword"
        elif graph:
            method = "graph"
        else:
            method = "fts" if self._fts else "keyword"
        return {"method": method,
                "hybrid": sum(available.values()) > 1,
                "signals": [n for n, on in available.items() if on],
                "results": scored[:limit]}

    def embedding_vectors(self, memory_ids: list[str]) -> dict:
        """id -> vector for connector push (never via the API)."""
        if not memory_ids:
            return {}
        marks = ", ".join("?" for _ in memory_ids)
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT id, embedding FROM memories"
                f" WHERE id IN ({marks}) AND embedding IS NOT NULL",
                tuple(memory_ids)).fetchall()
        out = {}
        for row in rows:
            try:
                out[row["id"]] = json.loads(row["embedding"])
            except Exception:
                continue
        return out

    # -- recall ------------------------------------------------------------
    def recall(self, query: str, scopes: list[str] | None = None,
               limit: int | None = None, agent: str = "",
               project: str = "", session_id: str = "") -> dict:
        """Top memories for a run + the system-prompt block. Marks
        them used. Empty when recall is switched off. Agent/project
        context enforces scope isolation; session_id also recalls
        that session's working memory."""
        settings = self.get_settings()
        if not settings["recall"]:
            return {"memories": [], "prompt_block": "",
                    "method": "off"}
        limit = limit or settings["recall_limit"]
        found = self.search(query, scopes=scopes, limit=limit,
                            agent=agent, project=project)
        memories = found["results"]
        if session_id:
            seen_working = {m["id"] for m in memories}
            for memory in self.list(memory_type="working",
                                    session_id=session_id, limit=20,
                                    agent=agent, project=project,
                                    scopes=scopes):
                if memory["id"] not in seen_working and \
                        memory.get("integrity_ok"):
                    memories.append({**memory, "score": 0.0,
                                     "match": "working"})
        # Pinned memories always ride along (scope permitting).
        seen = {m["id"] for m in memories}
        for memory in self.list(pinned_only=True, limit=50,
                                agent=agent, project=project,
                                scopes=scopes):
            if memory["id"] in seen or not memory.get("integrity_ok"):
                continue
            memories.append({**memory, "score": 0.0,
                             "match": "pinned"})
            if len(memories) >= limit + 5:
                break
        if memories:
            now = _now_iso()
            with self._lock, self._conn() as conn:
                conn.executemany(
                    "UPDATE memories SET use_count = use_count + 1,"
                    " last_used = ? WHERE id = ?",
                    [(now, m["id"]) for m in memories])
        return {"memories": memories,
                "prompt_block": format_recall(memories),
                "method": found["method"]}

    # -- review queue --------------------------------------------------------
    def enqueue_candidate(self, data: dict) -> dict:
        """Queue a candidate memory for user review (never auto-save)."""
        clean = self._validate(data or {})
        digest = content_hash(clean["content"])
        with self._lock, self._conn() as conn:
            dup = self._find_duplicate(conn, clean)
            if dup:
                return {"queued": False, "duplicate": True,
                        "memory": dup["memory"]}
            queued = conn.execute(
                "SELECT id FROM review_queue WHERE content_hash = ?",
                (digest,)).fetchone()
            if queued:
                return {"queued": False, "duplicate": True,
                        "review_id": queued["id"]}
            candidate = {
                "id": f"rev_{uuid.uuid4().hex[:12]}", **clean,
                "reason": str((data or {}).get("reason") or "")[:200],
                "content_hash": digest, "created_at": _now_iso(),
            }
            conn.execute(
                "INSERT INTO review_queue (id, scope, kind, title,"
                " content, tags, source, confidence, content_hash,"
                " created_at, memory_type, session_id, expires_at,"
                " valid_from, valid_until, trust_level, reason)"
                " VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?,"
                " ?, ?, ?)",
                (candidate["id"], clean["scope"], clean["kind"],
                 clean["title"], clean["content"],
                 json.dumps(clean["tags"]), clean["source"],
                 clean["confidence"], digest, candidate["created_at"],
                 clean["memory_type"], clean["session_id"],
                 clean["expires_at"], clean["valid_from"],
                 clean["valid_until"], clean["trust_level"],
                 candidate["reason"]))
            return {"queued": True, "candidate": candidate}

    def list_review(self) -> list[dict]:
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM review_queue ORDER BY created_at DESC"
            ).fetchall()
        return [self._row(r) for r in rows]

    def approve_review(self, review_id: str,
                       edits: dict | None = None) -> dict:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT * FROM review_queue WHERE id = ?",
                (str(review_id or ""),)).fetchone()
            if not row:
                raise MemoryError("No such review candidate.")
            candidate = self._row(row)
        merged = {**candidate, **(edits or {})}
        result = self.add(merged, allow_duplicate=True)
        with self._lock, self._conn() as conn:
            conn.execute("DELETE FROM review_queue WHERE id = ?",
                         (candidate["id"],))
        return result

    def reject_review(self, review_id: str) -> dict:
        with self._lock, self._conn() as conn:
            cur = conn.execute("DELETE FROM review_queue WHERE id = ?",
                               (str(review_id or ""),))
            return {"deleted": cur.rowcount > 0,
                    "id": str(review_id or "")}

    # -- auto-capture --------------------------------------------------------
    def _extract_chat(self, messages: list[dict]) -> str:
        if self.chat_fn is not None:
            result = self.chat_fn(messages)
            if isinstance(result, dict):
                return str(result.get("text") or "")
            return str(result or "")
        if self.sidecar is None:
            raise MemoryError(
                "Auto-capture needs a model connection. Open LocalBotz "
                "so Creator Hub can run hub-cheap, or add memories "
                "manually.")
        # Service model > Flash (memory_extraction task override).
        try:
            import service_models
        except ImportError:
            from . import service_models  # type: ignore
        result = service_models.chat_for_task(
            self.sidecar, "memory_extraction", messages)
        if result is None:
            raise MemoryError(
                "Memory extraction is switched off in Settings > "
                "Service model > Advanced. Turn it on or add "
                "memories manually.")
        return str(result.get("text") or "")

    def extract_candidates(self, transcript: str, source: str = "chat",
                           scope: str = "user") -> dict:
        """Ask hub-cheap for candidate memories; queue them for review.

        Strict JSON only. Candidates with secrets, bad kinds or
        duplicates are skipped and counted — never saved directly.
        """
        transcript = str(transcript or "").strip()[:12000]
        if not transcript:
            raise MemoryError("Nothing to capture from an empty "
                              "transcript.")
        prompt = (
            "Extract durable memories worth remembering about the user "
            "from this conversation: facts, preferences, decisions, "
            "people, projects, tasks and lessons. Ignore small talk, "
            "one-off questions and anything secret (keys, passwords, "
            "tokens). Reply with ONLY a JSON array, no markdown, each "
            'item: {"title": "...", "content": "...", "kind": '
            '"fact|preference|decision|person|project|task|lesson", '
            '"tags": ["..."], "confidence": 0.0-1.0}. '
            "Use [] when nothing is worth remembering.\n\n"
            f"Conversation:\n{transcript}")
        text = self._extract_chat([
            {"role": "system",
             "content": "You extract memories as strict JSON only."},
            {"role": "user", "content": prompt}])
        start, end = text.find("["), text.rfind("]")
        if start < 0 or end <= start:
            raise MemoryError(
                "The model did not return a memory list we could read. "
                "Nothing was saved.")
        try:
            items = json.loads(text[start:end + 1])
        except Exception:
            raise MemoryError(
                "The model did not return valid JSON. Nothing was "
                "saved.")
        if not isinstance(items, list):
            raise MemoryError("The model did not return a memory list.")
        queued, skipped = [], 0
        for item in items[:20]:
            if not isinstance(item, dict):
                skipped += 1
                continue
            try:
                result = self.enqueue_candidate({
                    **item, "scope": scope, "source": source})
            except MemoryError:
                skipped += 1
                continue
            if result.get("queued"):
                queued.append(result["candidate"])
            else:
                skipped += 1
        return {"candidates": queued, "queued": len(queued),
                "skipped": skipped}

    def capture_transcript(self, transcript: str, source: str = "chat",
                           scope: str = "user",
                           force: bool = False) -> dict:
        """Auto-capture hook for finished runs. No-op (and no model
        call) unless auto-capture is on or ``force`` is set."""
        if not force and not self.get_settings()["auto_capture"]:
            return {"queued": 0, "skipped": 0, "candidates": [],
                    "auto_capture": False}
        result = self.extract_candidates(transcript, source=source,
                                         scope=scope)
        result["auto_capture"] = True
        return result

    # -- export / import / backup --------------------------------------------
    def export_json(self) -> dict:
        memories = self.list(include_archived=True, limit=1000,
                             include_superseded=True)
        return {
            "format": "localbotz-agent-memory", "version": 2,
            "exported_at": _now_iso(),
            "memories": [{
                k: m.get(k) for k in (
                    "scope", "kind", "title", "content", "tags",
                    "source", "confidence", "pinned", "archived",
                    "memory_type", "session_id", "expires_at",
                    "valid_from", "valid_until", "trust_level",
                    "content_hash", "created_at", "updated_at")
            } for m in memories],
        }

    def import_json(self, payload) -> dict:
        """Merge an export; dedupe by content hash. Secrets skipped."""
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except Exception:
                raise MemoryError("That is not a memory export file.")
        if not isinstance(payload, dict) or \
                not isinstance(payload.get("memories"), list):
            raise MemoryError("That is not a memory export file.")
        imported = skipped = duplicates = 0
        for item in payload["memories"]:
            if not isinstance(item, dict):
                skipped += 1
                continue
            try:
                result = self.add({**item, "source": "import",
                                   "trust_level": item.get(
                                       "trust_level") or "import"})
            except MemoryError:
                skipped += 1
                continue
            if result.get("saved"):
                imported += 1
            else:
                duplicates += 1
        return {"imported": imported, "duplicates": duplicates,
                "skipped": skipped}

    def backup_payload(self) -> dict:
        return self.export_json()

    def restore_backup_payload(self, payload) -> dict:
        return self.import_json(payload)

    # -- temporal validity -------------------------------------------------
    def supersede(self, memory_id: str, new_data: dict) -> dict:
        """Replace a fact with a newer one, keeping history.

        The new memory is saved (inheriting scope/kind/type/trust
        unless overridden); the old one gets ``valid_until`` = the
        new memory's ``valid_from`` and ``superseded_by`` pointing
        at it. Default search sees only the new fact; ``as_of``
        search still finds the old one for dates when it was true.
        """
        old = self.get(memory_id)
        if not old:
            raise MemoryError("No such memory to supersede.")
        if old.get("superseded_by"):
            raise MemoryError(
                "That memory was already superseded — supersede the "
                "current one instead.")
        data = {"scope": old["scope"], "kind": old["kind"],
                "memory_type": old["memory_type"],
                "trust_level": old["trust_level"],
                "tags": old["tags"], **(new_data or {})}
        result = self.add(data, allow_duplicate=True)
        if not result.get("saved"):
            return result
        new = result["memory"]
        valid_until = new.get("valid_from") or _now_iso()
        updated_old = {**old, "valid_until": valid_until,
                       "superseded_by": new["id"]}
        with self._lock, self._conn() as conn:
            conn.execute(
                "UPDATE memories SET valid_until=?, superseded_by=?,"
                " integrity_hash=?, updated_at=? WHERE id=?",
                (valid_until, new["id"], integrity_hash(updated_old),
                 _now_iso(), old["id"]))
        return {"saved": True, "memory": new,
                "superseded": {**updated_old, "integrity_ok": True}}

    # -- knowledge graph API -------------------------------------------------
    def graph(self, scope: str = "", agent: str = "",
              project: str = "", limit: int = 200) -> dict:
        """Entities + edges for the graph view (isolation applies)."""
        allowed = self.allowed_scopes(agent, project)
        if scope and allowed is not None and scope not in allowed:
            return {"entities": [], "edges": []}
        clauses, params = [], []
        if allowed is not None:
            clauses.append(
                f"scope IN ({', '.join('?' for _ in allowed)})")
            params.extend(allowed)
        elif scope:
            clauses.append("scope = ?")
            params.append(scope)
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit = max(1, min(500, int(limit or 200)))
        with self._lock, self._conn() as conn:
            entities = [dict(r) for r in conn.execute(
                f"SELECT * FROM entities {where}"
                " ORDER BY mention_count DESC, name LIMIT ?",
                (*params, limit))]
            ids = {e["id"] for e in entities}
            edges = []
            if ids:
                marks = ", ".join("?" for _ in ids)
                for row in conn.execute(
                        "SELECT e.*, s.name AS src_name,"
                        " d.name AS dst_name FROM edges e"
                        " JOIN entities s ON s.id = e.src_entity_id"
                        " JOIN entities d ON d.id = e.dst_entity_id"
                        f" WHERE e.src_entity_id IN ({marks})"
                        f" AND e.dst_entity_id IN ({marks})",
                        (*ids, *ids)):
                    edges.append(dict(row))
            counts = dict(conn.execute(
                "SELECT entity_id, COUNT(*) FROM memory_entities"
                " GROUP BY entity_id").fetchall())
        for entity in entities:
            entity["memory_count"] = counts.get(entity["id"], 0)
        # Collapse parallel edges (same pair+relation, many memories).
        collapsed = {}
        for edge in edges:
            key = (edge["src_entity_id"], edge["dst_entity_id"],
                   edge["relation"])
            if key in collapsed:
                collapsed[key]["weight"] += 1
            else:
                collapsed[key] = {**edge, "weight": 1}
        return {"entities": entities,
                "edges": list(collapsed.values())}

    def _find_entity(self, conn, ref: str, allowed):
        ref = str(ref or "").strip()
        row = conn.execute("SELECT * FROM entities WHERE id = ?",
                           (ref,)).fetchone()
        if row is None:
            rows = conn.execute(
                "SELECT * FROM entities WHERE normalized = ?",
                (normalize(ref),)).fetchall()
            if allowed is not None:
                rows = [r for r in rows if r["scope"] in allowed]
            row = rows[0] if rows else None
        if row is not None and allowed is not None and \
                row["scope"] not in allowed:
            return None
        return dict(row) if row else None

    def entity_memories(self, entity_ref: str, agent: str = "",
                        project: str = "", limit: int = 50) -> dict:
        allowed = self.allowed_scopes(agent, project)
        with self._lock, self._conn() as conn:
            entity = self._find_entity(conn, entity_ref, allowed)
            if not entity:
                raise MemoryError("No such entity in this scope.")
            ids = [r[0] for r in conn.execute(
                "SELECT memory_id FROM memory_entities"
                " WHERE entity_id = ?", (entity["id"],))]
        memories = [m for m in self.list(
            limit=1000, agent=agent, project=project,
            include_superseded=True) if m["id"] in set(ids)]
        return {"entity": entity, "memories": memories[:limit]}

    def neighbors(self, entity_ref: str, depth: int = 1,
                  agent: str = "", project: str = "") -> dict:
        """Traversal: entities/edges within ``depth`` hops + the
        memories mentioning any of them."""
        depth = max(1, min(3, int(depth or 1)))
        allowed = self.allowed_scopes(agent, project)
        with self._lock, self._conn() as conn:
            start = self._find_entity(conn, entity_ref, allowed)
            if not start:
                raise MemoryError("No such entity in this scope.")
            frontier = {start["id"]}
            seen = {start["id"]}
            edges = []
            for _ in range(depth):
                if not frontier:
                    break
                marks = ", ".join("?" for _ in frontier)
                rows = [dict(r) for r in conn.execute(
                    "SELECT e.*, s.name AS src_name,"
                    " d.name AS dst_name FROM edges e"
                    " JOIN entities s ON s.id = e.src_entity_id"
                    " JOIN entities d ON d.id = e.dst_entity_id"
                    f" WHERE e.src_entity_id IN ({marks})"
                    f" OR e.dst_entity_id IN ({marks})",
                    (*frontier, *frontier))]
                next_frontier = set()
                for edge in rows:
                    if allowed is not None and \
                            edge["scope"] not in allowed:
                        continue
                    edges.append(edge)
                    for endpoint in (edge["src_entity_id"],
                                     edge["dst_entity_id"]):
                        if endpoint not in seen:
                            seen.add(endpoint)
                            next_frontier.add(endpoint)
                frontier = next_frontier
            marks = ", ".join("?" for _ in seen)
            entities = [dict(r) for r in conn.execute(
                f"SELECT * FROM entities WHERE id IN ({marks})",
                tuple(seen))]
            if allowed is not None:
                entities = [e for e in entities
                            if e["scope"] in allowed]
            memory_ids = [r[0] for r in conn.execute(
                f"SELECT DISTINCT memory_id FROM memory_entities"
                f" WHERE entity_id IN ({marks})", tuple(seen))]
        memories = [m for m in self.list(
            limit=1000, agent=agent, project=project,
            include_superseded=True) if m["id"] in set(memory_ids)]
        return {"entity": start, "depth": depth,
                "entities": entities, "edges": edges,
                "memories": memories}

    # -- consolidation ---------------------------------------------------
    def consolidate(self, dry_run: bool = True,
                    archive_after_days: int = 180,
                    episodic_age_days: int = 90,
                    now: str | None = None) -> dict:
        """Tidy the store: dedupe, merge near-dupes, propose
        episodic->semantic summaries, decay/archive stale low-use
        memories, and flag conflicts. Dry-run (default) reports
        exactly what would happen and changes nothing; apply does
        it and queues summary/conflict proposals for review —
        consolidation never silently rewrites meaning.
        """
        moment = _iso_to_dt(parse_iso(now)) or datetime.now(
            timezone.utc)
        memories = [m for m in self.list(
            include_archived=False, limit=1000,
            include_superseded=True)
            if m.get("integrity_ok") and not m.get("superseded_by")
            and m["memory_type"] != "working"]
        actions = []

        def keep_rank(m):
            return (m["pinned"], m.get("use_count") or 0,
                    m["trust_score"], m["confidence"])

        archived_ids = set()
        # 1) Exact duplicates (same content hash).
        by_hash = {}
        for memory in memories:
            by_hash.setdefault(memory["content_hash"], []).append(memory)
        for group in by_hash.values():
            if len(group) < 2:
                continue
            keeper = max(group, key=keep_rank)
            for dupe in group:
                if dupe["id"] == keeper["id"]:
                    continue
                archived_ids.add(dupe["id"])
                actions.append({
                    "type": "duplicate_archived",
                    "memory_id": dupe["id"], "title": dupe["title"],
                    "kept_id": keeper["id"],
                    "detail": "Exact duplicate of "
                              f"“{keeper['title']}”."})
        # 2) Near-duplicates: merge unique sentences/tags, archive.
        remaining = [m for m in memories
                     if m["id"] not in archived_ids]
        merged_into = {}
        for i, a in enumerate(remaining):
            if a["id"] in archived_ids:
                continue
            for b in remaining[i + 1:]:
                if b["id"] in archived_ids or a["scope"] != b["scope"]:
                    continue
                score = overlap(a["content"], b["content"])
                if score < NEAR_DUP_OVERLAP:
                    continue
                keeper, other = (a, b) if keep_rank(a) >= \
                    keep_rank(b) else (b, a)
                archived_ids.add(other["id"])
                merged_into.setdefault(keeper["id"], []).append(other)
                actions.append({
                    "type": "near_duplicate_merged",
                    "memory_id": other["id"], "title": other["title"],
                    "kept_id": keeper["id"],
                    "overlap": round(score, 3),
                    "detail": f"Merged into “{keeper['title']}” "
                              f"({round(score * 100)}% overlap)."})
                if keeper["id"] == b["id"]:
                    break
        # 3) Conflicts: same subject, different value.
        by_subject = {}
        for memory in memories:
            if memory["id"] in archived_ids:
                continue
            subject, value = subject_value(memory["title"],
                                           memory["content"])
            if subject:
                by_subject.setdefault(
                    (memory["scope"], subject), []).append(
                    (memory, value))
        conflict_proposals = []
        for (scope, subject), group in by_subject.items():
            values = {v for _, v in group}
            if len(group) < 2 or len(values) < 2:
                continue
            titles = [m["title"] for m, _ in group]
            conflict_proposals.append({
                "title": f"Conflict: {subject}",
                "content": (
                    f"Memories disagree about “{subject}”:\n"
                    + "\n".join(
                        f"- {m['title']}: {m['content']}"
                        for m, _ in group)
                    + "\nApprove a corrected memory and supersede "
                      "the wrong one."),
                "scope": scope, "kind": "fact",
                "memory_type": "semantic",
                "tags": ["conflict"], "source": "agent",
                "trust_level": "agent", "confidence": 0.5,
                "reason": "consolidation:conflict"})
            actions.append({
                "type": "conflict_detected", "subject": subject,
                "memory_ids": [m["id"] for m, _ in group],
                "detail": "Same subject, different values: "
                          + "; ".join(titles)})
        # 4) Old episodic -> semantic summary proposals (per scope).
        summary_proposals = []
        old_episodic = {}
        for memory in memories:
            if memory["id"] in archived_ids or \
                    memory["memory_type"] != "episodic" or \
                    memory["pinned"]:
                continue
            created = _iso_to_dt(memory["created_at"]) or moment
            if (moment - created).days >= episodic_age_days:
                old_episodic.setdefault(memory["scope"], []).append(
                    memory)
        for scope, group in old_episodic.items():
            if len(group) < 3:
                continue
            summary_proposals.append({
                "title": f"Summary of {len(group)} older episodes "
                         f"({scope})",
                "content": "Older episodic memories, summarized:\n"
                           + "\n".join(
                               f"- {m['title']}: {m['content']}"
                               for m in group[:20]),
                "scope": scope, "kind": "fact",
                "memory_type": "semantic",
                "tags": ["summary", "consolidation"],
                "source": "agent", "trust_level": "agent",
                "confidence": 0.6,
                "reason": "consolidation:episodic-summary"})
            actions.append({
                "type": "episodic_summary_proposed", "scope": scope,
                "memory_ids": [m["id"] for m in group],
                "detail": f"{len(group)} episodic memories older "
                          f"than {episodic_age_days} days."})
        # 5) Decay: old, never used, unpinned -> archive.
        for memory in memories:
            if memory["id"] in archived_ids or memory["pinned"] or \
                    (memory.get("use_count") or 0) > 0 or \
                    memory["memory_type"] == "procedural":
                continue
            updated = _iso_to_dt(memory["updated_at"]) or moment
            age = (moment - updated).days
            if age >= archive_after_days:
                archived_ids.add(memory["id"])
                actions.append({
                    "type": "decayed_archived",
                    "memory_id": memory["id"],
                    "title": memory["title"], "age_days": age,
                    "detail": f"Unused for {age} days."})

        report = {
            "dry_run": bool(dry_run), "at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "examined": len(memories), "actions": actions,
            "counts": {},
            "proposals": len(conflict_proposals)
                         + len(summary_proposals),
        }
        for action in actions:
            report["counts"][action["type"]] = \
                report["counts"].get(action["type"], 0) + 1
        if dry_run:
            return report

        # Apply: merges first (content), then archives, then queue.
        by_id = {m["id"]: m for m in memories}
        for keeper_id, others in merged_into.items():
            keeper = by_id[keeper_id]
            content = keeper["content"]
            tags = list(keeper["tags"])
            for other in others:
                for sentence in re.split(r"(?<=[.!?])\s+",
                                         other["content"]):
                    if sentence and normalize(sentence) not in \
                            normalize(content):
                        content = (content + " " + sentence).strip()
                for tag in other["tags"]:
                    if tag not in tags:
                        tags.append(tag)
            self.update(keeper_id, {
                "content": content[:MAX_CONTENT], "tags": tags[:12]})
        for memory_id in archived_ids:
            self.update(memory_id, {"archived": True})
        queued = 0
        for proposal in conflict_proposals + summary_proposals:
            try:
                if self.enqueue_candidate(proposal).get("queued"):
                    queued += 1
            except MemoryError:
                continue
        report["proposals_queued"] = queued
        with self._lock, self._conn() as conn:
            conn.execute(
                "INSERT INTO consolidation_runs (id, created_at,"
                " dry_run, report) VALUES (?, ?, 0, ?)",
                (f"con_{uuid.uuid4().hex[:12]}", report["at"],
                 json.dumps(report)))
        return report

    def last_consolidation(self) -> dict | None:
        with self._lock, self._conn() as conn:
            row = conn.execute(
                "SELECT report FROM consolidation_runs"
                " ORDER BY created_at DESC LIMIT 1").fetchone()
        if not row:
            return None
        try:
            return json.loads(row[0])
        except Exception:
            return None

    def maybe_run_scheduled_consolidation(
            self, now: datetime | None = None) -> dict | None:
        """Nightly consolidation when the user enabled it: runs at
        most once per day, at/after the configured hour. Cheap
        check, safe to call on Memory page loads."""
        settings = self.get_settings()
        if not settings.get("consolidation_nightly"):
            return None
        moment = now or datetime.now(timezone.utc)
        if moment.hour < int(settings.get("consolidation_hour", 3)):
            return None
        last = self.last_consolidation()
        if last and str(last.get("at") or "")[:10] == \
                moment.strftime("%Y-%m-%d"):
            return None
        return self.consolidate(dry_run=False, now=moment.isoformat())

    # -- benchmark ---------------------------------------------------------
    BENCHMARK_SAMPLES = [
        ("CCTV quotation margin",
         "CCTV quotations add a fifteen percent margin on supplier "
         "equipment prices.", "decision"),
        ("Video music taste",
         "Background music must be intense, slow and deep cinematic "
         "with no ducking under narration.", "preference"),
        ("Office printer",
         "The office printer sits on the second floor near the "
         "meeting room.", "fact"),
        ("Webginet company",
         "Webginet Enterprise builds LocalBotz and client software "
         "products.", "project"),
        ("Release day",
         "The team ships LocalBotz releases on Friday afternoons "
         "after testing.", "task"),
        ("Backup lesson",
         "Always verify the encrypted backup restores before "
         "deleting the original files.", "lesson"),
        ("Short replies",
         "David prefers short, warm, practical replies over long "
         "explanations.", "preference"),
        ("Dinosaur series",
         "When Giants Ruled is a prehistoric Facebook Reels series "
         "about dinosaurs.", "project"),
    ]
    BENCHMARK_CASES = [
        {"query": "quotation margin equipment",
         "expected_title": "CCTV quotation margin"},
        {"query": "cinematic music narration",
         "expected_title": "Video music taste"},
        {"query": "printer second floor",
         "expected_title": "Office printer"},
        {"query": "Webginet LocalBotz company",
         "expected_title": "Webginet company"},
        {"query": "ship releases Friday",
         "expected_title": "Release day"},
        {"query": "backup restore lesson",
         "expected_title": "Backup lesson"},
        {"query": "short practical replies",
         "expected_title": "Short replies"},
        {"query": "dinosaurs Facebook Reels",
         "expected_title": "Dinosaur series"},
    ]

    def benchmark(self, cases: list[dict] | None = None, k: int = 5,
                  seed: bool = True) -> dict:
        """Recall quality: hit rate@k and latency per query.

        Built-in mode seeds sample memories into a throwaway store
        (your real memories are untouched) and runs the built-in
        cases. Pass ``cases`` + ``seed=False`` to test against your
        own memories: each case is {query, expected_title} or
        {query, expected_id}.
        """
        k = max(1, min(50, int(k or 5)))
        if seed:
            import tempfile
            tmp = tempfile.mkdtemp(prefix="localbotz-mem-bench-")
            store = MemoryStore(Path(tmp), chat_fn=self.chat_fn,
                                embed_fn=self.embed_fn)
            settings = self.get_settings()
            if settings.get("embedding_model"):
                store.update_settings({
                    "embedding_model": settings["embedding_model"]})
            for title, content, kind in self.BENCHMARK_SAMPLES:
                store.add({"title": title, "content": content,
                           "kind": kind})
            run_cases = cases or self.BENCHMARK_CASES
        else:
            store = self
            run_cases = cases or []
            if not run_cases:
                raise MemoryError(
                    "Give benchmark cases ({query, expected_title}) "
                    "or use the built-in seeded set.")
        results = []
        try:
            for case in run_cases:
                query = str(case.get("query") or "")
                expected_title = str(case.get("expected_title") or "")
                expected_id = str(case.get("expected_id") or "")
                started = time.perf_counter()
                found = store.search(query, limit=k)
                latency_ms = round(
                    (time.perf_counter() - started) * 1000, 2)
                rank = None
                for index, memory in enumerate(found["results"], 1):
                    if (expected_id and memory["id"] == expected_id) \
                            or (expected_title and
                                memory["title"] == expected_title):
                        rank = index
                        break
                results.append({
                    "query": query, "expected_title": expected_title,
                    "expected_id": expected_id, "hit": rank is not None,
                    "rank": rank, "latency_ms": latency_ms,
                    "method": found["method"],
                    "top": [m["title"] for m in found["results"]]})
        finally:
            if seed:
                import shutil
                shutil.rmtree(tmp, ignore_errors=True)
        hits = sum(1 for r in results if r["hit"])
        return {
            "k": k, "seeded": bool(seed), "cases": results,
            "hit_rate_at_k": round(hits / len(results), 4)
            if results else 0.0,
            "hits": hits, "total": len(results),
            "mean_latency_ms": round(
                sum(r["latency_ms"] for r in results)
                / len(results), 2) if results else 0.0,
            "mrr": round(sum(1.0 / r["rank"] for r in results
                             if r["rank"]) / len(results), 4)
            if results else 0.0,
        }

    # -- external connectors -------------------------------------------------
    def connectors(self):
        if self._connectors is None:
            try:
                from memory_connectors import MemoryConnectors
            except ImportError:
                from .memory_connectors import MemoryConnectors  # type: ignore
            self._connectors = MemoryConnectors(
                self.root, self, secret_getter=self.secret_getter,
                secret_setter=self.secret_setter,
                http_fn=self.http_fn)
        return self._connectors

    def connector_status(self) -> dict:
        return self.connectors().status()

    def connector_configure(self, provider: str, patch: dict) -> dict:
        try:
            return self.connectors().configure(provider, patch or {})
        except Exception as exc:
            raise MemoryError(str(exc)) from exc

    def connector_test(self, provider: str) -> dict:
        try:
            return self.connectors().test(provider)
        except Exception as exc:
            raise MemoryError(str(exc)) from exc

    def connector_sync(self, provider: str, direction: str = "push",
                       query: str = "", scope: str = "") -> dict:
        try:
            return self.connectors().sync(provider, direction,
                                          query=query, scope=scope)
        except Exception as exc:
            raise MemoryError(str(exc)) from exc

    # -- MCP tools -------------------------------------------------------------
    def handle_mcp(self, name: str, args: dict | None = None) -> dict:
        """memory_search / memory_add / memory_list / memory_forget /
        memory_graph / memory_consolidate / memory_benchmark.

        Agent-added memories go to the Review queue; forgetting and
        applying consolidation need explicit approval
        (``approved: true``) from the user. Passing ``agent`` or
        ``project`` enforces scope isolation on every read.
        """
        args = args or {}
        if name == "memory_search":
            return self.search(
                str(args.get("query") or ""),
                scope=str(args.get("scope") or ""),
                kind=str(args.get("kind") or ""),
                memory_type=str(args.get("memory_type") or ""),
                agent=str(args.get("agent") or ""),
                project=str(args.get("project") or ""),
                as_of=args.get("as_of") or None,
                limit=int(args.get("limit") or 10))
        if name == "memory_list":
            return {"memories": self.list(
                scope=str(args.get("scope") or ""),
                kind=str(args.get("kind") or ""),
                memory_type=str(args.get("memory_type") or ""),
                agent=str(args.get("agent") or ""),
                project=str(args.get("project") or ""),
                limit=int(args.get("limit") or 50))}
        if name == "memory_add":
            result = self.enqueue_candidate({
                "title": args.get("title"), "content": args.get("content"),
                "scope": args.get("scope") or "user",
                "kind": args.get("kind") or "fact",
                "tags": args.get("tags") or [],
                "confidence": args.get("confidence", 0.7),
                "memory_type": args.get("memory_type") or "",
                "session_id": args.get("session_id") or "",
                "source": "agent"})
            result["note"] = (
                "Queued for the user's review in LocalBotz Memory — "
                "not saved until they approve it."
                if result.get("queued") else
                "Already remembered; nothing queued.")
            return result
        if name == "memory_forget":
            memory_id = str(args.get("id") or "")
            memory = self.get(memory_id)
            if not memory:
                raise MemoryError("No such memory.")
            if not args.get("approved"):
                return {"needs_approval": True, "deleted": False,
                        "memory": memory,
                        "note": "Forgetting is permanent. Ask the user "
                                "to approve, then call again with "
                                "approved: true."}
            return self.forget(memory_id)
        if name == "memory_graph":
            agent = str(args.get("agent") or "")
            project = str(args.get("project") or "")
            entity = str(args.get("entity") or "")
            if entity:
                return self.neighbors(
                    entity, depth=int(args.get("depth") or 1),
                    agent=agent, project=project)
            return self.graph(scope=str(args.get("scope") or ""),
                              agent=agent, project=project,
                              limit=int(args.get("limit") or 200))
        if name == "memory_consolidate":
            dry_run = not bool(args.get("approved"))
            report = self.consolidate(dry_run=dry_run)
            if dry_run:
                report["note"] = (
                    "Dry run only — nothing changed. Ask the user to "
                    "approve, then call again with approved: true "
                    "to apply.")
            return report
        if name == "memory_benchmark":
            return self.benchmark(k=int(args.get("k") or 5))
        raise MemoryError(f"Unknown memory tool: {name}")
