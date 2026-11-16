"""Sidecar tests — run the real HTTP server in-process on a temp data dir.

Run:  python3 -m pytest sidecar/tests -v
"""

import json
import os
import sqlite3
import sys
import tempfile
import threading
import time
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from localbotz_sidecar import QuietServer, Sidecar, make_handler  # noqa: E402

TOKEN = "test-sidecar-token"
BASE = None  # set in fixture
SC = None  # the Sidecar instance, for direct DB seeding in tests


def call(method, path, body=None, token=TOKEN):
    req = urllib.request.Request(
        BASE + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def setup_module():
    global BASE, SC
    tmp = tempfile.mkdtemp(prefix="lb-sidecar-test-")
    sc = Sidecar(Path(tmp), "http://127.0.0.1:1", TOKEN)
    SC = sc
    server = QuietServer(("127.0.0.1", 0), make_handler(sc))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    BASE = f"http://127.0.0.1:{server.server_address[1]}"


def test_health_no_auth():
    status, body = call("GET", "/health", token=None)
    assert status == 200 and body["ok"] is True


def test_auth_required():
    status, body = call("GET", "/device", token=None)
    assert status == 401
    status, body = call("GET", "/device", token="wrong")
    assert status == 401


def test_device_fingerprint():
    status, body = call("GET", "/device")
    assert status == 200
    assert len(body["device_hash"]) == 64
    assert all(c in "0123456789abcdef" for c in body["device_hash"])
    assert len(body["install_id"]) == 32
    # Stable across calls: same install id + same hash.
    _, body2 = call("GET", "/device")
    assert body2["device_hash"] == body["device_hash"]
    assert body2["install_id"] == body["install_id"]
    assert body["os"] and body["app_version"] == "2.0.0"


def test_settings_roundtrip():
    status, body = call("PUT", "/settings", {"theme": "dark", "text_size": 15})
    assert status == 200 and body["theme"] == "dark"
    status, body = call("GET", "/settings")
    assert body["theme"] == "dark" and body["text_size"] == 15


def test_usage_empty_then_recorded():
    status, body = call("GET", "/usage")
    assert status == 200 and body["runs_this_month"] == 0
    assert body["daily"] == []
    status, _ = call("POST", "/usage/record", {"model": "qwen3.5", "tokens": 120})
    assert status == 200
    status, body = call("GET", "/usage")
    assert body["runs_this_month"] == 1 and body["tokens_this_month"] == 120
    assert body["by_model"][0]["model"] == "qwen3.5"


def _noon(days_ago: int) -> int:
    """Unix seconds for local noon `days_ago` days ago (avoids day-boundary
    flakiness in the daily buckets)."""
    now = time.localtime()
    noon = int(time.mktime((now.tm_year, now.tm_mon, now.tm_mday,
                            12, 0, 0, 0, 0, -1)))
    return noon - days_ago * 86400


def test_dashboard_stats_empty_db():
    status, body = call("GET", "/dashboard/stats")
    assert status == 200
    assert body["range_days"] == 7 and len(body["daily"]) == 7
    assert body["totals"] == {"sessions": 0, "messages": 0, "tokens": 0,
                              "tool_calls": 0, "tool_calls_allowed": 0,
                              "tool_calls_denied": 0, "artifacts": 0, "runs": 0}
    assert all(d["messages"] == 0 and d["tokens"] == 0 and d["tool_calls"] == 0
               for d in body["daily"])
    assert body["by_model"] == []
    assert body["recent"] == {"sessions": [], "artifacts": [], "tool_calls": []}


def test_dashboard_stats_seeded():
    today, yesterday, old = _noon(0), _noon(1), _noon(10)
    conn = sqlite3.connect(SC.db_path)
    conn.execute("INSERT INTO sessions (id, title, folder, model, permission_mode, created_at, updated_at) VALUES ('ses-a', 'Alpha session', '', "
                 "'app-default', 'ask', ?, ?)", (today, today))
    conn.execute("INSERT INTO sessions (id, title, folder, model, permission_mode, created_at, updated_at) VALUES ('ses-b', 'Beta session', '', "
                 "'app-default', 'ask', ?, ?)", (yesterday, yesterday))
    conn.execute("INSERT INTO sessions (id, title, folder, model, permission_mode, created_at, updated_at) VALUES ('ses-c', 'Old session', '', "
                 "'app-default', 'ask', ?, ?)", (old, old))
    msgs = [
        ("ses-a", "user", "", 0, today),
        ("ses-a", "assistant", "qwen2.5:0.5b", 100, today),
        ("ses-a", "assistant", "", 50, today),
        ("ses-b", "assistant", "qwen2.5:0.5b", 200, yesterday),
        ("ses-c", "assistant", "qwen2.5:0.5b", 500, old),
    ]
    conn.executemany(
        "INSERT INTO messages (session_id, role, content, model, tokens, "
        "stopped, created_at) VALUES (?, ?, '', ?, ?, 0, ?)", msgs)
    tools = [
        ("ses-a", "run-1", "read_file", "notes.txt", 1, today),
        ("ses-a", "run-1", "write_file", "out.txt", 0, today),
        ("ses-a", "run-2", "run_shell", "ls", 1, today),
        ("ses-b", "run-3", "read_file", "notes.txt", 1, yesterday),
        ("ses-c", "run-4", "read_file", "old.txt", 1, old),
    ]
    conn.executemany(
        "INSERT INTO tool_log (session_id, run_id, tool, target, allowed, "
        "reason, duration_ms, ts) VALUES (?, ?, ?, ?, ?, '', 5, ?)", tools)
    conn.execute("INSERT INTO artifacts VALUES ('art-1', 'ses-a', "
                 "'Daily report', 'document', 'report.md', '/tmp/report.md', ?, ?)",
                 (today, today))
    conn.execute("INSERT INTO artifacts VALUES ('art-2', 'ses-c', "
                 "'Old chart', 'chart', 'chart.json', '/tmp/chart.json', ?, ?)",
                 (old, old))
    conn.commit()
    conn.close()

    status, body = call("GET", "/dashboard/stats?range=7d")
    assert status == 200 and body["range_days"] == 7
    assert body["totals"] == {"sessions": 2, "messages": 4, "tokens": 350,
                              "tool_calls": 4, "tool_calls_allowed": 3,
                              "tool_calls_denied": 1, "artifacts": 1, "runs": 3}
    by_date = {d["date"]: d for d in body["daily"]}
    today_s = time.strftime("%Y-%m-%d", time.localtime(today))
    yest_s = time.strftime("%Y-%m-%d", time.localtime(yesterday))
    assert by_date[today_s] == {"date": today_s, "messages": 3, "tokens": 150,
                                "tool_calls": 3}
    assert by_date[yest_s] == {"date": yest_s, "messages": 1, "tokens": 200,
                               "tool_calls": 1}
    assert body["by_model"] == [
        {"model": "qwen2.5:0.5b", "messages": 2, "tokens": 300},
        {"model": "unknown", "messages": 1, "tokens": 50},
    ]
    assert [s["title"] for s in body["recent"]["sessions"]] == [
        "Alpha session", "Beta session", "Old session"]
    assert [a["title"] for a in body["recent"]["artifacts"]] == [
        "Daily report", "Old chart"]
    assert len(body["recent"]["tool_calls"]) == 5

    status, body = call("GET", "/dashboard/stats?range=30d")
    assert status == 200 and body["range_days"] == 30 and len(body["daily"]) == 30
    assert body["totals"] == {"sessions": 3, "messages": 5, "tokens": 850,
                              "tool_calls": 5, "tool_calls_allowed": 4,
                              "tool_calls_denied": 1, "artifacts": 2, "runs": 4}


def test_dashboard_stats_range_validation():
    status, body = call("GET", "/dashboard/stats?range=99d")
    assert status == 400 and "range must be 7d or 30d" in body["error"]
    status, body = call("GET", "/dashboard/stats?range=30d")
    assert status == 200 and body["range_days"] == 30


def test_license_token_store_and_read():
    fake = "aaa." + "b" * 40 + "." + "c" * 40  # shape of a JWT, not a real one
    status, body = call("POST", "/license/store", {"token": fake})
    assert status == 200 and body["stored"] is True
    assert body["keychain"] in ("os", "file")
    status, body = call("GET", "/license/token")
    assert status == 200 and body["token"] == fake
    status, _ = call("POST", "/license/clear")
    assert status == 200
    status, body = call("GET", "/license/token")
    assert body["token"] is None


def test_license_store_rejects_garbage():
    status, body = call("POST", "/license/store", {"token": "not-a-token"})
    assert status == 400


def test_license_store_verifies_real_token_signature(monkeypatch):
    """Regression: verify_token_signature used load_pem_public_key on
    a DER key, so every real token came back verified: False with an
    'Unable to load PEM file' note. The env key is DER SPKI b64 (same
    as bot_templates/updates), so the DER loader must be used."""
    import base64
    import time

    import jwt as pyjwt
    from cryptography.hazmat.primitives.serialization import (
        Encoding, PublicFormat, load_pem_private_key)

    key_pem = Path("/home/hatch/workspace/.scratch/lb-test-signing-key.pem")
    key = load_pem_private_key(key_pem.read_bytes(), None)
    pub_b64 = base64.b64encode(key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo)).decode()
    monkeypatch.setenv("LOCALBOTZ_LICENSE_PUBLIC_KEY", pub_b64)
    now = int(time.time())
    token = pyjwt.encode(
        {"sub": "ws_test", "license_id": "lic_test", "plan": "free",
         "iat": now, "exp": now + 3600},
        key, algorithm="EdDSA", headers={"kid": "las-1"})
    status, body = call("POST", "/license/store", {"token": token})
    assert status == 200 and body["stored"] is True
    assert body["verified"] is True, body
    tampered = token[:-2] + ("aa" if token[-2:] != "aa" else "bb")
    status, body = call("POST", "/license/store", {"token": tampered})
    assert status == 200 and body["verified"] is False
    status, _ = call("POST", "/license/clear")
    assert status == 200


