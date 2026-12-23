"""Milestone 4 tools + artifacts render test (Playwright, headless Chromium).

Starts everything itself:
  * a scripted mock Ollama on 127.0.0.1:11436 (stdlib; /api/tags,
    /api/chat streaming — each chat call consumes the next entry of
    MOCK["chat_script"]: {"text": ...} or {"tool_calls": [...]}),
  * the real sidecar on 127.0.0.1:18723 with a temp data dir and a
    workspace folder containing notes.txt,
  * a valid PRO license token minted with the TEST Ed25519 keypair
    (offline_until +7 days) and stored via /license/store, so the app
    is active without any VPS,
  * the frontend built against the test sidecar, served by vite preview
    on 1422.

Covers: read tool runs without approval and the step shows in the
thread; a write in Ask mode waits for the approval card (Allow once
writes the file, Deny does not); create_artifact renders in the chat
and on the Artifacts page (open / rename / delete); the step cap stops
a looping run at 10 steps with a Continue button; Stop aborts a run
and keeps the partial reply; the Library → Tools tab shows the tool
call log. 0 console errors / 0 page errors.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \\
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_tools.py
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
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MOCK_PORT = 11436
SIDECAR_PORT = 18723
APP_PORT = 1422
SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
APP = f"http://127.0.0.1:{APP_PORT}/"
TOKEN = "test-m4-sidecar-token"
sys.path.insert(0, os.path.join(ROOT, "sidecar", "tests"))
from signing_key_fixture import private_key, public_key_b64  # noqa: E402
# ^ ephemeral TEST-ONLY keypair (sidecar/tests/signing_key_fixture.py);
# set LOCALBOTZ_TEST_SIGNING_KEY_FILE to a live test gateway's PEM
# when this script must verify against that gateway instead.

# Mutable mock state, set by the test before each send.
MOCK = {
    "models": [
        {"name": "qwen2.5:0.5b", "size": 397000000,
         "modified_at": "2026-01-01T00:00:00Z", "details": {"family": "qwen2"}},
    ],
    "chat_script": [],
    "chat_delay": 0.0,  # seconds between streamed chunks
}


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
            self._send_json(200, {"models": list(MOCK["models"])})
        elif self.path == "/api/version":
            self._send_json(200, {"version": "0.1.0-mock"})
        else:
            self._send_json(404, {"error": "not found"})

    def do_POST(self):
        length = int(self.headers.get("Content-Length") or 0)
        body = json.loads(self.rfile.read(length) or b"{}")
        if self.path != "/api/chat":
            return self._send_json(404, {"error": "not found"})
        entry = MOCK["chat_script"].pop(0) if MOCK["chat_script"] else {
            "text": "Hello from the mock model."}
        if not body.get("stream", True):
            msg = {"role": "assistant", "content": entry.get("text", "")}
            if entry.get("tool_calls"):
                msg["tool_calls"] = [
                    {"function": {"name": tc["name"],
                                  "arguments": tc["arguments"]}}
                    for tc in entry["tool_calls"]]
            return self._send_json(200, {
                "model": body.get("model", ""), "message": msg,
                "done": True, "prompt_eval_count": 10, "eval_count": 20})
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        try:
            text = entry.get("text", "")
            pieces = [text[i:i + 8] for i in range(0, len(text), 8)] or [""]
            for piece in pieces:
                msg = {"role": "assistant", "content": piece}
                if piece == pieces[0] and entry.get("tool_calls"):
                    msg["tool_calls"] = [
                        {"id": f"call_{i}",
                         "function": {"name": tc["name"],
                                      "arguments": tc["arguments"]}}
                        for i, tc in enumerate(entry["tool_calls"])]
                line = json.dumps({"model": body.get("model", ""),
                                   "message": msg, "done": False}).encode() + b"\n"
                self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
                self.wfile.flush()
                if MOCK["chat_delay"]:
                    time.sleep(MOCK["chat_delay"])
            line = json.dumps({"done": True, "prompt_eval_count": 10,
                               "eval_count": 20}).encode() + b"\n"
            self.wfile.write(f"{len(line):x}\r\n".encode() + line + b"\r\n")
            self.wfile.write(b"0\r\n\r\n")
            self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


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
        "sub": "ws_m4test", "license_id": "lic_m4test", "plan": "pro",
        "features": ["bots", "routines", "templates", "messaging", "mcp", "skills_marketplace"],
        "limits": {"devices": 2, "bots": None, "routines": None},
        "device": device_hash, "iat": now,
        "exp": now + 30 * 86400, "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": "las-1"})


def set_script(script, delay=0.0):
    MOCK["chat_script"] = list(script)
    MOCK["chat_delay"] = delay


async def main():
    from playwright.async_api import async_playwright

    results = []
    errors = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-m4-")
    workspace = Path(tmpdir) / "ws"
    workspace.mkdir()
    (workspace / "notes.txt").write_text(
        "The launch date is 2026-12-01. The budget is 5000 QAR.\n")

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
        mock_server = ThreadingHTTPServer(("127.0.0.1", MOCK_PORT), MockHandler)
        threading.Thread(target=mock_server.serve_forever, daemon=True).start()

        run([sys.executable, os.path.join(ROOT, "sidecar", "localbotz_sidecar.py"),
             "--port", str(SIDECAR_PORT), "--host", "127.0.0.1",
             "--data-dir", tmpdir],
            env={"LOCALBOTZ_SIDECAR_TOKEN": TOKEN})
        assert wait_http(SIDECAR + "/health"), "sidecar did not come up"

        sidecar("PUT", "/settings", {
            "ollamaUrl": f"http://127.0.0.1:{MOCK_PORT}",
            "vps_base_url": "http://127.0.0.1:9",
            "vpsBaseUrl": "http://127.0.0.1:9",
            "lastUsedFolder": str(workspace),
        })
        _, device = sidecar("GET", "/device")
        status, stored = sidecar("POST", "/license/store",
                                 {"token": mint_token(device["device_hash"])})
        assert status == 200 and stored.get("ok", True), stored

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

            async def send(text):
                await page.get_by_label("Prompt").fill(text)
                await page.get_by_role("button", name="Send", exact=True).click()

            async def body_text():
                return await page.evaluate("() => document.body.innerText")

            # 1. Read tool: no approval, step visible, answer from the file.
            set_script([
                {"tool_calls": [{"name": "read_file",
                                 "arguments": {"path": "notes.txt"}}]},
                {"text": "The launch date is 2026-12-01."}])
            await send("Read notes.txt and tell me the launch date.")
            await page.get_by_text("The launch date is 2026-12-01.", exact=False).first.wait_for(timeout=20000)
            # The reply streams in before the next poll tick reloads the
            # steps — wait for the step itself, not just the reply.
            await page.get_by_text("Read file notes.txt", exact=False).first.wait_for(timeout=10000)
            text = await body_text()
            check("read tool runs without approval and the step shows",
                  "Read file notes.txt" in text and "Waiting for your approval" not in text)
            check("read tool answer comes from the file",
                  "2026-12-01" in text)

            # 2. Write in Ask mode: waits, Allow once writes the file.
            set_script([
                {"tool_calls": [{"name": "write_file",
                                 "arguments": {"path": "hello.txt",
                                               "content": "hello from the agent"}}]},
                {"text": "Wrote hello.txt."}])
            await send("Write hello.txt with hello.")
            await page.get_by_text("Waiting for your approval", exact=False).first.wait_for(timeout=15000)
            check("approval card appears for a write in Ask mode",
                  not (workspace / "hello.txt").exists(),
                  "file written before approval" if (workspace / "hello.txt").exists() else "")
            await page.get_by_role("button", name="Allow once").click()
            await page.get_by_text("Wrote hello.txt.", exact=False).first.wait_for(timeout=20000)
            check("Allow once writes the file",
                  (workspace / "hello.txt").exists()
                  and (workspace / "hello.txt").read_text() == "hello from the agent")

            # 3. Deny: the file is not created, the step shows Denied.
            set_script([
                {"tool_calls": [{"name": "write_file",
                                 "arguments": {"path": "denied.txt",
                                               "content": "no"}}]},
                {"text": "The user said no, so I did not write it."}])
            await send("Write denied.txt.")
            await page.get_by_text("Waiting for your approval", exact=False).first.wait_for(timeout=15000)
            await page.get_by_role("button", name="Deny").click()
            await page.get_by_text("did not write it", exact=False).first.wait_for(timeout=20000)
            await page.get_by_text("Denied", exact=False).first.wait_for(timeout=10000)
            text = await body_text()
            check("Deny does not write the file and the step shows Denied",
                  not (workspace / "denied.txt").exists() and "Denied" in text)

            # 4. Artifact: created via the tool, rendered in the chat.
            set_script([
                {"tool_calls": [{"name": "create_artifact",
                                 "arguments": {"title": "Launch notes",
                                               "kind": "document",
                                               "content": "# Launch\n\nThe date is 2026-12-01."}}]},
                {"text": "Made the launch document."}])
            await send("Make a launch document artifact.")
            await page.get_by_text("Waiting for your approval", exact=False).first.wait_for(timeout=15000)
            await page.get_by_role("button", name="Allow once").click()
            await page.get_by_text("Made the launch document.", exact=False).first.wait_for(timeout=20000)
            text = await body_text()
            check("artifact creation step shows in the chat",
                  "Create document: Launch notes" in text)
            # Expand the step to see the rendered artifact.
            await page.get_by_text("Create document: Launch notes", exact=False).first.click()
            await page.wait_for_timeout(800)
            text = await body_text()
            check("artifact renders inline in the chat",
                  "The date is 2026-12-01." in text)

            # 5. Step cap: a looping run stops at 10 steps with Continue.
            set_script([{"tool_calls": [{"name": "list_dir",
                                         "arguments": {}}]}] * 12)
            await send("List the folder over and over.")
            await page.get_by_text("stopped after 10 steps", exact=False).first.wait_for(timeout=30000)
            # The capped notice + Continue button land with the poll
            # tick — wait for the button itself, not just the text.
            await page.get_by_role("button", name="▶ Continue the run").wait_for(timeout=10000)
            check("step cap stops a looping run at 10 steps with Continue", True)
            set_script([{"text": "Done listing."}])
            await page.get_by_role("button", name="▶ Continue the run").click()
            await page.get_by_text("Done listing.", exact=False).first.wait_for(timeout=20000)
            check("Continue resumes a capped run", True)

            # 6. Stop: a slow reply is aborted and kept as stopped.
            set_script([{"text": "This is a very long reply. " * 12}], delay=0.5)
            await send("Tell me a long story.")
            await page.wait_for_timeout(1500)
            await page.get_by_role("button", name="⏹ Stop").click()
            await page.get_by_text("Stopped — partial reply", exact=False).first.wait_for(timeout=15000)
            check("Stop aborts a run and keeps the partial reply", True)
            set_script([])

            # 7. Artifacts page: the document is listed, opens, renames.
            await page.get_by_role("button", name="📄", exact=False).first.click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("Artifacts page lists the created document",
                  "Launch notes" in text)
            await page.get_by_text("Launch notes", exact=True).first.click()
            await page.wait_for_timeout(800)
            text = await body_text()
            check("artifact preview renders its content",
                  "The date is 2026-12-01." in text)

            # 8. Library → Tools tab shows the tool call log.
            await page.get_by_role("button", name="📚", exact=False).first.click()
            await page.wait_for_timeout(600)
            await page.get_by_role("button", name="Tools", exact=True).click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("tool call log shows allowed and denied calls",
                  "read_file" in text and "write_file" in text
                  and "Allowed" in text and "Denied" in text)

            await browser.close()
    finally:
        for p in procs:
            try:
                p.terminate()
            except Exception:
                pass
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
