"""AirLLM UI test (Playwright, headless Chromium).

Starts everything itself:
  * a stub ``airllm`` + ``torch`` package on PYTHONPATH (no real torch,
    no downloads — from_pretrained creates a fake split model on disk),
  * the real sidecar on 127.0.0.1:18725 with a temp data dir and an
    HF_HOME on the real disk (this box's /tmp is a 512 MB tmpfs),
  * a valid PRO license token minted with the TEST Ed25519 keypair
    (offline_until +7 days) and stored via /license/store,
  * the frontend built against the test sidecar, served by vite preview
    on 1422.

Covers: Models page AirLLM section (installed, biggest-model
recommendation biggest-first with disk + speed class, one-click
download & load behind the honest speed warning), the model picker
AirLLM group, a chat through the stub AirLLM model that streams in
and persists, Stop marking the reply stopped, Usage showing the
AirLLM model, delete removing it. 0 console errors / 0 page errors.
The real-CPU end-to-end test lives in tests/test_real_airllm.py.

Run with the license venv (PyJWT + cryptography) plus Playwright on
PYTHONPATH, e.g.:
  PYTHONPATH=/home/hatch/workspace/.scratch/lb-off-test/venv/lib/python3.12/site-packages \\
    /home/hatch/workspace/.scratch/lb-license-venv/bin/python tests/test_airllm.py
"""
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SIDECAR_PORT = 18725
APP_PORT = 1422
SIDECAR = f"http://127.0.0.1:{SIDECAR_PORT}"
APP = f"http://127.0.0.1:{APP_PORT}/"
TOKEN = "test-airllm-ui-token"
sys.path.insert(0, os.path.join(ROOT, "sidecar", "tests"))
from signing_key_fixture import private_key, public_key_b64  # noqa: E402
# ^ ephemeral TEST-ONLY keypair (sidecar/tests/signing_key_fixture.py);
# set LOCALBOTZ_TEST_SIGNING_KEY_FILE to a live test gateway's PEM
# when this script must verify against that gateway instead.

STUB_REPLY = "Hello from the stub AirLLM model."
RECOMMENDED = "Qwen/Qwen2.5-3B-Instruct"  # biggest "slow" model on this CPU-only box

AIRLLM_STUB = '''
import os, time
from pathlib import Path

__version__ = "4.0.0-stub"


class _Ids:
    def __init__(self, n=3):
        self.shape = (1, n)

    def to(self, _device):
        return self


class _Out:
    def __init__(self, seqs):
        self.sequences = seqs


class _Tokenizer:
    def apply_chat_template(self, messages, tokenize=False, add_generation_prompt=True):
        return "\\n".join(f"{m['role']}: {m['content']}" for m in messages) + "\\nassistant:"

    def __call__(self, text, return_tensors="pt", return_attention_mask=False,
                 truncation=True, max_length=4096, padding=False):
        return {"input_ids": _Ids(3)}

    def decode(self, ids, skip_special_tokens=True):
        return "Hello from the stub AirLLM model."


class _Model:
    def __init__(self, name):
        self.tokenizer = _Tokenizer()
        self.device = "cpu"

    def generate(self, input_ids, max_new_tokens=256, use_cache=True,
                 return_dict_in_generate=True):
        time.sleep(float(os.environ.get("AIRLLM_STUB_DELAY", "1.5")))
        return _Out([[101, 102, 103, 201, 202]])


class AutoModel:
    @staticmethod
    def from_pretrained(target, device="cpu", delete_original=False, **_kw):
        if isinstance(target, str) and "/" in target and not os.path.exists(target):
            hub = Path(os.environ["HF_HOME"]) / "hub"
            repo_dir = hub / ("models--" + target.replace("/", "--"))
            snap = repo_dir / "snapshots" / "deadbeef"
            (snap / "splitted_model").mkdir(parents=True, exist_ok=True)
            (snap / "model.safetensors").write_bytes(b"x" * 1024)
            (snap / "splitted_model" / "layer_0.safetensors").write_bytes(b"y" * 512)
        return _Model(target)
'''

TORCH_STUB = '''
__version__ = "2.15.0+cpu-stub"


class _Cuda:
    @staticmethod
    def is_available():
        return False

    @staticmethod
    def empty_cache():
        return None


cuda = _Cuda()


def device(name):
    return name
'''


def wait_http(url, timeout=30):
    for _ in range(int(timeout * 3)):
        try:
            urllib.request.urlopen(url, timeout=2)
            return True
        except Exception:
            time.sleep(0.3)
    return False


def sidecar(method, path, body=None):
    req = urllib.request.Request(
        SIDECAR + path, method=method,
        data=json.dumps(body).encode() if body is not None else None,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {TOKEN}"},
    )
    with urllib.request.urlopen(req, timeout=30) as resp:
        return resp.status, json.loads(resp.read() or b"{}")


