"""Lightpanda engine tests — detection, command construction,
MCP client mock, dump parsing, robots flag, record/replay,
benchmark honesty. No real binary needed."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from lightpanda import (
    BrowserEngines, CdpClient, LightpandaError, McpClient,
    build_fetch_command, build_mcp_command, build_serve_command,
    find_binary, parse_dump, telemetry_env,
)


class FakeResult:
    def __init__(self, stdout=b"", stderr=b"", returncode=0):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode


class LightpandaTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_detection_path_and_engines_folder(self):
        self.assertIsNone(find_binary(self.tmp,
                                      which_fn=lambda _: None))
        self.assertEqual(
            find_binary(self.tmp,
                        which_fn=lambda _: "/usr/bin/lightpanda"),
            "/usr/bin/lightpanda")
        engines = Path(self.tmp) / "engines"
        engines.mkdir()
        (engines / "lightpanda").write_text("#!/bin/sh\n")
        self.assertTrue(find_binary(
            self.tmp, which_fn=lambda _: None).endswith(
                "engines/lightpanda"))

    def test_detect_version_and_guidance(self):
        def runner(cmd, timeout):
            return FakeResult(stdout=b"lightpanda 1.0.0\n")
        store = BrowserEngines(
            self.tmp, which_fn=lambda _: "/opt/lightpanda",
            runner=runner, probe_fn=lambda port: None)
        info = store.detect()
        self.assertTrue(info["lightpanda"]["installed"])
        self.assertEqual(info["lightpanda"]["version"], "1.0.0")
        self.assertIn("releases",
                      info["lightpanda"]["guidance"]
                      ["releases_url"])
        self.assertIn("WSL2",
                      info["lightpanda"]["guidance"]
                      ["windows_note"])
        self.assertFalse(info["chrome"]["cdp_answering"])
        # default engine + robots on
        self.assertEqual(info["settings"]["engine"], "builtin")
        self.assertTrue(info["settings"]["obey_robots"])

    def test_command_construction_and_robots(self):
        fetch = build_fetch_command("/bin/lightpanda",
                                    "https://example.com",
                                    "structured_data", True)
        self.assertIn("--obey-robots", fetch)
        self.assertIn("semantic_tree", fetch)
        fetch_off = build_fetch_command("/bin/lightpanda",
                                        "https://example.com",
                                        "markdown", False)
        self.assertNotIn("--obey-robots", fetch_off)
        serve = build_serve_command("/bin/lightpanda", 9222, True)
        self.assertEqual(serve[1], "serve")
        self.assertIn("127.0.0.1", serve)
        self.assertIn("--obey-robots", serve)
        mcp = build_mcp_command("/bin/lightpanda", True)
        self.assertEqual(mcp[1], "mcp")
        self.assertIn("--obey-robots", mcp)
        env = telemetry_env({})
        self.assertEqual(env["LIGHTPANDA_DISABLE_TELEMETRY"],
                         "true")
        with self.assertRaises(LightpandaError):
            build_fetch_command("/bin/lightpanda", "ftp://x")
        with self.assertRaises(LightpandaError):
            build_fetch_command("/bin/lightpanda",
                                "https://example.com", "docx")

    def test_dump_parsing(self):
        md = parse_dump("markdown", b"# Title\n\nHello")
        self.assertIn("Hello", md["text"])
        structured = parse_dump(
            "structured_data",
            json.dumps({"title": "T", "links": []}).encode())
        self.assertEqual(structured["data"]["title"], "T")
        text_tree = parse_dump("structured_data", b"tree text")
        self.assertIsNone(text_tree["data"])
        self.assertIn("note", text_tree)
        png = parse_dump("png", b"\x89PNG....")
        self.assertEqual(png["size"], 8)
        self.assertTrue(png["base64"])

    def test_mcp_client_mock_and_agent_task(self):
        calls = []

        def transport(request):
            calls.append(request)
            if request["method"] == "initialize":
                return {"jsonrpc": "2.0", "id": request["id"],
                        "result": {"serverInfo":
                                   {"name": "lightpanda"}}}
            name = request["params"]["name"]
            return {"jsonrpc": "2.0", "id": request["id"],
                    "result": {"content": [
                        {"type": "text",
                         "text": f"{name} ok"}]}}

        client = McpClient(transport=transport)
        client.initialize()
        result = client.call_tool("goto",
                                  {"url": "https://example.com"})
        self.assertEqual(result["text"], "goto ok")
        with self.assertRaises(LightpandaError):
            client.call_tool("eval", {})

        store = BrowserEngines(
            self.tmp, which_fn=lambda _: "/opt/lightpanda",
            probe_fn=lambda port: None,
            mcp_factory=lambda: McpClient(transport=transport))
        record = store.agent_task(
            [{"tool": "goto", "url": "https://example.com"},
             {"tool": "tree"},
             {"tool": "extract", "selector": "h1"}],
            engine="lightpanda", record_name="demo script")
        self.assertEqual(len(record["results"]), 3)
        self.assertTrue(record["obey_robots"])
        self.assertEqual(store.list_scripts()[0]["name"],
                         "demo-script")
        replay = store.replay_script("demo-script")
        self.assertTrue(replay["deterministic"])
        self.assertEqual(len(replay["results"]), 3)
        # builtin cannot click/fill — honest error
        with self.assertRaises(LightpandaError):
            store.agent_task([{"tool": "click",
                               "selector": "a"}],
                             engine="builtin")

    def test_chrome_cdp_steps_mock(self):
        seen = []

        def transport(method, params):
            seen.append((method, params))
            if method == "Runtime.evaluate":
                return {"result": {"value": "Example Domain"}}
            return {}

        client = CdpClient(transport=transport)
        self.assertEqual(client.evaluate("document.title"),
                         "Example Domain")
        store = BrowserEngines(
            self.tmp, which_fn=lambda _: None,
            probe_fn=lambda port: None,
            cdp_transport=transport)
        record = store.agent_task(
            [{"tool": "goto", "url": "https://example.com"},
             {"tool": "extract"}],
            engine="chrome")
        self.assertEqual(record["results"][1]["text"],
                         "Example Domain")
        self.assertIn("Page.navigate",
                      [m for m, _ in seen])

    def test_fetch_dump_and_benchmark_honesty(self):
        store = BrowserEngines(
            self.tmp, which_fn=lambda _: None,
            probe_fn=lambda port: None)
        bench = store.benchmark()
        self.assertFalse(bench["measured"])
        self.assertIn("Vendor claim", bench["label"])
        with self.assertRaises(LightpandaError):
            store.fetch_dump("https://example.com")

        def runner(cmd, timeout):
            if "--version" in cmd:
                return FakeResult(stdout=b"1.0.0")
            assert "--obey-robots" in cmd
            return FakeResult(stdout=b"# Example\n\nText")
        store2 = BrowserEngines(
            self.tmp, which_fn=lambda _: "/opt/lightpanda",
            runner=runner, probe_fn=lambda port: None)
        dump = store2.fetch_dump("https://example.com",
                                 "markdown")
        self.assertIn("Example", dump["text"])
        self.assertTrue(dump["obey_robots"])
        bench2 = store2.benchmark(["https://example.com"])
        self.assertTrue(bench2["measured"])
        self.assertGreater(bench2["pages_per_second"], 0)

    def test_settings_engine_picker(self):
        store = BrowserEngines(self.tmp,
                               which_fn=lambda _: None,
                               probe_fn=lambda port: None)
        updated = store.update_settings(
            {"engine": "lightpanda", "obey_robots": False})
        self.assertEqual(updated["engine"], "lightpanda")
        self.assertFalse(updated["obey_robots"])
        with self.assertRaises(LightpandaError):
            store.update_settings({"engine": "netscape"})


if __name__ == "__main__":
    unittest.main()
