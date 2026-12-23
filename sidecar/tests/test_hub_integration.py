"""Creator Hub merged-mode integration test.

Spawns the real hub (hub/server.js, Node) in merged mode against a
mock OpenAI-compatible provider, then checks:
  * health + status report merged mode / Free plan by default
  * Free blocks cloud providers and employee keys (plan mapping)
  * pushing Pro allows cloud providers; Team allows employee keys
  * the LocalBotz app key is created once and stored via the secret
    store interface
  * chat streams through the hub-cheap alias (mock provider reply)
  * /v1/models lists the aliases for the app key

No real provider keys, no network beyond 127.0.0.1.
Run: python3 -m unittest sidecar.tests.test_hub_integration -v
     (or pytest sidecar/tests/test_hub_integration.py)
"""

import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import hub_client  # noqa: E402

REPO = Path(__file__).resolve().parents[2]
LOCAL_TOKEN = "test-local-token"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class MockProvider(BaseHTTPRequestHandler):
    def log_message(self, *args):  # quiet
        pass

    def do_GET(self):
        body = json.dumps({"data": [{"id": "mock-model"}]}).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        req = json.loads(self.rfile.read(length) or b"{}")
        assert req["model"] == "mock-model", req
        chunks = [
            {"choices": [{"delta": {"role": "assistant", "content": "Hello "}}]},
            {"choices": [{"delta": {"content": "from mock."}}],
             "usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}},
        ]
        payload = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
        body = payload.encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class FakeSidecar:
    """Secret-store interface used by hub_client.ensure_app_key."""

    def __init__(self):
        self.secrets = {}

    def get_secret(self, name):
        return self.secrets.get(name)

    def store_secret(self, name, value):
        self.secrets[name] = value
        return {"stored": True, "keychain": "file"}


def call(method, url, body=None, token=""):
    req = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 **({"Authorization": f"Bearer {token}"} if token else {})})
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


class HubMergedTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock = ThreadingHTTPServer(("127.0.0.1", 0), MockProvider)
        threading.Thread(target=cls.mock.serve_forever, daemon=True).start()
        cls.mock_url = f"http://127.0.0.1:{cls.mock.server_address[1]}/v1"

        cls.hub_port = free_port()
        cls.hub_url = f"http://127.0.0.1:{cls.hub_port}"
        cls.tmp = tempfile.mkdtemp(prefix="localbotz-hub-test-")
        env = {**os.environ,
               "PORT": str(cls.hub_port), "HOST": "127.0.0.1",
               "CREATOR_HUB_MERGED": "1",
               "CREATOR_HUB_LOCAL_TOKEN": LOCAL_TOKEN,
               "CREATOR_HUB_DATA_DIR": cls.tmp}
        cls.hub_proc = subprocess.Popen(
            ["node", str(REPO / "hub" / "server.js")], env=env,
            stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        os.environ["LOCALBOTZ_HUB_URL"] = cls.hub_url
        os.environ["LOCALBOTZ_HUB_TOKEN"] = LOCAL_TOKEN
        deadline = time.time() + 15
        while time.time() < deadline:
            try:
                status, _ = call("GET", cls.hub_url + "/healthz")
                if status == 200:
                    break
            except Exception:
                time.sleep(0.2)
        else:
            raise RuntimeError("hub did not start: " + cls.hub_proc.stdout.read())

    @classmethod
    def tearDownClass(cls):
        cls.hub_proc.terminate()
        cls.mock.shutdown()

    def test_merged_plan_gating_and_chat(self):
        # Health/status: merged, Free by default, API allowed (no
        # standalone trial/license double-gate).
        status, health = call("GET", self.hub_url + "/healthz")
        self.assertEqual(status, 200)
        self.assertTrue(health["merged"])
        self.assertEqual(health["plan"], "free")
        status, st = call("GET", self.hub_url + "/api/admin/status")
        self.assertTrue(st["license"]["apiAllowed"])
        self.assertEqual(st["license"]["seats"], 2)

        # Free: cloud provider blocked, local (custom mock via
        # magnitude type is local) — use ollama type pointing at mock.
        status, resp = call("POST", self.hub_url + "/api/admin/providers",
                            {"name": "Cloud", "type": "openai", "apiKey": "sk-test"},
                            token=LOCAL_TOKEN)
        self.assertEqual(status, 403, resp)
        status, resp = call("POST", self.hub_url + "/api/admin/providers",
                            {"name": "Mock local", "type": "ollama",
                             "baseUrl": self.mock_url},
                            token=LOCAL_TOKEN)
        self.assertEqual(status, 201, resp)
        provider_id = resp["provider"]["id"]

        # LocalBotz Engine provider is local/free-plan, $0.
        status, resp = call("POST", self.hub_url + "/api/admin/providers",
                            {"name": "LocalBotz Engine",
                             "type": "localbotz-engine",
                             "baseUrl": self.mock_url},
                            token=LOCAL_TOKEN)
        self.assertEqual(status, 201, resp)

        # Route hub-cheap -> mock model.
        status, resp = call("PUT", self.hub_url + "/api/admin/aliases",
                            {"aliases": {"hub-cheap": [{"providerId": provider_id,
                                                         "model": "mock-model"}],
                                         "hub-fast": [], "hub-quality": []}},
                            token=LOCAL_TOKEN)
        self.assertEqual(status, 200, resp)

        # App key created once, stored via secret store, reused.
        fake = FakeSidecar()
        key1 = hub_client.ensure_app_key(fake)
        key2 = hub_client.ensure_app_key(fake)
        self.assertEqual(key1, key2)
        self.assertTrue(key1.startswith("ch_"))

        # Models list for the app key.
        status, resp = call("GET", self.hub_url + "/v1/models", token=key1)
        self.assertEqual(status, 200, resp)
        self.assertIn("hub-cheap", [m["id"] for m in resp["data"]])

        # Streaming chat through the alias.
        seen = []
        text, tool_calls, tokens = hub_client.chat_stream(
            fake, "hub-cheap",
            [{"role": "user", "content": "hi"}], None,
            on_text=seen.append, should_stop=lambda: False)
        self.assertEqual(text, "Hello from mock.")
        self.assertEqual(tool_calls, [])
        self.assertEqual(tokens, 7)
        self.assertTrue(seen)

        # Employee key blocked on Free and Pro, allowed on Team.
        status, _ = call("POST", self.hub_url + "/api/admin/hub-keys",
                         {"name": "Employee", "role": "office"}, token=LOCAL_TOKEN)
        self.assertEqual(status, 403)
        status, resp = call("POST", self.hub_url + "/api/admin/plan",
                            {"plan": "pro"}, token=LOCAL_TOKEN)
        self.assertEqual(status, 200, resp)
        self.assertEqual(resp["license"]["seats"], 10)
        status, _ = call("POST", self.hub_url + "/api/admin/providers",
                         {"name": "Cloud", "type": "openai", "apiKey": "sk-test"},
                         token=LOCAL_TOKEN)
        self.assertEqual(status, 201)
        status, _ = call("POST", self.hub_url + "/api/admin/hub-keys",
                         {"name": "Employee", "role": "office"}, token=LOCAL_TOKEN)
        self.assertEqual(status, 403)
        status, _ = call("POST", self.hub_url + "/api/admin/plan",
                         {"plan": "team"}, token=LOCAL_TOKEN)
        self.assertEqual(status, 200)
        status, resp = call("POST", self.hub_url + "/api/admin/hub-keys",
                            {"name": "Employee", "role": "office"}, token=LOCAL_TOKEN)
        self.assertEqual(status, 201, resp)


if __name__ == "__main__":
    unittest.main()
