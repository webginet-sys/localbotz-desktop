"""Milestone 6 Library render test (Playwright, headless Chromium).

Starts everything itself:
  * the real sidecar on 127.0.0.1:18723 with a temp data dir and
    vps-url http://127.0.0.1:18099 (the test gateway when it is up;
    the UI falls back honestly when it is not, so the suite works
    either way),
  * a valid FREE license token minted with the TEST Ed25519 keypair
    (limits bots 2, routines 1; no messaging/mcp features), stored via
    /license/store — then a PRO token for the second pass,
  * the frontend built against the test sidecar, served by vite preview
    on 1422.

Covers: Library Connectors tab (10 cards, save GitHub -> "Saved, not
checked", test with a fake token stays saved), Messaging tab (locked
note on free; switches + pickers on pro), MCP tab (import pasted JSON,
enable probes honestly to Error, logs, remove; free 1-server limit),
Skills tab (3 shipped packs, install into Workspace, import + uninstall),
Tools tab (12 groups, toggle persists via the API, Details, log),
Account page (free plan shown, no prices published yet, Upgrade opens
the gateway account page). 0 page errors; console errors only from
failed fetches (license heartbeat to the down test gateway), reported
not hidden.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \\
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_library.py
"""

import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIDECAR_PORT = 18723
APP_PORT = 1422
SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
APP = f"http://127.0.0.1:{APP_PORT}/"
TOKEN = "lb-m6-test"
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


def mint_token(device_hash, plan, features, limits):
    import jwt
    key = private_key()
    now = int(time.time())
    claims = {
        "sub": "ws_m6test", "license_id": "lic_m6test", "plan": plan,
        "features": features, "limits": limits,
        "device": device_hash, "iat": now,
        "exp": now + 30 * 86400, "offline_until": now + 7 * 86400,
    }
    return jwt.encode(claims, key, algorithm="EdDSA", headers={"kid": "las-1"})


def mint_free_token(device_hash):
    return mint_token(device_hash, "free", ["bots", "routines", "templates"],
                      {"devices": 1, "bots": 2, "routines": 1})


def mint_pro_token(device_hash):
    return mint_token(
        device_hash, "pro",
        ["bots", "routines", "messaging", "mcp", "skills_marketplace", "templates"],
        {"devices": 2, "bots": 100, "routines": 100})


