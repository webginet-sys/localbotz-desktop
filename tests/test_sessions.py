"""Milestone 3 Sessions render test (Playwright, headless Chromium).

Starts everything itself:
  * a mock Ollama on 127.0.0.1:11435 (stdlib; /api/tags, /api/chat
    streaming, /api/pull, /api/delete — one model, qwen2.5:0.5b),
  * the real sidecar on 127.0.0.1:18722 with a temp data dir,
  * a valid PRO license token minted with the TEST Ed25519 keypair
    (offline_until +7 days) and stored via /license/store, so the app
    is active without any VPS,
  * the frontend built against the test sidecar, served by vite preview
    on 1421.

Covers: composer sends a message and the reply streams in; Stop
aborts the stream and the partial reply is kept as stopped; starter
card fills the composer; model picker lists only the models the
sidecar reports (plus honest "key not saved" cloud rows); switching
sessions keeps history; permission mode persists per session;
Continue from a summary starts a new session from a model summary;
Models page shows real Ollama status, pull adds a model, hardware
suggestion shown; Usage page shows real tokens per model per day.
0 console errors / 0 page errors.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_sessions.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK_PORT = 11435
SIDECAR_PORT = 18722
APP_PORT = 1421
SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
APP = f"http://127.0.0.1:{APP_PORT}/"
TOKEN = "test-m3-sidecar-token"
sys.path.insert(0, os.path.join(ROOT, "sidecar", "tests"))
from signing_key_fixture import private_key, public_key_b64  # noqa: E402
# ^ ephemeral TEST-ONLY keypair (sidecar/tests/signing_key_fixture.py);
# set LOCALBOTZ_TEST_SIGNING_KEY_FILE to a live test gateway's PEM
# when this script must verify against that gateway instead.

MOCK_REPLY = "Hello from the mock model. This is a streamed reply."
MOCK_SUMMARY = "Mock summary: the user asked about arithmetic and the model answered 4."


# ---------------------------------------------------------------- mock Ollama
class MockOllama:
    def __init__(self):
        self.models = [
            {"name": "qwen2.5:0.5b", "size": 397000000,
             "modified_at": "2026-01-01T00:00:00Z",
             "details": {"family": "qwen2"}},
        ]
        self.chat_calls = 0


MOCK = MockOllama()


class MockHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *args):
        pass

    def _send_json(self, status, obj):
        body = json.dumps(obj).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/tags":
            self._send_json(200, {"models": list(MOCK.models)})
        elif self.path == "/api/version":
            self._send_json(200, {"version": "0.1.0-mock"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path == "/api/chat":
            MOCK.chat_calls += 1
            text = " ".join(
                str(m.get("content") or "") for m in body.get("messages") or [])
            reply = MOCK_SUMMARY if "summar" in text.lower() else MOCK_REPLY
            if not body.get("stream", True):
                self._send_json(200, {
                    "model": body.get("model", ""), "created_at": "2026-01-01T00:00:00Z",
                    "message": {"role": "assistant", "content": reply},
                    "done": True, "prompt_eval_count": 10, "eval_count": 20})
                return
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            pieces = [reply[i:i + 8] for i in range(0, len(reply), 8)]
            try:
                for piece in pieces:
                    line = json.dumps({
                        "model": body.get("model", ""),
                        "message": {"role": "assistant", "content": piece},
                        "done": False}).encode() + b"\n"
                    self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.6)
                line = json.dumps(
                    {"done": True, "prompt_eval_count": 10,
                     "eval_count": 20}).encode() + b"\n"
                self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
        elif self.path == "/api/pull":
            name = body.get("name", "")
            self.send_response(200)
            self.send_header("Content-Type", "application/x-ndjson")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            try:
                for event in [
                        {"status": "pulling manifest"},
                        {"status": "downloading", "completed": 50, "total": 100},
                        {"status": "success"}]:
                    line = json.dumps(event).encode() + b"\n"
                    self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                    self.wfile.flush()
                    time.sleep(0.2)
                self.wfile.write(b"0\r\n\r\n")
                self.wfile.flush()
            except (BrokenPipeError, ConnectionResetError):
                pass
            if name and all(m["name"] != name for m in MOCK.models):
                MOCK.models.append({"name": name, "size": 1000000,
                                    "modified_at": "2026-01-01T00:00:00Z",
                                    "details": {}})
        elif self.path == "/api/delete":
            name = body.get("name", "")
            MOCK.models[:] = [m for m in MOCK.models if m["name"] != name]
            self._send_json(200, {"status": "success"})
        else:
            self._send_json(404, {"error": "not found"})


# ---------------------------------------------------------------- helpers
def req(method, url, body=None, headers=None):
    r = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    with urllib.request.urlopen(r, timeout=15) as resp:
        return resp.status, json.loads(resp.read() or b"{}")


def sidecar(method, path, body=None):
    return req(method, SIDECAR + path, body,
               {"Authorization": f"Bearer {TOKEN}"})


def wait_http(url, timeout=30):
    deadline = time.time() + timeout
    while time.time() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=3) as resp:
                if resp.status == 200:
                    return True
        except Exception:
            time.sleep(0.3)
    return False


def mint_token(device_hash):
    import jwt
    key = private_key()
    now = int(time.time())
    claims = {
        "sub": "ws_m3test", "license_id": "lic_m3test", "plan": "pro",
        "features": ["bots", "routines", "templates", "messaging", "mcp", "skills_marketplace"],
        "limits": {"devices": 2, "bots": None, "routines": None},
        "device": device_hash, "iat": now,
        "exp": now + 30 * 86400, "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": "las-1"})


async def main():
    from playwright.async_api import async_playwright

    results = []
    errors = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-m3-")

    def check(name, ok, detail=""):
        results.append((name, ok))
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))

    def run(cmd, env=None, cwd=None):
        merged = dict(os.environ)
        if env:
            merged.update(env)
        p = subprocess.Popen(cmd, env=merged, cwd=cwd,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        procs.append(p)
        return p

    try:
        # Mock Ollama (in-process thread).
        mock_server = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
        threading.Thread(target=mock_server.serve_forever, daemon=True).start()

        # Real sidecar with a throwaway data dir.
        run([sys.executable, os.path.join(ROOT, "sidecar", "localbotz_sidecar.py"),
             "--port", str(SIDECAR_PORT), "--host", "127.0.0.1",
             "--data-dir", tmpdir],
            env={"LOCALBOTZ_SIDECAR_TOKEN": TOKEN})
        assert wait_http(SIDECAR + "/health"), "sidecar did not come up"

        # Point the sidecar at the mock Ollama; the VPS is a dead local
        # port so starters fall back to the built-ins instantly.
        sidecar("PUT", "/settings", {
            "ollamaUrl": f"http://127.0.0.1:{MOCK_PORT}",
            "vps_base_url": "http://127.0.0.1:9",
            "vpsBaseUrl": "http://127.0.0.1:9",
        })
        _, device = sidecar("GET", "/device")
        status, stored = sidecar("POST", "/license/store",
                                 {"token": mint_token(device["device_hash"])})
        assert status == 200 and stored.get("ok", True), stored

        # Build the frontend against the test sidecar; serve the preview.
        build_env = {
            "VITE_SIDECAR_URL": SIDECAR,
            "VITE_SIDECAR_TOKEN": TOKEN,
            # TEST license key: the app now defaults to the production key,
            # so tests must build with the test key to mint their own tokens.
            "VITE_LICENSE_PUBLIC_KEY_B64": public_key_b64(),
        }
        subprocess.run(["npm", "run", "build"], cwd=ROOT, env={**os.environ, **build_env},
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run(["npm", "run", "preview", "--", "--port", str(APP_PORT), "--strictPort"],
            env=build_env, cwd=ROOT)
        assert wait_http(APP), "vite preview did not come up"

        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("console", lambda m: errors.append(f"console.{m.type}: {m.text}") if m.type == "error" else None)
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

            await page.goto(APP, wait_until="networkidle")
            await page.wait_for_timeout(2500)
            # Home is the default view now; open Sessions first.
            await page.get_by_role("button", name="Sessions", exact=False).first.click()
            await page.wait_for_timeout(800)
            text = await page.evaluate("() => document.body.innerText")

            check("sessions composer renders", "What should we build?" in text)
            check("starter cards render", "Review my pull requests" in text)

            # Model picker lists only what the sidecar reports.
            await page.get_by_role("button", name="Choose model").first.click()
            await page.wait_for_timeout(800)
            text = await page.evaluate("() => document.body.innerText")
            check("model picker lists the mock Ollama model", "qwen2.5:0.5b" in text)
            check("model picker shows cloud keys as not saved", "key not saved" in text)
            await page.keyboard.press("Escape")
            await page.wait_for_timeout(300)

            # Starter card fills the composer.
            await page.get_by_text("Review my pull requests", exact=True).first.click()
            await page.wait_for_timeout(400)
            filled = await page.get_by_label("Prompt").input_value()
            check("starter card fills the composer", "Review my open pull requests" in filled)
            await page.get_by_label("Prompt").fill("What is 2+2?")

            # Send: the reply streams in token by token.
            await page.get_by_role("button", name="Send", exact=True).click()
            await page.get_by_text("Hello from the mock model", exact=False).first.wait_for(timeout=20000)
            check("streaming reply arrives in the thread", True)
            # The done event carries the token count — wait for it so the
            # stream has fully finished before switching sessions.
            await page.get_by_text("30 tokens", exact=False).first.wait_for(timeout=20000)
            text = await page.evaluate("() => document.body.innerText")
            check("session appears in the list", "What is 2+2?" in text)
            check("reply tokens recorded in the thread", "30 tokens" in text)

            # Switching sessions keeps history.
            await page.get_by_role("button", name="+ New session").click()
            await page.wait_for_timeout(600)
            text = await page.evaluate("() => document.body.innerText")
            check("new session shows the empty composer", "What should we build?" in text)
            await page.get_by_role("button", name="What is 2+2?").first.click()
            await page.wait_for_timeout(800)
            text = await page.evaluate("() => document.body.innerText")
            check("switching back keeps history", "Hello from the mock model" in text)

            # Stop aborts a run mid-stream; the partial reply is kept.
            await page.get_by_label("Prompt").fill("Tell me a long story")
            await page.get_by_role("button", name="Send", exact=True).click()
            await page.wait_for_timeout(1200)
            await page.get_by_role("button", name="⏹ Stop").click()
            await page.get_by_text("Stopped — partial reply", exact=False).first.wait_for(timeout=10000)
            check("Stop aborts the stream and marks the reply stopped", True)

            # Permission mode persists per session across a reload.
            await page.get_by_label("Permission mode").select_option("full")
            await page.wait_for_timeout(500)
            await page.reload(wait_until="networkidle")
            await page.wait_for_timeout(2000)
            # Reload lands on Home now; open Sessions first.
            await page.get_by_role("button", name="Sessions", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="What is 2+2?").first.click()
            await page.wait_for_timeout(800)
            perm = await page.get_by_label("Permission mode").input_value()
            check("permission mode persists per session", perm == "full", f"got {perm}")

            # Continue from a summary starts a new session from the model.
            await page.get_by_role("button", name="Continue from a summary").click()
            await page.get_by_text("Mock summary", exact=False).first.wait_for(timeout=15000)
            check("continue from a summary starts a new session", True)

            # Models page: real Ollama status, pull, hardware suggestion.
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(600)
            await page.get_by_role("button", name="Models", exact=True).click()
            await page.wait_for_timeout(1000)
            text = await page.evaluate("() => document.body.innerText")
            check("models page shows Ollama running", "Running" in text)
            check("models page lists the installed model", "qwen2.5:0.5b" in text)
            check("models page shows the hardware suggestion", "Suggested model" in text)
            await page.get_by_label("Install a model").fill("qwen2.5:1b")
            await page.get_by_role("button", name="Pull", exact=True).click()
            await page.get_by_text("qwen2.5:1b", exact=False).first.wait_for(timeout=20000)
            check("pull installs a model with live progress", True)

            # Usage page: real tokens per model per day.
            await page.get_by_role("button", name="Usage", exact=True).click()
            await page.wait_for_timeout(1000)
            text = await page.evaluate("() => document.body.innerText")
            check("usage page shows real tokens per model per day",
                  "qwen2.5:0.5b" in text and "By model, by day" in text)

            await browser.close()
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
        # Leave a clean build behind (no test sidecar URL baked in).
        subprocess.run(["npm", "run", "build"], cwd=ROOT,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    print()
    print("CONSOLE/PAGE ERRORS:", errors if errors else "none")
    failed = [r for r in results if not r[1]]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    if failed or errors:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
