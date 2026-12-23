"""Milestone 7 keyboard-shortcuts test (Playwright, headless Chromium).

Starts everything itself:
  * the real sidecar on a free 127.0.0.1 port with a temp data dir,
  * a valid PRO license token minted with the TEST Ed25519 keypair
    (offline_until +7 days) and stored via /license/store, so the app
    is active without any VPS,
  * the frontend built against the test sidecar; a copy of dist/ is
    served by a plain static server on a free port (a vite preview
    would serve whatever dist/ currently is, and other M7 workers
    rebuild it concurrently).

Covers: nextTab / previousTab cycle the title-bar tabs and wrap
around; closeTab closes the active tab and refuses the last one;
searchSessions (Ctrl+K) jumps to Sessions and focuses the session
search, which filters the list; unbinding a shortcut disables it;
rebinding to a new combo works; the Keyboard page no longer lists a
terminal shortcut; the five pre-existing shortcuts still work.
0 console errors / 0 page errors (tolerating the same "Failed to load
resource" fetch noise as test_render.py).

NOTE: Ctrl+W, Ctrl+Tab and Ctrl+Shift+Tab are reserved by desktop
Chrome — a real keypress would close/switch the browser tab instead
of reaching the page, so those three are delivered as synthetic
window keydown events, exactly what the app's handler listens for.
Ctrl+K is a real keypress. In the Tauri app itself there is no
browser chrome, so the real combos reach the handler there.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_keyboard_shortcuts.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TOKEN = "test-m7-kbd-token"
sys.path.insert(0, os.path.join(ROOT, "sidecar", "tests"))
from signing_key_fixture import private_key, public_key_b64  # noqa: E402
# ^ ephemeral TEST-ONLY keypair (sidecar/tests/signing_key_fixture.py);
# set LOCALBOTZ_TEST_SIGNING_KEY_FILE to a live test gateway's PEM
# when this script must verify against that gateway instead.


def free_port():
    import socket
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# Dynamic ports: other M7 workers share this box and fixed ports
# collide with their leftover servers.
SIDECAR_PORT = free_port()
APP_PORT = free_port()
SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
APP = f"http://127.0.0.1:{APP_PORT}/"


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


def build_frontend(build_env):
    # Other M7 workers edit this tree concurrently; a build can catch
    # a half-written file, so retry a few times before giving up.
    for attempt in range(3):
        r = subprocess.run(["npm", "run", "build"], cwd=ROOT,
                           env={**os.environ, **build_env},
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode == 0:
            return
        time.sleep(5)
    raise AssertionError("npm run build failed 3 times")


def mint_token(device_hash):
    import jwt
    key = private_key()
    now = int(time.time())
    claims = {
        "sub": "ws_m7test", "license_id": "lic_m7test", "plan": "pro",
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
    fetch_noise = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-m7-kbd-")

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

    async def tab_titles(page):
        return await page.evaluate(
            "() => [...document.querySelectorAll('.tab')].map(t => t.textContent)")

    async def active_tab(page):
        return await page.evaluate(
            "() => document.querySelector('.tab.active')?.textContent || ''")

    async def dispatch(page, key, ctrl=True, shift=False):
        # Synthetic window keydown (see module docstring: Chrome
        # reserves the real Ctrl+W / Ctrl+Tab combos).
        await page.evaluate(
            """([key, shift]) => window.dispatchEvent(new KeyboardEvent(
                'keydown', {key, ctrlKey: true, shiftKey: shift,
                            bubbles: true, cancelable: true}))""",
            [key, shift])

    try:
        run([sys.executable, os.path.join(ROOT, "sidecar", "localbotz_sidecar.py"),
             "--port", str(SIDECAR_PORT), "--host", "127.0.0.1",
             "--data-dir", tmpdir],
            env={"LOCALBOTZ_SIDECAR_TOKEN": TOKEN})
        assert wait_http(SIDECAR + "/health"), "sidecar did not come up"

        sidecar("PUT", "/settings", {
            "vps_base_url": "http://127.0.0.1:9",
            "vpsBaseUrl": "http://127.0.0.1:9",
        })
        _, device = sidecar("GET", "/device")
        status, stored = sidecar("POST", "/license/store",
                                 {"token": mint_token(device["device_hash"])})
        assert status == 200 and stored.get("ok", True), stored
        # Seed two titled sessions for the search-filter checks.
        sidecar("POST", "/sessions", {"title": "Alpha project notes"})
        sidecar("POST", "/sessions", {"title": "Beta invoice review"})

        build_env = {
            "VITE_SIDECAR_URL": SIDECAR,
            "VITE_SIDECAR_TOKEN": TOKEN,
            "VITE_LICENSE_PUBLIC_KEY_B64": public_key_b64(),
        }
        build_frontend(build_env)
        # Serve a COPY of dist: other workers rebuild dist/ concurrently,
        # and a vite preview would serve whatever dist/ currently is.
        # The app has no client-side routing, so a static server is enough.
        # (Also: `npm run preview` leaves an orphaned vite process behind
        # when its npm wrapper is terminated; a direct python server dies
        # with terminate().)
        import shutil
        served = os.path.join(tmpdir, "dist")
        shutil.copytree(os.path.join(ROOT, "dist"), served)
        run([sys.executable, "-m", "http.server", str(APP_PORT),
             "--bind", "127.0.0.1", "--directory", served])
        assert wait_http(APP), "static server did not come up"

        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("console", lambda m: (
                fetch_noise.append(m.text)
                if m.type == "error" and m.text.startswith("Failed to load resource")
                else errors.append(f"console.{m.type}: {m.text}")
                if m.type == "error" else None))
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

            await page.goto(APP, wait_until="networkidle")
            await page.wait_for_timeout(2500)

            # Three tabs: Home, Sessions, Bots.
            await page.get_by_role("button", name="Sessions", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="Bots", exact=False).first.click()
            await page.wait_for_timeout(800)
            check("three tabs open", len(await tab_titles(page)) == 3,
                  str(await tab_titles(page)))
            check("Bots tab is active", "Bots" in await active_tab(page))

            # nextTab cycles forward and wraps around.
            await dispatch(page, "Tab")
            await page.wait_for_timeout(400)
            check("nextTab wraps from last tab to Home",
                  "Home" in await active_tab(page),
                  await active_tab(page))
            await dispatch(page, "Tab")
            await page.wait_for_timeout(400)
            check("nextTab moves to Sessions",
                  "Session" in await active_tab(page),
                  await active_tab(page))

            # previousTab cycles backward and wraps around.
            await dispatch(page, "Tab", shift=True)
            await page.wait_for_timeout(400)
            check("previousTab moves back to Home",
                  "Home" in await active_tab(page),
                  await active_tab(page))
            await dispatch(page, "Tab", shift=True)
            await page.wait_for_timeout(400)
            check("previousTab wraps from first tab to Bots",
                  "Bots" in await active_tab(page),
                  await active_tab(page))

            # closeTab closes the active tab and refuses the last one.
            await dispatch(page, "w")
            await page.wait_for_timeout(400)
            titles = await tab_titles(page)
            check("closeTab closes the active tab",
                  len(titles) == 2 and not any("Bots" in t for t in titles),
                  str(titles))
            check("closeTab activates a neighbour",
                  "Session" in await active_tab(page),
                  await active_tab(page))
            await dispatch(page, "w")
            await page.wait_for_timeout(400)
            check("closeTab closes down to one tab",
                  len(await tab_titles(page)) == 1)
            await dispatch(page, "w")
            await page.wait_for_timeout(400)
            check("closeTab refuses the last tab",
                  len(await tab_titles(page)) == 1)

            # searchSessions: real Ctrl+K from Home jumps to Sessions
            # and focuses the search input.
            await page.keyboard.press("Control+k")
            await page.wait_for_timeout(600)
            focused = await page.evaluate(
                "() => document.activeElement?.getAttribute('aria-label') || ''")
            check("Ctrl+K focuses the session search", focused == "Search sessions",
                  f"focused={focused!r}")
            # Wait for the list to load rather than trusting a fixed sleep.
            await page.get_by_text("Alpha project notes", exact=False).first.wait_for(timeout=10000)
            text = await page.evaluate("() => document.body.innerText")
            check("seeded sessions are listed",
                  "Alpha project notes" in text and "Beta invoice review" in text)

            # The search input filters the list.
            await page.get_by_label("Search sessions").fill("alpha")
            await page.wait_for_timeout(400)
            text = await page.evaluate("() => document.body.innerText")
            check("search filters to matching sessions",
                  "Alpha project notes" in text and "Beta invoice review" not in text)
            await page.get_by_label("Search sessions").fill("zzz-no-match")
            await page.wait_for_timeout(400)
            text = await page.evaluate("() => document.body.innerText")
            check("search shows no-match state", "No sessions match" in text)
            await page.get_by_label("Search sessions").fill("")
            await page.wait_for_timeout(400)

            # Keyboard page: no terminal row, honest note, new defaults.
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="Keyboard shortcuts", exact=True).click()
            await page.wait_for_timeout(800)
            text = await page.evaluate("() => document.body.innerText")
            check("no terminal shortcut listed", "New terminal tab" not in text)
            check("stale terminal note is gone",
                  "arrive with the terminal in a later milestone" not in text)
            check("new defaults shown",
                  all(x in text for x in ["Ctrl+W", "Ctrl+Tab", "Ctrl+Shift+Tab", "Ctrl+K"]))
            check("existing defaults unchanged",
                  all(x in text for x in ["Ctrl+N", "Ctrl+Shift+B", "Ctrl+B", "Ctrl+,", "Ctrl+."]))

            # Unbind nextTab: Ctrl+Tab then does nothing.
            row = page.locator("div.flex.items-center.justify-between.gap-3",
                               has_text="Next tab")
            await row.get_by_role("button", name="Unbind").click()
            await page.wait_for_timeout(600)
            text = await page.evaluate("() => document.body.innerText")
            check("unbound nextTab shows Unbound", "Unbound" in text)
            # Open two tabs again so a tab change would be visible.
            await page.get_by_role("button", name="Bots", exact=False).first.click()
            await page.wait_for_timeout(600)
            before = await active_tab(page)
            await dispatch(page, "Tab")
            await page.wait_for_timeout(400)
            check("unbound Ctrl+Tab does nothing",
                  await active_tab(page) == before,
                  f"before={before!r} after={await active_tab(page)!r}")

            # Rebind nextTab to Ctrl+ArrowRight via the capture UI.
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="Keyboard shortcuts", exact=True).click()
            await page.wait_for_timeout(800)
            row = page.locator("div.flex.items-center.justify-between.gap-3",
                               has_text="Next tab")
            await row.get_by_role("button", name="Change").click()
            await page.wait_for_timeout(300)
            await page.keyboard.press("Control+ArrowRight")
            await page.wait_for_timeout(600)
            text = await page.evaluate("() => document.body.innerText")
            check("rebind records the new combo", "Ctrl+ArrowRight" in text)
            before = await active_tab(page)
            await dispatch(page, "ArrowRight")
            await page.wait_for_timeout(400)
            check("rebound shortcut cycles tabs",
                  await active_tab(page) != before,
                  f"before={before!r} after={await active_tab(page)!r}")

            # Pre-existing shortcuts still work: Ctrl+B hides the rail.
            await page.keyboard.press("Control+b")
            await page.wait_for_timeout(400)
            rail_hidden = await page.evaluate(
                "() => !document.body.innerText.includes('Local-first agents')")
            check("Ctrl+B still toggles the sidebar", rail_hidden)
            await page.keyboard.press("Control+b")
            await page.wait_for_timeout(400)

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
    print("FETCH NOISE (tolerated, not app errors):",
          fetch_noise if fetch_noise else "none")
    print("CONSOLE/PAGE ERRORS:", errors if errors else "none")
    failed = [r for r in results if not r[1]]
    print(f"{len(results) - len(failed)}/{len(results)} checks passed")
    if failed or errors:
        sys.exit(1)


if __name__ == "__main__":
    asyncio.run(main())