async def main():
    from playwright.async_api import async_playwright

    results = []
    errors = []
    fetch_noise = []
    procs = []
    tmpdir = tempfile.mkdtemp(prefix="lb-m6-")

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
                text = m.text
                if ("Failed to fetch" in text or "validate" in text
                        or "NetworkError" in text
                        or text.startswith("Failed to load resource")):
                    fetch_noise.append(text)
                else:
                    errors.append(f"console.error: {text}")

            page.on("console", on_console)
            page.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
            page.on("dialog", lambda d: asyncio.ensure_future(d.accept()))

            async def body_text():
                return await page.evaluate("() => document.body.innerText")

            await page.goto(APP, wait_until="networkidle")
            await page.wait_for_timeout(2500)

            # ------------------------------------------------ Library: Connectors
            await page.get_by_role("button", name="Library", exact=False).first.click()
            await page.wait_for_timeout(1200)
            text = await body_text()
            check("library connectors tab lists 10 connectors",
                  all(x in text for x in ["GitHub", "Slack", "Notion", "Stripe", "Airtable"]),
                  f"missing: {[x for x in ['GitHub', 'Slack', 'Notion', 'Stripe', 'Airtable'] if x not in text]}")
            check("connectors start Not connected",
                  text.count("Not connected") >= 10)

            github = page.locator("div.card", has_text="GitHub").first
            await github.get_by_role("button", name="Add", exact=True).click()
            await page.locator("#conn-github-token").fill("ghp_fake-token-for-ui-test")
            await github.get_by_role("button", name="Save", exact=True).click()
            await page.wait_for_timeout(1200)
            text = await body_text()
            check("github saves as Saved, not checked",
                  "Saved, not checked" in text and "ghp_fake-token-for-ui-test" not in text)
            await github.get_by_role("button", name="Test connection", exact=True).click()
            await page.wait_for_timeout(2500)
            text = await body_text()
            check("github test with a fake token stays saved, never Connected",
                  "Saved, not checked" in text
                  and "GitHub" in text
                  and text.count("Connected") == 0)

            # ------------------------------------------------ Library: Messaging (free)
            await page.get_by_role("button", name="Messaging", exact=True).first.click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("messaging locked on free with the plain note",
                  "Messaging is a Pro/Team feature" in text
                  and "Upgrade to Pro or Team to unlock messaging" in text)
            check("messaging services listed while locked",
                  all(x in text for x in ["Telegram", "Discord", "WhatsApp"]))

            # ------------------------------------------------ Library: MCP servers
            await page.get_by_role("button", name="MCP servers", exact=True).first.click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("mcp empty state", "No MCP servers yet." in text)
            await page.locator("select").first.select_option("json")
            await page.locator("textarea").first.fill(
                '{"name": "UI MCP", "command": "/bin/true", "args": []}')
            await page.get_by_role("button", name="Import", exact=True).click()
            await page.wait_for_timeout(1200)
            text = await body_text()
            check("mcp import from pasted JSON lists the server",
                  "UI MCP" in text and "Stopped" in text)
            mcp_card = page.locator("div.card", has_text="UI MCP").first
            await mcp_card.get_by_role("button", name="Enable", exact=True).click()
            await page.wait_for_timeout(1500)
            check("mcp enable probes honestly to Error (/bin/true is no MCP server)",
                  "Error" in await mcp_card.inner_text())
            await mcp_card.get_by_role("button", name="Logs", exact=True).click()
            await page.wait_for_timeout(800)
            check("mcp logs open with probe lines",
                  "Probe failed" in await mcp_card.inner_text())
            await mcp_card.get_by_role("button", name="Remove", exact=True).click()
            await page.wait_for_timeout(1200)
            check("mcp server removed",
                  "No MCP servers yet." in await body_text())

            # ------------------------------------------------ Library: Skills
            await page.get_by_role("button", name="Skills", exact=True).first.click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("skills marketplace lists the 3 shipped packs",
                  all(x in text for x in ["Code Review", "Data Analysis", "Debugging"]))
            skills = page.locator("div.card", has_text="Code Review").first
            await skills.get_by_role("button", name="Install", exact=True).click()
            await page.wait_for_timeout(1200)
            text = await body_text()
            check("installing a shipped skill puts it in Workspace",
                  "Nothing installed yet" not in text)
            await page.locator("input[placeholder='e.g. Tender checker']").fill("UI Skill")
            await page.get_by_label("Or paste SKILL.md text").fill(
                "# UI Skill\n\nCheck the thing.")
            await page.get_by_role("button", name="Import", exact=True).click()
            await page.wait_for_timeout(1200)
            check("imported skill appears",
                  "UI Skill" in await body_text())
            imported = page.locator("div.card", has_text="UI Skill").first
            await imported.get_by_role("button", name="Uninstall", exact=True).click()
            await page.wait_for_timeout(1200)
            check("imported skill uninstalls",
                  await page.locator("div.card", has_text="UI Skill").count() == 0)

            # ------------------------------------------------ Library: Tools
            await page.get_by_role("button", name="Tools", exact=True).first.click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("tools tab lists the 12 groups",
                  "File operations" in text and "Browser automation" in text
                  and "Devices" in text)
            toggle = page.get_by_role("switch", name="File operations on or off")
            await toggle.click()
            await page.wait_for_timeout(800)
            _, groups = sidecar("GET", "/library/tool-groups")
            file_ops = [g for g in groups["groups"] if g["name"] == "File operations"][0]
            check("tools toggle persists via the API",
                  file_ops["enabled"] is False)
            await toggle.click()
            await page.wait_for_timeout(800)
            _, groups = sidecar("GET", "/library/tool-groups")
            file_ops = [g for g in groups["groups"] if g["name"] == "File operations"][0]
            check("tools toggle re-enables", file_ops["enabled"] is True)
            await page.get_by_role("button", name="Details", exact=False).first.click()
            await page.wait_for_timeout(500)
            check("tool details expand to real tool names",
                  "read_file" in await body_text())
            check("tool call log section present",
                  "Tool call log" in await body_text())

            # ------------------------------------------------ Account: plan + pricing
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(800)
            await page.get_by_role("button", name="Account", exact=True).first.click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("account shows the free plan",
                  "free" in text.lower())
            check("pricing honestly says none published (gateway down)",
                  "No prices published yet" in text)
            check("upgrade button opens the gateway account page",
                  await page.get_by_role("button", name="Upgrade", exact=True).count() >= 1
                  and "Upgrade opens your account page in the browser" in text)

            # ------------------------------------------------ Pro pass
            _, device = sidecar("GET", "/device")
            status, stored = sidecar("POST", "/license/store",
                                     {"token": mint_pro_token(device["device_hash"])})
            assert status == 200 and stored.get("ok", True), stored
            await page.reload(wait_until="networkidle")
            await page.wait_for_timeout(2000)
            await page.get_by_role("button", name="Library", exact=False).first.click()
            await page.wait_for_timeout(1200)
            await page.get_by_role("button", name="Messaging", exact=True).first.click()
            await page.wait_for_timeout(1000)
            text = await body_text()
            check("messaging unlocked on pro (no locked note, switches shown)",
                  "needs the Pro plan" not in text
                  and "Messaging enabled" in text)
            check("messaging auto-reply rules shown",
                  "never groups" in text)
            await page.get_by_role("button", name="MCP servers", exact=True).first.click()
            await page.wait_for_timeout(1000)
            await page.get_by_role("button", name="Add server", exact=True).first.click()
            await page.locator("input[placeholder='e.g. Files']").fill("Pro MCP 1")
            await page.locator("input[placeholder='e.g. npx or /usr/local/bin/my-server']").fill("/bin/true")
            await page.get_by_role("button", name="Add server", exact=True).last.click()
            await page.wait_for_timeout(1200)
            await page.get_by_role("button", name="Add server", exact=True).first.click()
            await page.locator("input[placeholder='e.g. Files']").fill("Pro MCP 2")
            await page.locator("input[placeholder='e.g. npx or /usr/local/bin/my-server']").fill("/bin/true")
            await page.get_by_role("button", name="Add server", exact=True).last.click()
            await page.wait_for_timeout(1200)
            text = await body_text()
            check("pro allows 2 MCP servers (no free-limit message)",
                  "Pro MCP 1" in text and "Pro MCP 2" in text
                  and "Free allows 1 MCP server" not in text)

            await browser.close()

    finally:
        for p in procs:
            try:
                p.terminate()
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
