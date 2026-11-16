"""Milestone 7 auto-update UI test (Playwright, headless Chromium).

Starts everything itself:
  * a tiny manifest server on 127.0.0.1:0 serving a signed updates
    manifest whose payload the test flips between runs,
  * the real sidecar on 127.0.0.1:18725 with a temp data dir and
    LOCALBOTZ_UPDATES_MANIFEST_URL pointing at that server (the
    test gateway is not needed — it reports its own 0.3.0 and is
    covered by sidecar/tests/test_updates.py when it is up),
  * a valid FREE license token minted with the TEST Ed25519 keypair,
  * the frontend built against the test sidecar, served by vite
    preview on 1424.

Covers: Settings -> About "Check for updates" shows the honest
verified state for both manifest versions (2.0.0 = up to date,
9.9.9 = update available with a Download button) and says so
plainly for a tampered manifest. 0 page errors; console errors
only from failed fetches, reported not hidden.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \\
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_updates.py
"""
import asyncio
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

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
# Ephemeral ports: other milestone-7 workers run concurrently, so
# fixed ports collide (another worker's vite preview is on 1424
# right now). Pick free ones per run.
SIDECAR_PORT = None
APP_PORT = None
SIDECAR = None
APP = None
TOKEN = "lb-m7-updates-test"
KEY = "/home/hatch/workspace/.scratch/lb-test-signing-key.pem"
TEST_PUBKEY_B64 = "MCowBQYDK2VwAyEAoFdarmmnDpRvZcd41vYvKHFBPOohvO+OVVRuk0ZfaYE="
DOWNLOAD = "https://github.com/webginet-sys/localbotz/releases/latest"

# Mutable payload served by the manifest server; the test flips it.
CURRENT_MANIFEST = {"version": "2.0.0"}


def _sign(payload: dict) -> dict:
    from cryptography.hazmat.primitives.serialization import (
        load_pem_private_key)
    key = load_pem_private_key(open(KEY, "rb").read(), None)
    canonical = json.dumps(payload, sort_keys=True,
                           separators=(",", ":")).encode()
    return {**payload,
            "signature": base64.b64encode(key.sign(canonical)).decode()}


def _manifest(version: str) -> dict:
    return _sign({"version": version, "download_url": DOWNLOAD,
                  "sha256": None, "released_at": None,
                  "issued_at": 1763200000})


class _ManifestHandler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_GET(self):
        body = json.dumps(CURRENT_MANIFEST).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


def req(method, url, body=None, headers=None):
    r = urllib.request.Request(
        url, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json", **(headers or {})},
    )
    try:
        with urllib.request.urlopen(r, timeout=15) as resp:
            return resp.status, json.loads(resp.read() or b"{}")
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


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
    from cryptography.hazmat.primitives.serialization import load_pem_private_key

    key = load_pem_private_key(open(KEY, "rb").read(), None)
    now = int(time.time())
    claims = {
        "sub": "ws_m7test", "license_id": "lic_m7test", "plan": "free",
        "features": ["bots", "routines", "templates"],
        "limits": {"devices": 1, "bots": 2, "routines": 1},
        "device": device_hash, "iat": now,
        "exp": now + 30 * 86400, "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": "las-1"})


def _free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


