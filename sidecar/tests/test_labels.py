"""Labels: CRUD, assign/bulk, filter, rename/delete usage."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from labels import LabelsError, LabelsStore, labels_routes  # noqa: E402


class LabelsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = LabelsStore(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def make(self, **kw):
        data = {"kind": "agent", "name": "Sales team"}
        data.update(kw)
        return self.store.create_label(data)

    def test_create_defaults_and_validation(self):
        label = self.make()
        self.assertEqual(label["scope"], "personal")
        self.assertEqual(label["usage_count"], 0)
        self.assertTrue(label["color"].startswith("#"))
        with self.assertRaises(LabelsError):  # duplicate name
            self.make(name="sales TEAM")
        team = self.make(scope="team")  # same name, other scope ok
        self.assertEqual(team["scope"], "team")
        with self.assertRaises(LabelsError):
            self.make(kind="bogus", name="X")
        with self.assertRaises(LabelsError):
            self.make(name="  ")
        with self.assertRaises(LabelsError):
            self.make(name="Bad colour", color="red")

    def test_list_filter_by_kind_scope_and_name(self):
        self.make()
        self.make(name="Design", scope="team")
        self.store.create_label(
            {"kind": "task", "name": "Urgent",
             "description": "Do today"})
        self.assertEqual(
            len(self.store.list_labels(kind="agent")), 2)
        self.assertEqual(
            len(self.store.list_labels(scope="team")), 1)
        self.assertEqual(
            [r["name"] for r in self.store.list_labels(query="urg")],
            ["Urgent"])
        self.assertEqual(
            [r["name"] for r in
             self.store.list_labels(query="today")], ["Urgent"])

    def test_assign_bulk_and_entity_kind_rules(self):
        label = self.make()
        result = self.store.bulk_assign(
            label["id"], "employee", ["maya", "ravi", "maya"])
        self.assertEqual((result["added"],
                          result["already_labelled"]), (2, 0))
        again = self.store.assign(label["id"], "employee", "maya")
        self.assertEqual((again["added"],
                          again["already_labelled"]), (0, 1))
        with self.assertRaises(LabelsError):  # agent label on task
            self.store.assign(label["id"], "task", "t1")
        task_label = self.store.create_label(
            {"kind": "task", "name": "Urgent"})
        self.store.assign(task_label["id"], "goal", "g1")
        self.store.assign(task_label["id"], "task", "t1")
        self.assertEqual(task_label["usage_count"], 0)
        listed = self.store.list_labels(kind="task")[0]
        self.assertEqual(listed["usage_count"], 2)

    def test_assignments_and_filter(self):
        sales = self.make()
        vip = self.make(name="VIP")
        self.store.bulk_assign(sales["id"], "employee",
                               ["maya", "ravi"])
        self.store.assign(vip["id"], "employee", "maya")
        assigned = self.store.assignments_for("employee")
        self.assertEqual(
            [l["name"] for l in assigned["maya"]],
            ["Sales team", "VIP"])
        self.assertEqual(
            self.store.filter_entity_ids(
                "employee", [sales["id"]]), ["maya", "ravi"])
        self.assertEqual(  # ALL labels required
            self.store.filter_entity_ids(
                "employee", [sales["id"], vip["id"]]), ["maya"])
        self.assertIsNone(
            self.store.filter_entity_ids("employee", []))
        self.assertEqual(
            self.store.entities_with_label(sales["id"], "employee"),
            ["maya", "ravi"])

    def test_rename_keeps_assignments_delete_removes_them(self):
        label = self.make()
        self.store.bulk_assign(label["id"], "bot", ["b1", "b2"])
        renamed = self.store.update_label(
            label["id"], {"name": "Revenue", "scope": "team"})
        self.assertEqual(renamed["name"], "Revenue")
        self.assertEqual(renamed["usage_count"], 2)
        self.assertEqual(
            [l["name"] for l in
             self.store.assignments_for("bot")["b1"]], ["Revenue"])
        other = self.make(name="Other", scope="team")
        with self.assertRaises(LabelsError):  # rename clash
            self.store.update_label(other["id"], {"name": "revenue"})
        deleted = self.store.delete_label(label["id"])
        self.assertEqual(deleted["assignments_removed"], 2)
        self.assertEqual(self.store.assignments_for("bot"), {})
        with self.assertRaises(LabelsError):
            self.store.delete_label(label["id"])

    def test_unassign_and_bulk_unassign(self):
        label = self.make()
        self.store.bulk_assign(label["id"], "agent",
                               ["a1", "a2", "a3"])
        self.assertEqual(self.store.unassign(
            label["id"], "agent", "a1")["removed"], 1)
        self.assertEqual(self.store.bulk_unassign(
            label["id"], "agent", ["a2", "a3", "nope"])["removed"], 2)
        self.assertEqual(self.store.overview()["total_assignments"], 0)

    def test_routes(self):
        status, payload = labels_routes(
            self.store, "POST", "/labels/create", {},
            {"kind": "task", "name": "Urgent"})
        self.assertEqual(status, 200)
        label_id = payload["label"]["id"]
        status, payload = labels_routes(
            self.store, "POST", "/labels/bulk-assign", {},
            {"label_id": label_id, "entity_type": "task",
             "entity_ids": ["t1", "t2"]})
        self.assertEqual(payload["added"], 2)
        status, payload = labels_routes(
            self.store, "GET", "/labels/list",
            {"kind": "task", "scope": "personal", "q": "urg"}, {})
        self.assertEqual(len(payload["labels"]), 1)
        status, payload = labels_routes(
            self.store, "POST", "/labels/filter", {},
            {"entity_type": "task", "label_ids": [label_id]})
        self.assertEqual(payload["entity_ids"], ["t1", "t2"])
        self.assertIsNone(labels_routes(
            self.store, "GET", "/labels/nope", {}, {}))


if __name__ == "__main__":
    unittest.main()
