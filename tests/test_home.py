"""Home dashboard render test (Playwright, headless Chromium).

Starts everything itself:
  * the real sidecar on 127.0.0.1:18724 with a temp data dir seeded
    directly in SQLite (2 sessions + 4 messages + 5 tool calls +
    2 artifacts across today / yesterday / 10 days ago),
  * a valid PRO license token minted with the TEST Ed25519 keypair
    (offline_until +7 days) and stored via /license/store, so the app
    is active without any VPS,
  * the frontend built against the test sidecar, served by vite preview
    on 1424.

Covers: Home is the default view; stat cards equal the seeded DB
exactly; the tokens-per-day chart renders one bar per day; the
tokens-by-model bars match the seeded totals; recent activity lists
sessions, artifacts and tool calls; switching 7d -> 30d changes the
numbers; a second pass with a fresh empty data dir shows the honest
empty state and the Start a session button opens Sessions.
0 console errors / 0 page errors.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \\
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_home.py
"""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIDECAR_PORT = 18724
APP_PORT = 1424
SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
APP = f"http://127.0.0.1:{APP_PORT}/"
TOKEN = "test-home-sidecar-token"
sys.path.insert(0, os.path.join(ROOT, "sidecar", "tests"))
from signing_key_fixture import private_key, public_key_b64  # noqa: E402
# ^ ephemeral TEST-ONLY keypair (sidecar/tests/signing_key_fixture.py);
# set LOCALBOTZ_TEST_SIGNING_KEY_FILE to a live test gateway's PEM
# when this script must verify against that gateway instead.
TEST_PUBLIC_KEY_B64 = public_key_b64()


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
        "sub": "ws-hometest", "license_id": "lic-hometest", "plan": "pro",
        "features": ["bots", "routines", "templates", "messaging", "mcp", "skills_marketplace"],
        "limits": {"devices": 2, "bots": None, "routines": None},
        "device": device_hash, "iat": now,
        "exp": now + 30 * 86400, "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": "las-1"})


def noon(days_ago):
    now = time.localtime()
    return int(time.mktime((now.tm_year, now.tm_mon, now.tm_mday,
                            12, 0, 0, 0, 0, -1))) - days_ago * 86400


def seed_db(tmpdir):
    """Same seed as the sidecar dashboard tests: activity today,
    yesterday and 10 days ago (outside 7d, inside 30d)."""
    today, yesterday, old = noon(0), noon(1), noon(10)
    conn = sqlite3.connect(Path(tmpdir) / "localbotz.db")
    conn.execute("INSERT INTO sessions (id, title, folder, model, permission_mode, created_at, updated_at) VALUES ('ses-a', 'Alpha session', '', "
                 "'app-default', 'ask', ?, ?)", (today, today))
    conn.execute("INSERT INTO sessions (id, title, folder, model, permission_mode, created_at, updated_at) VALUES ('ses-b', 'Beta session', '', "
                 "'app-default', 'ask', ?, ?)", (yesterday, yesterday))
    conn.execute("INSERT INTO sessions (id, title, folder, model, permission_mode, created_at, updated_at) VALUES ('ses-c', 'Old session', '', "
                 "'app-default', 'ask', ?, ?)", (old, old))
    conn.executemany(
        "INSERT INTO messages (session_id, role, content, model, tokens, "
        "stopped, created_at) VALUES (?, ?, '', ?, ?, 0, ?)",
        [("ses-a", "user", "", 0, today),
         ("ses-a", "assistant", "qwen2.5:0.5b", 100, today),
         ("ses-a", "assistant", "", 50, today),
         ("ses-b", "assistant", "qwen2.5:0.5b", 200, yesterday),
         ("ses-c", "assistant", "qwen2.5:0.5b", 500, old)])
    conn.executemany(
        "INSERT INTO tool_log (session_id, run_id, tool, target, allowed, "
        "reason, duration_ms, ts) VALUES (?, ?, ?, ?, ?, '', 5, ?)",
        [("ses-a", "run-1", "read_file", "notes.txt", 1, today),
         ("ses-a", "run-1", "write_file", "out.txt", 0, today),
         ("ses-a", "run-2", "run_shell", "ls", 1, today),
         ("ses-b", "run-3", "read_file", "notes.txt", 1, yesterday),
         ("ses-c", "run-4", "read_file", "old.txt", 1, old)])
    conn.execute("INSERT INTO artifacts VALUES ('art-1', 'ses-a', "
                 "'Daily report', 'document', 'report.md', '/tmp/report.md', ?, ?)",
                 (today, today))
    conn.execute("INSERT INTO artifacts VALUES ('art-2', 'ses-c', "
                 "'Old chart', 'chart', 'chart.json', '/tmp/chart.json', ?, ?)",
                 (old, old))
    conn.commit()
    conn.close()


