"""Multi-agent backend tests — team modes, canvas, notebook, backup,
safety, and the pure-Python AES-256-GCM vector. Mock chat only; no
network, no real provider keys.

Run:  python -m pytest sidecar/tests/test_multiagent.py -q
"""

import base64
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import hub_client  # noqa: E402
from multiagent import (HIGH_RISK_TOOLS, MultiAgentError, MultiAgentStore,  # noqa: E402
                        aes_gcm_decrypt, aes_gcm_encrypt, tool_risk)

AGENTS = [
    {"name": "Ada", "role": "Lead", "model": "hub-fast"},
    {"name": "Ben", "role": "Researcher", "model": "hub-cheap"},
    {"name": "Cid", "role": "Critic", "model": "engine:local"},
]


def mock_chat(agent, messages):
    user = messages[-1]["content"]
    if "ONLY a numbered list" in user:
        text = "1. Gather facts\n2. Draft outline\n3. Check numbers"
    elif "Review this draft" in user:
        text = f"{agent['name']} review: tighten the intro."
    elif "Your subtask:" in user:
        subtask = user.split("Your subtask:\n")[1].split("\n")[0]
        text = f"{agent['name']} did: {subtask}"
    else:
        text = f"{agent['name']} ({agent['role']}) answers."
    return {"text": text, "tokens": 10, "cost_usd": 0.01,
            "provider": "Mock", "model": agent["model"]}


@pytest.fixture()
def store(tmp_path):
    return MultiAgentStore(tmp_path, chat_fn=mock_chat)


# ------------------------------------------------------------ AES-GCM

def test_aes_gcm_nist_vector():
    # NIST GCM spec, 256-bit zero key/IV, one zero plaintext block.
    ct, tag = aes_gcm_encrypt(bytes(32), bytes(12), bytes(16))
    assert ct.hex() == "cea7403d4d606b6e074ec5d3baf39d18"
    assert tag.hex() == "d0d1c8a799996bf0265b98b5d48ab919"
    assert aes_gcm_decrypt(bytes(32), bytes(12), ct, tag) == bytes(16)
    # Empty plaintext, zero key/IV.
    ct, tag = aes_gcm_encrypt(bytes(32), bytes(12), b"")
    assert ct == b""
    assert tag.hex() == "530f8afbc74536b9a963b4f1c4cb738b"


def test_aes_gcm_tamper_rejected():
    ct, tag = aes_gcm_encrypt(bytes(32), bytes(12), b"hello world")
    bad = bytes([ct[0] ^ 1]) + ct[1:]
    with pytest.raises(MultiAgentError):
        aes_gcm_decrypt(bytes(32), bytes(12), bad, tag)


# ------------------------------------------------------------ team modes

def test_validate_agents(store):
    cleaned = store.validate_agents(
        [{"name": " Ada ", "role": " Lead "}, {"name": "Ben"}])
    assert cleaned[0] == {"name": "Ada", "role": "Lead", "model": "hub-fast",
                          "use_memory": True, "skills": []}
    assert cleaned[1]["model"] == "hub-fast"
    with pytest.raises(MultiAgentError):
        store.validate_agents([{"name": "Ada"}, {"name": "ada"}])
    with pytest.raises(MultiAgentError):
        store.validate_agents([{"name": "Solo"}])  # team min is 2
    with pytest.raises(MultiAgentError):
        store.validate_agents([{"name": f"A{i}"} for i in range(7)])


def test_parallel_mode(store):
    out = store.run_team("parallel", "Plan a launch", AGENTS)
    t = out["transcript"]
    assert [m["agent"] for m in t["messages"]] == ["Ada", "Ben", "Cid"]
    assert all(m["kind"] == "answer" and not m["error"]
               for m in t["messages"])
    assert t["totals"] == {"tokens": 30, "cost_usd": 0.03}
    assert "Ada" in out["markdown"] and "Plan a launch" in out["markdown"]


