"""Regression tests — agent error path, bare /fleet alias, and
wired-dispatch body parsing for PUT/PATCH/DELETE.

Run:  python3 -m pip install -r requirements-dev.txt && \\
        python3 -m pytest sidecar/tests/test_dispatch_regressions.py -q
"""

import json
import sys
import threading
import time
import urllib.request
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import localbotz_sidecar  # noqa: E402
from agent import RunManager  # noqa: E402
from localbotz_sidecar import QuietServer, Sidecar, make_handler  # noqa: E402

TOKEN = "test-token"


@pytest.fixture()
def sc(tmp_path):
    return Sidecar(tmp_path, "http://127.0.0.1:9", TOKEN)


# -- agent thread crash -------------------------------------------------
def test_add_message_tolerates_none_content_and_model(sc):
    """content=None used to violate the NOT NULL column and
    model=None crashed on model[:128] (role=None on role[:32])."""
    session = sc.create_session("t")
    msg = sc.add_message(session["id"], None, None, model=None,
                         tokens=None)
    assert msg["role"] == "" and msg["content"] == ""
    assert msg["model"] == "" and msg["tokens"] == 0
    stored = sc.get_session(session["id"])["messages"]
    assert stored[-1]["content"] == "" and stored[-1]["model"] == ""


def test_agent_run_error_before_model_resolution(sc, monkeypatch):
    """A run that fails while resolving the model (Ollama down) has
    no resolved_model yet; the error path must still persist the
    failure message instead of dying in the run thread with a
    TypeError from add_message(model=None)."""
    monkeypatch.setattr(sc, "resolve_app_default",
                        lambda models=None: None)
    monkeypatch.setattr(sc, "ollama_status",
                        lambda: {"running": False})
    session = sc.create_session("t")
    manager = RunManager(sc)
    run = manager.start_run(session["id"], "hello", "app-default",
                            "ask", 5)
    deadline = time.time() + 10
    while time.time() < deadline:
        state = manager.get_run(run["run_id"])
        if state["status"] != "running":
            break
        time.sleep(0.05)
    assert state["status"] == "error", state
    assert "Ollama is not running" in state["error"]
    messages = sc.get_session(session["id"])["messages"]
    assert messages, "the failure message was not persisted"
    assert messages[-1]["content"].startswith("The run failed:")
    assert "Ollama is not running" in messages[-1]["content"]
    assert messages[-1]["model"] == ""


# -- bare /fleet alias ----------------------------------------------------
def test_bare_fleet_alias_dispatches(sc):
    """GET /fleet is the overview alias fleet._fleet_routes handles;
    _wired_dispatch used to forward only /fleet/... and 404 it."""
    status, payload = localbotz_sidecar._wired_dispatch(
        sc, "GET", "/fleet", {}, {})
    assert status == 200, payload
    assert "agents" in payload
    status2, payload2 = localbotz_sidecar._wired_dispatch(
        sc, "GET", "/fleet/overview", {}, {})
    assert status2 == 200 and payload2.keys() == payload.keys()


# -- PUT/PATCH/DELETE body parsing ---------------------------------------
@pytest.fixture()
def http_server(sc):
    server = QuietServer(("127.0.0.1", 0), make_handler(sc))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()
    server.server_close()


def _call(base, method, path, body):
    req = urllib.request.Request(
        base + path, method=method,
        data=json.dumps(body).encode(),
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"})
    with urllib.request.urlopen(req, timeout=10) as resp:
        return resp.status, json.loads(resp.read() or b"{}")


@pytest.mark.parametrize("method", ["PUT", "PATCH", "DELETE"])
@pytest.mark.parametrize("path", ["/fleet/anything", "/v1/anything"])
def test_wired_dispatch_parses_non_post_bodies(
        http_server, monkeypatch, method, path):
    """Only POST bodies used to be parsed for wired routes; a
    PUT/PATCH/DELETE body arrived as {} (and stayed unread on the
    keep-alive connection)."""
    seen = {}

    def fake_dispatch(sidecar, m, p, query, body):
        seen.update(method=m, path=p, body=body)
        return 200, {"ok": True}

    monkeypatch.setattr(localbotz_sidecar, "_wired_dispatch",
                        fake_dispatch)
    status, payload = _call(http_server, method, path,
                            {"name": "x", "n": 3})
    assert status == 200 and payload == {"ok": True}
    assert seen["method"] == method and seen["path"] == path
    assert seen["body"]["name"] == "x" and seen["body"]["n"] == 3
