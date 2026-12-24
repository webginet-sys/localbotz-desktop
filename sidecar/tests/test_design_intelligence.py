import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from design_intelligence import (
    MODULES, DesignError, DesignStore, analyze_html,
    contrast_ratio, default_tokens, design_routes,
    screenshot_status, validate_tokens)

GOOD_HTML = """<html lang="en"><head>
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>
body{font-family:Inter,sans-serif;font-size:14px;color:#1f2937;
 background:#ffffff}
.card{padding:16px;margin:8px;border-radius:8px;display:flex;gap:12px;
 box-shadow:0 1px 2px rgba(0,0,0,.1)}
a:hover{color:#0f766e} :focus-visible{outline:2px solid #0f766e}
.loading{opacity:.6} .empty-state{padding:24px}
.error-message{color:#b91c1c}
@media (max-width:900px){.card{padding:12px}}
@media (max-width:600px){.card{padding:8px;flex-direction:column}}
</style></head><body>
<nav aria-label="Main"><a href="/">Home</a></nav>
<aside class="sidebar">Filters</aside>
<h1>Restaurants</h1><h2>Near you</h2>
<form role="search"><label for="q">Search</label>
<input id="q" type="search"></form>
<div class="restaurant-card product-card">
<img src="x.jpg" alt="Dish"><button>Add to cart</button></div>
<table><tr><th>Order</th></tr></table>
<div role="dialog" aria-label="Checkout">checkout</div>
</body></html>"""

BAD_HTML = """<html><head><style>
p{color:#aaaaaa;background:#ffffff;font-size:11px;padding:7px}
</style></head><body><p>hi</p><img src="x.jpg">
<input type="text"></body></html>"""


class DesignStoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = DesignStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_seed_library_covers_modules(self):
        ov = self.store.overview()
        self.assertGreaterEqual(ov["patterns"], 28)
        for module in MODULES:
            self.assertIn(module, ov["by_module"], module)
        seeds = self.store.search("", limit=100)["results"]
        self.assertTrue(all(p["source"] == "localbotz-seed"
                            for p in seeds))
        self.assertTrue(ov["token_validation"]["ok"])

    def test_add_dedupe_and_supersede(self):
        p = {"title": "Test card", "guidance": "Use clear cards.",
             "module": "marketplace", "component_type": "card",
             "quality": 0.8, "status": "candidate"}
        first = self.store.add_pattern(p)
        again = self.store.add_pattern({**p, "quality": 0.9})
        self.assertTrue(again["deduped"])
        self.assertEqual(first["id"], again["id"])
        self.assertEqual(again["quality"], 0.9)
        newer = self.store.add_pattern(
            {**p, "guidance": "Use clearer cards with prices.",
             "status": "approved"})
        old = self.store.get_pattern(first["id"])
        self.assertEqual(old["status"], "superseded")
        self.assertTrue(any(h["event"] == "superseded"
                            for h in old["history"]))
        self.assertNotEqual(newer["id"], first["id"])

    def test_low_quality_and_secret_refused(self):
        with self.assertRaises(DesignError):
            self.store.add_pattern(
                {"title": "Weak", "guidance": "Meh.",
                 "quality": 0.1, "status": "candidate"})
        failed = self.store.add_pattern(
            {"title": "Weak but recorded", "guidance": "Meh.",
             "quality": 0.1, "status": "failed"})
        self.assertEqual(failed["status"], "failed")
        with self.assertRaises(DesignError):
            self.store.add_pattern(
                {"title": "Leak",
                 "guidance": "api_key = sk-1234567890abcdef1234",
                 "quality": 0.9})

    def test_search_ranking_and_filters(self):
        out = self.store.search("checkout", module="b2c-ecommerce")
        self.assertTrue(out["results"])
        self.assertIn("checkout",
                      out["results"][0]["title"].lower()
                      + out["results"][0]["guidance"].lower())
        filtered = self.store.search(
            "", module="inventory", min_quality=0.8)
        self.assertTrue(all(p["module"] == "inventory"
                            and p["quality"] >= 0.8
                            for p in filtered["results"]))
        self.assertIn("no embeddings", out["method"])

    def test_analyze_html_extraction(self):
        a = analyze_html(GOOD_HTML, url="https://example.com/x?y=1")
        self.assertEqual(a["url"], "https://example.com/x")
        for component in ("navigation", "sidebar", "search",
                          "form", "data-table", "dialog"):
            self.assertIn(component, a["components"], component)
        self.assertTrue(a["palette"])
        self.assertEqual(a["typography"]["families"][0]["family"],
                         "Inter")
        self.assertIn(600, a["responsive"]["breakpoints_px"])
        self.assertEqual(a["responsive"]["basis"],
                         "inferred-from-css")
        self.assertEqual(a["accessibility"]["images_with_alt"], 1)
        self.assertEqual(a["accessibility"]["inputs_labelled"], 1)
        self.assertGreater(a["scores"]["overall"], 0.7)
        bad = analyze_html(BAD_HTML)
        self.assertLess(bad["scores"]["overall"],
                        a["scores"]["overall"])
        self.assertTrue(bad["weaknesses"])

    def test_contrast_and_token_validation(self):
        self.assertEqual(contrast_ratio("#000000", "#ffffff"), 21.0)
        self.assertLess(contrast_ratio("#aaaaaa", "#ffffff"), 4.5)
        good = validate_tokens(default_tokens("food-delivery"))
        self.assertTrue(good["ok"], good)
        broken = default_tokens()
        broken["color"]["light"]["text"] = "#cccccc"
        broken["spacing"]["scale"] = [0, 7, 16]
        result = validate_tokens(broken)
        self.assertFalse(result["ok"])
        self.assertTrue(result["defects"])

    def test_strategy_per_module_and_style(self):
        for module, style in (
                ("restaurant-management", "food-delivery"),
                ("admin-dashboard", "data-dense-admin"),
                ("b2c-ecommerce", "conversion-ecommerce"),
                ("general", "premium-minimal")):
            s = self.store.strategy("Improve the listing page",
                                    module=module, style=style)
            self.assertEqual(s["module"], module)
            self.assertEqual(s["style"], style)
            self.assertGreaterEqual(len(s["selected_patterns"]), 4)
            self.assertTrue(s["approval_required"])
            self.assertIn("Design brief", s["design_brief"])
            self.assertTrue(s["token_validation"]["ok"])

    def test_workflow_approval_gate_and_learning(self):
        run = self.store.create_workflow(
            "Improve restaurant listing",
            module="restaurant-management", style="food-delivery")
        self.assertEqual(run["status"], "awaiting-approval")
        steps = {s["step"]: s["status"] for s in run["steps"]}
        self.assertEqual(steps["approval-gate"],
                         "awaiting-approval")
        with self.assertRaises(DesignError):
            self.store.coding_brief(workflow_id=run["id"])
        done = self.store.decide_workflow(
            run["id"], "approve", evaluation_html=GOOD_HTML,
            outcome="successful")
        self.assertEqual(done["status"], "evaluated")
        self.assertIn("evaluation", done)
        brief = self.store.coding_brief(workflow_id=run["id"])
        self.assertIn("Design brief", brief["task_prefix"])
        rejected = self.store.create_workflow("Another page")
        out = self.store.decide_workflow(rejected["id"], "reject")
        self.assertEqual(out["status"], "rejected")

    def test_evaluation_scoring_and_feedback_loop(self):
        pattern = self.store.search(
            "checkout", module="b2c-ecommerce")["results"][0]
        before = pattern["quality"]
        ev = self.store.evaluate(
            html=BAD_HTML, target="bad page",
            pattern_ids=[pattern["id"]], outcome="failed")
        self.assertTrue(ev["defects"])
        self.assertTrue(all(d["fix"] for d in ev["defects"]))
        after = self.store.get_pattern(pattern["id"])
        self.assertLess(after["quality"], before)
        self.assertEqual(after["status"], "failed")
        self.assertEqual(len(self.store.list_evaluations()), 1)

    def test_compare_and_candidate_extraction(self):
        good, bad = analyze_html(GOOD_HTML), analyze_html(BAD_HTML)
        ranked = self.store.compare([bad, good])["ranking"]
        self.assertEqual(ranked[0]["overall"],
                         good["scores"]["overall"])
        candidate = self.store.save_analysis_candidate(
            good, module="food-delivery")
        self.assertEqual(candidate["status"], "candidate")
        self.assertIn("do not copy", candidate["guidance"].lower())

    def test_analyze_url_with_injected_fetcher_and_ssrf(self):
        store = DesignStore(Path(self.tmp.name) / "b",
                            fetcher=lambda url: GOOD_HTML)
        out = store.analyze_url("https://example.com/page")
        self.assertTrue(out["ok"])
        with self.assertRaises(DesignError):
            store.analyze_url("http://127.0.0.1/admin")
        with self.assertRaises(DesignError):
            store.analyze_url("file:///etc/passwd")

    def test_screenshot_status_is_honest(self):
        status = screenshot_status()
        self.assertIn("available", status)
        if not status["available"]:
            self.assertIn("unavailable", status["note"])

    def test_routes_dispatch(self):
        status, payload = design_routes(
            self.store, "GET", "/design-intelligence/overview",
            {}, {})
        self.assertEqual(status, 200)
        self.assertIn("patterns", payload)
        status, payload = design_routes(
            self.store, "POST", "/design-intelligence/analyze", {},
            {"html": GOOD_HTML})
        self.assertEqual(status, 200)
        self.assertTrue(payload["ok"])
        status, _ = design_routes(
            self.store, "GET", "/design-intelligence/nope", {}, {})
        self.assertEqual(status, 404)