def test_review_mode(store):
    t = store.run_team("review", "Write a pitch", AGENTS)["transcript"]
    kinds = [(m["agent"], m["kind"]) for m in t["messages"]]
    assert kinds == [("Ada", "draft"), ("Ben", "review"),
                     ("Cid", "review"), ("Ada", "final")]


def test_relay_mode_builds_on_previous(tmp_path):
    seen = []

    def chat(agent, messages):
        seen.append(messages[-1]["content"])
        return {"text": f"{agent['name']} step", "tokens": 5,
                "cost_usd": 0.0, "provider": "Mock", "model": "m"}

    store = MultiAgentStore(tmp_path, chat_fn=chat)
    t = store.run_team("relay", "Build it", AGENTS)["transcript"]
    assert [m["kind"] for m in t["messages"]] == ["relay"] * 3
    assert "Ada step" in seen[1]           # Ben saw Ada's work
    assert "Ada step" in seen[2] and "Ben step" in seen[2]


def test_commander_mode(store):
    t = store.run_team("commander", "Ship the report", AGENTS)["transcript"]
    kinds = [m["kind"] for m in t["messages"]]
    assert kinds == ["plan", "subtask", "subtask", "subtask", "merge"]
    subtasks = [m for m in t["messages"] if m["kind"] == "subtask"]
    # Round-robin over workers Ben, Cid, Ben.
    assert [m["agent"] for m in subtasks] == ["Ben", "Cid", "Ben"]
    assert subtasks[0]["subtask"] == "Gather facts"
    assert t["messages"][0]["agent"] == "Ada"
    assert t["messages"][-1]["agent"] == "Ada"


def test_mention_routing_parallel_and_broadcast(store):
    t = store.run_team("parallel", "@Ben only you please", AGENTS)["transcript"]
    assert [m["agent"] for m in t["messages"]] == ["Ben"]
    assert "@mention" in t["routing"]
    t2 = store.broadcast("@Ada @Cid hi", AGENTS)["transcript"]
    assert [m["agent"] for m in t2["messages"]] == ["Ada", "Cid"]


def test_broadcast_cost_and_tokens(store):
    out = store.broadcast("Status?", AGENTS)
    t = out["transcript"]
    assert t["mode"] == "broadcast"
    assert [m["tokens"] for m in t["messages"]] == [10, 10, 10]
    assert [m["cost_usd"] for m in t["messages"]] == [0.01] * 3
    assert t["totals"] == {"tokens": 30, "cost_usd": 0.03}


def test_agent_error_does_not_crash_run(tmp_path):
    def flaky(agent, messages):
        if agent["name"] == "Ben":
            raise RuntimeError("provider down")
        return mock_chat(agent, messages)

    store = MultiAgentStore(tmp_path, chat_fn=flaky)
    t = store.run_team("parallel", "Hi", AGENTS)["transcript"]
    by_name = {m["agent"]: m for m in t["messages"]}
    assert by_name["Ben"]["error"] == "provider down"
    assert by_name["Ada"]["text"] and by_name["Cid"]["text"]


def test_bad_mode_and_empty_prompt(store):
    with pytest.raises(MultiAgentError):
        store.run_team("swarm", "Hi", AGENTS)
    with pytest.raises(MultiAgentError):
        store.run_team("parallel", "  ", AGENTS)


# ------------------------------------------------------------ transcripts

def test_transcript_save_markdown_delete(store, tmp_path):
    out = store.run_team("parallel", "Hello team", AGENTS)
    tid = out["transcript"]["id"]
    assert (tmp_path / "multiagent" / "transcripts.json").exists()
    listed = store.list_transcripts()
    assert listed[0]["id"] == tid and listed[0]["message_count"] == 3
    got = store.get_transcript(tid)
    assert got["transcript"]["prompt"] == "Hello team"
    assert "# LocalBotz team run" in got["markdown"]
    assert store.transcript_markdown(got["transcript"]) == got["markdown"]
    assert store.delete_transcript(tid) is True
    assert store.get_transcript(tid) is None
    assert store.delete_transcript(tid) is False


# ------------------------------------------------------------ notebook

