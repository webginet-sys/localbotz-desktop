"""Agent Memory tests — CRUD, FTS ranking, scopes, review queue,
dedupe, secret refusal, export/import, recall, MCP, embeddings,
team-run recall + auto-capture, backup round-trip."""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agent_memory import (MemoryError, MemoryStore, cosine,
                          detect_secret, format_recall)
from multiagent import MultiAgentStore


@pytest.fixture()
def store(tmp_path):
    return MemoryStore(tmp_path)


def add(store, title, content, **kw):
    result = store.add({"title": title, "content": content, **kw})
    assert result["saved"], result
    return result["memory"]


# -- CRUD ----------------------------------------------------------------

def test_crud_pin_archive_forget(store):
    m = add(store, "Prefers short answers",
            "David prefers short, warm, practical replies.",
            kind="preference", tags=["style"])
    assert store.get(m["id"])["title"] == "Prefers short answers"
    updated = store.update(m["id"], {"pinned": True})["memory"]
    assert updated["pinned"] is True
    assert store.list(pinned_only=True)[0]["id"] == m["id"]
    store.update(m["id"], {"archived": True})
    assert store.list() == []
    assert len(store.list(include_archived=True)) == 1
    assert store.forget(m["id"])["deleted"] is True
    assert store.get(m["id"]) is None
    assert store.forget(m["id"])["deleted"] is False


def test_validation(store):
    with pytest.raises(MemoryError):
        store.add({"title": "", "content": ""})
    with pytest.raises(MemoryError):
        store.add({"title": "x", "content": "y", "kind": "bogus"})
    with pytest.raises(MemoryError):
        store.add({"title": "x", "content": "y", "scope": "everywhere"})
    m = add(store, "Agent note", "Aria handles research.",
            scope="agent:Aria", kind="fact")
    assert m["scope"] == "agent:Aria"


def test_secret_refusal(store):
    for text in ("key is sk-1234567890abcdefghijklmnop",
                 "password=hunter2secret",
                 "token ghp_1234567890abcdefghijklmnopqrstuv",
                 "-----BEGIN PRIVATE KEY----- abc"):
        assert detect_secret(text)
        with pytest.raises(MemoryError):
            store.add({"title": "secret", "content": text})
    assert detect_secret("The office wifi is fast") is None
    assert store.stats()["total"] == 0


# -- search ----------------------------------------------------------------

def test_fts_search_ranking_and_filters(store):
    add(store, "CCTV quotation margin",
        "CCTV quotations use a 15 percent margin on supplier equipment.",
        kind="decision", scope="project:cctv", tags=["cctv"])
    add(store, "Video music taste",
        "Music must be intense, slow and deep cinematic, no ducking.",
        kind="preference")
    add(store, "Office location", "The office team works on video "
        "workflow and coding.", kind="fact")
    found = store.search("CCTV margin quotation")
    assert found["method"] in ("fts", "keyword")
    assert found["results"][0]["title"] == "CCTV quotation margin"
    scoped = store.search("quotation", scope="project:cctv")
    assert len(scoped["results"]) == 1
    assert store.search("quotation", scope="user")["results"] == []
    kinded = store.search("music", kind="preference")
    assert kinded["results"][0]["kind"] == "preference"
    recent = store.search("")
    assert recent["method"] == "recent" and len(recent["results"]) == 3


def test_semantic_search_with_fake_vectors(tmp_path):
    vectors = {
        "Cats": [1.0, 0.0], "Dogs": [0.0, 1.0],
    }

    def embed(texts):
        out = []
        for text in texts:
            if "cat" in text.lower() or "kitten" in text.lower():
                out.append([1.0, 0.05])
            elif "dog" in text.lower():
                out.append([0.05, 1.0])
            else:
                out.append([0.5, 0.5])
        return out

    store = MemoryStore(tmp_path, embed_fn=embed)
    store.update_settings({"embedding_model": "fake-embed"})
    add(store, "Cats", "The cat sleeps all day.")
    add(store, "Dogs", "The dog runs in the park.")
    found = store.search("kitten naps")
    assert found["method"] == "semantic"
    assert found["results"][0]["title"] == "Cats"
    assert cosine([1, 0], [1, 0]) == 1.0
    assert cosine([1, 0], [0, 1]) == 0.0
    assert cosine([], [1]) == 0.0
    # Embedding failure falls back to full-text, labelled.
    store.embed_fn = lambda texts: (_ for _ in ()).throw(RuntimeError())
    fallback = store.search("cat sleeps")
    assert fallback["method"] in ("fts", "keyword")
    assert fallback["results"]