async def main():
    from playwright.async_api import async_playwright

    results = []
    errors = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-home-")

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

    def start_sidecar(data_dir):
        p = run([sys.executable, os.path.join(ROOT, "sidecar", "localbotz_sidecar.py"),
                 "--port", str(SIDECAR_PORT), "--host", "127.0.0.1",
                 "--data-dir", data_dir],
                env={"LOCALBOTZ_SIDECAR_TOKEN": TOKEN})
        assert wait_http(SIDECAR + "/health"), "sidecar did not come up"
        # Point the VPS at a dead local port so the heartbeat falls back
        # to the stored token offline instead of calling the real gateway.
        sidecar("PUT", "/settings", {"vps_base_url": "http://127.0.0.1:9",
                                     "vpsBaseUrl": "http://127.0.0.1:9"})
        _, device = sidecar("GET", "/device")
        status, stored = sidecar("POST", "/license/store",
                                 {"token": mint_token(device["device_hash"])})
        assert status == 200 and stored.get("ok", True), stored
        return p

    try:
        sidecar_proc = start_sidecar(tmpdir)
        seed_db(tmpdir)

        build_env = {
            "VITE_SIDECAR_URL": SIDECAR,
            "VITE_SIDECAR_TOKEN": TOKEN,
            "VITE_LICENSE_PUBLIC_KEY_B64": TEST_PUBLIC_KEY_B64,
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

            async def body_text():
                return await page.evaluate("() => document.body.innerText")

            # 1. Home is the default view, with a greeting.
            text = await body_text()
            check("home is the default view with a greeting",
                  any(g in text for g in ("Good morning", "Good afternoon", "Good evening"))
                  and "No activity yet" not in text)

            # 2. Stat cards equal the seeded DB exactly (7d range).
            def card(testid):
                return page.get_by_test_id(testid).inner_text()
            check("7d stat cards match the seeded DB",
                  (await card("stat-sessions")).startswith("Sessions\n2")
                  and (await card("stat-tokens")).startswith("Tokens\n350")
                  and (await card("stat-tools")).startswith("Tool calls\n4")
                  and (await card("stat-artifacts")).startswith("Artifacts\n1"))

            # 3. Tokens-per-day chart: one bar per day in the range.
            check("tokens chart renders 7 bars for 7d",
                  await page.get_by_test_id("tokens-bar").count() == 7)

            # 4. Tokens by model: seeded totals, unknown model labelled.
            model_text = await page.get_by_test_id("model-bars").inner_text()
            check("tokens by model matches the seeded DB",
                  "qwen2.5:0.5b" in model_text and "300 tokens" in model_text
                  and "unknown" in model_text and "50 tokens" in model_text
                  and await page.get_by_test_id("model-bar").count() == 2)

            # 5. Recent activity lists sessions, artifacts and tool calls.
            check("recent activity shows sessions, artifacts and tool calls",
                  "Alpha session" in text and "Daily report" in text
                  and "read_file notes.txt" in text)

            # 6. Switching 7d -> 30d changes the numbers (old session counts).
            await page.get_by_role("button", name="Last 30 days").click()
            await page.wait_for_timeout(1500)
            check("30d range includes the 10-day-old activity",
                  (await card("stat-sessions")).startswith("Sessions\n3")
                  and (await card("stat-tokens")).startswith("Tokens\n850")
                  and await page.get_by_test_id("tokens-bar").count() == 30)

            # 7. Empty database: honest empty state, no invented numbers.
            sidecar_proc.terminate()
            sidecar_proc.wait(timeout=10)
            empty_dir = tempfile.mkdtemp(prefix="lb-home-empty-")
            sidecar_proc = start_sidecar(empty_dir)
            await page.goto(APP, wait_until="networkidle")
            await page.wait_for_timeout(2500)
            text = await body_text()
            check("empty DB shows the honest empty state",
                  "No activity yet" in text and "No sessions yet" in text
                  and await page.get_by_test_id("home-empty").count() == 1
                  and await page.get_by_test_id("stat-sessions").count() == 0)
            await page.get_by_role("button", name="Start a session").click()
            await page.wait_for_timeout(1500)
            text = await body_text()
            check("start a session opens the Sessions view",
                  "What should we build?" in text)

            await browser.close()
    finally:
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass
        # Leave dist/ built with the production key (no test env).
        subprocess.run(["npm", "run", "build"], cwd=ROOT,
                       stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)

    real_errors = [e for e in errors if "ERR_CONNECTION_REFUSED" not in e]
    print()
    print("CONSOLE/PAGE ERRORS:", real_errors if real_errors else "none")
    passed = sum(1 for _, ok in results if ok)
    print(f"{passed}/{len(results)} checks passed")
    if passed != len(results) or real_errors:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
