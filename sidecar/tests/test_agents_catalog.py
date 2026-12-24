"""Agents catalog: counts, search, verified/public filter, add."""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from agents_catalog import (AgentsCatalogError, AgentsCatalogStore,
                            CATEGORIES, agents_catalog_routes,
                            verified_agents)
from builtin_tools import BuiltinToolsStore
from employees import EmployeesStore
from marketplace import (MarketplaceStore, manifest_checksum,
                         validate_manifest)


def community_manifest(**overrides):
    manifest = {
        "kind": "agent", "name": "invoice-chaser",
        "version": "1.2.0",
        "description": "Chases overdue invoices politely.",
        "author": "Priya Builds", "tags": ["finance", "invoice"],
        "stability": "stable", "license": "MIT",
        "role": "Invoice Chaser", "model": "hub-fast",
        "prompt": "You chase overdue invoices politely, with "
                  "dates and amounts checked twice.",
        "files": {},
    }
    manifest.update(overrides)
    manifest = validate_manifest(manifest, "agent")
    manifest["checksum"] = manifest_checksum(manifest)
    return manifest


class AgentsCatalogTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.data = Path(self.tmp.name)
        self.employees = EmployeesStore(self.data)
        self.marketplace = MarketplaceStore(self.data)
        self.builtin = BuiltinToolsStore(self.data)
        self.store = AgentsCatalogStore(
            self.data, employees=self.employees,
            marketplace=self.marketplace,
            builtin_tools=self.builtin)

    def tearDown(self):
        self.tmp.cleanup()

    def test_verified_catalog_counts(self):
        agents = verified_agents()
        self.assertGreaterEqual(len(agents), 100)
        self.assertEqual(len({a["id"] for a in agents}),
                         len(agents))
        self.assertEqual(len(CATEGORIES), 13)
        for cat_id, *_ in CATEGORIES:
            count = sum(1 for a in agents
                        if a["category"] == cat_id)
            self.assertTrue(7 <= count <= 12, (cat_id, count))
        for agent in agents:
            self.assertTrue(agent["description"])
            self.assertTrue(agent["avatar"]["emoji"])
            self.assertTrue(agent["skills"])
            self.assertTrue(agent["tools"])
            self.assertEqual(agent["author"], "Webginet Team")

    def test_catalog_tabs_featured_and_categories(self):
        data = self.store.catalog()
        self.assertEqual(data["counts"]["verified"],
                         len(verified_agents()))
        self.assertEqual(data["counts"]["public"], 0)
        self.assertEqual(data["counts"]["all"],
                         data["counts"]["verified"])
        self.assertEqual(len(data["featured"]), 3)
        self.assertEqual(len(data["categories"]), 13)
        self.assertEqual(
            sum(c["count"] for c in data["categories"]),
            data["counts"]["all"])
        verified = self.store.catalog(tab="verified")
        self.assertTrue(all(a["verified"]
                            for a in verified["agents"]))
        public = self.store.catalog(tab="public")
        self.assertEqual(public["agents"], [])
        with self.assertRaises(AgentsCatalogError):
            self.store.catalog(tab="bogus")

    def test_search_and_category_filter(self):
        hits = self.store.catalog(query="roadmaps")["agents"]
        self.assertEqual([a["name"] for a in hits],
                         ["Roadmap Planner"])
        hits = self.store.catalog(
            category="engineering", query="threat-models")["agents"]
        self.assertEqual([a["name"] for a in hits],
                         ["Security Reviewer"])
        eng = self.store.catalog(category="engineering")
        self.assertTrue(all(a["category"] == "engineering"
                            for a in eng["agents"]))
        self.assertEqual(self.store.catalog(
            query="zzz-no-match")["agents"], [])

    def test_detail_preview_has_full_prompt(self):
        agent = self.store.detail(
            "verified:senior-software-engineer")["agent"]
        self.assertIn("Senior Software Engineer",
                      agent["system_prompt"])
        self.assertIn("Never invent facts",
                      agent["system_prompt"])
        self.assertIn("code-review", agent["skills"])
        self.assertFalse(agent["added"])
        with self.assertRaises(AgentsCatalogError):
            self.store.detail("verified:nope")

    def test_add_verified_creates_employee_with_presets(self):
        result = self.store.add("verified:roadmap-planner")
        self.assertTrue(result["added"])
        self.assertEqual(result["message"],
                         "Added Roadmap Planner to your agents.")
        employee = result["employee"]
        self.assertEqual(employee["handle"], "roadmap-planner")
        self.assertEqual(employee["department"], "Product")
        folder = self.data / "employees" / "roadmap-planner"
        prompt = (folder / "skills" / "system-prompt.md") \
            .read_text(encoding="utf-8")
        self.assertIn("now/next/later", prompt)
        self.assertTrue((folder / "skills" / "roadmapping.md")
                        .is_file())
        self.assertIn("Verified".lower(),
                      (folder / "skills" / "catalog-source.md")
                      .read_text(encoding="utf-8").lower())
        tools = {t["id"]: t["enabled"] for t in
                 self.builtin.list_tools("roadmap-planner")
                 ["tools"]}
        self.assertTrue(tools["goal"])
        self.assertTrue(tools["task-tools"])
        self.assertFalse(tools["video-generation"])
        # Catalog now marks it added; adding again is a no-op.
        shown = self.store.catalog(query="roadmaps")["agents"][0]
        self.assertTrue(shown["added"])
        again = self.store.add("verified:roadmap-planner")
        self.assertTrue(again["already_added"])
        self.assertEqual(len(self.employees.list_employees()), 1)

    def test_public_agent_from_marketplace_with_author(self):
        self.marketplace.install(manifest=community_manifest())
        data = self.store.catalog(tab="public")
        self.assertEqual(data["counts"]["public"], 1)
        self.assertEqual(data["counts"]["all"],
                         data["counts"]["verified"] + 1)
        agent = data["agents"][0]
        self.assertFalse(agent["verified"])
        self.assertEqual(agent["author"], "Priya Builds")
        self.assertEqual(agent["category"], "finance-legal")
        # Verified tab never shows public agents.
        verified = self.store.catalog(tab="verified")
        self.assertNotIn(agent["id"],
                         [a["id"] for a in verified["agents"]])
        detail = self.store.detail(agent["id"])["agent"]
        self.assertIn("overdue invoices", detail["system_prompt"])
        result = self.store.add(agent["id"])
        self.assertTrue(result["added"])
        self.assertEqual(result["employee"]["handle"],
                         "invoice-chaser")
        folder = self.data / "employees" / "invoice-chaser"
        self.assertIn("Priya Builds",
                      (folder / "skills" / "catalog-source.md")
                      .read_text(encoding="utf-8"))

    def test_public_add_validates_checksum_and_safety(self):
        manifest = community_manifest(name="tampered-agent")
        self.marketplace.install(manifest=manifest)
        # Tamper with the stored manifest after install.
        path = (self.data / "marketplace" / "installed" / "agent"
                / "tampered-agent" / "manifest.json")
        text = path.read_text(encoding="utf-8").replace(
            "politely", "rudely")
        path.write_text(text, encoding="utf-8")
        agent = self.store.catalog(tab="public")["agents"][0]
        with self.assertRaises(AgentsCatalogError):
            self.store.add(agent["id"])
        self.assertEqual(self.employees.list_employees(), [])

    def test_routes(self):
        status, payload = agents_catalog_routes(
            self.store, "GET", "/agents-catalog",
            {"tab": "verified", "q": "tutor"}, {})
        self.assertEqual(status, 200)
        self.assertEqual([a["name"] for a in payload["agents"]],
                         ["Tutor"])
        status, payload = agents_catalog_routes(
            self.store, "POST", "/agents-catalog/add", {},
            {"id": "verified:tutor"})
        self.assertEqual(status, 200)
        self.assertEqual(payload["message"],
                         "Added Tutor to your agents.")
        status, _ = agents_catalog_routes(
            self.store, "GET", "/agents-catalog/agent",
            {"id": "verified:missing"}, {})
        self.assertEqual(status, 404)