def mint_token(device_hash):
    import jwt
    key = private_key()
    now = int(time.time())
    claims = {
        "sub": "ws_airllm_test", "license_id": "lic_airllm_test", "plan": "pro",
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
    tmpdir = tempfile.mkdtemp(prefix="lb-airllm-ui-")
    # /tmp is a 512 MB tmpfs here — the stub HF cache goes on the disk.
    scratch = Path.home() / "workspace" / ".scratch"
    hf_home = tempfile.mkdtemp(prefix="lb-airllm-ui-hf-", dir=str(scratch))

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
        # Stub airllm + torch packages for the sidecar subprocess.
        stub_root = Path(tmpdir) / "stubs"
        (stub_root / "airllm").mkdir(parents=True)
        (stub_root / "airllm" / "__init__.py").write_text(AIRLLM_STUB)
        (stub_root / "torch").mkdir(parents=True)
        (stub_root / "torch" / "__init__.py").write_text(TORCH_STUB)

        sidecar_env = {
            "LOCALBOTZ_SIDECAR_TOKEN": TOKEN,
            "HF_HOME": hf_home,
            "PYTHONPATH": str(stub_root),
        }
        run([sys.executable, os.path.join(ROOT, "sidecar", "localbotz_sidecar.py"),
             "--port", str(SIDECAR_PORT), "--host", "127.0.0.1",
             "--data-dir", tmpdir],
            env=sidecar_env)
        assert wait_http(SIDECAR + "/health"), "sidecar did not come up"

        # Ollama is a dead port and the VPS is unreachable — the app
        # must still work for AirLLM, with honest empty states.
        sidecar("PUT", "/settings", {
            "ollamaUrl": "http://127.0.0.1:1",
            "vps_base_url": "http://127.0.0.1:9",
            "vpsBaseUrl": "http://127.0.0.1:9",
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

            # Models page: AirLLM section, recommendation, suggestions.
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(600)
            await page.get_by_role("button", name="Models", exact=True).click()
            await page.wait_for_timeout(1500)
            text = await page.evaluate("() => document.body.innerText")
            check("models page shows the AirLLM section", "AirLLM — big models on a weak PC" in text)
            check("models page shows AirLLM installed", "Installed" in text)
            check("one-click biggest-model card renders", "Biggest model this PC can run" in text)
            check("recommendation names the 3B model on this CPU box",
                  "Qwen2.5-3B-Instruct" in text)
            check("suggestions are biggest-first (DeepSeek-V3 first)",
                  text.index("DeepSeek-V3") < text.index("Qwen2.5-0.5B-Instruct"))
            check("suggestions show disk needed and a speed class",
                  "needs ~" in text and ("Slow" in text or "Very slow" in text))
            check("speed warning is shown before the download",
                  "seconds per token is normal" in text)

            # One-click download & load, behind the confirm warning.
            await page.get_by_role("button", name="Download & load Qwen2.5-3B-Instruct").click()
            await page.wait_for_timeout(500)
            text = await page.evaluate("() => document.body.innerText")
            check("confirm panel shows the warning before downloading",
                  "Download & load Qwen2.5-3B-Instruct?" in text and "needs about" in text)
            await page.get_by_role("button", name="Yes — start the download").click()
            await page.get_by_text("Loaded", exact=False).first.wait_for(timeout=30000)
            text = await page.evaluate("() => document.body.innerText")
            check("one-click download & load finishes with the model loaded",
                  "Loaded" in text and RECOMMENDED in text)

            # Sessions: the picker lists the on-disk AirLLM model.
            await page.get_by_role("button", name="Sessions", exact=False).first.click()
            await page.wait_for_timeout(1200)
            await page.get_by_role("button", name="Choose model").first.click()
            await page.wait_for_timeout(800)
            text = await page.evaluate("() => document.body.innerText")
            check("model picker lists the on-disk AirLLM model", RECOMMENDED in text)
            await page.get_by_text(RECOMMENDED, exact=False).first.click()
            await page.wait_for_timeout(400)

            # Send: the stub reply streams in word chunks.
            await page.get_by_label("Prompt").fill("What is 2+2?")
            await page.get_by_role("button", name="Send", exact=True).click()
            await page.get_by_text(STUB_REPLY, exact=False).first.wait_for(timeout=30000)
            await page.get_by_text("2 tokens", exact=False).first.wait_for(timeout=20000)
            text = await page.evaluate("() => document.body.innerText")
            check("AirLLM chat streams the reply into the thread", STUB_REPLY in text)
            check("AirLLM reply tokens recorded", "2 tokens" in text)

            # Stop: the stub generation takes ~1.5s, so stopping
            # mid-generation marks the reply stopped once it lands.
            await page.get_by_label("Prompt").fill("Tell me a long story")
            await page.get_by_role("button", name="Send", exact=True).click()
            await page.wait_for_timeout(600)
            await page.get_by_role("button", name="⏹ Stop").click()
            await page.get_by_text("Stopped — partial reply", exact=False).first.wait_for(timeout=70000)
            check("Stop marks the AirLLM reply stopped", True)

            # Usage page shows the AirLLM model.
            await page.get_by_role("button", name="Settings", exact=False).first.click()
            await page.wait_for_timeout(600)
            await page.get_by_role("button", name="Usage", exact=True).click()
            await page.wait_for_timeout(1000)
            text = await page.evaluate("() => document.body.innerText")
            check("usage page shows the AirLLM model",
                  f"airllm:{RECOMMENDED}" in text and "By model, by day" in text)

            # Models page: delete the AirLLM model again.
            await page.get_by_role("button", name="Models", exact=True).click()
            await page.wait_for_timeout(1000)
            page.on("dialog", lambda d: d.accept())
            await page.get_by_role("button", name="Delete", exact=True).first.click()
            await page.wait_for_timeout(1500)
            text = await page.evaluate("() => document.body.innerText")
            check("delete removes the AirLLM model", RECOMMENDED not in text)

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
