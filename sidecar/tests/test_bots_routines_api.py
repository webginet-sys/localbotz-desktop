"""Milestone 5 HTTP tests — bots + routines against the real sidecar.

Starts everything itself:
  * a mock Ollama on an ephemeral port (/api/tags, /api/chat streaming —
    one model, qwen2.5:0.5b, 21 tokens per reply),
  * a real sidecar subprocess per test (temp data dir, temp port, bearer
    token "test-token", scheduler running via main()),
  * license tokens minted with the TEST Ed25519 key (see below) and
    stored via /license/store,
  * a stub gateway (signed manifest + pack) for the deterministic
    templates cases, and the real test gateway on 127.0.0.1:18099 when
    it is up (started by the fixture if it is not).

Covers: bots CRUD + validation, plan limits (free 2 bots / 1 routine,
pro unlimited, expired token read-only), bot sessions (first message
is the bot system message), templates (live gateway, local pack,
gateway down, tampered manifest), routines CRUD + pause/resume +
run-now + run log, webhook auth, launch at login, delete-all, and
unauthenticated 401s.

Run:  /home/hatch/workspace/.scratch/lb-license-venv/bin/python \
        -m pytest sidecar/tests/test_bots_routines_api.py -q
"""

import base64
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import jwt
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import bot_templates  # noqa: E402

ROOT = Path(__file__).resolve().parents[2]
SIDECAR_PY = ROOT / "sidecar" / "localbotz_sidecar.py"
TEST_KEY_PEM = Path("/home/hatch/workspace/.scratch/lb-test-signing-key.pem")
TEST_GATEWAY = "http://127.0.0.1:18099"
TOKEN = "test-token"
MOCK_REPLY = "Routine reply from the mock model."
MOCK_TOKENS = 21  # mock: 12 prompt + 9 eval

# Corrected TEST Ed25519 public key (DER SPKI base64), derived from
# /home/hatch/workspace/.scratch/lb-test-signing-key.pem — verified
# against the PEM at import time below.
TEST_KEY_B64 = "MCowBQYDK2VwAyEAoFdarmmnDpRvZcd41vYvKHFBPOohvO+OVVRuk0ZfaYE="