def test_notebook_crud_and_search(store):
    a = store.add_note("Launch plan", "Ship on Monday")
    b = store.add_note("Shopping", "Coffee and cables")
    assert {n["id"] for n in store.list_notes()} == {a["id"], b["id"]}
    assert [n["id"] for n in store.list_notes("monday")] == [a["id"]]
    assert [n["id"] for n in store.list_notes("COFFEE")] == [b["id"]]
    updated = store.update_note(a["id"], "Launch plan v2", "Ship Tuesday")
    assert updated["title"] == "Launch plan v2"
    assert store.update_note("note_missing", "x", "y") is None
    assert store.delete_note(b["id"]) is True
    assert store.delete_note(b["id"]) is False
    with pytest.raises(MultiAgentError):
        store.add_note("", "  ")


# ------------------------------------------------------------ canvas

WORKFLOW = {
    "name": "Draft and polish",
    "nodes": [
        {"id": "p1", "type": "prompt", "config": {"text": "Topic: {input}"}},
        {"id": "m1", "type": "model",
         "config": {"model": "hub-fast", "name": "Writer", "role": "Writer"}},
        {"id": "o1", "type": "output", "config": {}},
    ],
    "edges": [{"from": "p1", "to": "m1"}, {"from": "m1", "to": "o1"}],
}


def test_canvas_save_and_run(store):
    saved = store.save_workflow(WORKFLOW)
    assert saved["id"].startswith("wf_")
    assert [w["id"] for w in store.list_workflows()] == [saved["id"]]
    out = store.run_workflow(saved["id"], input_text="local AI")
    assert out["order"] == ["p1", "m1", "o1"]
    assert out["results"]["p1"]["output"] == "Topic: local AI"
    assert "Writer" in out["results"]["m1"]["output"]
    assert out["results"]["o1"]["output"] == out["results"]["m1"]["output"]
    assert out["totals"] == {"tokens": 10, "cost_usd": 0.01}
    # Running an unsaved dict works too; delete removes the saved one.
    assert store.run_workflow(WORKFLOW, "x")["order"][0] == "p1"
    assert store.delete_workflow(saved["id"]) is True
    with pytest.raises(MultiAgentError):
        store.run_workflow(saved["id"])


def test_canvas_cycle_and_validation_rejected(store):
    cyclic = {"name": "Loop",
              "nodes": [{"id": "a", "type": "prompt", "config": {}},
                        {"id": "b", "type": "output", "config": {}}],
              "edges": [{"from": "a", "to": "b"}, {"from": "b", "to": "a"}]}
    with pytest.raises(MultiAgentError, match="loop|cycle"):
        store.save_workflow(cyclic)
    with pytest.raises(MultiAgentError):
        store.save_workflow({"nodes": [{"id": "a", "type": "nope"}],
                             "edges": []})
    with pytest.raises(MultiAgentError):
        store.save_workflow({"nodes": [{"id": "a", "type": "note"},
                                       {"id": "a", "type": "note"}],
                             "edges": []})
    with pytest.raises(MultiAgentError):
        store.save_workflow({"nodes": [{"id": "a", "type": "note"}],
                             "edges": [{"from": "a", "to": "ghost"}]})


def test_canvas_high_risk_tool_blocked_without_approval(tmp_path):
    calls = []

    def tool_fn(tool, args, input_text):
        calls.append(tool)
        return f"ran {tool}"

    store = MultiAgentStore(tmp_path, chat_fn=mock_chat, tool_fn=tool_fn)
    assert HIGH_RISK_TOOLS == {"run_shell", "write_file", "delete_file"}
    assert tool_risk("run_shell") == "high"
    assert tool_risk("read_file") == "low"

    def wf(config):
        return {"name": "Tools",
                "nodes": [{"id": "t", "type": "tool", "config": config},
                          {"id": "o", "type": "output", "config": {}}],
                "edges": [{"from": "t", "to": "o"}]}

    blocked = store.run_workflow(
        wf({"tool": "run_shell", "args": {"command": "ls"}}))
    assert "blocked" in blocked["results"]["t"]["error"]
    assert calls == []  # never executed

    approved = store.run_workflow(
        wf({"tool": "run_shell", "args": {"command": "ls"},
            "approved": True}))
    assert approved["results"]["t"]["output"] == "ran run_shell"

    safe = store.run_workflow(
        wf({"tool": "read_file", "args": {"path": "a.txt"}}))
    assert safe["results"]["t"]["output"] == "ran read_file"