def test_secrets_never_return_values():
    status, body = call("POST", "/secrets/set", {"name": "openai", "value": "sk-test-123"})
    assert status == 200 and body["stored"] is True
    status, body = call("GET", "/secrets/present?name=openai")
    assert status == 200 and body["present"] is True
    assert "sk-test-123" not in json.dumps(body)
    status, body = call("GET", "/secrets/present?name=missing")
    assert body["present"] is False
    status, _ = call("POST", "/secrets/delete", {"name": "openai"})
    assert status == 200
    _, body = call("GET", "/secrets/present?name=openai")
    assert body["present"] is False


def test_delete_all_wipes_everything():
    call("PUT", "/settings", {"theme": "dark"})
    call("POST", "/usage/record", {"model": "x", "tokens": 1})
    status, _ = call("POST", "/data/delete-all")
    assert status == 200
    _, settings = call("GET", "/settings")
    assert settings == {}
    _, usage = call("GET", "/usage")
    assert usage["runs_this_month"] == 0


def test_vps_proxy_falls_back_to_builtin_starters_offline():
    # The test sidecar points at http://127.0.0.1:1 (nothing there).
    # Starters must answer 200 with the built-ins, never a 502 — the
    # app works offline and the page says where the cards came from.
    status, body = call("GET", "/vps/starters")
    assert status == 200
    assert body["source"] == "built-in"
    assert len(body["starters"]) == 6
    assert body["starters"][0]["id"] == "pr-review"
    # Updates has no offline fallback: it still reports honestly.
    status, body = call("GET", "/vps/updates")
    assert status == 502
    assert "error" in body


