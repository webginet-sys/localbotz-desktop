"""Notifications tests — real Sidecar on a temp data dir, mock Ollama.

Covers the store (CRUD, dedupe, cap), the add_notification helper
and its exact contract (sidecar, kind, title, body), and the real
event hooks: a routine run to completion emits routine_fired +
routine_done, a routine with a missing target emits routine_failed,
and a run error notified once per run id.

Run:  python3 -m pip install -r requirements-dev.txt && \
        python3 -m pytest sidecar/tests/test_notifications.py -q
"""

import json
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from localbotz_sidecar import Sidecar  # noqa: E402
from notifications import (KIND_TOGGLE, NotificationsStore,  # noqa: E402
                           add_notification)

TOKEN = "test-m7-notifications-token"
MOCK_REPLY = "Routine reply here."
MOCK = {"chat_calls": 0}


class MockOllamaHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _json(self, payload, status=200):
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def _chunk(self, data: bytes):
        self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
        self.wfile.flush()

    def do_GET(self):
        if self.path == "/api/tags":
            return self._json({"models": [{"name": "qwen2.5:0.5b",
                                           "size": 397000000,
                                           "modified_at": "2026-01-01T00:00:00Z",
                                           "details": {}}]})
        if self.path == "/api/version":
            return self._json({"version": "0.40.16-mock"})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/api/chat":
            return self._json({"error": "not found"}, 404)
        MOCK["chat_calls"] += 1
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for word in MOCK_REPLY.split(" "):
                self._chunk(json.dumps({
                    "model": body.get("model", ""),
                    "message": {"role": "assistant", "content": word + " "},
                    "done": False}).encode() + b"\n")
            self._chunk(json.dumps(
                {"model": body.get("model", ""), "done": True,
                 "prompt_eval_count": 12, "eval_count": 9}).encode() + b"\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


@pytest.fixture(scope="module")
def mock_ollama():
    server = ThreadingHTTPServer(("127.0.0.1", 0), MockOllamaHandler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}"
    server.shutdown()


@pytest.fixture()
def sc(mock_ollama):
    MOCK["chat_calls"] = 0
    tmp = tempfile.mkdtemp(prefix="lb-notifications-test-")
    sidecar = Sidecar(Path(tmp), "http://127.0.0.1:9", TOKEN)
    sidecar.put_settings({"ollamaUrl": mock_ollama})
    yield sidecar


# ---------------------------------------------------------------- store
def test_store_crud(sc):
    store = NotificationsStore(sc)
    assert store.list() == [] and store.unread_count() == 0
    row = store.add("routine_done", "Done", "finished")
    assert row["id"] and row["read"] == 0 and row["created_at"] > 0
    assert store.unread_count() == 1
    assert store.list()[0]["title"] == "Done"
    assert store.mark_read(row["id"]) is True
    assert store.unread_count() == 0
    assert store.mark_read(999999) is False
    store.mark_all_read()
    store.clear()
    assert store.list() == [] and store.unread_count() == 0


def test_add_notification_helper_and_dedupe(sc):
    row = add_notification(sc, "update_available", "Update",
                           "2.1.0 is out", dedupe_key="update:2.1.0")
    assert row and row["kind"] == "update_available"
    # Same key again: no second row.
    assert add_notification(sc, "update_available", "Update", "2.1.0",
                            dedupe_key="update:2.1.0") is None
    assert len(NotificationsStore(sc).list()) == 1
    # A different key records again.
    assert add_notification(sc, "update_available", "Update", "2.2.0",
                            dedupe_key="update:2.2.0") is not None
    assert len(NotificationsStore(sc).list()) == 2


def test_kind_toggle_mapping_covers_sound_kinds():
    # Every kind that may sound has a real settings toggle key.
    assert KIND_TOGGLE == {
        "routine_fired": "routineFired",
        "routine_done": "done",
        "routine_failed": "failed",
        "run_failed": "failed",
    }
    # Update/license kinds are deliberately silent (no toggle).
    assert "update_available" not in KIND_TOGGLE
    assert "license_expiring" not in KIND_TOGGLE


def test_store_caps_at_200(sc):
    store = NotificationsStore(sc)
    for i in range(205):
        store.add("routine_done", f"Done {i}")
    rows = store.list(limit=500)
    assert len(rows) == 200
    assert rows[0]["title"] == "Done 204"  # newest kept
    assert rows[-1]["title"] == "Done 5"


# ---------------------------------------------------------------- hooks
# The routine hooks live in routines.execute_routine, which binds its
# bots contract at import time — importing it here would poison
# test_routines.py's fake-bots setup in the same pytest process. So
# the hook tests run the real sidecar as a subprocess (the pattern
# from test_bots_routines_api.py) and drive it over HTTP.
import os
import subprocess
import urllib.error
import urllib.request

import jwt  # noqa: E402

SIDECAR_PY = Path(__file__).resolve().parents[1] / "localbotz_sidecar.py"
from signing_key_fixture import (  # noqa: E402
    private_key_pem, public_key_b64)

# Ephemeral TEST-ONLY keypair (see signing_key_fixture.py): tokens are
# minted with the private half, the sidecar subprocess verifies with
# the public half passed in its environment below.
TEST_KEY_B64 = public_key_b64()


def _mint_free_token():
    now = int(time.time())
    claims = {
        "sub": "ws_m7test", "license_id": "lic_m7test", "plan": "free",
        "limits": {"bots": 2, "routines": 1, "devices": 1},
        "iat": now - 60, "exp": now + 30 * 86400,
        "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, private_key_pem(), algorithm="EdDSA",
                      headers={"kid": "test-1"})


def _free_port() -> int:
    import socket

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _wait_http(url, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.2)
    return False


class Api:
    """A running sidecar subprocess + tiny HTTP client."""

    def __init__(self, tmp_path, ollama_url):
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.data_dir = tempfile.mkdtemp(prefix="lb-m7-notif-",
                                         dir=str(tmp_path))
        env = dict(os.environ)
        env["LOCALBOTZ_SIDECAR_TOKEN"] = TOKEN
        env["LOCALBOTZ_LICENSE_PUBLIC_KEY"] = TEST_KEY_B64
        self.proc = subprocess.Popen(
            [sys.executable, str(SIDECAR_PY), "--port", str(self.port),
             "--host", "127.0.0.1", "--data-dir", self.data_dir,
             "--vps-url", "http://127.0.0.1:9"],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert _wait_http(self.base + "/health"), "sidecar did not come up"
        status, _ = self.req("PUT", "/settings", {"ollamaUrl": ollama_url})
        assert status == 200
        status, _ = self.req("POST", "/license/store",
                             {"token": _mint_free_token()})
        assert status == 200

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def req(self, method, path, body=None):
        headers = {"Content-Type": "application/json",
                   "Authorization": f"Bearer {TOKEN}"}
        r = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def notifications(self):
        status, body = self.req("GET", "/notifications")
        assert status == 200, body
        return body

    def wait_for_kind(self, kind, timeout=30):
        deadline = time.time() + timeout
        while time.time() < deadline:
            kinds = [n["kind"] for n in self.notifications()["notifications"]]
            if kind in kinds:
                return kinds
            time.sleep(0.3)
        raise AssertionError(f"no {kind} notification after {timeout}s; "
                             f"got {self.notifications()}")


@pytest.fixture()
def api(tmp_path, mock_ollama):
    handle = Api(tmp_path, mock_ollama)
    yield handle
    handle.stop()


def test_routine_missing_target_emits_failed(api):
    status, routine = api.req("POST", "/routines", {
        "prompt": "hi", "trigger_type": "interval", "interval_minutes": 60,
        "target_type": "session", "target_id": "nope"})
    assert status == 200, routine
    status, _ = api.req("POST", f"/routines/{routine['id']}/run")
    assert status == 202
    kinds = api.wait_for_kind("routine_failed")
    assert kinds == ["routine_failed"]
    assert api.notifications()["unread"] == 1


def test_routine_run_to_completion_emits_fired_and_done(api):
    status, session = api.req("POST", "/sessions", {"title": "Target"})
    assert status == 200, session
    status, routine = api.req("POST", "/routines", {
        "prompt": "Say hello", "trigger_type": "interval",
        "interval_minutes": 60, "target_type": "session",
        "target_id": session["id"]})
    assert status == 200, routine
    status, _ = api.req("POST", f"/routines/{routine['id']}/run")
    assert status == 202
    kinds = api.wait_for_kind("routine_done")
    # Newest first: done, then fired.
    assert kinds == ["routine_done", "routine_fired"], kinds
    # Mark-read + clear round-trip over the API.
    nid = api.notifications()["notifications"][0]["id"]
    status, body = api.req("POST", "/notifications/read", {"id": nid})
    assert status == 200 and body["unread"] == 1
    status, _ = api.req("POST", "/notifications/clear")
    assert status == 200
    assert api.notifications()["notifications"] == []


def test_license_expiry_helper(sc):
    # No token stored -> no notification, no raise.
    from localbotz_sidecar import _check_license_expiry

    _check_license_expiry(sc)
    assert NotificationsStore(sc).list() == []


def _mint_token_with_offline_until(offline_until):
    now = int(time.time())
    claims = {
        "sub": "ws_m7test", "license_id": "lic_m7test", "plan": "free",
        "limits": {"bots": 2, "routines": 1, "devices": 1},
        "iat": now - 60, "exp": now + 30 * 86400,
        "offline_until": offline_until,
    }
    return jwt.encode(claims, private_key_pem(), algorithm="EdDSA",
                      headers={"kid": "test-1"})


def test_license_expiring_and_expired_notify_once(sc):
    from localbotz_sidecar import _check_license_expiry

    store = NotificationsStore(sc)
    # Offline grace ends in 1 hour: expiring, once.
    sc.store_token(_mint_token_with_offline_until(int(time.time()) + 3600))
    _check_license_expiry(sc)
    _check_license_expiry(sc)
    rows = store.list()
    assert [r["kind"] for r in rows] == ["license_expiring"]
    # Already expired: expired, once (and no second expiring row).
    sc.store_token(_mint_token_with_offline_until(int(time.time()) - 60))
    _check_license_expiry(sc)
    _check_license_expiry(sc)
    kinds = [r["kind"] for r in store.list()]
    assert kinds.count("license_expired") == 1
    assert kinds.count("license_expiring") == 1


def test_run_error_notifies_once(api):
    # Point this sidecar at a dead Ollama: the agent run fails for
    # real, and reading the run notifies once per run id.
    status, _ = api.req("PUT", "/settings",
                        {"ollamaUrl": "http://127.0.0.1:9"})
    assert status == 200
    status, session = api.req("POST", "/sessions", {"title": "Target"})
    assert status == 200, session
    status, run = api.req("POST", "/runs", {
        "session_id": session["id"], "message": "Hello",
        "model": "qwen2.5:0.5b"})
    assert status == 200, run
    run_id = run["run_id"]
    deadline = time.time() + 60
    while time.time() < deadline:
        status, state = api.req("GET", f"/runs/{run_id}")
        assert status == 200, state
        if state["status"] == "error":
            break
        time.sleep(0.5)
    else:
        raise AssertionError(f"run never errored: {state}")
    # Read it again: still exactly one notification (dedupe).
    api.req("GET", f"/runs/{run_id}")
    kinds = [n["kind"] for n in api.notifications()["notifications"]]
    assert kinds == ["run_failed"], kinds
