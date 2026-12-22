"""Any-model-any-agent: list/set agent model in connections.py.

Unittest-compatible (no pytest needed):
    python3 -m unittest sidecar.tests.test_connections_model
or  python3 -m unittest discover -s sidecar/tests -p test_connections_model.py
"""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import connections  # noqa: E402


class ConnectionsModelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name)
        patcher = mock.patch.dict(
            os.environ, {"LOCALBOTZ_CONNECTIONS_HOME": str(self.home)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def write(self, rel, text):
        path = self.home / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    # -- JSON ---------------------------------------------------------
    def test_opencode_hub_model_rewrite_preserves_formatting_and_auth(self):
        original = (
            '{\n'
            '    "theme": "dark",\n'
            '    "provider": {\n'
            '        "mine": {"options": {"apiKey": "sk-user-own"}},\n'
            '        "localbotz-hub": {\n'
            '            "options": {"baseURL": "http://127.0.0.1:1/v1",'
            ' "apiKey": "ch_hubkey"},\n'
            '            "models": {"hub-fast": {"name": "LocalBotz hub-fast"}}\n'
            '        }\n'
            '    }\n'
            '}\n')
        path = self.write(".config/opencode/opencode.json", original)
        listed = connections.list_agent_models(
            "opencode",
            available={"aliases": ["hub-fast", "hub-quality"],
                       "models": [{"id": "local/llama", "label": "Llama"}]})
        self.assertEqual(listed["current_model"], "hub-fast")
        self.assertTrue(listed["connected"])
        self.assertTrue(listed["can_set"])
        self.assertEqual([a["id"] for a in listed["available"]],
                         ["hub-fast", "hub-quality", "local/llama"])

        result = connections.set_agent_model("opencode", "hub-quality")
        self.assertEqual(result["agent"], "opencode")
        self.assertEqual(result["model"], "hub-quality")
        self.assertEqual(result["previous"], "hub-fast")
        self.assertTrue(Path(result["backup_path"]).exists())
        self.assertEqual(Path(result["backup_path"]).read_text(), original)
        text = path.read_text()
        # formatting/indent and auth fields untouched; only model key moved
        self.assertIn('    "theme": "dark"', text)
        self.assertIn('"apiKey": "sk-user-own"', text)
        self.assertIn('"apiKey": "ch_hubkey"', text)
        cfg = json.loads(text)
        self.assertEqual(list(cfg["provider"]["localbotz-hub"]["models"]),
                         ["hub-quality"])
        self.assertEqual(cfg["theme"], "dark")

    def test_pi_hub_entry_model_id(self):
        self.write(".pi/agent/models.json", json.dumps({
            "providers": {"localbotz-hub": {
                "baseUrl": "http://x/v1", "apiKey": "ch_k",
                "models": [{"id": "hub-cheap", "name": "LocalBotz hub-cheap"}]}},
            "other": {"apiKey": "keep-me"}}))
        listed = connections.list_agent_models("pi", available=["hub-fast"])
        self.assertEqual(listed["current_model"], "hub-cheap")
        result = connections.set_agent_model("pi", "hub-fast")
        self.assertEqual(result["previous"], "hub-cheap")
        cfg = json.loads((self.home / ".pi/agent/models.json").read_text())
        self.assertEqual(
            cfg["providers"]["localbotz-hub"]["models"][0]["id"], "hub-fast")
        self.assertEqual(cfg["providers"]["localbotz-hub"]["apiKey"], "ch_k")
        self.assertEqual(cfg["other"]["apiKey"], "keep-me")

    def test_top_level_model_with_hub_prefix_opencode(self):
        path = self.write(".config/opencode/opencode.json", json.dumps({
            "model": "localbotz-hub/hub-fast",
            "provider": {"localbotz-hub": {"options": {"apiKey": "ch_k"},
                                           "models": {}}}}))
        # hub models empty dict -> falls through to top-level model
        listed = connections.list_agent_models("opencode")
        self.assertEqual(listed["current_model"], "hub-fast")
        self.assertEqual(listed["stored_model"], "localbotz-hub/hub-fast")
        result = connections.set_agent_model("opencode", "hub-quality")
        self.assertEqual(result["stored_model"], "localbotz-hub/hub-quality")
        self.assertEqual(json.loads(path.read_text())["model"],
                         "localbotz-hub/hub-quality")

    def test_jsonc_comment_preserved_by_targeted_replace(self):
        path = self.write("custom.json",
                          '{\n  // my settings\n  "model": "old-model",\n'
                          '  "apiKey": "secret-keep"\n}\n')
        result = connections.set_agent_model(
            "hermes", "hub-fast", config_path=str(path))
        self.assertEqual(result["previous"], "old-model")
        text = path.read_text()
        self.assertIn("// my settings", text)
        self.assertIn('"model": "hub-fast"', text)
        self.assertIn('"apiKey": "secret-keep"', text)

    def test_missing_config_and_missing_model_field_errors(self):
        with self.assertRaises(ValueError) as ctx:
            connections.set_agent_model("pi", "hub-fast")
        self.assertIn("connect", str(ctx.exception).lower())
        self.write(".hermes/config.json",
                   json.dumps({"mcpServers": {"localbotz-hub": {}}}))
        with self.assertRaises(ValueError) as ctx:
            connections.set_agent_model("hermes", "hub-fast")
        self.assertIn("No model field", str(ctx.exception))
        listed = connections.list_agent_models("hermes")
        self.assertFalse(listed["can_set"])
        self.assertIsNone(listed["current_model"])
        with self.assertRaises(ValueError):
            connections.set_agent_model("generic", "hub-fast")
        with self.assertRaises(ValueError):
            connections.set_agent_model("pi", 'bad"; rm -rf')

    # -- TOML -----------------------------------------------------------
    def test_codex_toml_preserves_comments_and_auth_block(self):
        original = (
            '# my codex config\n'
            'model = "gpt-5"  # keep this comment\n'
            'model_provider = "localbotz-hub"\n'
            '\n'
            '[model_providers.localbotz-hub]\n'
            'base_url = "http://127.0.0.1:1/v1"\n'
            'env_key = "LOCALBOTZ_HUB_KEY"\n'
            '\n'
            '[mcp_servers.localbotz-hub.env]\n'
            'CREATOR_HUB_KEY = "ch_secret"\n')
        path = self.write(".codex/config.toml", original)
        listed = connections.list_agent_models("codex", ["hub-fast"])
        self.assertEqual(listed["current_model"], "gpt-5")
        result = connections.set_agent_model("codex", "hub-fast")
        self.assertEqual(result["previous"], "gpt-5")
        self.assertEqual(Path(result["backup_path"]).read_text(), original)
        text = path.read_text()
        self.assertIn('# my codex config', text)
        self.assertIn('model = "hub-fast"  # keep this comment', text)
        self.assertIn('CREATOR_HUB_KEY = "ch_secret"', text)
        self.assertIn('env_key = "LOCALBOTZ_HUB_KEY"', text)
        # only the model line changed
        changed = [a for a, b in zip(original.splitlines(),
                                     text.splitlines()) if a != b]
        self.assertEqual(changed, ['model = "gpt-5"  # keep this comment'])

    def test_codex_connected_without_model_line_inserts_model(self):
        path = self.write(
            ".codex/config.toml",
            '# hi\n[model_providers.localbotz-hub]\n'
            'base_url = "http://x/v1"\n')
        result = connections.set_agent_model("codex", "hub-cheap")
        self.assertIsNone(result["previous"])
        text = path.read_text()
        self.assertTrue(text.startswith('model = "hub-cheap"\n'))
        self.assertIn("[model_providers.localbotz-hub]", text)

    def test_codex_not_connected_no_model_errors(self):
        self.write(".codex/config.toml", "[tui]\ntheme = 'dark'\n")
        with self.assertRaises(ValueError) as ctx:
            connections.set_agent_model("codex", "hub-fast")
        self.assertIn("Connect", str(ctx.exception))

    # -- YAML-ish ---------------------------------------------------------
    def test_yaml_model_line(self):
        path = self.write("agent.yaml",
                          "# hermes-ish\nmodel: old-one # comment\n"
                          "api_key: keep-me\n")
        result = connections.set_agent_model(
            "hermes", "hub-fast", config_path=str(path))
        self.assertEqual(result["previous"], "old-one")
        text = path.read_text()
        self.assertIn("model: hub-fast # comment", text)
        self.assertIn("api_key: keep-me", text)
        self.assertTrue(Path(result["backup_path"]).exists())

    def test_available_normalization_dedupes(self):
        listed = connections.list_agent_models(
            "generic", available=["a", {"alias": "b"}, "a",
                                  {"id": "c", "group": "local"}])
        self.assertEqual([a["id"] for a in listed["available"]],
                         ["a", "b", "c"])
        self.assertFalse(listed["can_set"])


if __name__ == "__main__":
    unittest.main()
