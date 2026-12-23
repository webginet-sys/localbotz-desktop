"""Milestone 7 notifications UI test (Playwright, headless Chromium).

Starts everything itself:
  * the real sidecar on 127.0.0.1:18724 with a temp data dir and
    vps-url http://127.0.0.1:18099 (down — the UI falls back honestly),
  * a valid FREE license token minted with the TEST Ed25519 keypair,
  * the frontend built against the test sidecar, served by vite preview
    on 1423.

Covers, with REAL events (no demo notifications):
  * a routine run against a missing target fails -> the bell badge
    shows 1 and the panel lists "Routine failed";
  * the failed sound plays on arrival (window.__lbToneLog);
  * turning the Failed toggle OFF in Settings -> Notifications, then
    a second real failure: the entry still appears, but no new tone;
  * quiet hours covering now, toggle back ON, a third failure: the
    entry appears, still no tone;
  * Mark all read clears the badge; Clear empties the list to the
    honest "No notifications yet." state.
0 page errors; console errors only from failed fetches (license
heartbeat to the down test gateway), reported not hidden.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \\
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_notifications.py
"""

import asyncio
import datetime
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIDECAR_PORT = 18724
APP_PORT = 1423
SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
APP = f"http://127.0.0.1:{APP_PORT}/"
TOKEN = "lb-m7-test"
sys.path.insert(0, os.path.join(ROOT, "sidecar", "tests"))
from signing_key_fixture import private_key, public_key_b64  # noqa: E402
# ^ ephemeral TEST-ONLY keypair (sidecar/tests/signing_key_fixture.py);
# set LOCALBOTZ_TEST_SIGNING_KEY_FILE to a live test gateway's PEM
# when this script must verify against that gateway instead.
TEST_GATEWAY = "http://127.0.0.1:18099"
TEST_PUBKEY_B64 = public_key_b64()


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


def mint_free_token(device_hash):
    import jwt
    key = private_key()
    now = int(time.time())
    claims = {
        "sub": "ws_m7test", "license_id": "lic_m7test", "plan": "free",
        "features": ["bots", "routines", "templates"],
        "limits": {"devices": 1, "bots": 2, "routines": 1},
        "device": device_hash, "iat": now,
        "exp": now + 30 * 86400, "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": "las-1"})


def trigger_real_failure(n):
    """Create a routine against a missing session and run it now;
    the run fails for real. Returns when the notification exists."""
    status, routine = sidecar("POST", "/routines", {
        "prompt": f"Failing routine {n}", "trigger_type": "interval",
        "interval_minutes": 60, "target_type": "session",
        "target_id": "missing-session"})
    assert status == 200, routine
    status, _ = sidecar("POST", f"/routines/{routine['id']}/run")
    assert status == 202
    deadline = time.time() + 30
    while time.time() < deadline:
        status, body = sidecar("GET", "/notifications")
        assert status == 200, body
        if len(body["notifications"]) >= n:
            return routine["id"]
        time.sleep(0.3)
    raise AssertionError("notification did not appear")


