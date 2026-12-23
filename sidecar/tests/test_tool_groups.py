"""Tool groups tests (milestone 6, Library → Tools).

Covers the wired routes GET/PUT /library/tool-groups, the persisted
"tool_groups" settings map, the agent's tool list (a disabled group's
tools must not reach the model), and the GET /library/pricing proxy
when the gateway is unreachable.

Run:  python3 -m pytest sidecar/tests/test_tool_groups.py -q
"""

import json
import sys
import tempfile
import threading
import urllib.error
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import tools as tools_mod  # noqa: E402
from localbotz_sidecar import QuietServer, Sidecar, make_handler  # noqa: E402

TOKEN = "test-token"
BASE = None
SC = None

EXPECTED_ORDER = [
    "File operations",
    "Terminal and processes",
    "Browser automation",
    "Web search and scraping",
    "Connectors and MCP",
    "Messaging",
    "Cron jobs",
    "Task delegation",
    "Task planning and session search",
    "Skills",
    "Documents, slide decks, design",
    "Devices",
]

# Groups with real tools today; the rest are planned names only.
REAL_GROUPS = {"File operations", "Terminal and processes",
               "Documents, slide decks, design"}


def call(method, path, body=None, token=TOKEN):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def setup_module():
    global BASE, SC
    tmp = tempfile.mkdtemp(prefix="lb-tool-groups-test-")
    SC = Sidecar(Path(tmp), "http://127.0.0.1:1", TOKEN)
    server = QuietServer(("127.0.0.1", 0), make_handler(SC))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{server.server_address[1]}"


def reset_groups():
    SC.put_settings({"tool_groups": {}})


def by_name(groups):
    return {g["name"]: g for g in groups}


# ---------------------------------------------------------------- defaults


def test_default_groups():
    reset_groups()
    groups = tools_mod.list_tool_groups(SC)
    assert [g["name"] for g in groups] == EXPECTED_ORDER
    by = by_name(groups)
    # Devices is "Off" in the doc — the only group off by default.
    assert by["Devices"]["enabled"] is False
    assert by["Devices"]["permission"] == "Off"
    # Groups with real tools are on by default.
    for name in REAL_GROUPS:
        assert by[name]["enabled"] is True, name
        assert by[name]["available"] is True, name
    # Groups with no real tools yet are marked not available, never on.
    for name, g in by.items():
        if name not in REAL_GROUPS:
            assert g["available"] is False, name
            assert g["enabled"] is False, name
    # Real tools map to their TOOL_DEFS descriptions; planned tools say so.
    assert by["File operations"]["tools"] == [
        "read_file", "list_dir", "search_files", "write_file", "delete_file"]
    assert "Read a text file" in by["File operations"]["descriptions"]["read_file"]
    assert "Browser Agent" in by["Browser automation"]["descriptions"]["navigate"]
    assert by["Browser automation"]["status"] == "built"
    assert by["Terminal and processes"]["permission"] == "Ask each time"


def test_enabled_tool_names_default():
    reset_groups()
    names = tools_mod.enabled_tool_names(SC)
    assert names == {"read_file", "list_dir", "search_files", "write_file",
                     "delete_file", "run_shell", "create_artifact"}


# ---------------------------------------------------------------- set + persist


def test_set_persist_and_read_back():
    reset_groups()
    updated = tools_mod.set_tool_group(
        SC, {"group": "File operations", "enabled": False})
    assert updated["name"] == "File operations"
    assert updated["enabled"] is False
    # Persisted in the settings table under "tool_groups" ...
    assert SC.get_settings()["tool_groups"] == {"File operations": False}
    # ... and read back by the list.
    assert by_name(tools_mod.list_tool_groups(SC))["File operations"]["enabled"] is False
    assert "read_file" not in tools_mod.enabled_tool_names(SC)
    # Re-enable, and it comes back.
    tools_mod.set_tool_group(SC, {"group": "File operations", "enabled": True})
    assert by_name(tools_mod.list_tool_groups(SC))["File operations"]["enabled"] is True
    assert "read_file" in tools_mod.enabled_tool_names(SC)
    reset_groups()


def test_unknown_group_raises():
    reset_groups()
    with pytest.raises(ValueError):
        tools_mod.set_tool_group(SC, {"group": "No such group", "enabled": True})
    status, body = call("PUT", "/library/tool-groups",
                        {"group": "No such group", "enabled": True})
    assert status == 400
    assert "No tool group" in body["error"]


# ---------------------------------------------------------------- agent list


def test_agent_tool_list_excludes_disabled_group():
    reset_groups()
    tools_mod.set_tool_group(SC, {"group": "File operations", "enabled": False})
    try:
        enabled = tools_mod.enabled_tool_names(SC)
        assert "read_file" not in enabled
        assert "write_file" not in enabled
        assert "run_shell" in enabled
        assert "create_artifact" in enabled
        schemas = tools_mod.ollama_tool_schemas(enabled)
        assert {s["function"]["name"] for s in schemas} == enabled
        prompt = tools_mod.airllm_tool_prompt(enabled)
        assert "read_file" not in prompt
        assert "run_shell" in prompt
    finally:
        reset_groups()


def test_disabled_group_refusal_reason():
    # The denial path the agent uses names the group and where to fix it.
    assert tools_mod.group_of_tool("read_file") == "File operations"
    assert tools_mod.group_of_tool("run_shell") == "Terminal and processes"
    assert tools_mod.group_of_tool("create_artifact") == "Documents, slide decks, design"
    assert tools_mod.group_of_tool("nope") is None


# ---------------------------------------------------------------- HTTP routes


def test_http_get_and_put_tool_groups():
    reset_groups()
    status, body = call("GET", "/library/tool-groups")
    assert status == 200
    assert len(body["groups"]) == 12
    status, body = call("PUT", "/library/tool-groups",
                        {"group": "Terminal and processes", "enabled": False})
    assert status == 200
    assert body["name"] == "Terminal and processes"
    assert body["enabled"] is False
    status, body = call("GET", "/library/tool-groups")
    assert by_name(body["groups"])["Terminal and processes"]["enabled"] is False
    reset_groups()


def test_pricing_proxy_empty_when_gateway_unreachable(monkeypatch):
    # The gateway is unreachable -> honest empty list, not a 502.
    monkeypatch.setattr(
        SC, "_vps",
        lambda method, path, body=None, bearer=None: (0, {"error": "unreachable"}))
    status, body = call("GET", "/library/pricing")
    assert status == 200
    assert body == {"models": [], "note": "Pricing is not published yet."}


def test_pricing_proxy_passes_through_when_published(monkeypatch):
    published = {"currency": "USD",
                 "models": [{"id": "sonnet", "per_1m_input_usd": 3.0,
                             "per_1m_output_usd": 15.0}],
                 "note": "Prices are USD per 1M tokens."}
    monkeypatch.setattr(SC, "_vps", lambda *a, **k: (200, published))
    status, body = call("GET", "/library/pricing")
    assert status == 200
    assert body == published
