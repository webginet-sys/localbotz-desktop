"""Update-check tests — signed VPS manifest, verified before trust.

Run:  /home/hatch/workspace/.scratch/lb-license-venv/bin/python \\
        -m pytest sidecar/tests/test_updates.py -q
"""
import base64
import json
import os
import sys
import tempfile
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import updates  # noqa: E402
from localbotz_sidecar import QuietServer, Sidecar, make_handler  # noqa: E402

TEST_KEY_PEM = Path(
    "/home/hatch/workspace/.scratch/lb-test-signing-key.pem")
TEST_GATEWAY = "http://127.0.0.1:18099"
CURRENT = "2.0.0"
DOWNLOAD = "https://github.com/webginet-sys/localbotz/releases/latest"


def _test_key_b64() -> str:
    from cryptography.hazmat.primitives.serialization import (
        Encoding, PublicFormat, load_pem_private_key)
    key = load_pem_private_key(TEST_KEY_PEM.read_bytes(), None)
    der = key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode()


def _sign(payload: dict) -> dict:
    from cryptography.hazmat.primitives.serialization import (
        load_pem_private_key)
    key = load_pem_private_key(TEST_KEY_PEM.read_bytes(), None)
    canonical = json.dumps(payload, sort_keys=True,
                           separators=(",", ":")).encode()
    sig = base64.b64encode(key.sign(canonical)).decode()
    return {**payload, "signature": sig}


def _manifest(version: str) -> dict:
    return _sign({"version": version, "download_url": DOWNLOAD,
                  "sha256": None, "released_at": None,
                  "issued_at": 1763200000})


class _Handler(BaseHTTPRequestHandler):
    routes = {}  # path -> (status, body bytes)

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
def server(monkeypatch):
    monkeypatch.setenv("LOCALBOTZ_LICENSE_PUBLIC_KEY", _test_key_b64())
    monkeypatch.delenv("LOCALBOTZ_UPDATES_MANIFEST_URL", raising=False)
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    _Handler.routes = {}
    thread = __import__("threading").Thread(target=srv.serve_forever,
                                           daemon=True)
    thread.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def _sidecar(tmp_path, base_url):
    return Sidecar(tmp_path / "data", base_url, "test-token")


def _serve(server, path, body, status=200):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    _Handler.routes[path] = (status, raw)
    return f"http://127.0.0.1:{server.server_address[1]}{path}"


def test_signed_current_version_is_up_to_date(tmp_path, server):
    _serve(server, "/v1/updates/latest", _manifest(CURRENT))
    sc = _sidecar(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    status, result = updates.check_updates(sc, CURRENT)
    assert status == 200
    assert result["verified"] is True
    assert result["version"] == CURRENT
    assert result["current"] == CURRENT
    assert result["update_available"] is False
    assert result["download_url"] == DOWNLOAD
    assert result["note"] == ""


def test_signed_newer_version_is_update_available(tmp_path, server):
    _serve(server, "/v1/updates/latest", _manifest("9.9.9"))
    sc = _sidecar(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    status, result = updates.check_updates(sc, CURRENT)
    assert status == 200
    assert result["verified"] is True
    assert result["version"] == "9.9.9"
    assert result["update_available"] is True
    assert result["download_url"] == DOWNLOAD


def test_older_manifest_version_is_not_an_update(tmp_path, server):
    # The real test gateway reports its own 0.3.0 — older than the
    # Tauri app's 2.0.0, so it is up to date, not an update.
    _serve(server, "/v1/updates/latest", _manifest("0.3.0"))
    sc = _sidecar(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    status, result = updates.check_updates(sc, CURRENT)
    assert status == 200
    assert result["verified"] is True
    assert result["update_available"] is False


def test_tampered_manifest_is_not_trusted(tmp_path, server):
    manifest = _manifest("9.9.9")
    manifest["version"] = "9.9.8"  # tampered after signing
    _serve(server, "/v1/updates/latest", manifest)
    sc = _sidecar(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    status, result = updates.check_updates(sc, CURRENT)
    assert status == 200
    assert result["verified"] is False
    assert result["update_available"] is False
    assert result["version"] is None
    assert result["download_url"] is None  # never trust the URL either
    assert result["note"] == updates.NOTE_BAD_SIGNATURE


def test_gateway_down_reports_unreachable(tmp_path):
    sc = _sidecar(tmp_path, "http://127.0.0.1:9")
    status, result = updates.check_updates(sc, CURRENT)
    assert status == 502
    assert result["verified"] is False
    assert result["update_available"] is False
    assert result["note"] == updates.NOTE_UNREACHABLE
    assert "error" in result


def test_manifest_override_url(tmp_path, server, monkeypatch):
    # Test-only override: the manifest comes from the given URL, not
    # the gateway — this is how the UI test serves both states.
    url = _serve(server, "/manifest.json", _manifest("3.0.0"))
    monkeypatch.setenv("LOCALBOTZ_UPDATES_MANIFEST_URL", url)
    sc = _sidecar(tmp_path, "http://127.0.0.1:9")  # gateway down
    status, result = updates.check_updates(sc, CURRENT)
    assert status == 200
    assert result["verified"] is True
    assert result["update_available"] is True


def test_route_and_notify_flag_do_not_crash_without_notifications(
        tmp_path, server, monkeypatch):
    # ?notify=1 (the check on app start) must not crash when the
    # notifications module does not exist yet.
    url = _serve(server, "/manifest.json", _manifest("3.0.0"))
    monkeypatch.setenv("LOCALBOTZ_UPDATES_MANIFEST_URL", url)
    tmp = tempfile.mkdtemp(prefix="lb-updates-route-")
    sc = Sidecar(Path(tmp), "http://127.0.0.1:9", "test-token")
    srv = QuietServer(("127.0.0.1", 0), make_handler(sc))
    __import__("threading").Thread(target=srv.serve_forever,
                                  daemon=True).start()
    base = f"http://127.0.0.1:{srv.server_address[1]}"
    try:
        for path in ("/vps/updates", "/vps/updates?notify=1"):
            req = urllib.request.Request(
                base + path,
                headers={"Authorization": "Bearer test-token"})
            with urllib.request.urlopen(req, timeout=10) as resp:
                body = json.loads(resp.read())
            assert resp.status == 200
            assert body["verified"] is True
            assert body["update_available"] is True
    finally:
        srv.shutdown()
        srv.server_close()


def test_real_test_gateway_if_running(tmp_path, monkeypatch):
    try:
        with urllib.request.urlopen(TEST_GATEWAY + "/v1/updates/latest",
                                   timeout=3) as resp:
            resp.read()
    except Exception:
        pytest.skip("test gateway not running on 127.0.0.1:18099")
    monkeypatch.setenv("LOCALBOTZ_LICENSE_PUBLIC_KEY", _test_key_b64())
    monkeypatch.delenv("LOCALBOTZ_UPDATES_MANIFEST_URL", raising=False)
    sc = _sidecar(tmp_path, TEST_GATEWAY)
    status, result = updates.check_updates(sc, CURRENT)
    assert status == 200
    assert result["verified"] is True
    # The gateway reports its own version 0.3.0 — older than the
    # Tauri app's 2.0.0, so no update is available.
    assert result["version"] == "0.3.0"
    assert result["update_available"] is False
