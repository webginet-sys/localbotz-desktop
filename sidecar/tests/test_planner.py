import base64
import io
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from planner import (PlannerStore, PlannerError, eval_formula,
                     markdown_to_blocks, blocks_to_markdown,
                     planner_routes)


def b64(data):
    if isinstance(data, str):
        data = data.encode()
    return base64.b64encode(data).decode()


class PlannerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = PlannerStore(Path(self.tmp.name))

    def tearDown(self):
        self.tmp.cleanup()

    def test_seed_starters(self):
        ov = self.store.overview()
        titles = [p["title"] for p in ov["pages"]]
        self.assertIn("Content plan", titles)
        self.assertIn("Clients", titles)
        self.assertIn("This week", titles)
        content = next(p for p in ov["pages"] if p["title"] == "Content plan")
        q = self.store.query_db(content["id"])
        self.assertEqual(q["views"][0]["type"], "board")
        self.assertEqual(len(q["rows"]), 2)

    def test_block_ops_and_markdown_roundtrip(self):
        page = self.store.create_page("Notes")
        r = self.store.block_op(page["id"], "add",
                                block={"type": "h1", "text": "Hello"})
        bid = r["block"]["id"]
        self.store.block_op(page["id"], "add",
                            block={"type": "todo", "text": "Ship",
                                   "checked": True})
        self.store.block_op(page["id"], "update", block_id=bid,
                            text="Hello world")
        md = blocks_to_markdown(self.store.get(page["id"])["data"]["blocks"])
        self.assertIn("# Hello world", md)
        self.assertIn("- [x] Ship", md)
        blocks = markdown_to_blocks(md)
        self.assertEqual(blocks[0]["type"], "h1")
        self.assertTrue(blocks[1]["checked"])
        self.store.block_op(page["id"], "delete", block_id=bid)
        with self.assertRaises(PlannerError):
            self.store.block_op(page["id"], "delete", block_id=bid)

    def test_formula(self):
        self.assertEqual(eval_formula('prop("Views") * 2 + 1',
                                      {"Views": 10}), 21)
        self.assertEqual(eval_formula('if(prop("Views") > 5, "hot", "cold")',
                                      {"Views": 9}), "hot")
        with self.assertRaises(PlannerError):
            eval_formula('__import__("os")', {})

    def test_database_views_filter_sort_totals(self):
        db = self.store.create_page("Sales", kind="database")
        props = db["data"]["properties"]
        amount = {"id": "amt", "name": "Amount", "type": "number",
                  "options": []}
        double = {"id": "dbl", "name": "Double", "type": "formula",
                  "options": [], "formula": 'prop("Amount") * 2'}
        self.store.update_page(db["id"],
                               properties=props + [amount, double])
        status = props[1]["id"]
        self.store.add_row(db["id"], "A", {status: "Done", "amt": 10})
        self.store.add_row(db["id"], "B", {status: "Done", "amt": 30})
        self.store.add_row(db["id"], "C", {status: "In progress",
                                           "amt": 5})
        q = self.store.query_db(db["id"], {
            "filters": [{"prop": status, "op": "is", "value": "Done"}],
            "sorts": [{"prop": "amt", "dir": "desc"}],
            "group_by": status})
        self.assertEqual([r["title"] for r in q["rows"]], ["B", "A"])
        self.assertEqual(q["rows"][0]["props"]["dbl"], 60)
        self.assertEqual(q["totals"]["amt"]["sum"], 40)
        self.assertEqual(q["totals"]["amt"]["average"], 20)
        self.assertEqual(len(q["groups"]["Done"]), 2)
        # every row is a page
        row = self.store.get(q["rows"][0]["id"])
        self.assertEqual(row["kind"], "row")

    def test_import_export(self):
        r = self.store.import_data("notes.md", b64("# Title\n\n- [ ] Task"))
        self.assertEqual(r["created"][0]["title"], "notes")
        r = self.store.import_data(
            "clients.csv", b64("Name,Email,Value\nAcme,a@b.com,500\n"))
        db_id = r["created"][0]["id"]
        q = self.store.query_db(db_id)
        self.assertEqual(q["rows"][0]["title"], "Acme")
        out = self.store.export_data("csv", db_id)
        self.assertIn("Acme", out["content"])
        portable = self.store.export_data("portable")
        self.assertEqual(portable["filename"], "localbotz-planner.html")
        self.assertIn("showSaveFilePicker", portable["content"])
        md = self.store.export_data("markdown")
        self.assertIn("Content plan", md["content"])

    def test_import_zip_notion_obsidian(self):
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w") as zf:
            zf.writestr("Vault/Ideas/One.md", "# One\n\nHello")
            zf.writestr("Vault/Tasks.csv", "Name,Status\nJob,Done\n")
        r = self.store.import_data("vault.zip", b64(buf.getvalue()))
        titles = [c["title"] for c in r["created"]]
        self.assertIn("One", titles)
        self.assertIn("Ideas", titles)

    def test_trash_versions_comments_backlinks(self):
        a = self.store.create_page("Alpha")
        b = self.store.create_page("Beta")
        self.store.update_page(b["id"], blocks=[
            {"id": "x", "type": "text", "text": "See [[Alpha]]"}])
        self.assertEqual(self.store.backlinks(a["id"])[0]["title"], "Beta")
        self.store.add_comment(a["id"], "Nice")
        self.assertEqual(len(self.store.comments(a["id"])), 1)
        self.assertTrue(self.store.versions(b["id"]))
        self.store.trash(a["id"])
        self.assertNotIn(a["id"],
                         [p["id"] for p in self.store.overview()["pages"]])
        self.store.trash(a["id"], restore=True)
        self.assertIn(a["id"],
                      [p["id"] for p in self.store.overview()["pages"]])

    def test_ai_propose_deny_apply(self):
        page = self.store.create_page("Plan")
        proposal = self.store.ai_propose(page["id"], "Add launch task")
        # proposal alone changes nothing
        self.assertEqual(self.store.get(page["id"])["data"]["blocks"], [])
        self.store.ai_apply(page["id"], proposal["proposed_markdown"])
        blocks = self.store.get(page["id"])["data"]["blocks"]
        self.assertTrue(any("launch" in b["text"] for b in blocks))

    def test_routes(self):
        status, payload = planner_routes(
            self.store, "GET", "/planner/overview", {}, {})
        self.assertEqual(status, 200)
        self.assertTrue(payload["pages"])


if __name__ == "__main__":
    unittest.main()
