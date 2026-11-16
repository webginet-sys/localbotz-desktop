"""MCP servers backend tests — import, limits, probe, logs, sign-in.

Run:  ~/workspace/.scratch/lb-license-venv/bin/python -m pytest sidecar/tests/test_mcp.py -q
"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from bots import LimitError  # noqa: E402
from localbotz_sidecar import Sidecar  # noqa: E402
from mcp import (create_server, delete_server, get_server, import_servers,  # noqa: E402
                 list_servers, restart_server, server_logs, sign_in,
                 update_server)

# A tiny fake MCP server: answers initialize + tools/list on stdin/stdout.
FAKE_OK = (
    "import sys, json\n"
    "for line in sys.stdin:\n"
    "    line = line.strip()\n"
    "    if not line:\n"
    "        continue\n"
    "    m = json.loads(line)\n"
    "    mid = m.get('id')\n"
    "    if m.get('method') == 'initialize':\n"
    "        print(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': "
    "{'protocolVersion': '2024-11-05', 'capabilities': {}, "
    "'serverInfo': {'name': 'fake', 'version': '1'}}}), flush=True)\n"
    "    elif m.get('method') == 'tools/list':\n"
    "        print(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': "
    "{'tools': [{'name': 'read_note'}, {'name': 'write_note'}]}}), "
    "flush=True)\n"
)

# Exits non-zero with real stderr.
FAKE_FAIL = ("import sys; print('boom: bad config on line 3', "
             "file=sys.stderr); sys.exit(3)")

# Exits 0 but never speaks JSON-RPC.
FAKE_GARBAGE = "print('hello, I am not an MCP server')"


@pytest.fixture()
def sc(tmp_path):
    return Sidecar(tmp_path, "http://127.0.0.1:9", "test")


def _fake_ok():
    return {"name": "Fake", "command": sys.executable,
            "args": ["-u", "-c", FAKE_OK]}


def _fake_fail():
    return {"name": "Broken", "command": sys.executable,
            "args": ["-u", "-c", FAKE_FAIL]}


# -- create + validation -------------------------------------------------
def test_create_stopped_and_get(sc):
    srv = create_server(sc, _fake_ok())
    assert srv["id"].startswith("mcp_")
    assert srv["status"] == "stopped" and srv["enabled"] is False
    assert srv["tools"] == [] and srv["error"] == ""
    assert srv["signed_in"] is False
    assert get_server(sc, srv["id"])["name"] == "Fake"
    assert get_server(sc, "mcp_nope") is None
    assert [s["id"] for s in list_servers(sc)] == [srv["id"]]


def test_create_validation(sc):
    with pytest.raises(ValueError, match="Give the server a name"):
        create_server(sc, {"name": "  ", "command": "x"})
    with pytest.raises(ValueError, match="command to run"):
        create_server(sc, {"name": "X", "command": "  "})
    with pytest.raises(ValueError, match="plain executable"):
        create_server(sc, {"name": "X", "command": "npx foo | tee out"})
    with pytest.raises(ValueError, match="plain executable"):
        create_server(sc, {"name": "X", "command": "foo; rm -rf /"})
    with pytest.raises(ValueError, match="args must be a list"):
        create_server(sc, {"name": "X", "command": "x", "args": "nope"})
    with pytest.raises(ValueError, match="env must be an object"):
        create_server(sc, {"name": "X", "command": "x", "env": ["K"]})
    assert list_servers(sc) == []


def test_env_values_go_to_keychain_not_the_row(sc):
    srv = create_server(sc, {**_fake_ok(), "env": {"API_KEY": "sekrit-value"}})
    assert srv["env"] == {"API_KEY": f"mcp-{srv['id']}-API_KEY"}
    assert "sekrit-value" not in json.dumps(srv)
    assert sc.secret_present(f"mcp-{srv['id']}-API_KEY") is True


def test_free_limit_one_server(sc):
    create_server(sc, _fake_ok())
    with pytest.raises(LimitError, match="Free plan allows 1 MCP server"):
        create_server(sc, {"name": "Second", "command": sys.executable})
    assert len(list_servers(sc)) == 1


# -- import ---------------------------------------------------------------
def test_import_claude_config(sc):
    cfg = json.dumps({"mcpServers": {
        "notes": {"command": sys.executable, "args": ["-u", "-c", FAKE_OK],
                  "env": {"API_KEY": "k1"}},
    }})
    imported = import_servers(sc, {"source": "claude", "data": cfg})
    assert [s["name"] for s in imported] == ["notes"]
    assert imported[0]["status"] == "stopped"
    assert imported[0]["env"] == {"API_KEY": f"mcp-{imported[0]['id']}-API_KEY"}


def test_import_cursor_config_as_object(sc):
    imported = import_servers(sc, {"source": "cursor", "data": {
        "mcpServers": {"notes": {"command": sys.executable}}}})
    assert [s["name"] for s in imported] == ["notes"]


def test_import_pasted_json(sc):
    imported = import_servers(
        sc, {"source": "json",
             "data": json.dumps({"name": "Pasted", "command": sys.executable,
                                 "args": ["--help"]})})
    assert len(imported) == 1 and imported[0]["name"] == "Pasted"
    assert imported[0]["args"] == ["--help"]


def test_import_file_accepts_config_text(sc):
    cfg = json.dumps({"mcpServers": {
        "a": {"command": sys.executable}, "b": {"command": sys.executable}}})
    # Free allows 1: the first is imported, the rest refused.
    with pytest.raises(LimitError, match="Imported 1 server"):
        import_servers(sc, {"source": "file", "data": cfg})
    assert [s["name"] for s in list_servers(sc)] == ["a"]


def test_import_rejects_bad_shapes(sc):
    with pytest.raises(ValueError, match="not valid JSON"):
        import_servers(sc, {"source": "claude", "data": "{nope"})
    with pytest.raises(ValueError, match="mcpServers"):
        import_servers(sc, {"source": "claude", "data": "{}"})
    with pytest.raises(ValueError, match="mcpServers"):
        import_servers(sc, {"source": "claude", "data": {"servers": {}}})
    with pytest.raises(ValueError, match="one server object"):
        import_servers(sc, {"source": "json",
                            "data": json.dumps({"mcpServers": {}})})
    with pytest.raises(ValueError, match="Unknown import source"):
        import_servers(sc, {"source": "windsurf", "data": "{}"})
    with pytest.raises(ValueError, match="Give the server a name"):
        import_servers(sc, {"source": "json",
                            "data": json.dumps({"command": "x"})})
    assert list_servers(sc) == []


# -- probe lifecycle --------------------------------------------------------
def test_enable_probe_discovers_tools(sc):
    srv = create_server(sc, _fake_ok())
    enabled = update_server(sc, srv["id"], {"enabled": True})
    assert enabled["enabled"] is True
    assert enabled["status"] == "running"
    assert enabled["tools"] == ["read_note", "write_note"]
    assert enabled["error"] == ""


def test_failing_probe_keeps_real_stderr(sc):
    srv = create_server(sc, _fake_fail())
    enabled = update_server(sc, srv["id"], {"enabled": True})
    assert enabled["status"] == "error"
    assert "boom: bad config on line 3" in enabled["error"]
    assert enabled["tools"] == []


def test_garbage_probe_is_error_not_connected(sc):
    srv = create_server(sc, {"name": "Chatty", "command": sys.executable,
                             "args": ["-u", "-c", FAKE_GARBAGE]})
    enabled = update_server(sc, srv["id"], {"enabled": True})
    assert enabled["status"] == "error"
    assert "Not an MCP server" in enabled["error"]


def test_missing_command_is_error(sc):
    srv = create_server(sc, {"name": "Ghost",
                             "command": "definitely-not-a-real-binary-xyz"})
    enabled = update_server(sc, srv["id"], {"enabled": True})
    assert enabled["status"] == "error"
    assert enabled["error"] != ""


def test_disable_stops_and_restart_reprobes(sc):
    srv = create_server(sc, _fake_ok())
    update_server(sc, srv["id"], {"enabled": True})
    stopped = update_server(sc, srv["id"], {"enabled": False})
    assert stopped["enabled"] is False and stopped["status"] == "stopped"
    again = restart_server(sc, srv["id"])
    assert again["enabled"] is True and again["status"] == "running"
    assert again["tools"] == ["read_note", "write_note"]
    with pytest.raises(ValueError, match="No such server"):
        restart_server(sc, "mcp_nope")


def test_update_edits_fields(sc):
    srv = create_server(sc, _fake_ok())
    updated = update_server(sc, srv["id"], {"name": "Renamed"})
    assert updated["name"] == "Renamed"
    assert update_server(sc, "mcp_nope", {"name": "Ghost"}) is None


# -- logs + sign-in + delete -------------------------------------------------
def test_logs_recorded_newest_first(sc):
    srv = create_server(sc, _fake_ok())
    update_server(sc, srv["id"], {"enabled": True})
    logs = server_logs(sc, srv["id"])
    assert len(logs) >= 2
    lines = [entry["line"] for entry in logs]
    assert any("Probe OK" in line for line in lines)
    assert any("read_note" in line for line in lines)
    assert logs[0]["ts"] >= logs[-1]["ts"]


def test_sign_in_stores_secret_without_returning_it(sc):
    srv = create_server(sc, _fake_ok())
    signed = sign_in(sc, srv["id"], {"token": "tok-abc-123"})
    assert signed["signed_in"] is True
    assert "tok-abc-123" not in json.dumps(signed)
    assert get_server(sc, srv["id"])["signed_in"] is True
    with pytest.raises(ValueError, match="Paste a token"):
        sign_in(sc, srv["id"], {"token": "   "})
    with pytest.raises(ValueError, match="No such server"):
        sign_in(sc, "mcp_nope", {"token": "x"})


def test_delete_removes_row_and_logs(sc):
    srv = create_server(sc, _fake_ok())
    update_server(sc, srv["id"], {"enabled": True})
    assert server_logs(sc, srv["id"])
    assert delete_server(sc, srv["id"]) is True
    assert get_server(sc, srv["id"]) is None
    assert list_servers(sc) == []
    assert server_logs(sc, srv["id"]) == []
    assert delete_server(sc, srv["id"]) is False
    assert sc.secret_present(f"mcp-{srv['id']}-token") is False


# Only answers when its env secret reaches the process (non-empty).
FAKE_NEEDS_KEY = (
    "import sys, json, os\n"
    "if not os.environ.get('API_KEY'):\n"
    "    print('missing API key', file=sys.stderr); sys.exit(1)\n"
    "for line in sys.stdin:\n"
    "    line = line.strip()\n"
    "    if not line:\n"
    "        continue\n"
    "    m = json.loads(line)\n"
    "    mid = m.get('id')\n"
    "    if m.get('method') == 'initialize':\n"
    "        print(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': "
    "{'protocolVersion': '2024-11-05', 'capabilities': {}, "
    "'serverInfo': {'name': 'fake', 'version': '1'}}}), flush=True)\n"
    "    elif m.get('method') == 'tools/list':\n"
    "        print(json.dumps({'jsonrpc': '2.0', 'id': mid, 'result': "
    "{'tools': [{'name': 'has_key'}]}}), flush=True)\n"
)


def test_probe_passes_env_secrets_to_the_process(sc):
    srv = create_server(sc, {"name": "Keyed", "command": sys.executable,
                             "args": ["-u", "-c", FAKE_NEEDS_KEY],
                             "env": {"API_KEY": "sekrit-value"}})
    enabled = update_server(sc, srv["id"], {"enabled": True})
    assert enabled["status"] == "running"
    assert enabled["tools"] == ["has_key"]
    assert "sekrit-value" not in json.dumps(enabled)
    delete_server(sc, srv["id"])
    # No secret stored -> the same server fails honestly.
    srv2 = create_server(sc, {"name": "Keyless", "command": sys.executable,
                              "args": ["-u", "-c", FAKE_NEEDS_KEY],
                              "env": {"API_KEY": ""}})
    failed = update_server(sc, srv2["id"], {"enabled": True})
    assert failed["status"] == "error"
    assert "missing API key" in failed["error"]
