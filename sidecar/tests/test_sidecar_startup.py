"""Startup/CORS regression tests.

The packaged Windows app showed "Could not reach the local sidecar:
Failed to fetch" with Agents All (0): the Tauri v2 webview origin on
Windows is http://tauri.localhost, which the sidecar CORS allowlist
did not include, so the browser blocked every response. The
frontend also never received the per-launch token (it relied on the
__TAURI__ global, which needs app.withGlobalTauri), so calls that
did get through were 401.
"""

import json
import os
import sys
import threading
import unittest
import urllib.request
from pathlib import Path
from tempfile import TemporaryDirectory

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import localbotz_sidecar as sc  # noqa: E402


class CorsOriginTest(unittest.TestCase):
    def test_tauri_origins_allowed(self):
        for origin in ("http://tauri.localhost", "https://tauri.localhost",
                       "tauri://localhost"):
            self.assertEqual(sc.allowed_cors_origin(origin), origin)

    def test_local_dev_origins_allowed(self):
        for origin in ("http://127.0.0.1:1420", "http://localhost:1420"):
            self.assertEqual(sc.allowed_cors_origin(origin), origin)

    def test_remote_origins_rejected(self):
        for origin in ("https://evil.example", "http://tauri.localhost.evil.example",
                       "http://localhost.evil.example", ""):
            self.assertIsNone(sc.allowed_cors_origin(origin))


class LogTest(unittest.TestCase):
    def test_log_survives_windowed_no_stderr(self):
        # PyInstaller console=False on Windows: sys.stderr can be None.
        old = sys.stderr
        sys.stderr = None
        try:
            sc.log("startup test line")  # must not raise
        finally:
            sys.stderr = old

    def test_log_writes_file(self):
        with TemporaryDirectory() as td:
            path = Path(td) / "logs" / "sidecar.log"
            old_env = os.environ.get("LOCALBOTZ_LOG_FILE")
            old_cached = sc._LOG_FILE
            os.environ["LOCALBOTZ_LOG_FILE"] = str(path)
            sc._LOG_FILE = None
            try:
                sc.log("hello from test")
                self.assertIn("hello from test", path.read_text())
            finally:
                sc._LOG_FILE = old_cached
                if old_env is None:
                    os.environ.pop("LOCALBOTZ_LOG_FILE", None)
                else:
                    os.environ["LOCALBOTZ_LOG_FILE"] = old_env


class LiveServerTest(unittest.TestCase):
    """Real HTTP: health + CORS preflight from the Tauri origin."""

    @classmethod
    def setUpClass(cls):
        cls.td = TemporaryDirectory()
        sidecar = sc.Sidecar(Path(cls.td.name), sc.DEFAULT_VPS_URL, "tok123")
        cls.server = sc.QuietServer(("127.0.0.1", 0), sc.make_handler(sidecar))
        cls.port = cls.server.server_address[1]
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.td.cleanup()

    def _req(self, path, method="GET", headers=None):
        req = urllib.request.Request(
            f"http://127.0.0.1:{self.port}{path}", method=method,
            headers=headers or {})
        try:
            with urllib.request.urlopen(req, timeout=5) as res:
                return res.status, dict(res.headers), res.read()
        except urllib.error.HTTPError as e:
            return e.code, dict(e.headers), e.read()

    def test_health_cors_tauri_origin(self):
        status, headers, body = self._req(
            "/health", headers={"Origin": "http://tauri.localhost"})
        self.assertEqual(status, 200)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"),
                         "http://tauri.localhost")
        self.assertTrue(json.loads(body)["ok"])

    def test_preflight_tauri_origin(self):
        status, headers, _ = self._req(
            "/agents-catalog", method="OPTIONS",
            headers={"Origin": "http://tauri.localhost",
                     "Access-Control-Request-Method": "GET",
                     "Access-Control-Request-Headers": "authorization"})
        self.assertEqual(status, 204)
        self.assertEqual(headers.get("Access-Control-Allow-Origin"),
                         "http://tauri.localhost")
        self.assertIn("Authorization",
                      headers.get("Access-Control-Allow-Headers", ""))

    def test_auth_still_enforced(self):
        status, _, _ = self._req("/agents-catalog",
                                 headers={"Origin": "http://tauri.localhost"})
        self.assertEqual(status, 401)
        status, _, _ = self._req(
            "/agents-catalog",
            headers={"Origin": "http://tauri.localhost",
                     "Authorization": "Bearer tok123"})
        self.assertEqual(status, 200)


if __name__ == "__main__":
    unittest.main()