def test_canvas_video_node_honest_without_videokit(store):
    wf = {"name": "Video",
          "nodes": [{"id": "v", "type": "video",
                     "config": {"title": "Launch", "script": "Hello world"}},
                    {"id": "o", "type": "output", "config": {}}],
          "edges": [{"from": "v", "to": "o"}]}
    out = store.run_workflow(wf)
    assert "description only" in out["results"]["v"]["output"]
    assert "nothing was created" in out["results"]["v"]["output"]


def test_canvas_video_node_creates_project_with_sidecar(tmp_path):
    class FakeKit:
        def create_project(self, title, script):
            return {"id": "vk_test", "status": "created"}

    class FakeSidecar:
        def videokit(self):
            return FakeKit()

    store = MultiAgentStore(tmp_path, sidecar=FakeSidecar(),
                            chat_fn=mock_chat)
    wf = {"name": "Video",
          "nodes": [{"id": "v", "type": "video",
                     "config": {"title": "Launch", "script": "Hello"}}],
          "edges": []}
    out = store.run_workflow(wf)
    assert out["results"]["v"]["project_id"] == "vk_test"
    assert "project created" in out["results"]["v"]["output"]


# ------------------------------------------------------------ backup

def _seeded_store(tmp_path, **kw):
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = MultiAgentStore(tmp_path, chat_fn=mock_chat, **kw)
    store.run_team("parallel", "Remember this", AGENTS)
    store.add_note("Keep me", "note body")
    store.save_workflow(WORKFLOW)
    (tmp_path / "git-profiles.json").write_text(json.dumps(
        {"profiles": [{"name": "Work", "email": "w@example.com",
                       "token": "ghp_should_not_travel"}]}))
    return store


def test_backup_round_trip_excludes_secrets(tmp_path):
    applied = {}
    store = _seeded_store(
        tmp_path,
        config_provider=lambda: {
            "theme": "dark", "max_tokens": 500,
            "openai_api_key": "sk-secret-value",
            "nested": {"password": "hunter2", "cookie": "session=abc",
                       "region": "eu"}},
        config_applier=lambda cfg: applied.update(cfg))
    exported = store.export_backup("correct horse battery")
    assert exported["includes_vault"] is False
    assert exported["filename"].endswith(".lbak")
    assert len(exported["checksum_sha256"]) == 64
    assert "LAN" in exported["manifest"]["lan_sync"]
    blob = base64.b64decode(exported["content_b64"]).decode()
    assert "sk-secret-value" not in blob  # encrypted, and scrubbed anyway

    # Wipe local state, then import into a fresh store over the same dir.
    fresh_dir = tmp_path / "fresh"
    fresh_dir.mkdir()
    fresh = MultiAgentStore(
        fresh_dir, chat_fn=mock_chat,
        config_applier=lambda cfg: applied.update(cfg))
    result = fresh.import_backup("correct horse battery",
                                 exported["content_b64"])
    assert {"transcripts", "notebook", "workflows", "git profiles",
            "config"} <= set(result["imported"])
    assert result["vault_included"] is False
    assert fresh.list_transcripts()[0]["prompt"] == "Remember this"
    assert fresh.list_notes("Keep me")
    assert fresh.list_workflows()[0]["name"] == "Draft and polish"
    profiles = json.loads((fresh_dir / "git-profiles.json").read_text())
    assert "ghp_should_not_travel" not in json.dumps(profiles)
    # Config arrived scrubbed; harmless settings survive.
    assert applied["theme"] == "dark" and applied["max_tokens"] == 500
    assert "openai_api_key" not in applied
    assert applied["nested"] == {"region": "eu"}