def _test_key_b64() -> str:
    from cryptography.hazmat.primitives.serialization import (
        Encoding, PublicFormat, load_pem_private_key)
    key = load_pem_private_key(TEST_KEY_PEM.read_bytes(), None)
    return base64.b64encode(key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode()


# The corrected key must be the one the PEM derives; a mismatch here
# means every signed-token/templates test below is testing the wrong key.
assert _test_key_b64() == TEST_KEY_B64, "TEST key b64 does not match the PEM"


# ---------------------------------------------------------------- mock Ollama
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

    def do_GET(self):
        if self.path == "/api/tags":
            return self._json({"models": [
                {"name": "qwen2.5:0.5b", "size": 397000000,
                 "modified_at": "2026-01-01T00:00:00Z", "details": {}}]})
        if self.path == "/api/version":
            return self._json({"version": "0.40.16-mock"})
        return self._json({"error": "not found"}, 404)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/api/chat":
            return self._json({"error": "not found"}, 404)
        if not body.get("stream", True):
            return self._json({
                "model": body.get("model", ""),
                "message": {"role": "assistant", "content": MOCK_REPLY},
                "done": True, "prompt_eval_count": 12, "eval_count": 9})
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            for word in MOCK_REPLY.split(" "):
                line = json.dumps({
                    "model": body.get("model", ""),
                    "message": {"role": "assistant", "content": word + " "},
                    "done": False}).encode() + b"\n"
                self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                self.wfile.flush()
            line = json.dumps({"done": True, "prompt_eval_count": 12,
                               "eval_count": 9}).encode() + b"\n"
            self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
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


# ---------------------------------------------------------------- tokens
def _mint(bots=None, routines=None, plan="free", exp=None, offline_until=None):
    now = int(time.time())
    claims = {
        "sub": "ws_m5test", "license_id": "lic_m5test", "plan": plan,
        "limits": {"bots": bots, "routines": routines, "devices": 2},
        "iat": now - 60,
        "exp": exp if exp is not None else now + 30 * 86400,
        "offline_until": (offline_until if offline_until is not None
                          else now + 7 * 86400),
    }
    return jwt.encode(claims, TEST_KEY_PEM.read_bytes(), algorithm="EdDSA",
                      headers={"kid": "test-1"})


FREE_TOKEN = _mint(bots=2, routines=1, plan="free")
PRO_TOKEN = _mint(bots=None, routines=None, plan="pro")
EXPIRED_TOKEN = _mint(bots=2, routines=1, plan="free",
                      exp=int(time.time()) - 60)


# ---------------------------------------------------------------- sidecar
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

    def __init__(self, tmp_path, vps_url, env_extra=None):
        self.port = _free_port()
        self.base = f"http://127.0.0.1:{self.port}"
        self.data_dir = tempfile.mkdtemp(prefix="lb-m5-api-",
                                         dir=str(tmp_path))
        env = dict(os.environ)
        env["LOCALBOTZ_SIDECAR_TOKEN"] = TOKEN
        env["LOCALBOTZ_LICENSE_PUBLIC_KEY"] = TEST_KEY_B64
        if env_extra:
            env.update(env_extra)
        self.proc = subprocess.Popen(
            [sys.executable, str(SIDECAR_PY), "--port", str(self.port),
             "--host", "127.0.0.1", "--data-dir", self.data_dir,
             "--vps-url", vps_url],
            env=env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        assert _wait_http(self.base + "/health"), "sidecar did not come up"

    def stop(self):
        self.proc.terminate()
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()

    def req(self, method, path, body=None, auth=True):
        headers = {"Content-Type": "application/json"}
        if auth:
            headers["Authorization"] = f"Bearer {TOKEN}"
        r = urllib.request.Request(
            self.base + path, method=method,
            data=json.dumps(body).encode() if body is not None else None,
            headers=headers)
        try:
            with urllib.request.urlopen(r, timeout=30) as resp:
                return resp.status, json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b"{}")

    def store_token(self, token):
        status, body = self.req("POST", "/license/store", {"token": token})
        assert status == 200, body
        return body

    def set_ollama(self, url):
        status, _ = self.req("PUT", "/settings", {"ollamaUrl": url})
        assert status == 200

    def create_bot(self, **fields):
        body = {"name": "Bot", "instructions": "Be helpful."}
        body.update(fields)
        return self.req("POST", "/bots", body)

    def create_session(self, title="Target"):
        status, body = self.req("POST", "/sessions", {"title": title})
        assert status == 200, body
        return body

    def create_routine(self, **fields):
        body = {"prompt": "Say hello", "trigger_type": "interval",
                "interval_minutes": 60, "target_type": "session",
                "target_id": self.create_session()["id"]}
        body.update(fields)
        return self.req("POST", "/routines", body)


@pytest.fixture()
def api(tmp_path, mock_ollama):
    handle = Api(tmp_path, "http://127.0.0.1:9")
    handle.set_ollama(mock_ollama)
    yield handle
    handle.stop()


# ---------------------------------------------------------------- stub gateway
PACK = [
    {"id": "alpha", "name": "Alpha", "category": "research",
     "description": "Alpha desc", "instructions": "Do alpha",
     "persona": "curious", "avatar": "🔬"},
    {"id": "beta", "name": "Beta", "category": "personal_assistant",
     "description": "Beta desc"},
    {"id": "gamma", "name": "Gamma", "category": "sectors",
     "description": "Gamma desc", "instructions": "Do gamma"},
]


def _sign(payload: dict) -> dict:
    from cryptography.hazmat.primitives.serialization import (
        load_pem_private_key)
    key = load_pem_private_key(TEST_KEY_PEM.read_bytes(), None)
    canonical = json.dumps(payload, sort_keys=True,
                           separators=(",", ":")).encode()
    return {**payload,
            "signature": base64.b64encode(key.sign(canonical)).decode()}


def _manifest(pack_url: str) -> dict:
    return _sign({
        "packs": [{"name": "starter-templates", "version": 1,
                   "description": "starter pack",
                   "download_url": pack_url, "sha256": None}],
        "issued_at": 1763200000,
    })


class _StubHandler(BaseHTTPRequestHandler):
    routes = {}

    def log_message(self, *args):
        pass

    def do_GET(self):
        status, body = self.routes.get(self.path, (404, b"not found"))
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@pytest.fixture()
def stub_gateway():
    server = ThreadingHTTPServer(("127.0.0.1", 0), _StubHandler)
    _StubHandler.routes = {}
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    def serve(path, body, status=200):
        raw = body if isinstance(body, bytes) else json.dumps(body).encode()
        _StubHandler.routes[path] = (status, raw)
        return base + path

    yield base, serve
    server.shutdown()
    server.server_close()


# ---------------------------------------------------------------- test gateway
def _gateway_up():
    try:
        with urllib.request.urlopen(TEST_GATEWAY + "/v1/templates",
                                    timeout=3) as resp:
            return resp.status == 200
    except Exception:
        return False


@pytest.fixture(scope="module")
def live_gateway():
    """The real test gateway on 18099 — reuse it if it is already up,
    otherwise rebuild its fixtures and start it. Skips the live test
    only when the gateway cannot be started here at all."""
    if _gateway_up():
        yield True
        return
    gw_dir = Path("/home/hatch/workspace/.scratch/lb-test-gateway")
    setup = subprocess.run(
        [sys.executable, str(gw_dir / "setup.py")],
        capture_output=True, text=True, timeout=120)
    assert setup.returncode == 0, setup.stderr[-500:]
    env = dict(os.environ)
    env.update({
        "LICENSE_SIGNING_KEY_FILE": str(TEST_KEY_PEM),
        "JWT_SECRET": "test-jwt-secret",
        "ADMIN_TOKEN": "test-admin-token",
        "PREMIUM_API_TOKEN": "test-premium-token",
        "PORT": "18099",
    })
    proc = subprocess.Popen(
        [sys.executable, "app.py"], cwd=str(gw_dir / "server"), env=env,
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        if not _wait_http(TEST_GATEWAY + "/v1/templates", timeout=30):
            pytest.skip("test gateway would not start on 127.0.0.1:18099")
        yield True
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            proc.kill()


# ---------------------------------------------------------------- bots CRUD
def test_bots_crud(api):
    status, bot = api.create_bot(name="Chief", persona="reliable",
                                 instructions="Triage the inbox.",
                                 description="My chief of staff.",
                                 check_in="daily")
    assert status == 200, bot
    assert bot["id"].startswith("bot_")
    assert bot["name"] == "Chief" and bot["check_in"] == "daily"
    assert bot["next_check_in_at"] > 0
    bid = bot["id"]

    status, listed = api.req("GET", "/bots")
    assert status == 200 and [b["id"] for b in listed["bots"]] == [bid]

    status, got = api.req("GET", f"/bots/{bid}")
    assert status == 200 and got["description"] == "My chief of staff."

    status, updated = api.req("PATCH", f"/bots/{bid}",
                              {"description": "Updated.", "check_in": "off"})
    assert status == 200 and updated["description"] == "Updated."
    assert updated["check_in"] == "off" and updated["next_check_in_at"] == 0

    status, deleted = api.req("DELETE", f"/bots/{bid}")
    assert status == 200 and deleted["ok"] is True
    status, listed = api.req("GET", "/bots")
    assert listed["bots"] == []

    # 404s for an unknown id on every verb.
    for method, path in (("GET", "/bots/bot_nope"),
                         ("PATCH", "/bots/bot_nope"),
                         ("DELETE", "/bots/bot_nope")):
        status, body = api.req(method, path, {"description": "x"}
                               if method == "PATCH" else None)
        assert status == 404, (method, body)
        assert "No such bot" in body["error"]


def test_bots_validation_400s(api):
    cases = [
        ({}, "no name at all"),
        ({"name": ""}, "empty name"),
        ({"name": "   "}, "blank name"),
        ({"name": "x" * 81}, "name over 80 chars"),
        ({"name": "Ok", "avatar_shape": "triangle"}, "bad avatar shape"),
        ({"name": "Ok", "avatar_colour": "pink"}, "bad avatar colour"),
        ({"name": "Ok", "avatar_accessory": "cape"}, "bad avatar accessory"),
        ({"name": "Ok", "check_in": "monthly"}, "bad check-in"),
    ]
    for fields, why in cases:
        # POST the exact body — the create_bot helper fills defaults,
        # which would mask the missing-field cases.
        status, body = api.req("POST", "/bots", fields)
        assert status == 400, (why, body)
        assert body.get("error"), why
    # A bad value on an existing bot is a 400; an unknown bot is a 404
    # even with a bad value (the lookup runs before validation).
    status, bot = api.create_bot(name="Patch me")
    assert status == 200, bot
    status, body = api.req("PATCH", f"/bots/{bot['id']}",
                           {"avatar_shape": "triangle"})
    assert status == 400, body
    status, body = api.req("PATCH", "/bots/bot_nope",
                           {"avatar_shape": "triangle"})
    assert status == 404, body


# ---------------------------------------------------------------- plan limits
def test_bots_free_limit_2_then_403(api):
    api.store_token(FREE_TOKEN)
    for name in ("One", "Two"):
        status, body = api.create_bot(name=name)
        assert status == 200, body
    status, body = api.create_bot(name="Three")
    assert status == 403, body
    assert "You have used all 2 bot slots" in body["error"]
    status, listed = api.req("GET", "/bots")
    assert len(listed["bots"]) == 2


def test_bots_pro_limit_unlimited(api):
    api.store_token(PRO_TOKEN)
    for i in range(5):
        status, body = api.create_bot(name=f"Pro {i}")
        assert status == 200, body
    status, listed = api.req("GET", "/bots")
    assert len(listed["bots"]) == 5


def test_bots_expired_token_is_read_only(api):
    api.store_token(EXPIRED_TOKEN)
    status, body = api.create_bot(name="Nope")
    assert status == 403, body
    assert "license has expired" in body["error"].lower()


def test_routines_free_limit_1_then_403(api):
    api.store_token(FREE_TOKEN)
    status, body = api.create_routine(prompt="First")
    assert status == 200, body
    status, body = api.create_routine(prompt="Second")
    assert status == 403, body
    assert "1 routine" in body["error"]
    status, listed = api.req("GET", "/routines")
    assert len(listed["routines"]) == 1


# ---------------------------------------------------------------- bot session
def test_bot_session_first_message_is_system(api):
    status, bot = api.create_bot(name="Helper",
                                 instructions="Check the inbox every morning.")
    assert status == 200, bot
    status, body = api.req("GET", f"/bots/{bot['id']}/session")
    assert status == 200, body
    sid = body["session_id"]
    status, session = api.req("GET", f"/sessions/{sid}")
    assert status == 200, session
    assert session["title"] == "Helper"
    assert session["messages"], "bot session has no messages"
    first = session["messages"][0]
    assert first["role"] == "system"
    assert "You are Helper." in first["content"]
    assert "Check the inbox every morning." in first["content"]
    # The same session comes back on a second call (not a new one).
    status, again = api.req("GET", f"/bots/{bot['id']}/session")
    assert again["session_id"] == sid
    status, body = api.req("GET", "/bots/bot_nope/session")
    assert status == 404, body


# ---------------------------------------------------------------- templates
def test_templates_live_gateway(tmp_path, live_gateway, mock_ollama):
    api = Api(tmp_path, TEST_GATEWAY)
    try:
        status, body = api.req("GET", "/vps/templates")
        assert status == 200, body
        # raw.githubusercontent.com decides the source here: reachable
        # -> the signed VPS pack; unreachable -> built-in with the
        # download note. Either way the answer must say which.
        if body["source"] == "vps":
            assert body["note"] == ""
            assert len(body["templates"]) >= 1
        else:
            assert body["source"] == "built-in"
            assert body["note"] == bot_templates.NOTE_PACK_FAILED
            assert len(body["templates"]) == 14
        assert all(t["category"] in
                   {"Personal Assistant", "Productivity", "Research"}
                   for t in body["templates"])
    finally:
        api.stop()


def test_templates_local_pack_is_vps(tmp_path, stub_gateway):
    base, serve = stub_gateway
    pack_url = serve("/pack.json", PACK)
    serve("/v1/templates", _manifest(pack_url))
    api = Api(tmp_path, base,
              env_extra={"LOCALBOTZ_TEMPLATES_PACK_URL": pack_url})
    try:
        status, body = api.req("GET", "/vps/templates")
        assert status == 200, body
        assert body["source"] == "vps" and body["note"] == ""
        assert [t["name"] for t in body["templates"]] == ["Alpha", "Beta", "Gamma"]
        # Categories are normalised to the three design-doc values.
        assert [t["category"] for t in body["templates"]] == [
            "Research", "Personal Assistant", "Productivity"]
        assert body["templates"][0]["persona"] == "curious"
    finally:
        api.stop()


def test_templates_gateway_down_is_builtin(api):
    status, body = api.req("GET", "/vps/templates")
    assert status == 200, body
    assert body["source"] == "built-in"
    assert body["note"] == bot_templates.NOTE_UNREACHABLE
    assert len(body["templates"]) == 14


def test_templates_tampered_manifest_is_builtin(tmp_path, stub_gateway):
    base, serve = stub_gateway
    pack_url = serve("/pack.json", PACK)
    manifest = _manifest(pack_url)
    manifest["packs"][0]["description"] = "tampered after signing"
    serve("/v1/templates", manifest)
    api = Api(tmp_path, base,
              env_extra={"LOCALBOTZ_TEMPLATES_PACK_URL": pack_url})
    try:
        status, body = api.req("GET", "/vps/templates")
        assert status == 200, body
        assert body["source"] == "built-in"
        assert body["note"] == bot_templates.NOTE_BAD_SIGNATURE
        assert len(body["templates"]) == 14
    finally:
        api.stop()


# ---------------------------------------------------------------- routines
def test_routines_crud(api):
    session = api.create_session()
    status, routine = api.create_routine(
        prompt="Morning brief", trigger_type="daily", time="08:00",
        target_type="session", target_id=session["id"])
    assert status == 200, routine
    assert routine["id"].startswith("rtn_")
    assert routine["webhook_secret"] and len(routine["webhook_secret"]) >= 24
    assert routine["paused"] is False
    assert routine["next_run_at"] > int(time.time())
    rid = routine["id"]

    status, listed = api.req("GET", "/routines")
    assert status == 200 and [r["id"] for r in listed["routines"]] == [rid]

    status, got = api.req("GET", f"/routines/{rid}")
    assert status == 200 and got["prompt"] == "Morning brief"

    status, updated = api.req("PATCH", f"/routines/{rid}",
                              {"prompt": "Evening brief"})
    assert status == 200 and updated["prompt"] == "Evening brief"

    # Pause and resume round-trip.
    status, paused = api.req("PATCH", f"/routines/{rid}", {"paused": True})
    assert status == 200 and paused["paused"] is True
    status, resumed = api.req("PATCH", f"/routines/{rid}", {"paused": False})
    assert status == 200 and resumed["paused"] is False

    status, deleted = api.req("DELETE", f"/routines/{rid}")
    assert status == 200 and deleted["ok"] is True
    status, listed = api.req("GET", "/routines")
    assert listed["routines"] == []

    for method, path in (("GET", "/routines/rtn_nope"),
                         ("PATCH", "/routines/rtn_nope"),
                         ("DELETE", "/routines/rtn_nope")):
        status, body = api.req(method, path, {"prompt": "x"}
                               if method == "PATCH" else None)
        assert status == 404, (method, body)


def test_routines_validation_400s(api):
    session = api.create_session()
    sid = session["id"]
    cases = [
        ({"prompt": ""}, "empty prompt"),
        ({"prompt": "x", "trigger_type": "sometimes"}, "bad trigger"),
        ({"prompt": "x", "trigger_type": "daily"}, "daily trigger with no time"),
        ({"prompt": "x", "trigger_type": "daily", "time": "25:00"}, "bad time"),
        ({"prompt": "x", "trigger_type": "interval", "interval_minutes": 45},
         "bad interval"),
        ({"prompt": "x", "trigger_type": "interval", "interval_minutes": None},
         "interval with no minutes"),
        ({"prompt": "x", "target_type": "folder"}, "bad target type"),
        ({"prompt": "x", "target_type": "session", "target_id": ""},
         "empty target"),
    ]
    for patch, why in cases:
        # POST the exact body — the create_routine helper fills
        # defaults (interval 60, a fresh session), which would mask
        # the missing-field cases.
        body = {"prompt": "x", "trigger_type": "interval",
                "interval_minutes": 60, "target_type": "session",
                "target_id": sid}
        body.update(patch)
        status, resp = api.req("POST", "/routines", body)
        assert status == 400, (why, resp)
        assert resp.get("error"), why
    # Webhook routines need no time or interval.
    status, hook = api.create_routine(prompt="Hook", trigger_type="webhook",
                                      target_type="session", target_id=sid)
    assert status == 200, hook
    assert hook["next_run_at"] == 0


def _wait_for_run(api, routine_id, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        status, body = api.req("GET", "/routines/runs?limit=50")
        assert status == 200, body
        rows = [r for r in body["runs"] if r["routine_id"] == routine_id]
        if rows and rows[0]["status"] in ("done", "error", "stopped"):
            return rows[0]
        time.sleep(0.5)
    raise AssertionError(f"no finished run for {routine_id} in {timeout}s")


def test_routine_run_now_logs_done_row(api):
    session = api.create_session()
    status, routine = api.create_routine(
        prompt="Say hello", trigger_type="interval", interval_minutes=60,
        target_type="session", target_id=session["id"])
    assert status == 200, routine
    rid = routine["id"]
    status, body = api.req("POST", f"/routines/{rid}/run")
    assert status == 202, body
    assert body.get("run") == "started"
    row = _wait_for_run(api, rid)
    assert row["status"] == "done", row
    assert row["tokens"] == MOCK_TOKENS, row
    assert MOCK_REPLY.strip() in row["result"]
    assert row["ended_at"] >= row["started_at"] > 0
    # Run-now on a missing routine is a 400, not a 404.
    status, body = api.req("POST", "/routines/rtn_nope/run")
    assert status == 400, body


def test_run_log_fields(api):
    session = api.create_session()
    status, routine = api.create_routine(
        prompt="Say hello", trigger_type="interval", interval_minutes=60,
        target_type="session", target_id=session["id"])
    assert status == 200, routine
    api.req("POST", f"/routines/{routine['id']}/run")
    row = _wait_for_run(api, routine["id"])
    status, body = api.req("GET", "/routines/runs")
    assert status == 200, body
    assert body["runs"], "run log is empty after a run"
    for key in ("started_at", "ended_at", "status", "result", "tokens"):
        assert key in row, f"run row missing {key}"
    assert isinstance(row["tokens"], int) and row["tokens"] > 0


def test_webhook_auth(api):
    session = api.create_session()
    status, routine = api.create_routine(
        prompt="Hooked", trigger_type="webhook",
        target_type="session", target_id=session["id"])
    assert status == 200, routine
    rid, secret = routine["id"], routine["webhook_secret"]
    # No sidecar bearer at all — the webhook's own token authenticates.
    status, body = api.req(
        "POST", f"/webhooks/routines/{rid}?token={secret}", auth=False)
    assert status == 202, body
    assert body.get("run") == "started"
    status, body = api.req(
        "POST", f"/webhooks/routines/{rid}?token=wrong-token", auth=False)
    assert status == 401, body
    status, body = api.req("POST", f"/webhooks/routines/{rid}", auth=False)
    assert status == 401, body
    status, body = api.req(
        "POST", f"/webhooks/routines/rtn_nope?token={secret}", auth=False)
    assert status == 401, body
    # A paused routine refuses the trigger with a 400.
    api.req("PATCH", f"/routines/{rid}", {"paused": True})
    status, body = api.req(
        "POST", f"/webhooks/routines/{rid}?token={secret}", auth=False)
    assert status == 400, body
    assert "paused" in body["error"].lower()
    _wait_for_run(api, rid)  # the first (accepted) trigger finishes


# ---------------------------------------------------------------- misc
def test_launch_at_login(api):
    status, body = api.req("GET", "/launch-at-login")
    assert status == 200, body
    assert "enabled" in body and "detail" in body
    status, body = api.req("POST", "/launch-at-login", {"enabled": False})
    assert status == 200, body
    assert body["enabled"] is False
    status, body = api.req("GET", "/launch-at-login")
    assert status == 200 and body["enabled"] is False


def test_delete_all_empties_bots_and_routines(api):
    api.create_bot(name="Gone")
    status, routine = api.create_routine(prompt="Gone too")
    assert status == 200, routine
    status, body = api.req("POST", "/data/delete-all")
    assert status == 200, body
    status, bots = api.req("GET", "/bots")
    assert status == 200 and bots["bots"] == []
    status, routines = api.req("GET", "/routines")
    assert status == 200 and routines["routines"] == []


def test_unauthenticated_is_401(api):
    for method, path in (("GET", "/bots"), ("POST", "/bots"),
                         ("GET", "/routines"), ("POST", "/routines"),
                         ("GET", "/launch-at-login"),
                         ("GET", "/sessions")):
        status, body = api.req(method, path, {"name": "x"}
                               if method == "POST" else None, auth=False)
        assert status == 401, (method, path, body)
        assert "token" in body["error"].lower()
