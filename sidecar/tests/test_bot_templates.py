"""Bot template tests — signed VPS manifest + built-in fallback.

Run:  /home/hatch/workspace/.scratch/lb-license-venv/bin/python \
        -m pytest sidecar/tests/test_bot_templates.py -q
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

import bot_templates  # noqa: E402
from localbotz_sidecar import Sidecar  # noqa: E402

TEST_KEY_PEM = Path(
    "/home/hatch/workspace/.scratch/lb-test-signing-key.pem")


def _test_key_b64() -> str:
    """Public key matching the test signing key, derived from the PEM
    (the TEST key b64 in the task brief does not match this PEM)."""
    from cryptography.hazmat.primitives.serialization import (
        Encoding, PublicFormat, load_pem_private_key)
    key = load_pem_private_key(TEST_KEY_PEM.read_bytes(), None)
    der = key.public_key().public_bytes(
        Encoding.DER, PublicFormat.SubjectPublicKeyInfo)
    return base64.b64encode(der).decode()
TEST_GATEWAY = "http://127.0.0.1:18099"

PACK = [
    {"id": "alpha", "name": "Alpha", "category": "research",
     "description": "Alpha desc", "instructions": "Do alpha",
     "persona": "curious", "avatar": "🔬"},
    {"id": "beta", "name": "Beta", "category": "personal_assistant",
     "description": "Beta desc"},  # no instructions/persona/avatar
    {"id": "gamma", "name": "Gamma", "category": "sectors",
     "description": "Gamma desc", "instructions": "Do gamma"},
    {"id": "delta", "name": "Delta", "category": "made-up",
     "description": "Delta desc"},
]


def _sign(payload: dict) -> dict:
    from cryptography.hazmat.primitives.serialization import (
        load_pem_private_key)
    key = load_pem_private_key(TEST_KEY_PEM.read_bytes(), None)
    canonical = json.dumps(payload, sort_keys=True,
                           separators=(",", ":")).encode()
    sig = base64.b64encode(key.sign(canonical)).decode()
    return {**payload, "signature": sig}


def _manifest(pack_url: str) -> dict:
    return _sign({
        "packs": [{"name": "starter-templates", "version": 1,
                   "description": "starter pack",
                   "download_url": pack_url, "sha256": None}],
        "issued_at": 1763200000,
    })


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
    monkeypatch.delenv("LOCALBOTZ_TEMPLATES_PACK_URL", raising=False)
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


def test_valid_signed_manifest_uses_vps_pack(tmp_path, server, monkeypatch):
    pack_url = _serve(server, "/pack.json", PACK)
    _serve(server, "/v1/templates", _manifest(pack_url))
    monkeypatch.setenv("LOCALBOTZ_TEMPLATES_PACK_URL", pack_url)
    sc = _sidecar(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    templates, source, note = bot_templates.fetch_templates(sc)
    assert source == "vps" and note == ""
    assert [t["name"] for t in templates] == ["Alpha", "Beta", "Gamma", "Delta"]
    assert templates[0]["category"] == "Research"
    assert templates[0]["persona"] == "curious"
    assert templates[0]["avatar"] == "🔬"
    # v1 underscore spelling maps, unknown/sectors fall to Productivity
    assert templates[1]["category"] == "Personal Assistant"
    assert templates[1]["instructions"] == ""
    assert templates[1]["persona"] == "" and templates[1]["avatar"] == ""
    assert templates[2]["category"] == "Productivity"
    assert templates[3]["category"] == "Productivity"
    assert set(templates[0]) == {"id", "name", "category", "description",
                                 "instructions", "persona", "avatar"}


def test_tampered_manifest_falls_back(tmp_path, server):
    pack_url = _serve(server, "/pack.json", PACK)
    manifest = _manifest(pack_url)
    manifest["packs"][0]["description"] = "tampered"  # after signing
    _serve(server, "/v1/templates", manifest)
    sc = _sidecar(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    templates, source, note = bot_templates.fetch_templates(sc)
    assert source == "built-in"
    assert note == bot_templates.NOTE_BAD_SIGNATURE
    assert [t["name"] for t in templates] == [
        t["name"] for t in bot_templates.BUNDLED_TEMPLATES]


def test_gateway_down_falls_back(tmp_path):
    sc = _sidecar(tmp_path, "http://127.0.0.1:9")
    templates, source, note = bot_templates.fetch_templates(sc)
    assert source == "built-in"
    assert note == bot_templates.NOTE_UNREACHABLE
    assert len(templates) == 14


def test_valid_manifest_pack_404_falls_back(tmp_path, server, monkeypatch):
    bad_url = _serve(server, "/pack-404.json", b"nope", status=404)
    _serve(server, "/v1/templates", _manifest(bad_url))
    monkeypatch.setenv("LOCALBOTZ_TEMPLATES_PACK_URL", bad_url)
    sc = _sidecar(tmp_path, f"http://127.0.0.1:{server.server_address[1]}")
    templates, source, note = bot_templates.fetch_templates(sc)
    assert source == "built-in"
    assert note == bot_templates.NOTE_PACK_FAILED
    assert len(templates) == 14


def test_bundled_list_is_exactly_the_14():
    names = [t["name"] for t in bot_templates.BUNDLED_TEMPLATES]
    assert names == [
        "Chief of Staff", "Inbox to Calendar", "Morning Brief",
        "Meeting Prep Bot", "Telegram Agent", "Deep Researcher",
        "Competitor Watch", "News Radar", "Research Paper Scout",
        "Decision Researcher", "Document Reviewer", "Tender Comparator",
        "BOQ Reviewer", "Contract Checker",
    ]
    valid = {"Personal Assistant", "Productivity", "Research"}
    assert all(t["category"] in valid for t in bot_templates.BUNDLED_TEMPLATES)
    assert all(t["description"] for t in bot_templates.BUNDLED_TEMPLATES)
    # 11 have v1 instructions copied in; the 3 with no v1 match stay empty
    with_instr = [t["name"] for t in bot_templates.BUNDLED_TEMPLATES
                  if t["instructions"]]
    assert len(with_instr) == 11
    assert set(with_instr).isdisjoint(
        {"Inbox to Calendar", "Meeting Prep Bot", "Telegram Agent"})


def test_real_test_gateway_if_running(tmp_path, monkeypatch):
    try:
        with urllib.request.urlopen(TEST_GATEWAY + "/v1/templates",
                                   timeout=3) as resp:
            resp.read()
    except Exception:
        pytest.skip("test gateway not running on 127.0.0.1:18099")
    monkeypatch.setenv("LOCALBOTZ_LICENSE_PUBLIC_KEY", _test_key_b64())
    monkeypatch.delenv("LOCALBOTZ_TEMPLATES_PACK_URL", raising=False)
    sc = _sidecar(tmp_path, TEST_GATEWAY)
    templates, source, note = bot_templates.fetch_templates(sc)
    assert templates and source in ("vps", "built-in")
    assert all(t["category"] in
               {"Personal Assistant", "Productivity", "Research"}
               for t in templates)