# -- dedupe / review ---------------------------------------------------------

def test_dedupe_exact_and_near(store):
    first = add(store, "Margin rule",
                "Always add fifteen percent margin on equipment quotes.")
    again = store.add({"title": "Margin again",
                       "content": "Always add fifteen percent margin "
                                  "on equipment quotes."})
    assert again["saved"] is False and again["exact"] is True
    assert again["memory"]["id"] == first["id"]
    near = store.add({"title": "Margin near",
                      "content": "Always add fifteen percent margin "
                                 "on equipment quotes please."})
    assert near["saved"] is False and near["duplicate"] is True
    forced = store.add({"title": "Margin copy",
                        "content": "Always add fifteen percent margin "
                                   "on equipment quotes."},
                       allow_duplicate=True)
    assert forced["saved"] is True


def test_review_approve_reject(store):
    queued = store.enqueue_candidate({
        "title": "Likes Urdu tutorials",
        "content": "David watches Urdu tech tutorials.",
        "kind": "preference", "source": "chat", "confidence": 0.8})
    assert queued["queued"] is True
    assert store.list() == []  # not saved yet
    approved = store.approve_review(
        queued["candidate"]["id"],
        edits={"title": "Watches Urdu tutorials"})
    assert approved["saved"] is True
    assert store.list()[0]["title"] == "Watches Urdu tutorials"
    assert store.list_review() == []
    second = store.enqueue_candidate({
        "title": "Temp", "content": "Something temporary happened."})
    assert store.reject_review(second["candidate"]["id"])["deleted"]
    assert store.list_review() == []
    # Duplicate candidates are not queued twice.
    dup = store.enqueue_candidate({
        "title": "Again", "content": "David watches Urdu tech tutorials."})
    assert dup["queued"] is False


def test_extract_candidates_strict_json(tmp_path):
    def chat(messages):
        assert "ONLY a JSON array" in messages[1]["content"]
        return json.dumps([
            {"title": "Company", "content": "Company is Webginet.",
             "kind": "fact", "tags": ["company"], "confidence": 0.95},
            {"title": "Bad", "content": "api_key=supersecretvalue",
             "kind": "fact"},
            {"title": "Bad kind", "content": "Something else entirely.",
             "kind": "nope"},
        ])

    store = MemoryStore(tmp_path, chat_fn=chat)
    result = store.extract_candidates("User: our company is Webginet")
    assert result["queued"] == 1 and result["skipped"] == 2
    assert store.list() == []
    assert store.list_review()[0]["title"] == "Company"
    # Auto-capture off = no model call, no queue.
    store.chat_fn = lambda m: (_ for _ in ()).throw(AssertionError())
    off = store.capture_transcript("hello")
    assert off["queued"] == 0 and off["auto_capture"] is False


# -- recall / export / MCP -----------------------------------------------------

def test_recall_injection_and_use_count(store):
    m = add(store, "Short replies",
            "Keep replies short and practical for David.",
            kind="preference", pinned=True)
    add(store, "Unrelated", "The printer is on the second floor.")
    recalled = store.recall("write a short practical reply",
                            scopes=["user", "team"])
    assert recalled["memories"]
    assert "Short replies" in recalled["prompt_block"]
    assert "[preference/user]" in recalled["prompt_block"]
    assert store.get(m["id"])["use_count"] >= 1
    assert format_recall([]) == ""
    store.update_settings({"recall": False})
    off = store.recall("short reply")
    assert off["memories"] == [] and off["method"] == "off"


