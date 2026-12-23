"""Create Agent dialog backend: avatar/device on employees,
plan gating, and device routing for tasks."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from employees import (  # noqa: E402
    EmployeesError, EmployeesStore, device_route,
    normalize_device)


class CreateAgentDeviceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.routed = []

        def device_runner(employee, task, messages):
            self.routed.append(
                (employee["handle"], task["device_route"]))
            if task["device_route"] == "cloud-host":
                return {"text": "waiting for approval",
                        "waiting": True,
                        "device_note": "host waking"}
            return {"text": f"ran on {task['device_route']}",
                    "device_note": "temporary files discarded"}

        self.store = EmployeesStore(
            self.tmp.name,
            chat_fn=lambda model, messages: "local answer",
            device_runner=device_runner)

    def tearDown(self):
        self.tmp.cleanup()

    def test_create_with_avatar_and_auto_device(self):
        emp = self.store.create_employee({
            "name": "Margot",
            "avatar": {"emoji": "🦉", "color": "#166534"},
            "device": {"kind": "auto"}, "plan": "free"})
        self.assertEqual(emp["handle"], "margot")
        self.assertEqual(emp["avatar"]["emoji"], "🦉")
        self.assertEqual(emp["device"]["kind"], "auto")
        self.assertEqual(emp["device"]["status"], "online")
        task = self.store.create_task("margot", "hello")
        self.assertEqual(task["device_route"], "local")
        self.assertEqual(task["answer"], "local answer")
        self.assertEqual(self.routed, [])

    def test_handle_auto_unique_from_name(self):
        self.store.create_employee({"name": "Margot"})
        second = self.store.create_employee({"name": "Margot"})
        self.assertEqual(second["handle"], "margot-2")

    def test_cloud_host_plan_gated(self):
        with self.assertRaises(EmployeesError):
            self.store.create_employee({
                "name": "Hosty", "plan": "free",
                "device": {"kind": "cloud-host",
                           "host_id": "host_1"}})
        emp = self.store.create_employee({
            "name": "Hosty", "plan": "pro",
            "device": {"kind": "cloud-host",
                       "host_id": "host_1"}})
        self.assertEqual(emp["device"]["status"], "sleeping")
        self.assertEqual(emp["device"]["workspace"],
                         "~/localbotz-agents/hosty")

    def test_cloud_host_needs_host_and_cli_needs_agent(self):
        with self.assertRaises(EmployeesError):
            normalize_device({"kind": "cloud-host"}, plan="pro")
        with self.assertRaises(EmployeesError):
            normalize_device({"kind": "cli"})
        with self.assertRaises(EmployeesError):
            normalize_device({"kind": "moon"})

    def test_sandbox_task_routes_to_device(self):
        self.store.create_employee({
            "name": "Sandy", "plan": "free",
            "device": {"kind": "cloud-sandbox"}})
        task = self.store.create_task("sandy", "do it")
        self.assertEqual(task["device_route"], "cloud-sandbox")
        self.assertEqual(task["status"], "done")
        self.assertIn("cloud-sandbox", task["answer"])
        self.assertIn("discarded", task["device_note"])
        self.assertEqual(self.routed,
                         [("sandy", "cloud-sandbox")])

    def test_cloud_host_task_waits_not_faked(self):
        self.store.create_employee({
            "name": "Hosty", "plan": "team",
            "device": {"kind": "cloud-host",
                       "host_id": "host_1"}})
        task = self.store.create_task("hosty", "run overnight")
        self.assertEqual(task["status"], "waiting")
        self.assertEqual(task["device_route"], "cloud-host")
        status = self.store.device_status("hosty")
        self.assertEqual(status["route"], "cloud-host")

    def test_cli_task_routes_to_cli_agent(self):
        emp = self.store.create_employee({
            "name": "Coder", "plan": "free",
            "device": {"kind": "cli",
                       "cli_agent": "claude-code"}})
        self.assertEqual(emp["device"]["cli_agent"],
                         "claude-code")
        task = self.store.create_task("coder", "fix tests")
        self.assertEqual(task["device_route"], "cli")
        self.assertEqual(task["status"], "done")

    def test_update_device_and_route_helper(self):
        self.store.create_employee({"name": "Margot"})
        updated = self.store.update_employee("margot", {
            "plan": "pro",
            "avatar": {"emoji": "🦊", "color": "bad"},
            "device": {"kind": "cloud-host",
                       "host_id": "host_9"}})
        self.assertEqual(updated["avatar"]["emoji"], "🦊")
        self.assertEqual(updated["avatar"]["color"], "#0e7490")
        self.assertEqual(device_route(updated["device"]),
                         "cloud-host")
        self.assertEqual(device_route({"kind": "auto"}), "local")
        self.assertEqual(device_route(None), "local")


if __name__ == "__main__":
    unittest.main()
