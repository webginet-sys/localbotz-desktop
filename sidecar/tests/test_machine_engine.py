"""Your-machine fit advisor + LocalBotz Engine state machine tests.

Mock backend only (LOCALBOTZ_ENGINE_MOCK=1) — no real inference,
no multi-GB downloads. Download resume is tested against a local
HTTP server serving a small fake GGUF with Range support.
"""

import os
import sys
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["LOCALBOTZ_ENGINE_MOCK"] = "1"

import engine as engine_mod  # noqa: E402
import machine as machine_mod  # noqa: E402

# David's reference machine: HP OMEN, GTX 1070 Max-Q 7.9 GB, 32 GB RAM.
OMEN = {"gpu": {"name": "GTX 1070 Max-Q", "vram_gb": 7.9},
        "ram_total_gb": 32.0, "disk_free_gb": 166.0}


def rating(model_id, machine=OMEN):
    entry = next(m for m in machine_mod.CATALOG if m["id"] == model_id)
    return machine_mod.fit_model(entry, machine)["rating"]


class FitAdvisorTest(unittest.TestCase):
    def test_omen_recommendations(self):
        self.assertEqual(rating("qwen3.5-4b"), "runs_well")
        self.assertEqual(rating("llama3.1-8b"), "runs_well")
        self.assertEqual(rating("gemma4-12b"), "offload")
        self.assertEqual(rating("qwen2.5-14b"), "offload")
        self.assertEqual(rating("llama3.1-70b"), "too_big")

    def test_small_machine_and_disk(self):
        small = {"gpu": None, "ram_total_gb": 8.0, "disk_free_gb": 100.0}
        self.assertEqual(rating("qwen3.5-4b", small), "offload")
        self.assertEqual(rating("llama3.1-70b", small), "too_big")
        nodisk = {**OMEN, "disk_free_gb": 2.0}
        self.assertEqual(rating("llama3.1-8b", nodisk), "too_big")

    def test_machine_shape(self):
        data = machine_mod.detect_machine(refresh=True)
        for key in ("machine_name", "os", "cpu", "ram_total_gb",
                    "gpu", "disk_free_gb", "models"):
            self.assertIn(key, data)
        self.assertTrue(all("rating" in m for m in data["models"]))


