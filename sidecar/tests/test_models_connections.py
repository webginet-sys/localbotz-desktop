"""Models (HF Explore, fit/est-speed, custom/folders) + Connections
(detection, config write/backup/restore) — mocked, no network."""
import json
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connections  # noqa: E402
import hf_models  # noqa: E402
import machine  # noqa: E402
from engine import EngineManager  # noqa: E402

OMEN = {"gpu": {"vram_gb": 7.9}, "ram_total_gb": 32, "disk_free_gb": 166}

HF_PAYLOAD = [
    {"id": "bartowski/Qwen2.5-14B-Instruct-GGUF", "author": "bartowski",
     "downloads": 120000, "likes": 50, "gated": False,
     "tags": ["gguf", "license:apache-2.0"],
     "siblings": [
         {"rfilename": "Qwen2.5-14B-Instruct-Q4_K_M.gguf", "size": int(9.0 * 1024**3)},
         {"rfilename": "Qwen2.5-14B-Instruct-Q8_0.gguf", "size": int(15.7 * 1024**3)},
         {"rfilename": "mmproj-model-f16.gguf", "size": int(0.5 * 1024**3)},
         {"rfilename": "README.md", "size": 100},
     ]},
    {"id": "someone/uncensored-7b-GGUF", "author": "someone",
     "downloads": 5000, "gated": True, "tags": ["gguf", "uncensored"],
     "siblings": [{"rfilename": "model-Q4_K_M.gguf", "size": int(4.1 * 1024**3)}]},
]


def test_est_speed_and_fit():
    fits = {m["id"]: machine.fit_model(m, OMEN) for m in machine.CATALOG}
    assert fits["nemotron-bolt-e4b"]["rating"] == "runs_well"
    assert fits["nemotron-bolt-e4b"]["est_tok_per_sec"] > 20
    assert fits["gemma4-12b"]["rating"] == "offload"
    assert 0 < fits["gemma4-12b"]["gpu_fit_fraction"] < 1
    assert fits["llama3.1-70b"]["rating"] == "too_big"
    assert fits["llama3.1-70b"]["est_tok_per_sec"] is None
    # smaller = faster on same rating
    assert (fits["qwen3.5-4b"]["est_tok_per_sec"]
            > fits["llama3.1-8b"]["est_tok_per_sec"])


def test_hf_parse_best_quant_and_filters():
    rows = hf_models.parse_hf_models(HF_PAYLOAD, OMEN, "popular")
    assert len(rows) == 2
    qwen = rows[0]
    assert qwen["quant_count"] == 2  # mmproj + README excluded
    assert qwen["best_quant"]["quant"] == "Q4_K_M"  # Q8 offloads more
    assert qwen["best_quant"]["best"] is True
    assert qwen["license"] == "apache-2.0"
    unc = hf_models.parse_hf_models(HF_PAYLOAD, OMEN, "uncensored")
    assert [r["repo"] for r in unc] == ["someone/uncensored-7b-GGUF"]
    assert unc[0]["gated"] is True


def test_hf_link_parse_and_resolve_mock():
    assert hf_models.parse_hf_link(
        "https://huggingface.co/bartowski/Qwen2.5-14B-Instruct-GGUF"
    )["repo"] == "bartowski/Qwen2.5-14B-Instruct-GGUF"
    parsed = hf_models.parse_hf_link(
        "https://huggingface.co/a/b/resolve/main/model-Q4_K_M.gguf")
    assert parsed == {"repo": "a/b", "file": "model-Q4_K_M.gguf"}
    assert hf_models.parse_hf_link("not a link") is None
    result = hf_models.resolve_hf_link(
        "bartowski/Qwen2.5-14B-Instruct-GGUF", OMEN,
        fetcher=lambda url: HF_PAYLOAD[0])
    assert result["ok"] and result["result"]["best_quant"]["quant"] == "Q4_K_M"
    search = hf_models.search_hf("qwen", OMEN, fetcher=lambda url: HF_PAYLOAD)
    assert search["ok"] and len(search["results"]) == 2
    offline = hf_models.search_hf(
        "qwen", OMEN, fetcher=lambda url: (_ for _ in ()).throw(OSError("x")))
    assert offline["ok"] is False