def test_export_import_dedupe(store, tmp_path):
    add(store, "One", "First memory content here.", tags=["a"])
    add(store, "Two", "Second memory content here.", kind="task")
    payload = store.export_json()
    assert payload["format"] == "localbotz-agent-memory"
    other = MemoryStore(tmp_path / "other")
    result = other.import_json(payload)
    assert result == {"imported": 2, "duplicates": 0, "skipped": 0}
    again = other.import_json(payload)
    assert again["imported"] == 0 and again["duplicates"] == 2
    with pytest.raises(MemoryError):
        other.import_json({"nope": True})


def test_mcp_tools(store):
    added = store.handle_mcp("memory_add", {
        "title": "Office hours", "content": "Office starts at nine.",
        "kind": "fact"})
    assert added["queued"] is True
    assert store.list() == []  # review queue, not saved
    store.approve_review(added["candidate"]["id"])
    found = store.handle_mcp("memory_search", {"query": "office nine"})
    assert found["results"][0]["title"] == "Office hours"
    listed = store.handle_mcp("memory_list", {})
    assert len(listed["memories"]) == 1
    memory_id = listed["memories"][0]["id"]
    gated = store.handle_mcp("memory_forget", {"id": memory_id})
    assert gated["needs_approval"] is True and gated["deleted"] is False
    assert store.get(memory_id) is not None
    done = store.handle_mcp("memory_forget",
                            {"id": memory_id, "approved": True})
    assert done["deleted"] is True
    with pytest.raises(MemoryError):
        store.handle_mcp("memory_nope", {})


def test_stats(store):
    add(store, "A", "Alpha memory content.", kind="fact")
    add(store, "B", "Beta memory content.", kind="task",
        scope="team", pinned=True)
    stats = store.stats()
    assert stats["total"] == 2 and stats["pinned"] == 1
    assert stats["by_kind"] == {"fact": 1, "task": 1}
    assert stats["by_scope"]["team"] == 1


# -- integration: team recall, auto-capture, backup -----------------------------

def test_team_recall_and_autocapture(tmp_path):
    memory = MemoryStore(tmp_path, chat_fn=lambda messages: json.dumps([
        {"title": "Team fact", "content": "The team ships on Fridays.",
         "kind": "fact", "confidence": 0.9}]))
    add(memory, "Short replies",
        "Keep team replies short and practical.", kind="preference")
    memory.update_settings({"auto_capture": True})
    seen = {}

    def chat(agent, messages):
        seen[agent["name"]] = messages[0]["content"]
        return {"text": "ok", "tokens": 1, "cost_usd": 0.0,
                "provider": "test", "model": agent["model"]}

    ma = MultiAgentStore(tmp_path, chat_fn=chat,
                         memory_provider=lambda: memory)
    result = ma.run_team("parallel", "Write a short practical reply", [
        {"name": "Aria", "role": "Writer", "model": "hub-fast"},
        {"name": "Ben", "role": "Writer", "model": "hub-fast",
         "use_memory": False},
    ])
    assert "Short replies" in seen["Aria"]
    assert "Short replies" not in seen["Ben"]
    messages = result["transcript"]["messages"]
    assert messages[0]["memories_used"][0]["title"] == "Short replies"
    assert messages[1]["memories_used"] == []
    # Auto-capture queued a candidate; nothing auto-saved.
    assert result["transcript"]["memory_candidates_queued"] == 1
    assert memory.list_review()[0]["title"] == "Team fact"


def test_backup_includes_memories(tmp_path):
    memory = MemoryStore(tmp_path)
    add(memory, "Backed up", "This memory rides in the backup.")
    ma = MultiAgentStore(tmp_path, memory_provider=lambda: memory)
    exported = ma.export_backup("correct horse battery")
    assert exported["manifest"]["counts"]["memories"] == 1
    other_dir = tmp_path / "restored"
    other_memory = MemoryStore(other_dir)
    other = MultiAgentStore(other_dir,
                            memory_provider=lambda: other_memory)
    imported = other.import_backup("correct horse battery",
                                   exported["content_b64"])
    assert any("memories" in item for item in imported["imported"])
    assert other_memory.list()[0]["title"] == "Backed up"