class RangeHandler(BaseHTTPRequestHandler):
    payload = b"GGUF" + b"x" * 100000

    def log_message(self, *args):
        pass

    def do_GET(self):
        start = 0
        if self.headers.get("Range"):
            start = int(self.headers["Range"].split("=")[1].split("-")[0])
        body = self.payload[start:]
        self.send_response(206 if start else 200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class EngineTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="localbotz-engine-test-")
        self.eng = engine_mod.EngineManager(Path(self.tmp))

    def test_load_unload_chat_mock(self):
        loaded = self.eng.load("llama3.1-8b", machine=OMEN)
        self.assertEqual(loaded["display_name"],
                         "LocalBotz Engine · Llama 3.1 8B")
        self.assertEqual(loaded["backend"], "mock")
        text, tokens = self.eng.chat([{"role": "user", "content": "hi"}])
        self.assertIn("mock backend", text)
        self.assertGreater(tokens, 0)
        self.assertEqual(self.eng.unload()["unloaded"], "llama3.1-8b")
        with self.assertRaises(engine_mod.EngineError):
            self.eng.chat([{"role": "user", "content": "hi"}])

    def test_too_big_refused_and_gated_download(self):
        with self.assertRaises(engine_mod.EngineError):
            self.eng.load("llama3.1-70b", machine=OMEN)
        with self.assertRaises(engine_mod.EngineError):
            self.eng.start_download("gemma4-12b")  # license-gated

    def test_download_resume(self):
        server = ThreadingHTTPServer(("127.0.0.1", 0), RangeHandler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        entry = next(e for e in engine_mod.CATALOG if e["id"] == "llama3.1-8b")
        original = entry["download_url"]
        entry["download_url"] = f"http://127.0.0.1:{server.server_address[1]}/m.gguf"
        try:
            # Pre-seed a partial download; resume must complete it.
            part = self.eng._model_path("llama3.1-8b").with_suffix(".gguf.part")
            part.write_bytes(RangeHandler.payload[:40000])
            self.eng.start_download("llama3.1-8b")
            deadline = time.time() + 10
            while time.time() < deadline:
                state = self.eng.downloads["llama3.1-8b"]
                if state["status"] in ("done", "error"):
                    break
                time.sleep(0.1)
            self.assertEqual(state["status"], "done", state)
            self.assertEqual(self.eng._model_path("llama3.1-8b").read_bytes(),
                             RangeHandler.payload)
        finally:
            entry["download_url"] = original
            server.shutdown()

    def test_catalog_shape(self):
        models = self.eng.catalog(machine=OMEN)
        self.assertTrue(all(m["license"] for m in models))
        self.assertTrue(all(m["display_name"].startswith("LocalBotz Engine · ")
                            for m in models))
        self.assertTrue(all("settings" in m for m in models))


class ModelSettingsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="localbotz-settings-test-")
        self.eng = engine_mod.EngineManager(Path(self.tmp))

    def test_defaults(self):
        got = self.eng.get_settings("nemotron-bolt-e4b")
        self.assertTrue(got["supports_thinking"])
        self.assertFalse(got["customized"])
        s = got["settings"]
        self.assertEqual(s["thinking"], "off")
        self.assertEqual(
            s["system_prompt"],
            "You are a helpful assistant running inside LocalBotz "
            "Engine on the user's hardware.")
        self.assertEqual(s["temperature"], 0.7)
        self.assertEqual(s["max_output_tokens"], 4096)
        self.assertIsNone(s["gpu_layers"])
        self.assertIsNone(s["seed"])
        self.assertFalse(
            self.eng.get_settings("llama3.1-8b")["supports_thinking"])

    def test_persist_per_model_and_reset(self):
        saved = self.eng.save_settings("nemotron-bolt-e4b", {
            "thinking": "high", "temperature": 1.0,
            "max_output_tokens": 16384, "context_length": 32768,
            "system_prompt": "Be brief.", "seed": 42, "gpu_layers": 20})
        self.assertTrue(saved["customized"])
        # Other model untouched; new manager reads from disk.
        self.assertEqual(
            self.eng.get_settings("llama3.1-8b")["settings"]["temperature"],
            0.7)
        again = engine_mod.EngineManager(Path(self.tmp))
        s = again.get_settings("nemotron-bolt-e4b")["settings"]
        self.assertEqual((s["thinking"], s["temperature"], s["seed"]),
                         ("high", 1.0, 42))
        reset = again.reset_settings("nemotron-bolt-e4b")
        self.assertFalse(reset["customized"])
        self.assertEqual(reset["settings"]["temperature"], 0.7)

    def test_validation_ranges(self):
        bad = [
            {"temperature": 2.5}, {"temperature": -0.1},
            {"top_p": 0}, {"top_p": 1.5},
            {"max_output_tokens": 0}, {"max_output_tokens": 99999},
            {"context_length": 100},
            {"max_output_tokens": 16384, "context_length": 8192},
            {"gpu_layers": -2}, {"seed": -1}, {"thinking": "medium"},
            {"system_prompt": "x" * 4001},
        ]
        for raw in bad:
            with self.assertRaises(engine_mod.EngineError, msg=str(raw)):
                self.eng.save_settings("llama3.1-8b", raw)
        with self.assertRaises(engine_mod.EngineError):
            self.eng.save_settings("llama3.1-8b", {"thinking": "high"})
        with self.assertRaises(engine_mod.EngineError):
            self.eng.get_settings("no-such-model")

    def test_apply_on_load_and_request_override_wins(self):
        self.eng.save_settings("llama3.1-8b", {
            "temperature": 0.3, "max_output_tokens": 512,
            "context_length": 4096, "gpu_layers": 12,
            "system_prompt": "You are LocalBotz."})
        loaded = self.eng.load("llama3.1-8b", machine=OMEN)
        self.assertEqual(loaded["context_length"], 4096)
        self.assertEqual(loaded["gpu_layers"], 12)
        # Saved settings are defaults...
        self.eng.chat([{"role": "user", "content": "hi"}])
        eff = self.eng.last_effective_params
        self.assertEqual((eff["temperature"], eff["max_tokens"]), (0.3, 512))
        # ...per-request OpenAI params win.
        self.eng.chat([{"role": "user", "content": "hi"}],
                      params={"temperature": 1.5, "max_tokens": 99,
                              "top_p": 0.5, "seed": 7})
        eff = self.eng.last_effective_params
        self.assertEqual(
            (eff["temperature"], eff["max_tokens"], eff["top_p"], eff["seed"]),
            (1.5, 99, 0.5, 7))
        # Changing context of loaded model flags reload.
        out = self.eng.save_settings("llama3.1-8b",
                                     {"context_length": 8192})
        self.assertTrue(out["reload_required"])


if __name__ == "__main__":
    unittest.main()