def test_cors_preflight_allows_patch():
    # The browser sends a preflight for PATCH (session rename /
    # permission change). It must list PATCH or the call is blocked.
    req = urllib.request.Request(
        BASE + "/sessions/x",
        method="OPTIONS",
        headers={"Origin": "http://127.0.0.1:1421",
                 "Access-Control-Request-Method": "PATCH"},
    )
    with urllib.request.urlopen(req, timeout=10) as resp:
        methods = resp.headers.get("Access-Control-Allow-Methods") or ""
    assert "PATCH" in methods, methods


def test_validate_offline_grace_returns_stored_token():
    # VPS unreachable: validate answers 200 with the stored token and
    # says it was not refreshed, instead of a 502. (The token here is
    # a fake shape-only JWT, which is enough — the sidecar does not
    # verify the signature when returning the stored token offline.)
    fake = "aaa." + "b" * 40 + "." + "c" * 40
    status, _ = call("POST", "/license/store", {"token": fake})
    assert status == 200
    status, body = call("POST", "/license/validate")
    assert status == 200
    assert body["license_token"] == fake
    assert body["offline"] is True
    assert body["refreshed"] is False
    call("POST", "/license/clear")


def test_abrupt_client_disconnect_stays_quiet():
    # Browsers open speculative connections and close them without sending
    # a request. The server must stay healthy and log no traceback.
    import socket

    host, port = BASE.replace("http://", "").split(":")
    s = socket.create_connection((host, int(port)), timeout=5)
    s.close()
    status, body = call("GET", "/health")
    assert status == 200
    assert body["ok"] is True