async def main():
    from playwright.async_api import async_playwright

    results = []
    errors = []
    fetch_noise = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-m7-")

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
        run([sys.executable, os.path.join(ROOT, "sidecar", "localbotz_sidecar.py"),
             "--port", str(SIDECAR_PORT), "--host", "127.0.0.1",
             "--data-dir", tmpdir, "--vps-url", TEST_GATEWAY],
            env={"LOCALBOTZ_SIDECAR_TOKEN": TOKEN,
                 "LOCALBOTZ_LICENSE_PUBLIC_KEY": TEST_PUBKEY_B64})
        assert wait_http(SIDECAR + "/health"), "sidecar did not come up"

        _, device = sidecar("GET", "/device")
        status, stored = sidecar("POST", "/license/store",
                                 {"token": mint_free_token(device["device_hash"])})
        assert status == 200 and stored.get("ok", True), stored

        build_env = {
            "VITE_SIDECAR_URL": SIDECAR,
            "VITE_SIDECAR_TOKEN": TOKEN,
            "VITE_LICENSE_PUBLIC_KEY_B64": TEST_PUBKEY_B64,
        }
        subprocess.run(["npm", "run", "build"], cwd=ROOT, env={**os.environ, **build_env},
                       check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        run(["npm", "run", "preview", "--", "--port", str(APP_PORT), "--strictPort"],
            env=build_env, cwd=ROOT)
        assert wait_http(APP), "vite preview did not come up"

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

            await page.goto(APP, wait_until="networkidle")
            await page.wait_for_timeout(2500)

            bell = page.locator('button[aria-label="Notifications"]')
            check("bell renders in the title bar", await bell.count() == 1)
            check("bell has no badge before any event",
                  await bell.locator("span").count() == 0)
            await bell.click()
            await page.wait_for_timeout(600)
            check("empty state is honest",
                  await page.locator("text=No notifications yet.").count() == 1)
            await bell.click()
            await page.wait_for_timeout(300)

            # -- real failure 1: toggle ON -> entry + sound -----------
            rid1 = trigger_real_failure(1)
            await bell.click()  # refresh on open: plays the new tone
            await page.wait_for_timeout(800)
            text = await page.evaluate("() => document.body.innerText")
            check("panel lists the failed routine", "Failing routine 1" in text)
            tones = await page.evaluate("() => window.__lbToneLog || []")
            check("failed sound played (toggle on)",
                  tones.count("routine_failed") >= 1, str(tones))
            badge = await bell.locator("span").inner_text()
            check("badge shows unread count 1", badge.strip() == "1", badge)
            await bell.click()
            await page.wait_for_timeout(300)
            # Free plan allows 1 routine: remove it before the next.
            status, _ = sidecar("DELETE", f"/routines/{rid1}")
            assert status == 200

            # -- toggle OFF: entry still appears, no new tone ---------
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.locator("main >> button:text-is('Notifications')").click()
            await page.wait_for_timeout(800)
            failed_switch = page.get_by_role("switch", name="Failed", exact=True)
            check("Failed toggle starts on",
                  await failed_switch.get_attribute("aria-checked") == "true")
            await failed_switch.click()
            await page.wait_for_timeout(800)
            check("Failed toggle turns off",
                  await failed_switch.get_attribute("aria-checked") == "false")

            rid2 = trigger_real_failure(2)
            await bell.click()
            await page.wait_for_timeout(800)
            tones = await page.evaluate("() => window.__lbToneLog || []")
            check("no new failed sound with toggle off",
                  tones.count("routine_failed") == 1, str(tones))
            text = await page.evaluate("() => document.body.innerText")
            check("entry still recorded with toggle off",
                  text.count("target session not found") >= 2)
            await bell.click()
            await page.wait_for_timeout(300)
            status, _ = sidecar("DELETE", f"/routines/{rid2}")
            assert status == 200

            # -- quiet hours covering now, toggle back ON: no tone ----
            now = datetime.datetime.now()
            qh_from = (now - datetime.timedelta(hours=1)).strftime("%H:%M")
            qh_to = (now + datetime.timedelta(hours=1)).strftime("%H:%M")
            _, saved = sidecar("GET", "/settings")
            notifs = dict(saved.get("notifications") or {})
            notifs["failed"] = True
            status, _ = sidecar("PUT", "/settings", {
                "notifications": notifs,
                "quietHoursEnabled": True,
                "quietHoursFrom": qh_from, "quietHoursTo": qh_to})
            assert status == 200
            await page.reload(wait_until="networkidle")
            await page.wait_for_timeout(2000)
            rid3 = trigger_real_failure(3)
            await bell.click()
            await page.wait_for_timeout(800)
            tones = await page.evaluate("() => window.__lbToneLog || []")
            check("no sound during quiet hours",
                  tones == [], str(tones))
            text = await page.evaluate("() => document.body.innerText")
            check("entry still recorded during quiet hours",
                  text.count("target session not found") >= 3)
            status, _ = sidecar("DELETE", f"/routines/{rid3}")
            assert status == 200

            # -- mark all read clears the badge; clear empties --------
            await page.get_by_role("button", name="Mark all read").click()
            await page.wait_for_timeout(800)
            badge = await page.evaluate(
                "() => document.querySelector('[aria-label=\"Notifications\"] span')")
            check("badge clears after mark all read", badge is None)
            await page.get_by_role("button", name="Clear").click()
            await page.wait_for_timeout(800)
            check("clear shows the honest empty state",
                  await page.locator("text=No notifications yet.").count() == 1)

            await browser.close()
    finally:
        for proc in procs:
            try:
                proc.terminate()
            except Exception:
                pass

    print()
    print("FETCH NOISE (tolerated, not app errors):",
          fetch_noise if fetch_noise else "none")
    print("CONSOLE/PAGE ERRORS:", errors if errors else "none")
    failed = [r for r in results if not r[1]]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    if failed or errors:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