def test_custom_model_folder_delete(tmp_path):
    eng = EngineManager(tmp_path)
    r = eng.register_custom({
        "name": "My Model Q4_K_M", "weights_gb": 4.0, "quant": "Q4_K_M",
        "download_url": "https://huggingface.co/a/b/resolve/main/m.gguf"})
    assert r["id"] == "my-model-q4-k-m"
    assert eng.register_custom({"name": "My Model Q4_K_M"})["already"] is True
    catalog = {m["id"]: m for m in eng.catalog(OMEN)}
    assert catalog["my-model-q4-k-m"]["installed"] is False
    assert catalog["my-model-q4-k-m"]["downloadable"] is True
    # folder import
    folder = tmp_path / "myggufs"
    folder.mkdir()
    (folder / "tiny-model.gguf").write_bytes(b"GGUF-fake")
    out = eng.add_folder(str(folder))
    assert out["imported"] == ["tiny-model"]
    catalog = {m["id"]: m for m in eng.catalog(OMEN)}
    assert catalog["tiny-model"]["installed"] is True
    # persistence across managers
    eng2 = EngineManager(tmp_path)
    assert "tiny-model" in {m["id"] for m in eng2.catalog(OMEN)}
    assert eng2.list_folders()["folders"] == [str(folder)]
    # delete removes file + custom entry
    deleted = eng2.delete_model("tiny-model")
    assert deleted["file_removed"] is True
    assert "tiny-model" not in {m["id"] for m in eng2.catalog(OMEN)}


def _with_home(tmp_path, monkeypatch):
    monkeypatch.setenv("LOCALBOTZ_CONNECTIONS_HOME", str(tmp_path))


def test_connections_detect_fake_path(tmp_path, monkeypatch):
    _with_home(tmp_path, monkeypatch)
    tools = connections.detect_tools(
        which=lambda c: "/usr/bin/pi" if c == "pi" else None)
    by_id = {t["id"]: t for t in tools}
    assert by_id["pi"]["status"] == "not_connected"
    assert by_id["codex"]["status"] == "not_installed"
    assert by_id["generic"]["installed"] is True


def test_connections_json_roundtrip_backup(tmp_path, monkeypatch):
    _with_home(tmp_path, monkeypatch)
    cfg_path = tmp_path / ".config/opencode/opencode.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text(json.dumps({"theme": "dark", "provider": {"mine": {}}}))
    result = connections.connect(
        "opencode", "http://127.0.0.1:18722", "ch_testkey",
        "hub-quality", "hub/mcp-server.js")
    assert result["backup"] and Path(result["backup"]).exists()
    cfg = json.loads(cfg_path.read_text())
    assert cfg["theme"] == "dark" and "mine" in cfg["provider"]
    assert cfg["provider"]["localbotz-hub"]["options"]["baseURL"].endswith("/v1")
    assert cfg["mcp"]["localbotz-hub"]["environment"]["CREATOR_HUB_KEY"] == "ch_testkey"
    tools = {t["id"]: t for t in connections.detect_tools(which=lambda c: None)}
    assert tools["opencode"]["status"] == "connected"
    connections.disconnect("opencode")
    cfg = json.loads(cfg_path.read_text())
    assert "localbotz-hub" not in cfg["provider"]
    assert "localbotz-hub" not in cfg["mcp"]
    assert cfg["theme"] == "dark" and "mine" in cfg["provider"]


def test_connections_codex_toml_roundtrip(tmp_path, monkeypatch):
    _with_home(tmp_path, monkeypatch)
    cfg_path = tmp_path / ".codex/config.toml"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text('model = "gpt-5"\n')
    connections.connect("codex", "http://127.0.0.1:18722", "ch_k",
                        "hub-fast", "hub/mcp-server.js")
    text = cfg_path.read_text()
    assert 'model = "gpt-5"' in text
    assert "[model_providers.localbotz-hub]" in text
    assert "[mcp_servers.localbotz-hub]" in text
    connections.disconnect("codex")
    text = cfg_path.read_text()
    assert "localbotz-hub" not in text
    assert 'model = "gpt-5"' in text


def test_connections_preview_and_bad_json(tmp_path, monkeypatch):
    _with_home(tmp_path, monkeypatch)
    preview = connections.preview("pi", "http://127.0.0.1:18722", "hub-cheap")
    assert any("hub-cheap" in c for c in preview["changes"])
    assert not any("ch_" in c for c in preview["changes"])
    cfg_path = tmp_path / ".pi/agent/models.json"
    cfg_path.parent.mkdir(parents=True)
    cfg_path.write_text("{broken")
    try:
        connections.connect("pi", "http://x", "ch_k", "hub-cheap", "mcp.js")
        raise AssertionError("should refuse broken JSON")
    except ValueError:
        pass
    assert cfg_path.read_text() == "{broken"  # untouched


def test_connections_generic_no_file(tmp_path, monkeypatch):
    _with_home(tmp_path, monkeypatch)
    result = connections.connect(
        "generic", "http://127.0.0.1:18722", "ch_k", "hub-fast", "mcp.js")
    assert result["base_url"].endswith("/v1")
    assert result["config_path"] is None
