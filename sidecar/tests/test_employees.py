"""AI Employees tests — CRUD/files, task lifecycle with a mock
model, backup/restore, permission scopes, model change keeping
the employee, kill switch, team templates, studio honesty."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from employees import EmployeesError, EmployeesStore, openapi_spec


def make_store(tmp):
    calls = []

    def chat(model, messages):
        calls.append((model, messages))
        last = messages[-1]["content"]
        return {"text": f"Done: {last}\n\n```file:note.md\n"
                        f"answer file\n```",
                "model": model, "provider": "mock",
                "input_tokens": 10, "output_tokens": 5}

    return EmployeesStore(tmp, chat_fn=chat), calls


class EmployeesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, self.calls = make_store(self.tmp)

    def test_crud_and_files(self):
        emp = self.store.create_employee({
            "handle": "@Maya", "name": "Maya",
            "role": "Marketing Lead", "department": "Marketing",
            "model": "hub-quality"})
        self.assertEqual(emp["handle"], "maya")
        detail = self.store.get_employee("maya")
        paths = [f["path"] for f in detail["files"]]
        self.assertIn("IDENTITY.md", paths)
        self.assertIn("SOUL.md", paths)
        self.assertIn("MEMORY.md", paths)
        self.store.write_file("maya", "skills/seo.md",
                              "# SEO\nUse plain titles.\n")
        self.assertIn("plain titles",
                      self.store.read_file(
                          "maya", "skills/seo.md")["content"])
        with self.assertRaises(EmployeesError):
            self.store.write_file("maya", "../evil.md", "x")
        with self.assertRaises(EmployeesError):
            self.store.create_employee({"handle": "maya"})
        self.store.update_employee("maya", {"role": "CMO"})
        self.assertEqual(
            self.store.get_employee("maya")["role"], "CMO")

    def test_task_lifecycle_mock_model(self):
        self.store.create_employee({
            "handle": "leo", "role": "Writer",
            "department": "Creative", "model": "hub-fast"})
        task = self.store.create_task(
            "leo", "Write a launch post", task_type="writing")
        self.assertEqual(task["code"], "W-0001")
        self.assertEqual(task["status"], "done")
        self.assertIn("launch post", task["answer"])
        self.assertEqual(task["files"][0]["name"], "note.md")
        # identity/memory/skills reached the system prompt
        system = self.calls[0][1][0]["content"]
        self.assertIn("IDENTITY.md", system)
        self.assertIn("SOUL.md", system)
        # follow-up continues the thread
        task2 = self.store.reply_task("W-0001", "Shorter please")
        self.assertEqual(len(task2["messages"]), 4)
        self.assertEqual(self.store.wait_task("W-0001")["code"],
                         "W-0001")
        video = self.store.create_task(
            "leo", "Plan a reel", task_type="video")
        self.assertTrue(video["code"].startswith("V-"))
        batch = self.store.create_batch(
            "leo", ["One", "Two", "Three"])
        self.assertEqual(batch["count"], 3)

    def test_backup_restore_export(self):
        self.store.create_employee({"handle": "ada",
                                    "role": "Engineer",
                                    "department": "Engineering"})
        self.store.write_file("ada", "MEMORY.md",
                              "# Memory\nVersion one.\n")
        snap = self.store.backup_employee("ada")["snapshot"]
        self.store.write_file("ada", "MEMORY.md",
                              "# Memory\nVersion two.\n")
        self.store.restore_backup("ada", snap)
        self.assertIn("Version one", self.store.read_file(
            "ada", "MEMORY.md")["content"])
        exported = self.store.export_employee("ada")
        self.assertTrue(exported["zip_base64"])
        self.assertLessEqual(
            len(self.store.list_backups("ada")), 30)

    def test_permission_scopes(self):
        read_key = self.store.create_agent_key("reader", ["read"])
        gen_key = self.store.create_agent_key(
            "maker", ["generate"])
        staff_key = self.store.create_agent_key("boss", ["staff"])
        self.assertEqual(self.store.check_key(
            read_key["key"], "read")["name"], "reader")
        with self.assertRaises(EmployeesError):
            self.store.check_key(read_key["key"], "generate")
        # generate implies read; staff implies all
        self.store.check_key(gen_key["key"], "read")
        self.store.check_key(gen_key["key"], "generate")
        with self.assertRaises(EmployeesError):
            self.store.check_key(gen_key["key"], "staff")
        self.store.check_key(staff_key["key"], "staff")
        self.store.check_key(staff_key["key"], "generate")
        with self.assertRaises(EmployeesError):
            self.store.check_key("lbz_emp_wrong", "read")
        # raw key never listed back
        listed = self.store.list_agent_keys()
        self.assertNotIn("key_hash", listed[0])
        self.store.revoke_agent_key(read_key["id"])
        with self.assertRaises(EmployeesError):
            self.store.check_key(read_key["key"], "read")

    def test_model_change_keeps_employee_and_kill_switch(self):
        self.store.create_employee({
            "handle": "kim", "role": "QA",
            "department": "Engineering", "model": "hub-fast"})
        self.store.create_task("kim", "Check the build",
                               task_type="code")
        moved = self.store.set_model("kim", "hub-quality")
        self.assertEqual(moved["model"], "hub-quality")
        memory = self.store.read_file("kim", "MEMORY.md")["content"]
        self.assertIn("carry over", memory)
        self.assertIn("C-0001", memory)
        self.assertEqual(len(self.store.list_tasks("kim")), 1)
        # engineering prompt carries coding guidelines by default
        system = self.calls[-1][1][0]["content"]
        self.assertIn("Coding guidelines", system)
        self.store.set_paused(True)
        with self.assertRaises(EmployeesError):
            self.store.create_task("kim", "More work")
        self.store.set_paused(False)
        self.assertEqual(self.store.create_task(
            "kim", "More work")["status"], "done")

    def test_team_templates_studio_openapi(self):
        result = self.store.create_team("marketing")
        self.assertEqual(len(result["created"]), 3)
        again = self.store.create_team("marketing")
        self.assertEqual(len(again["skipped_existing"]), 3)
        studio = self.store.studio_generate(
            "maya", "image", "Product on a desk")
        self.assertEqual(studio["status"], "needs_provider")
        spec = openapi_spec()
        self.assertIn("/v1/employees", spec["paths"])
        self.assertIn("/v1/tasks", spec["paths"])
        audit = self.store.list_audit()
        self.assertTrue(any(a["action"] == "task_create"
                            or a["action"] == "employee_create"
                            for a in audit))


if __name__ == "__main__":
    unittest.main()
