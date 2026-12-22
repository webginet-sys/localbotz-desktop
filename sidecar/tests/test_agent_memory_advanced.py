"""Advanced Agent Memory (Phase 2) tests — types/working TTL,
hybrid ranking + explain, knowledge graph, temporal supersede/as-of,
consolidation dry-run/apply, isolation, integrity tamper,
connectors with mocked HTTP, benchmark, MCP additions."""

import json
import sqlite3
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_memory import MemoryError, MemoryStore, extract_entities


@pytest.fixture()
def store(tmp_path):
    return MemoryStore(tmp_path)


def add(store, title, content, **kw):
    result = store.add({"title": title, "content": content, **kw})
    assert result["saved"], result
    return result["memory"]


def backdate(store, memory_id, days):
    when = (datetime.now(timezone.utc)
            - timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with sqlite3.connect(store.db_path) as conn:
        conn.execute(
            "UPDATE memories SET created_at=?, updated_at=?"
            " WHERE id=?", (when, when, memory_id))


# -- types / working memory ------------------------------------------------

def test_memory_types_mapped_from_kinds(store):
    assert add(store, "F", "A durable fact here.",
               kind="fact")["memory_type"] == "semantic"
    assert add(store, "D", "We decided to ship Friday.",
               kind="decision")["memory_type"] == "episodic"
    assert add(store, "L", "Always verify backups restore.",
               kind="lesson")["memory_type"] == "procedural"
    explicit = add(store, "E", "Explicit episodic note.",
                   kind="fact", memory_type="episodic")
    assert explicit["memory_type"] == "episodic"
    with pytest.raises(MemoryError):
        store.add({"title": "x", "content": "y",
                   "memory_type": "bogus"})
    assert store.stats()["by_type"]["semantic"] == 1
    assert len(store.list(memory_type="episodic")) == 2


def test_working_memory_session_and_ttl(store):
    with pytest.raises(MemoryError):
        store.add({"title": "scratch", "content": "temp note",
                   "memory_type": "working"})  # no session
    work = add(store, "Scratch", "Current draft uses teal accents.",
               memory_type="working", session_id="ses-1",
               ttl_seconds=3600)
    assert work["expires_at"] > work["created_at"]
    assert store.list(memory_type="working",
                      session_id="ses-1")[0]["id"] == work["id"]
    assert store.list(memory_type="working",
                      session_id="other") == []
    recalled = store.recall("draft", session_id="ses-1")
    assert any(m["id"] == work["id"] for m in recalled["memories"])
    # Expire it: past TTL it is gone from list/search.
    past = (datetime.now(timezone.utc)
            - timedelta(seconds=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE memories SET expires_at=? WHERE id=?",
                     (past, work["id"]))
    # Integrity hash covers expires_at, so repair via expire path:
    # expire_working deletes by TTL regardless of the hash.
    assert store.expire_working()["expired"] == 1
    assert store.get(work["id"]) is None


# -- hybrid retrieval --------------------------------------------------------

def test_hybrid_ranking_and_explain(tmp_path):
    def embed(texts):
        out = []
        for text in texts:
            low = text.lower()
            if "cat" in low or "kitten" in low:
                out.append([1.0, 0.05])
            elif "dog" in low:
                out.append([0.05, 1.0])
            else:
                out.append([0.5, 0.5])
        return out

    store = MemoryStore(tmp_path, embed_fn=embed)
    store.update_settings({"embedding_model": "fake-embed"})
    add(store, "Cats", "The cat sleeps all day near Webginet office.")
    add(store, "Dogs", "The dog runs in the park.")
    found = store.search("cat Webginet")
    assert found["hybrid"] is True
    assert "vector" in found["signals"]
    assert "graph" in found["signals"]
    top = found["results"][0]
    assert top["title"] == "Cats"
    explain = top["explain"]
    assert explain["vector"] > 0.9
    assert explain["graph"] == 1.0
    assert explain["fts"] > 0
    assert explain["total"] == top["score"]
    assert "graph" in explain["reasons"]


def test_rerank_pin_trust_use(store):
    plain = add(store, "Alpha note", "Alpha bravo charlie delta.")
    pinned = add(store, "Alpha pinned", "Alpha bravo charlie echo.",
                 pinned=True)
    results = store.search("alpha bravo")["results"]
    assert results[0]["id"] == pinned["id"]
    assert results[0]["explain"]["pinned"] > 0
    assert plain["id"] in [r["id"] for r in results]


# -- knowledge graph -----------------------------------------------------------

def test_graph_extraction_and_traversal(store):
    extracted = extract_entities(
        "Aria works at Webginet",
        "Aria works at Webginet Enterprise and leads LocalBotz.",
        "person", [], "user")
    names = {e["name"] for e in extracted["entities"]}
    assert {"Aria", "Webginet Enterprise", "LocalBotz"} <= names
    assert any(e["relation"] == "works_at"
               for e in extracted["edges"])

    add(store, "Aria role",
        "Aria works at Webginet Enterprise and leads LocalBotz "
        "research.", kind="person")
    add(store, "LocalBotz stack",
        "LocalBotz uses SQLite for Agent Memory storage.",
        kind="project")
    graph = store.graph()
    entity_names = {e["name"] for e in graph["entities"]}
    assert "Webginet Enterprise" in entity_names
    assert graph["edges"]
    assert store.stats()["entities"] >= 3

    neighbors = store.neighbors("Aria", depth=2)
    neighbor_names = {e["name"] for e in neighbors["entities"]}
    assert "LocalBotz" in neighbor_names
    assert neighbors["memories"]

    entity = next(e for e in graph["entities"]
                  if e["name"] == "LocalBotz")
    memories = store.entity_memories(entity["id"])["memories"]
    assert len(memories) == 2
    with pytest.raises(MemoryError):
        store.neighbors("NoSuchEntityXYZ")


def test_graph_model_extraction_fallback(tmp_path):
    store = MemoryStore(
        tmp_path,
        chat_fn=lambda messages: json.dumps({
            "entities": [{"name": "Quasar", "type": "project"}],
            "edges": []}))
    store.update_settings({"graph_model_extraction": True})
    add(store, "Note", "Something about the Quasar launch plan.")
    names = {e["name"] for e in store.graph()["entities"]}
    assert "Quasar" in names
    # Model failure falls back to rules, save still works.
    store.chat_fn = lambda m: (_ for _ in ()).throw(RuntimeError())
    add(store, "Other", "Webginet ships LocalBotz updates.")
    names = {e["name"] for e in store.graph()["entities"]}
    assert "Webginet" in names


# -- temporal validity -----------------------------------------------------------

def test_supersede_and_as_of(store):
    old = add(store, "Office city", "The office is in Lahore.",
              valid_from="2025-01-01")
    result = store.supersede(old["id"], {
        "title": "Office city",
        "content": "The office is in Karachi now.",
        "valid_from": "2026-06-01"})
    new = result["memory"]
    assert result["superseded"]["superseded_by"] == new["id"]
    assert result["superseded"]["valid_until"] == \
        "2026-06-01T00:00:00Z"
    # Current search sees only the new fact (valid_from is future
    # relative to the sandbox clock only if before 2026-06; use
    # as_of to be clock-independent).
    current = store.search("office", as_of="2026-07-01")["results"]
    assert [m["id"] for m in current] == [new["id"]]
    past = store.search("office", as_of="2025-06-01")["results"]
    assert [m["id"] for m in past] == [old["id"]]
    listed = store.list(include_superseded=True)
    assert {m["id"] for m in listed} == {old["id"], new["id"]}
    assert store.stats()["superseded"] == 1
    with pytest.raises(MemoryError):
        store.supersede(old["id"], {"title": "x", "content": "y"})
    with pytest.raises(MemoryError):
        store.add({"title": "x", "content": "y",
                   "valid_from": "2026-01-02",
                   "valid_until": "2026-01-01"})


# -- consolidation ----------------------------------------------------------------

def test_consolidation_dry_run_and_apply(store):
    keeper = add(store, "Margin rule",
                 "Always add fifteen percent margin on equipment "
                 "quotes for clients.")
    # Exact duplicate via forced save.
    dupe = store.add(
        {"title": "Margin copy",
         "content": "Always add fifteen percent margin on "
                    "equipment quotes for clients."},
        allow_duplicate=True)["memory"]
    near = store.add(
        {"title": "Margin near",
         "content": "Always add fifteen percent margin on "
                    "equipment quotes for clients please."},
        allow_duplicate=True)["memory"]
    stale = add(store, "Old printer note",
                "The old printer was near the stairs.")
    backdate(store, stale["id"], 400)
    # Conflicting facts about the same subject.
    add(store, "Office city A", "Office city is Lahore.")
    add(store, "Office city B", "Office city is Karachi.")
    # Old episodic memories for a summary proposal.
    for i, what in enumerate(
            ("the hub release", "the office move", "the video launch")):
        episode = add(store, f"Episode {i}",
                      f"We completed {what} after careful testing "
                      f"and review number {i}.",
                      kind="decision")
        backdate(store, episode["id"], 200)

    dry = store.consolidate(dry_run=True)
    assert dry["dry_run"] is True
    assert dry["counts"].get("duplicate_archived", 0) >= 1
    assert dry["counts"].get("conflict_detected") == 1
    assert dry["counts"].get("episodic_summary_proposed") == 1
    assert dry["counts"].get("decayed_archived", 0) >= 1
    # Dry run changed nothing.
    assert store.get(dupe["id"])["archived"] is False
    assert store.list_review() == []

    applied = store.consolidate(dry_run=False)
    assert applied["dry_run"] is False
    assert store.get(dupe["id"])["archived"] is True
    assert store.get(near["id"])["archived"] is True
    assert store.get(stale["id"])["archived"] is True
    assert store.get(keeper["id"])["archived"] is False
    reasons = {c.get("reason") for c in store.list_review()}
    assert "consolidation:conflict" in reasons
    assert "consolidation:episodic-summary" in reasons
    assert store.last_consolidation()["dry_run"] is False
    # Approving a summary proposal saves a semantic memory.
    summary = next(c for c in store.list_review()
                   if c.get("reason") ==
                   "consolidation:episodic-summary")
    approved = store.approve_review(summary["id"])
    assert approved["memory"]["memory_type"] == "semantic"


def test_nightly_consolidation_flag(store):
    assert store.maybe_run_scheduled_consolidation() is None
    store.update_settings({"consolidation_nightly": True,
                           "consolidation_hour": 3})
    early = datetime(2026, 12, 22, 1, 0, tzinfo=timezone.utc)
    assert store.maybe_run_scheduled_consolidation(now=early) is None
    due = datetime(2026, 12, 22, 4, 0, tzinfo=timezone.utc)
    report = store.maybe_run_scheduled_consolidation(now=due)
    assert report is not None and report["dry_run"] is False
    # At most once per day.
    assert store.maybe_run_scheduled_consolidation(now=due) is None


# -- isolation / trust / integrity ------------------------------------------------

def test_agent_project_isolation(store):
    add(store, "User fact", "Shared user level fact about tea.")
    add(store, "Aria secret plan", "Aria private research plan.",
        scope="agent:Aria")
    add(store, "Ben plan", "Ben private sales plan.",
        scope="agent:Ben")
    add(store, "CCTV note", "CCTV project margin note.",
        scope="project:cctv")
    add(store, "Video note", "Video project music note.",
        scope="project:video")

    aria = store.search("plan", agent="Aria")["results"]
    assert {m["title"] for m in aria} == {"Aria secret plan"}
    # Even asking for another scope directly fails closed.
    assert store.search("plan", agent="Aria",
                        scope="agent:Ben")["results"] == []
    assert store.list(agent="Aria", scope="agent:Ben") == []
    listed = {m["scope"] for m in store.list(agent="Aria")}
    assert listed <= {"user", "team", "agent:Aria"}
    cctv = {m["scope"] for m in store.list(project="cctv")}
    assert cctv <= {"user", "team", "project:cctv"}
    recalled = store.recall("plan", agent="Ben")
    assert all(m["scope"] != "agent:Aria"
               for m in recalled["memories"])
    graph = store.graph(agent="Aria")
    assert all(e["scope"] in ("user", "team", "agent:Aria")
               for e in graph["entities"])


def test_trust_levels(store):
    manual = add(store, "Manual", "Typed by the user directly.")
    assert manual["trust_level"] == "user"
    assert manual["trust_score"] == 1.0
    imported = store.add({"title": "Imported",
                          "content": "Came from a file import.",
                          "source": "import"})["memory"]
    assert imported["trust_level"] == "import"
    with pytest.raises(MemoryError):
        store.add({"title": "x", "content": "y",
                   "trust_level": "absolute"})


def test_integrity_tamper_quarantine(store):
    memory = add(store, "Honest fact", "The vault code policy is "
                 "rotate monthly.")
    assert store.get(memory["id"])["integrity_ok"] is True
    # Tamper behind LocalBotz's back.
    with sqlite3.connect(store.db_path) as conn:
        conn.execute("UPDATE memories SET content=? WHERE id=?",
                     ("The vault code policy is never rotate.",
                      memory["id"]))
    flagged = store.get(memory["id"])
    assert flagged["integrity_ok"] is False
    assert flagged["quarantined"] is True
    assert store.search("vault policy")["results"] == []
    assert store.recall("vault policy")["memories"] == []
    assert store.stats()["quarantined"] == 1
    # Still visible in list (flagged) so the user can forget it.
    listed = store.list()
    assert listed[0]["quarantined"] is True
    assert store.forget(memory["id"])["deleted"] is True


def test_migration_backfills_old_database(tmp_path):
    # Simulate a pre-Phase-2 database.
    root = tmp_path / "memory"
    root.mkdir(parents=True)
    with sqlite3.connect(root / "memory.db") as conn:
        conn.executescript("""
            CREATE TABLE memories (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL
                DEFAULT 'user', kind TEXT NOT NULL DEFAULT 'fact',
                title TEXT NOT NULL, content TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'manual',
                confidence REAL NOT NULL DEFAULT 1.0,
                content_hash TEXT NOT NULL, embedding TEXT,
                embedding_model TEXT NOT NULL DEFAULT '',
                pinned INTEGER NOT NULL DEFAULT 0,
                archived INTEGER NOT NULL DEFAULT 0,
                use_count INTEGER NOT NULL DEFAULT 0,
                last_used TEXT, created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL);
            CREATE TABLE review_queue (
                id TEXT PRIMARY KEY, scope TEXT NOT NULL
                DEFAULT 'user', kind TEXT NOT NULL DEFAULT 'fact',
                title TEXT NOT NULL, content TEXT NOT NULL,
                tags TEXT NOT NULL DEFAULT '[]',
                source TEXT NOT NULL DEFAULT 'chat',
                confidence REAL NOT NULL DEFAULT 0.7,
                content_hash TEXT NOT NULL,
                created_at TEXT NOT NULL);
            INSERT INTO memories VALUES (
                'mem_old', 'user', 'lesson', 'Old lesson',
                'Webginet backups must be verified.', '[]', 'manual',
                1.0, 'x', NULL, '', 0, 0, 0, NULL,
                '2026-01-01T00:00:00Z', '2026-01-01T00:00:00Z');
        """)
    store = MemoryStore(tmp_path)
    memory = store.get("mem_old")
    assert memory["memory_type"] == "procedural"
    assert memory["trust_level"] == "user"
    assert memory["valid_from"] == "2026-01-01T00:00:00Z"
    assert memory["integrity_ok"] is True
    assert store.graph()["entities"]  # backfilled graph


# -- connectors (mocked HTTP) -------------------------------------------------------

def test_connectors_mock_http(tmp_path):
    calls = []
    secrets = {}

    def http(method, url, headers, body):
        calls.append((method, url, headers, body))
        if url.endswith("/v1/ping/"):
            return 200, {"ok": True}
        if url.endswith("/v1/memories/"):
            return 201, {"id": "remote-1"}
        if url.endswith("/v2/memories/search/"):
            return 200, {"results": [
                {"memory": "Remote fact about Webginet offices."},
                {"memory": "Remote fact about Webginet offices."}]}
        return 404, {"error": "nope"}

    store = MemoryStore(
        tmp_path, http_fn=http,
        secret_getter=lambda name: secrets.get(name),
        secret_setter=lambda name, value: secrets.__setitem__(
            name, value))
    add(store, "Local fact", "LocalBotz memory stays local first.")
    status = store.connector_status()
    assert status["local_default"] is True
    assert {p["id"] for p in status["providers"]} == {
        "cognee", "mem0", "zep", "letta", "qdrant", "chroma",
        "neo4j"}
    assert all(not p["key_saved"] for p in status["providers"])

    configured = store.connector_configure("mem0", {
        "enabled": True, "api_key": "test-key-123"})
    assert configured["key_saved"] is True
    # Key is in the secret store only — never in the config file.
    config_text = (store.root / "connectors.json").read_text()
    assert "test-key-123" not in config_text
    assert secrets["memory-connector-mem0-key"] == "test-key-123"

    assert store.connector_test("mem0")["ok"] is True
    pushed = store.connector_sync("mem0", "push")
    assert pushed["pushed"] == 1
    push_call = next(c for c in calls if c[1].endswith("/v1/memories/"))
    assert push_call[2]["Authorization"] == "Bearer test-key-123"
    assert "LocalBotz memory" in json.dumps(push_call[3])

    pulled = store.connector_sync("mem0", "pull")
    assert pulled["pulled"] == 2 and pulled["queued"] == 1
    assert pulled["duplicates"] == 1
    candidate = store.list_review()[0]
    assert candidate["trust_level"] == "external"
    # Pulled memories wait for review, not saved.
    assert len(store.list()) == 1

    # Honest errors: unknown route / bad URL / vectors missing.
    failed = store.connector_test("zep")
    assert failed["ok"] is False and "404" in failed["error"]
    with pytest.raises(MemoryError):
        store.connector_configure(
            "mem0", {"base_url": "https://user:pass@evil.example"})
    with pytest.raises(MemoryError):
        store.connector_sync("qdrant", "push")  # no embeddings
    with pytest.raises(MemoryError):
        store.connector_sync("nope", "push")


def test_connector_without_secret_store_refuses_key(tmp_path):
    store = MemoryStore(tmp_path, http_fn=lambda *a: (200, {}))
    with pytest.raises(MemoryError):
        store.connector_configure("mem0", {"api_key": "abc"})


# -- benchmark / MCP ------------------------------------------------------------------

def test_benchmark_builtin_and_user_cases(store):
    result = store.benchmark(k=5)
    assert result["seeded"] is True
    assert result["total"] == 8
    assert result["hit_rate_at_k"] >= 0.85
    assert result["mean_latency_ms"] >= 0
    assert all("latency_ms" in c for c in result["cases"])
    # Seeded benchmark does not pollute the real store.
    assert store.list() == []

    add(store, "Tea preference", "David drinks green tea daily.",
        kind="preference")
    own = store.benchmark(
        cases=[{"query": "green tea",
                "expected_title": "Tea preference"},
               {"query": "unrelated zebra",
                "expected_title": "Missing"}],
        k=3, seed=False)
    assert own["hits"] == 1 and own["hit_rate_at_k"] == 0.5


def test_mcp_graph_consolidate_benchmark(store):
    add(store, "Aria role", "Aria works at Webginet Enterprise.",
        kind="person")
    graph = store.handle_mcp("memory_graph", {"entity": "Aria"})
    assert graph["entity"]["name"] == "Aria"
    dry = store.handle_mcp("memory_consolidate", {})
    assert dry["dry_run"] is True and "note" in dry
    bench = store.handle_mcp("memory_benchmark", {"k": 3})
    assert bench["k"] == 3 and bench["total"] == 8
    found = store.handle_mcp("memory_search", {
        "query": "Aria Webginet", "agent": "Aria"})
    assert found["results"]
    assert "explain" in found["results"][0]