def test_backup_wrong_password_and_tamper(tmp_path):
    store = _seeded_store(tmp_path)
    exported = store.export_backup("right-password")
    with pytest.raises(MultiAgentError, match="Wrong password"):
        store.import_backup("wrong-password", exported["content_b64"])
    envelope = json.loads(base64.b64decode(exported["content_b64"]))
    data = bytearray(base64.b64decode(envelope["data"]))
    data[0] ^= 1
    envelope["data"] = base64.b64encode(bytes(data)).decode()
    tampered = base64.b64encode(json.dumps(envelope).encode()).decode()
    with pytest.raises(MultiAgentError, match="Wrong password"):
        store.import_backup("right-password", tampered)
    with pytest.raises(MultiAgentError):
        store.export_backup("short")
    with pytest.raises(MultiAgentError):
        store.import_backup("right-password", "not a backup!!!")


def test_backup_vault_warning_paths(tmp_path):
    # Requested but no vault_provider wired.
    store = _seeded_store(tmp_path)
    exported = store.export_backup("long-enough-password",
                                   include_vault=True)
    assert exported["includes_vault"] is False
    assert "no secrets are included" in exported["warning"]

    # Wired vault: included with a loud warning, not auto-applied.
    vault_store = _seeded_store(
        tmp_path / "v", vault_provider=lambda: {"openai": "sk-in-vault"})
    exported = vault_store.export_backup("long-enough-password",
                                         include_vault=True)
    assert exported["includes_vault"] is True
    assert "INCLUDES your secret vault" in exported["warning"]
    result = vault_store.import_backup("long-enough-password",
                                       exported["content_b64"])
    assert result["vault_included"] is True
    assert "vault (not applied — restore manually)" in result["imported"]
    assert "NOT" in result["warning"]


# ------------------------------------------------------------ safety

def test_emergency_stop_blocks_and_resume(store):
    assert store.safety_status()["stopped"] is False
    store.emergency_stop("Testing the stop")
    assert store.safety_status() == {
        "stopped": True, "reason": "Testing the stop",
        "ts": store.safety_status()["ts"]}
    with pytest.raises(MultiAgentError, match="Emergency stop"):
        store.run_team("parallel", "Hi", AGENTS)
    with pytest.raises(MultiAgentError, match="Emergency stop"):
        store.broadcast("Hi", AGENTS)
    with pytest.raises(MultiAgentError, match="Emergency stop"):
        store.run_workflow(WORKFLOW, "x")
    store.resume_safety()
    assert store.safety_status()["stopped"] is False
    assert store.broadcast("Hi again", AGENTS)["transcript"]["messages"]


def test_safety_persists_across_instances(tmp_path):
    MultiAgentStore(tmp_path, chat_fn=mock_chat).emergency_stop("halt")
    assert MultiAgentStore(tmp_path).safety_status()["stopped"] is True


# ------------------------------------------------------------ hub chat_once

def test_hub_chat_once_parses_headers_and_usage(monkeypatch):
    monkeypatch.setattr(hub_client, "ensure_app_key",
                        lambda sidecar: "hub-key")

    class FakeResp:
        headers = {"X-Creator-Hub-Provider": "OpenAI",
                   "X-Creator-Hub-Model": "gpt-test"}

        def read(self):
            return json.dumps({
                "choices": [{"message": {"content": "hello"}}],
                "usage": {"total_tokens": 42},
                "model": "ignored-body-model",
            }).encode()

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

    seen = {}

    def fake_urlopen(req, timeout=None):
        seen["url"] = req.full_url
        seen["body"] = json.loads(req.data)
        return FakeResp()

    monkeypatch.setattr(hub_client.urllib.request, "urlopen", fake_urlopen)
    out = hub_client.chat_once(object(), "hub-fast",
                               [{"role": "user", "content": "hi"}])
    assert out == {"text": "hello", "tokens": 42, "cost_usd": None,
                   "provider": "OpenAI", "model": "gpt-test"}
    assert seen["url"].endswith("/v1/chat/completions")
    assert seen["body"]["stream"] is False
