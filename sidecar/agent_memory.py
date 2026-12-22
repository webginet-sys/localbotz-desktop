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
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import sqlite3
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("fact", "preference", "decision", "person", "project",
         "task", "lesson")
SOURCES = ("manual", "chat", "import", "agent")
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


class MemoryStore:
    """Agent memory over one app data directory.

    ``chat_fn(messages) -> str | {text}`` extracts auto-capture
    candidates (default: hub-cheap via Creator Hub). ``embed_fn(texts)
    -> list[list[float]]`` provides embeddings (default: hub/engine
    ``/v1/embeddings``). Both are injection points for tests; neither
    is required — memory works fully offline with FTS search.
    """

    def __init__(self, data_dir: Path, sidecar=None, chat_fn=None,
                 embed_fn=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "memory"
        self.db_path = self.root / "memory.db"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self.embed_fn = embed_fn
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
        d.pop("embedding", None)  # vectors never leave the store
        return d

    # -- settings --------------------------------------------------------
    _DEFAULT_SETTINGS = {"auto_capture": False, "recall": True,
                         "embedding_model": "", "recall_limit": 5}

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
        for key in ("auto_capture", "recall"):
            if key in (patch or {}):
                current[key] = bool(patch[key])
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
        secret = detect_secret(f"{title}\n{content}\n{' '.join(tags)}")
        if secret:
            raise MemoryError(
                f"That looks like it contains {secret}. Memories are "
                "for facts and preferences — keys and passwords belong "
                "in the secret store, never in memory.")
        return {"title": title, "content": content, "scope": scope,
                "kind": kind, "tags": tags, "source": source,
                "confidence": confidence,
                "pinned": bool(data.get("pinned",
                                        base.get("pinned", False))),
                "archived": bool(data.get("archived",
                                          base.get("archived", False)))}

    # -- embeddings ------------------------------------------------------
    def _embed(self, texts: list[str]) -> list[list[float]] | None:
        """Vectors for texts, or None when unavailable (never raises)."""
        model = self.get_settings()["embedding_model"]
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
            memory = {
                "id": f"mem_{uuid.uuid4().hex[:12]}",
                **clean,
                "content_hash": content_hash(clean["content"]),
                "use_count": 0, "last_used": None,
                "created_at": now, "updated_at": now,
            }
            conn.execute(
                "INSERT INTO memories (id, scope, kind, title, content,"
                " tags, source, confidence, content_hash, embedding,"
                " embedding_model, pinned, archived, use_count,"
                " last_used, created_at, updated_at) VALUES"
                " (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, NULL, ?, ?)",
                (memory["id"], clean["scope"], clean["kind"],
                 clean["title"], clean["content"],
                 json.dumps(clean["tags"]), clean["source"],
                 clean["confidence"], memory["content_hash"],
                 embedding, embedding_model,
                 int(clean["pinned"]), int(clean["archived"]),
                 now, now))
            self._fts_sync(conn, memory)
            return {"saved": True, "duplicate": False, "memory": memory}

    def get(self, memory_id: str) -> dict | None:
        with self._lock, self._conn() as conn:
            row = conn.execute("SELECT * FROM memories WHERE id = ?",
                               (str(memory_id or ""),)).fetchone()
            return self._row(row) if row else None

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
            conn.execute(
                "UPDATE memories SET scope=?, kind=?, title=?,"
                " content=?, tags=?, source=?, confidence=?,"
                " content_hash=?, embedding=?, embedding_model=?,"
                " pinned=?, archived=?, updated_at=? WHERE id=?",
                (clean["scope"], clean["kind"], clean["title"],
                 clean["content"], json.dumps(clean["tags"]),
                 clean["source"], clean["confidence"],
                 content_hash(clean["content"]), embedding,
                 embedding_model, int(clean["pinned"]),
                 int(clean["archived"]), now, base["id"]))
            memory = {**base, **clean,
                      "content_hash": content_hash(clean["content"]),
                      "updated_at": now}
            self._fts_sync(conn, memory)
            return {"saved": True, "memory": memory}

    def forget(self, memory_id: str) -> dict:
        """Hard delete — the memory is gone, not archived."""
        with self._lock, self._conn() as conn:
            cur = conn.execute("DELETE FROM memories WHERE id = ?",
                               (str(memory_id or ""),))
            if self._fts:
                conn.execute("DELETE FROM memories_fts WHERE id = ?",
                             (str(memory_id or ""),))
            return {"deleted": cur.rowcount > 0,
                    "id": str(memory_id or "")}

    def list(self, scope: str = "", kind: str = "", tag: str = "",
             pinned_only: bool = False, include_archived: bool = False,
             limit: int = 200) -> list[dict]:
        clauses, params = [], []
        if not include_archived:
            clauses.append("archived = 0")
        if scope:
            clauses.append("scope = ?")
            params.append(scope)
        if kind:
            clauses.append("kind = ?")
            params.append(kind)
        if pinned_only:
            clauses.append("pinned = 1")
        where = f"WHERE {' AND '.join(clauses)}" if clauses else ""
        limit = max(1, min(1000, int(limit or 200)))
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM memories {where} "
                "ORDER BY pinned DESC, updated_at DESC LIMIT ?",
                (*params, limit)).fetchall()
        memories = [self._row(r) for r in rows]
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
        return {"total": total, "active": total - archived,
                "archived": archived, "pinned": pinned,
                "by_kind": by_kind, "by_scope": by_scope,
                "review_pending": review, "embedded": embedded,
                "fts5": self._fts}

    # -- search ------------------------------------------------------------
    def _filter_sql(self, scope, kind, scopes):
        clauses, params = ["m.archived = 0"], []
        if scopes:
            clauses.append(
                f"m.scope IN ({', '.join('?' for _ in scopes)})")
            params.extend(scopes)
        elif scope:
            clauses.append("m.scope = ?")
            params.append(scope)
        if kind:
            clauses.append("m.kind = ?")
            params.append(kind)
        return " AND ".join(clauses), params

    def search(self, query: str, scope: str = "", kind: str = "",
               scopes: list[str] | None = None, limit: int = 10,
               semantic: bool = True) -> dict:
        """Ranked search. ``method`` says how results were ranked:
        semantic (embeddings), fts (FTS5), keyword (LIKE fallback) or
        recent (empty query)."""
        query = str(query or "").strip()
        limit = max(1, min(100, int(limit or 10)))
        where, params = self._filter_sql(scope, kind, scopes)
        if not query:
            with self._lock, self._conn() as conn:
                rows = conn.execute(
                    f"SELECT m.* FROM memories m WHERE {where} "
                    "ORDER BY m.pinned DESC, m.updated_at DESC LIMIT ?",
                    (*params, limit)).fetchall()
            return {"method": "recent",
                    "results": [{**self._row(r), "score": 0.0,
                                 "match": "recent"} for r in rows]}
        if semantic:
            found = self._semantic_search(query, where, params, limit)
            if found:
                return {"method": "semantic", "results": found}
        if self._fts:
            found = self._fts_search(query, where, params, limit)
            if found is not None:
                return {"method": "fts", "results": found}
        return {"method": "keyword",
                "results": self._keyword_search(query, where, params,
                                                limit)}

    def _semantic_search(self, query, where, params, limit):
        model = self.get_settings()["embedding_model"]
        if not model:
            return None
        vectors = self._embed([query])
        if not vectors:
            return None
        query_vector = vectors[0]
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT m.* FROM memories m WHERE {where} "
                "AND m.embedding IS NOT NULL AND m.embedding_model = ?",
                (*params, model)).fetchall()
        scored = []
        for row in rows:
            try:
                vector = json.loads(row["embedding"])
            except Exception:
                continue
            score = cosine(query_vector, vector)
            if row["pinned"]:
                score += 0.05
            if score > 0.2:
                scored.append({**self._row(row),
                               "score": round(score, 4),
                               "match": "semantic"})
        scored.sort(key=lambda m: -m["score"])
        return scored[:limit] or None

    def _fts_search(self, query, where, params, limit):
        tokens = sorted(_tokens(query))
        if not tokens:
            return []
        match = " OR ".join(f'"{t}"*' for t in tokens)
        try:
            with self._lock, self._conn() as conn:
                rows = conn.execute(
                    "SELECT m.*, bm25(memories_fts) AS rank "
                    "FROM memories_fts JOIN memories m "
                    "ON m.id = memories_fts.id "
                    f"WHERE memories_fts MATCH ? AND {where} "
                    "ORDER BY m.pinned DESC, rank LIMIT ?",
                    (match, *params, limit)).fetchall()
        except sqlite3.Error:
            return None
        results = []
        for row in rows:
            memory = self._row(row)
            # bm25: lower (more negative) is better; expose a
            # friendly 0..1-ish score.
            memory["score"] = round(1.0 / (1.0 + abs(row["rank"])), 4)
            memory["match"] = "fts"
            results.append(memory)
        return results

    def _keyword_search(self, query, where, params, limit):
        tokens = sorted(_tokens(query))
        with self._lock, self._conn() as conn:
            rows = conn.execute(
                f"SELECT m.* FROM memories m WHERE {where}",
                params).fetchall()
        scored = []
        for row in rows:
            memory = self._row(row)
            haystack = normalize(
                f"{memory['title']} {memory['content']} "
                f"{' '.join(memory['tags'])}")
            hits = sum(1 for t in tokens if t in haystack)
            if hits:
                score = hits / max(1, len(tokens))
                if memory["pinned"]:
                    score += 0.05
                scored.append({**memory, "score": round(score, 4),
                               "match": "keyword"})
        scored.sort(key=lambda m: (-m["score"], m["updated_at"]),
                    reverse=False)
        scored.sort(key=lambda m: -m["score"])
        return scored[:limit]

    # -- recall ------------------------------------------------------------
    def recall(self, query: str, scopes: list[str] | None = None,
               limit: int | None = None) -> dict:
        """Top memories for a run + the system-prompt block. Marks
        them used. Empty when recall is switched off."""
        settings = self.get_settings()
        if not settings["recall"]:
            return {"memories": [], "prompt_block": "",
                    "method": "off"}
        limit = limit or settings["recall_limit"]
        found = self.search(query, scopes=scopes, limit=limit)
        memories = found["results"]
        # Pinned memories always ride along (scope permitting).
        seen = {m["id"] for m in memories}
        for memory in self.list(pinned_only=True, limit=50):
            if memory["id"] in seen:
                continue
            if scopes and memory["scope"] not in scopes:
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
                "content_hash": digest, "created_at": _now_iso(),
            }
            conn.execute(
                "INSERT INTO review_queue (id, scope, kind, title,"
                " content, tags, source, confidence, content_hash,"
                " created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (candidate["id"], clean["scope"], clean["kind"],
                 clean["title"], clean["content"],
                 json.dumps(clean["tags"]), clean["source"],
                 clean["confidence"], digest, candidate["created_at"]))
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
        try:
            import hub_client
        except ImportError:
            from . import hub_client  # type: ignore
        result = hub_client.chat_once(self.sidecar, "hub-cheap", messages)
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
        memories = self.list(include_archived=True, limit=1000)
        return {
            "format": "localbotz-agent-memory", "version": 1,
            "exported_at": _now_iso(),
            "memories": [{
                k: m[k] for k in (
                    "scope", "kind", "title", "content", "tags",
                    "source", "confidence", "pinned", "archived",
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
                result = self.add({**item, "source": "import"})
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

    # -- MCP tools -------------------------------------------------------------
    def handle_mcp(self, name: str, args: dict | None = None) -> dict:
        """memory_search / memory_add / memory_list / memory_forget.

        Agent-added memories go to the Review queue; forgetting needs
        explicit approval (``approved: true``) from the user.
        """
        args = args or {}
        if name == "memory_search":
            return self.search(
                str(args.get("query") or ""),
                scope=str(args.get("scope") or ""),
                kind=str(args.get("kind") or ""),
                limit=int(args.get("limit") or 10))
        if name == "memory_list":
            return {"memories": self.list(
                scope=str(args.get("scope") or ""),
                kind=str(args.get("kind") or ""),
                limit=int(args.get("limit") or 50))}
        if name == "memory_add":
            result = self.enqueue_candidate({
                "title": args.get("title"), "content": args.get("content"),
                "scope": args.get("scope") or "user",
                "kind": args.get("kind") or "fact",
                "tags": args.get("tags") or [],
                "confidence": args.get("confidence", 0.7),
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
        raise MemoryError(f"Unknown memory tool: {name}")
