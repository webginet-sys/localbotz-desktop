"""Milestone 7 themes test (Playwright, headless Chromium).

Starts everything itself (same harness as tests/test_library.py):
  * the real sidecar on 127.0.0.1:18724 with a temp data dir,
  * a valid FREE license token minted with the TEST Ed25519 keypair,
    stored via /license/store,
  * the frontend built against the test sidecar, served from a COPY
    of dist/ by a plain static server on 1423. (A copy, not vite
    preview: sibling M7 workers rebuild dist/ concurrently, and
    preview serves dist from disk, so another worker's rebuild would
    swap the bundle — and its baked sidecar URL — under this test.
    That is what the first version of this test tripped over: a
    reload fetched settings from another worker's sidecar and the
    theme "reverted". The app itself loads stored settings fine.)

Covers: every named theme (Default, Paper, Slate, Grove, Dusk,
Solarized, Midnight) in both light and dark actually changes the
computed styles of the app (body, app shell, cards); body text,
muted text and accent-on-soft all stay WCAG AA (>= 4.5:1) in every
theme/mode, computed from real computed styles; the theme persists
across reload (sidecar settings) and switching back to Default
restores the Default palette; VS Code theme import (file picker)
applies a Custom theme, persists, rejects a file with no colours,
and Clear returns to Default; accent + density still apply.
0 page errors; console errors only from failed fetches (license
heartbeat to the down test gateway), reported not hidden.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \\
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_themes.py
"""

import asyncio
import json
import os
import re
import shutil
import signal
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
TOKEN = "lb-m7-themes-test"
sys.path.insert(0, os.path.join(ROOT, "sidecar", "tests"))
from signing_key_fixture import private_key, public_key_b64  # noqa: E402
# ^ ephemeral TEST-ONLY keypair (sidecar/tests/signing_key_fixture.py);
# set LOCALBOTZ_TEST_SIGNING_KEY_FILE to a live test gateway's PEM
# when this script must verify against that gateway instead.
TEST_GATEWAY = "http://127.0.0.1:18099"
TEST_PUBKEY_B64 = public_key_b64()
THEMES = ["Default", "Paper", "Slate", "Grove", "Dusk", "Solarized", "Midnight"]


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


def parse_rgb(s):
    m = re.match(r"rgba?\((\d+),\s*(\d+),\s*(\d+)", s or "")
    if not m:
        raise ValueError(f"not an rgb() colour: {s!r}")
    return tuple(int(x) for x in m.groups())


def rel_lum(rgb):
    def f(c):
        c /= 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (f(c) for c in rgb)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a, b):
    la, lb = rel_lum(parse_rgb(a)), rel_lum(parse_rgb(b))
    hi, lo = max(la, lb), min(la, lb)
    return (hi + 0.05) / (lo + 0.05)


