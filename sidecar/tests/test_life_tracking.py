"""Life Tracking tests — parse, CRUD, aggregation, correlation,
vision confirm gate, NL query validation, CSV, privacy delete.

Run: python3 -m unittest sidecar.tests.test_life_tracking
"""
import json
import sys
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from life_tracking import (  # noqa: E402
    LifeTrackingStore, TrackError, parse_quick_text, pearson)


def offline(messages):
    raise RuntimeError("offline")


class LifeTrackingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = LifeTrackingStore(
            Path(self.tmp.name), chat_fn=offline)

    def test_seed_and_custom_tracker_crud(self):
        ids = [t["id"] for t in self.store.list_trackers()]
        for expected in ("water", "nutrition", "sleep", "workout",
                         "finance", "habits", "weight"):
            self.assertIn(expected, ids)
        custom = self.store.create_tracker({
            "name": "Reading", "category": "habits", "unit": "pages",
            "goal_daily": 20, "fields": ["book"]})
        self.assertEqual(custom["fields"][0]["key"], "book")
        updated = self.store.update_tracker(
            {"id": custom["id"], "goal_daily": 30})
        self.assertEqual(updated["goal_daily"], 30)
        self.store.log(custom["id"], 12, {"book": "Dune"})
        self.assertEqual(self.store.day_total(
            custom["id"], date.today().isoformat()), 12)
        self.store.delete_tracker(custom["id"])
        with self.assertRaises(TrackError):
            self.store.get_tracker(custom["id"])
        # Built-in delete deactivates, keeps history.
        result = self.store.delete_tracker("water")
        self.assertTrue(result["deactivated"])

    def test_quick_parse_rules_and_confirm_gate(self):
        p = parse_quick_text("drank 500ml water")
        self.assertEqual((p["tracker_id"], p["value"]), ("water", 500))
        self.assertEqual(parse_quick_text("drank 2 glasses of water")
                         ["value"], 500)
        self.assertEqual(parse_quick_text("slept 7.5 hours")["value"],
                         7.5)
        spent = parse_quick_text("spent 200 on fuel")
        self.assertEqual(spent["tracker_id"], "finance")
        self.assertEqual(spent["fields"]["category"], "fuel")
        proposal = self.store.quick_parse("drank 500ml water")
        self.assertTrue(proposal["needs_confirm"])
        with self.assertRaises(TrackError):
            self.store.quick_confirm(proposal, confirmed=False)
        self.assertEqual(self.store.entries("water"), [])
        entry = self.store.quick_confirm(proposal, confirmed=True)
        self.assertEqual(entry["value"], 500)
        with self.assertRaises(TrackError):
            self.store.quick_parse("flibberty gibbet")

    def test_quick_parse_ai_json(self):
        store = LifeTrackingStore(
            Path(self.tmp.name) / "ai",
            chat_fn=lambda m: json.dumps(
                {"tracker_id": "nutrition", "value": 450,
                 "fields": {"food": "biryani", "protein_g": 25},
                 "note": "biryani lunch"}))
        p = store.quick_parse("had biryani for lunch")
        self.assertEqual(p["source"], "ai")
        self.assertEqual(p["fields"]["protein_g"], 25)

    def test_vision_confirm_gate_mock(self):
        store = LifeTrackingStore(
            Path(self.tmp.name) / "vision", chat_fn=offline,
            vision_fn=lambda img, mime, prompt: json.dumps(
                {"tracker_id": "nutrition", "value": 620,
                 "fields": {"food": "burger", "protein_g": 30,
                            "carbs_g": 45, "fat_g": 32},
                 "note": "burger meal", "confidence": 0.7}))
        proposal = store.vision_parse("aGVsbG8=", "image/jpeg")
        self.assertTrue(proposal["labelled_estimate"])
        self.assertEqual(proposal["estimates"]["calories"], 620)
        self.assertEqual(store.entries("nutrition"), [])
        with self.assertRaises(TrackError):
            store.quick_confirm(proposal, confirmed=False)
        entry = store.quick_confirm(proposal, confirmed=True)
        self.assertEqual(entry["source"], "vision")
        with self.assertRaises(TrackError):
            self.store.vision_parse("aGVsbG8=")  # offline, no vision

    def test_aggregation_streak_breakdown(self):
        today = date.today()
        for i in range(5):
            d = (today - timedelta(days=i)).isoformat()
            self.store.log("water", 1000 + i * 100, on_date=d)
            self.store.log("finance", 100, {"category": "fuel"},
                           on_date=d)
        self.store.log("finance", 50, {"category": "food"})
        self.assertEqual(self.store.streak("water"), 5)
        data = self.store.analytics(7)
        self.assertEqual(data["totals"]["water"]["days_logged"], 5)
        self.assertEqual(len(data["series"]["water"]), 7)
        breakdown = {b["label"]: b["total"]
                     for b in data["breakdowns"]["finance"]}
        self.assertEqual(breakdown, {"fuel": 500, "food": 50})
        dash = self.store.dashboard()
        self.assertEqual(dash["today"]["water"]["total"], 1000)
        self.assertIn("not medical advice", dash["disclaimer"])
        self.assertTrue(dash["feed_card"]["lines"])

    def test_correlation_calc(self):
        self.assertEqual(pearson([1, 2, 3, 4], [2, 4, 6, 8]), 1.0)
        self.assertEqual(pearson([1, 2, 3, 4], [8, 6, 4, 2]), -1.0)
        self.assertIsNone(pearson([1, 2], [1, 2]))
        today = date.today()
        for i in range(6):
            d = (today - timedelta(days=i)).isoformat()
            self.store.log("sleep", 6 + i * 0.4, on_date=d)
            self.store.log("workout", 10 + i * 10, on_date=d)
        corrs = self.store.analytics(7)["correlations"]
        pair = [c for c in corrs
                if {c["a"], c["b"]} == {"sleep", "workout"}]
        self.assertTrue(pair and pair[0]["r"] > 0.9)

    def test_nl_query_validation(self):
        self.store.log("finance", 200, {"category": "fuel"})
        self.store.log("finance", 80, {"category": "food"})
        result = self.store.ask("how much did I spend by category "
                                "this week?")
        self.assertFalse(result["ai_used"])
        rows = {r["label"]: r["value"] for r in result["rows"]}
        self.assertEqual(rows, {"fuel": 200, "food": 80})
        # Raw SQL / bad enums are refused, never executed.
        for bad in ({"tracker_id": "water", "sql": "DROP TABLE x"},
                    {"tracker_id": "water", "metric": "median"},
                    {"tracker_id": "water", "group_by": "evil"},
                    {"tracker_id": "nope", "metric": "sum"}):
            with self.assertRaises(TrackError):
                self.store.run_query(bad)
        ok = self.store.run_query({"tracker_id": "finance",
                                   "metric": "sum",
                                   "group_by": "category"})
        self.assertEqual(sum(r["value"] for r in ok["rows"]), 280)

    def test_csv_roundtrip_and_delete_all(self):
        self.store.log("water", 750, note="morning")
        exported = self.store.export_csv()
        other = LifeTrackingStore(Path(self.tmp.name) / "b",
                                  chat_fn=offline)
        result = other.import_csv(exported["csv"])
        self.assertEqual(result["imported"], 1)
        self.assertEqual(other.entries("water")[0]["value"], 750)
        with self.assertRaises(TrackError):
            other.delete_all("yes")
        other.delete_all("DELETE")
        self.assertEqual(other.entries(), [])

    def test_mcp_confirm_flow(self):
        result = self.store.mcp("track_log",
                                {"text": "drank 300ml water"})
        self.assertTrue(result["needs_confirm"])
        self.assertEqual(self.store.entries("water"), [])
        done = self.store.mcp("track_log", {
            "confirmed": True, "proposal": result["proposal"]})
        self.assertEqual(done["entry"]["value"], 300)
        answer = self.store.mcp("track_query",
                                {"question": "water this week"})
        self.assertIn("answer", answer)


if __name__ == "__main__":
    unittest.main()