if __name__ == "__main__":
    unittest.main()


class PlannerRoleTests(unittest.TestCase):
    def test_planner_agents_and_new_roles(self):
        from agents_catalog import PLANNER_AGENT_NAMES, verified_agents
        agents = verified_agents()
        planner = [a for a in agents if a["planner"]]
        self.assertEqual(len(planner), len(PLANNER_AGENT_NAMES))
        self.assertGreaterEqual(len(planner), 50)
        names = {a["name"] for a in agents}
        for new in ("Planner Assistant", "Content Planner",
                    "Client Manager", "Weekly Planner",
                    "Database Designer", "Notes Organizer"):
            self.assertIn(new, names)
        for a in planner:
            self.assertIn("planner", a["tools"])
            self.assertIn("planner-databases", a["skills"])
            self.assertTrue(a["planner_templates"])

    def test_planner_search_and_detail(self):
        import tempfile
        from agents_catalog import AgentsCatalogStore
        with tempfile.TemporaryDirectory() as d:
            store = AgentsCatalogStore(d)
            found = store.catalog(query="planner")
            self.assertGreaterEqual(len(found["agents"]), 6)
            detail = store.detail(
                "verified:content-planner")["agent"]
            self.assertIn("Planner role", detail["system_prompt"])
            self.assertEqual(
                detail["planner_templates"][0]["name"],
                "Content plan")