async def main():
    from playwright.async_api import async_playwright

    results = []
    errors = []
    fetch_noise = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-m7-themes-")

    def check(name, ok, detail=""):
        results.append((name, ok))
        print(("PASS " if ok else "FAIL ") + name + (f" — {detail}" if detail else ""))

    def run(cmd, env=None, cwd=None):
        merged = dict(os.environ)
        if env:
            merged.update(env)
        # New session so cleanup can kill the whole process group:
        # `npm run preview` leaves its vite child behind on SIGTERM
        # to npm alone, and orphaned previews then squat the port.
        p = subprocess.Popen(cmd, env=merged, cwd=cwd,
                             stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                             start_new_session=True)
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
        # Build, then serve a private copy of dist (see docstring).
        # Retry the build if a concurrent worker's rebuild slipped in
        # between our build and the copy — the copy must contain this
        # run's baked sidecar URL.
        app_dir = os.path.join(tmpdir, "app")
        baked = False
        for _ in range(3):
            subprocess.run(["npm", "run", "build"], cwd=ROOT, env={**os.environ, **build_env},
                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            shutil.rmtree(app_dir, ignore_errors=True)
            shutil.copytree(os.path.join(ROOT, "dist"), app_dir)
            for dirpath, _, files in os.walk(app_dir):
                for f in files:
                    if f.endswith(".js"):
                        with open(os.path.join(dirpath, f), errors="ignore") as fh:
                            if SIDECAR in fh.read():
                                baked = True
            if baked:
                break
        assert baked, "built bundle never contained this run's sidecar URL"
        run([sys.executable, "-m", "http.server", str(APP_PORT),
             "--directory", app_dir, "--bind", "127.0.0.1"])
        assert wait_http(APP), "static server did not come up"

        async with async_playwright() as p:
            browser = await p.chromium.launch()
            page = await browser.new_page(viewport={"width": 1440, "height": 900})

            def on_console(m):
                if m.type != "error":
                    return
                text = m.text
                if ("Failed to fetch" in text or "validate" in text
                        or "NetworkError" in text
                        or text.startswith("Failed to load resource")):
                    fetch_noise.append(text)
                else:
                    errors.append(f"console.error: {text}")

            page.on("console", on_console)
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))

            await page.goto(APP, wait_until="networkidle")
            await page.wait_for_timeout(2500)
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="Appearance", exact=True).first.click()
            await page.wait_for_timeout(800)
            h1 = await page.evaluate("() => document.querySelector('h1')?.textContent || ''")
            check("appearance page renders", h1.strip() == "Appearance", h1)

            async def styles():
                return await page.evaluate("""() => {
                  const cs = getComputedStyle(document.body);
                  const root = document.documentElement;
                  const rootCs = getComputedStyle(root);
                  const card = document.querySelector('.card');
                  const sub = document.querySelector('.page-sub');
                  const railBtn = document.querySelector('.rail-btn.active');
                  const rail = document.querySelector('#root aside');
                  const app = document.querySelector('#root > div');
                  const varOf = (n) => rootCs.getPropertyValue(n).trim();
                  return {
                    theme: root.dataset.appearanceTheme,
                    dark: root.classList.contains('dark'),
                    bodyBg: cs.backgroundColor, bodyColor: cs.color,
                    cardBg: card ? getComputedStyle(card).backgroundColor : '',
                    subColor: sub ? getComputedStyle(sub).color : '',
                    pillBg: railBtn ? getComputedStyle(railBtn).backgroundColor : '',
                    pillColor: railBtn ? getComputedStyle(railBtn).color : '',
                    railBg: rail ? getComputedStyle(rail).backgroundColor : '',
                    appBg: app ? getComputedStyle(app).backgroundColor : '',
                    accent: varOf('--accent'), density: varOf('--density'),
                  };
                }""")

            async def set_mode(mode):
                selects = await page.query_selector_all("select")
                for sel in selects:
                    opts = await sel.query_selector_all("option")
                    values = [await o.get_attribute("value") for o in opts]
                    if "system" in values:
                        await sel.select_option(mode)
                        return True
                return False

            async def set_theme(name):
                await page.get_by_role("button", name=name, exact=True).first.click()
                await page.wait_for_timeout(400)

            # ---- every theme x mode: visible change + AA contrast
            seen_light, seen_dark = {}, {}
            for mode in ["light", "dark"]:
                assert await set_mode(mode), f"no light/dark select in {mode}"
                await page.wait_for_timeout(400)
                for theme in THEMES:
                    await set_theme(theme)
                    s = await styles()
                    ok_theme = s["theme"] == theme
                    bg_key = s["bodyBg"]
                    (seen_light if mode == "light" else seen_dark)[theme] = bg_key
                    c_text_bg = contrast(s["bodyColor"], s["bodyBg"])
                    c_text_card = contrast(s["bodyColor"], s["cardBg"]) if s["cardBg"] else 0
                    c_muted = contrast(s["subColor"], s["bodyBg"]) if s["subColor"] else 0
                    c_accent = contrast(s["pillColor"], s["pillBg"]) if s["pillBg"] else 0
                    check(f"{theme}/{mode}: applies (dataset + body bg {bg_key})",
                          ok_theme and s["appBg"] == s["bodyBg"],
                          f"dataset={s['theme']} appBg={s['appBg']}")
                    check(f"{theme}/{mode}: body text AA ({c_text_bg:.2f})", c_text_bg >= 4.5)
                    check(f"{theme}/{mode}: text on card AA ({c_text_card:.2f})",
                          c_text_card >= 4.5)
                    check(f"{theme}/{mode}: muted text AA ({c_muted:.2f})", c_muted >= 4.5)
                    check(f"{theme}/{mode}: accent on soft AA ({c_accent:.2f})",
                          c_accent >= 4.5)
                    check(f"{theme}/{mode}: rail recolours (rail {s['railBg']})",
                          s["railBg"] == s["cardBg"] and s["railBg"] != "",
                          f"rail={s['railBg']} card={s['cardBg']}")
            check("themes differ from each other (light)",
                  len(set(seen_light.values())) == len(THEMES), str(seen_light))
            check("themes differ from each other (dark)",
                  len(set(seen_dark.values())) == len(THEMES), str(seen_dark))

            # ---- accent + density still apply
            await set_mode("light")
            await set_theme("Default")
            await page.get_by_role("button", name="Accent #0891b2",
                                   exact=True).first.click()
            await page.wait_for_timeout(400)
            s = await styles()
            check("accent swatch still applies", s["accent"] == "#0891b2", s["accent"])
            selects = await page.query_selector_all("select")
            for sel in selects:
                opts = await sel.query_selector_all("option")
                values = [await o.get_attribute("value") for o in opts]
                if "compact" in values:
                    await sel.select_option("compact")
                    break
            await page.wait_for_timeout(400)
            s = await styles()
            check("density still applies", s["density"] == "0.85", s["density"])

            # ---- persistence across reload, then back to Default
            await set_theme("Grove")
            await set_mode("dark")
            await page.wait_for_timeout(400)
            before = await styles()
            await page.reload(wait_until="networkidle")
            await page.wait_for_timeout(2500)
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="Appearance", exact=True).first.click()
            await page.wait_for_timeout(800)
            after = await styles()
            check("theme persists across reload (Grove/dark)",
                  after["theme"] == "Grove" and after["dark"]
                  and after["bodyBg"] == before["bodyBg"],
                  f"before={before['bodyBg']} after={after['bodyBg']} theme={after['theme']}")
            _, saved = sidecar("GET", "/settings")
            check("sidecar stored Grove/dark",
                  saved.get("appearanceTheme") == "Grove" and saved.get("theme") == "dark",
                  str({k: saved.get(k) for k in ("appearanceTheme", "theme")}))
            await set_theme("Default")
            await set_mode("light")
            await page.wait_for_timeout(400)
            s = await styles()
            check("back to Default light", s["theme"] == "Default" and not s["dark"]
                  and s["bodyBg"] == seen_light["Default"], s["bodyBg"])

            # ---- VS Code theme import
            vscode = {
                "name": "Test Night",
                "type": "dark",
                "colors": {
                    "editor.background": "#1a1b26",
                    "editor.foreground": "#c0caf5",
                    "sideBar.background": "#16161e",
                    "sideBar.foreground": "#a9b1d6",
                    "editorGroup.border": "#2a2e3f",
                    "list.hoverBackground": "#292e42",
                },
            }
            theme_file = os.path.join(tmpdir, "test-night.json")
            with open(theme_file, "w") as f:
                json.dump(vscode, f)
            await page.set_input_files("input[type=file]", theme_file)
            await page.wait_for_timeout(800)
            s = await styles()
            check("VS Code import applies Custom theme",
                  s["theme"] == "Custom" and s["bodyBg"] == "rgb(26, 27, 38)" and s["dark"],
                  f"theme={s['theme']} bg={s['bodyBg']} dark={s['dark']}")
            text = await page.evaluate("() => document.body.innerText")
            check("Custom chip shows imported name", "Custom: Test Night" in text)
            await page.reload(wait_until="networkidle")
            await page.wait_for_timeout(2500)
            s = await styles()
            check("Custom theme persists across reload",
                  s["theme"] == "Custom" and s["bodyBg"] == "rgb(26, 27, 38)",
                  f"theme={s['theme']} bg={s['bodyBg']}")
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="Appearance", exact=True).first.click()
            await page.wait_for_timeout(800)
            bad_file = os.path.join(tmpdir, "bad.json")
            with open(bad_file, "w") as f:
                json.dump({"name": "No colours here"}, f)
            await page.set_input_files("input[type=file]", bad_file)
            await page.wait_for_timeout(800)
            text = await page.evaluate("() => document.body.innerText")
            check("import without colours shows an honest error",
                  "No workbench colours found" in text)
            s = await styles()
            check("failed import leaves Custom theme in place",
                  s["theme"] == "Custom" and s["bodyBg"] == "rgb(26, 27, 38)")
            await page.get_by_role("button", name="Clear custom theme",
                                   exact=True).first.click()
            await page.wait_for_timeout(600)
            s = await styles()
            # Clearing keeps the current Light/Dark mode (the import
            # had set Dark); only the palette returns to Default.
            check("clear custom theme returns to Default",
                  s["theme"] == "Default" and s["bodyBg"] == seen_dark["Default"],
                  f"theme={s['theme']} bg={s['bodyBg']}")

            await browser.close()

    finally:
        for proc in procs:
            try:
                os.killpg(os.getpgid(proc.pid), signal.SIGTERM)
            except Exception:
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