class IntegrationTests(unittest.TestCase):
    def test_builtin_tool_registered_and_callable(self):
        from builtin_tools import TOOL_BY_ID, BuiltinToolsStore
        self.assertIn("design-intelligence", TOOL_BY_ID)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        design = DesignStore(Path(tmp.name))

        class FakeSidecar:
            def design_intelligence_store(self):
                return design

        tools = BuiltinToolsStore(Path(tmp.name),
                                  sidecar=FakeSidecar())
        out = tools.call("localbotz", "design-intelligence",
                         "search", {"query": "checkout"},
                         approved=True)
        self.assertEqual(out["status"], "ok")
        self.assertTrue(out["result"]["results"])
        # Mutating action asks first under the default permission.
        gated = tools.call(
            "localbotz", "design-intelligence", "save_learning",
            {"title": "Learned", "guidance": "It worked."})
        self.assertEqual(gated["status"], "needs_approval")

    def test_catalog_design_role_and_presets_resolve(self):
        from agents_catalog import (DESIGN_AGENT_NAMES,
                                    verified_agents)
        from builtin_tools import TOOL_BY_ID
        agents = verified_agents()
        self.assertEqual(len(agents), 117)
        design = [a for a in agents if a["design_intelligence"]]
        self.assertEqual(len(design), len(DESIGN_AGENT_NAMES))
        self.assertGreaterEqual(len(design), 30)
        for agent in agents:
            for tool in agent["tools"]:
                self.assertIn(tool, TOOL_BY_ID,
                              f"{agent['name']}: {tool}")
            self.assertTrue(all(isinstance(s, str) and s
                                for s in agent["skills"]))
        for agent in design:
            self.assertIn("design-intelligence", agent["tools"])
            self.assertIn("design-intelligence", agent["skills"])
        names = {a["name"] for a in agents}
        for name in ("Frontend Design Engineer",
                     "Design System Architect",
                     "Design Intelligence Researcher",
                     "Visual QA Reviewer"):
            self.assertIn(name, names)

    def test_coding_brief_hook(self):
        from coding import CodingStore
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        coding = CodingStore(Path(tmp.name))
        app = coding.generate_app(
            "Test Shop", "A small shop", use_model=False,
            design_brief="Design brief: use clear product cards.")
        self.assertEqual(app["generated_by"], "template")
        self.assertTrue(app["files"])


if __name__ == "__main__":
    unittest.main()