async def main():
    from playwright.async_api import async_playwright

    global SIDECAR_PORT, APP_PORT, SIDECAR, APP
    SIDECAR_PORT = _free_port()
    APP_PORT = _free_port()
    SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
    APP = f"http://127.0.0.1:{APP_PORT}/"

    results = []
    errors = []
    fetch_noise = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-m7-updates-")

    def check(name, ok, detail=""):
        results.append((name, ok))
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))

    def run(cmd, env=None, cwd=None, log_to=None):
        merged = dict(os.environ)
        if env:
            merged.update(env)
        # New session so cleanup can kill the whole process group:
        # `npm run preview` spawns vite as a child, and terminating
        # npm alone leaves vite listening on the port.
        out = open(log_to, "wb") if log_to else subprocess.DEVNULL
        p = subprocess.Popen(cmd, env=merged, cwd=cwd,
                             stdout=out, stderr=out,
                             start_new_session=True)
        procs.append(p)
        return p

    sidecar_proc = []

    def start_sidecar():
        # Started AFTER the build: other milestone-7 workers run
        # concurrently and have killed a sidecar mid-run before, so
        # the window between start and use is kept short and
        # ensure_sidecar() below re-checks liveness.
        p = run([sys.executable,
                 os.path.join(ROOT, "sidecar", "localbotz_sidecar.py"),
                 "--port", str(SIDECAR_PORT), "--host", "127.0.0.1",
                 "--data-dir", tmpdir, "--vps-url", "http://127.0.0.1:9"],
                env={"LOCALBOTZ_SIDECAR_TOKEN": TOKEN,
                     "LOCALBOTZ_LICENSE_PUBLIC_KEY": TEST_PUBKEY_B64,
                     "LOCALBOTZ_UPDATES_MANIFEST_URL": manifest_url},
                log_to=os.path.join(tmpdir, "sidecar.log"))
        sidecar_proc.append(p)
        assert wait_http(SIDECAR + "/health"), "sidecar did not come up"
        store_token()

    def store_token():
        _, device = sidecar("GET", "/device")
        assert "device_hash" in device, \
            f"sidecar on {SIDECAR} is not ours: {device}"
        status, stored = sidecar("POST", "/license/store",
                                 {"token": mint_token(device["device_hash"])})
        assert status == 200 and stored.get("ok", True), stored

    def ensure_sidecar():
        # Liveness re-check: if something else killed the sidecar,
        # restart it (same data dir, so the stored token survives)
        # and re-store the token before the browser uses it again.
        try:
            with urllib.request.urlopen(SIDECAR + "/health", timeout=3) as resp:
                if resp.status == 200:
                    return
        except Exception:
            pass
        print("NOTE: sidecar was down — restarting it")
        for p in sidecar_proc:
            try:
                os.killpg(p.pid, 15)
            except Exception:
                pass
        time.sleep(0.5)
        start_sidecar()

    try:
        # Manifest server, initially the up-to-date manifest.
        CURRENT_MANIFEST.clear()
        CURRENT_MANIFEST.update(_manifest("2.0.0"))
        manifest_srv = ThreadingHTTPServer(("127.0.0.1", 0), _ManifestHandler)
        threading.Thread(target=manifest_srv.serve_forever,
                         daemon=True).start()
        manifest_url = (
            f"http://127.0.0.1:{manifest_srv.server_address[1]}/manifest.json")

        build_env = {
            "VITE_SIDECAR_URL": SIDECAR,
            "VITE_SIDECAR_TOKEN": TOKEN,
            "VITE_LICENSE_PUBLIC_KEY_B64": TEST_PUBKEY_B64,
        }
        # Build into a per-run directory and serve THAT with a plain
        # static server: other milestone-7 workers run `npm run build`
        # concurrently into the shared dist/, so serving dist/ can
        # hand the browser another worker's build (their sidecar URL)
        # or a half-written one.
        dist_dir = os.path.join(tmpdir, "dist")
        subprocess.run(["npx", "tsc", "-b"], cwd=ROOT,
                       env={**os.environ, **build_env},
                       check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        subprocess.run(["npx", "vite", "build", "--outDir", dist_dir],
                       cwd=ROOT, env={**os.environ, **build_env},
                       check=True, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL)
        start_sidecar()
        run([sys.executable, "-m", "http.server", str(APP_PORT),
             "--directory", dist_dir, "--bind", "127.0.0.1"], cwd=ROOT)
        assert wait_http(APP), "static server did not come up"

        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page(viewport={"width": 1440, "height": 900})

            def on_console(m):
                if m.type != "error":
                    return
                if m.text.startswith("Failed to load resource"):
                    fetch_noise.append(m.text)
                else:
                    errors.append(f"console.{m.type}: {m.text}")

            page.on("console", on_console)
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

            ensure_sidecar()
            await page.goto(APP, wait_until="networkidle")
            await page.wait_for_timeout(2500)

            # Settings -> About.
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="About", exact=False).first.click()
            await page.wait_for_timeout(600)
            h1 = await page.evaluate("() => document.querySelector('h1')?.textContent || ''")
            check("about page renders", h1.strip() == "About")

            async def check_updates():
                ensure_sidecar()
                await page.get_by_role("button", name="Check for updates").click()
                await page.wait_for_timeout(1200)
                return await page.evaluate("() => document.body.innerText")

            # 1. Up to date (manifest 2.0.0 == app 2.0.0).
            text = await check_updates()
            check("up to date: latest version message",
                  "You are on the latest version (2.0.0)" in text, text[-200:])
            check("up to date: no download button",
                  "Download" not in text)

            # 2. Update available (manifest 9.9.9).
            CURRENT_MANIFEST.clear()
            CURRENT_MANIFEST.update(_manifest("9.9.9"))
            text = await check_updates()
            check("update available: version message",
                  "Version 9.9.9 is available (you have 2.0.0)" in text, text[-200:])
            dl = page.get_by_role("button", name="Download", exact=True)
            check("update available: download button shown",
                  await dl.count() == 1)

            # 3. Tampered manifest: never trusted, said plainly.
            bad = _manifest("9.9.9")
            bad["version"] = "9.9.8"  # tampered after signing
            CURRENT_MANIFEST.clear()
            CURRENT_MANIFEST.update(bad)
            text = await check_updates()
            check("tampered manifest: check failed, plainly",
                  "Update check failed" in text and "signature check" in text,
                  text[-200:])
            check("tampered manifest: no download button",
                  "Download" not in text)

            await browser.close()
    finally:
        for proc in procs:
            try:
                os.killpg(proc.pid, 15)  # SIGTERM to the whole group
            except Exception:
                try:
                    proc.terminate()
                except Exception:
                    pass
        # Give the groups a moment to die so the ports are free for
        # the next run.
        time.sleep(1)

    print()
    print("SIDECAR LOG:", os.path.join(tmpdir, "sidecar.log"))
    try:
        print(open(os.path.join(tmpdir, "sidecar.log")).read()[-3000:])
    except Exception:
        pass
    print("FETCH NOISE (tolerated, not app errors):",
          fetch_noise if fetch_noise else "none")
    print("CONSOLE/PAGE ERRORS:", errors if errors else "none")
    failed = [r for r in results if not r[1]]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    if failed or errors:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
