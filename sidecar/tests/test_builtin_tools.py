"""Built-in Tools: registry, permissions, calculator, cards,
approvals, usage, MCP definitions and routes."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from builtin_tools import (  # noqa: E402
    TOOLS, BuiltinToolsError, BuiltinToolsStore, builtin_tools_routes,
    calculate, validate_card,
)

EXPECTED = ["Memory", "Web browsing", "Skill store", "Documents",
            "Credentials", "Works", "Image generation",
            "Video generation", "Agent management", "Cards",
            "Calculator", "Message", "Goal", "Task tools",
            "Canvas", "Planner", "Design Intelligence",
            "Multi-Agent RAG", "LocalBotz Agent"]


class BuiltinToolsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.sent = []
        self.store = BuiltinToolsStore(
            self.tmp.name,
            providers={
                "message": {
                    "channels": lambda args: {"channels": [
                        {"id": "c1", "platform": "telegram"}]},
                    "send": lambda args: self.sent.append(args)
                    or {"sent": True},
                },
                "goal": {
                    "list": lambda args: {"goals": []},
                    "create": lambda args: {"goal": {
                        "title": args["title"]}},
                },
            })

    def tearDown(self):
        self.tmp.cleanup()

    def test_registry_has_19_tools_in_order(self):
        self.assertEqual([t["name"] for t in TOOLS], EXPECTED)
        listing = self.store.list_tools()
        self.assertEqual(listing["count"], 19)
        for tool in listing["tools"]:
            self.assertTrue(tool["icon"])
            self.assertTrue(tool["description"])
            self.assertTrue(tool["actions"])
            self.assertTrue(tool["enabled"])
            self.assertIn(tool["permission"],
                          ("ask", "allow", "deny"))
            self.assertEqual(tool["usage_count"], 0)

    def test_calculator_safe_evaluator(self):
        self.assertEqual(calculate("2 + 3 * 4")["result"], 14)
        self.assertEqual(calculate("(2 + 3) ** 2")["result"], 25)
        self.assertEqual(calculate("sqrt(81) + max(1, 5)")["result"],
                         14)
        self.assertAlmostEqual(calculate("pi * 2")["result"],
                               6.283185307, places=8)
        for bad in ("__import__('os')", "open('x')", "1; 2",
                    "x + 1", "[1,2][0]", "'a' * 3", "1/0",
                    "10**10000", "().__class__", ""):
            with self.assertRaises(BuiltinToolsError, msg=bad):
                calculate(bad)

    def test_calculator_call_counts_usage(self):
        out = self.store.call("localbotz", "calculator",
                              "calculate", {"expression": "6*7"})
        self.assertEqual(out["result"]["result"], 42)
        self.assertEqual(out["usage_count"], 1)
        listing = self.store.list_tools()
        calc = next(t for t in listing["tools"]
                    if t["id"] == "calculator")
        self.assertEqual(calc["usage_count"], 1)
        self.assertIsNotNone(calc["last_used"])

    def test_permission_deny_and_disabled_refuse(self):
        self.store.set_agent_tool("maya", "calculator",
                                  {"permission": "deny"})
        with self.assertRaises(BuiltinToolsError):
            self.store.call("maya", "calculator", "calculate",
                            {"expression": "1+1"})
        # Other agents are unaffected.
        self.assertEqual(
            self.store.call("localbotz", "calculator", "calculate",
                            {"expression": "1+1"})["result"]["result"],
            2)
        self.store.set_agent_tool("maya", "calculator",
                                  {"enabled": False,
                                   "permission": "allow"})
        with self.assertRaises(BuiltinToolsError):
            self.store.call("maya", "calculator", "calculate",
                            {"expression": "1+1"})
        with self.assertRaises(BuiltinToolsError):
            self.store.set_agent_tool("maya", "calculator",
                                      {"permission": "sometimes"})

    def test_ask_permission_approval_flow(self):
        # Goal defaults to ask; create is mutating.
        out = self.store.call("localbotz", "goal", "create",
                              {"title": "Sell 10 units"})
        self.assertEqual(out["status"], "needs_approval")
        pending = self.store.list_approvals()
        self.assertEqual(len(pending), 1)
        decided = self.store.decide_approval(
            out["approval_id"], "approve")
        self.assertEqual(decided["status"], "approved")
        self.assertEqual(
            decided["call"]["result"]["goal"]["title"],
            "Sell 10 units")
        self.assertEqual(self.store.list_approvals(), [])
        with self.assertRaises(BuiltinToolsError):
            self.store.decide_approval(out["approval_id"], "approve")

    def test_message_send_always_asks_even_when_allowed(self):
        self.store.set_agent_tool("localbotz", "message",
                                  {"permission": "allow"})
        out = self.store.call("localbotz", "message", "send",
                              {"channel_id": "c1", "text": "Hi"})
        self.assertEqual(out["status"], "needs_approval")
        self.assertEqual(self.sent, [])
        denied = self.store.decide_approval(
            out["approval_id"], "deny")
        self.assertEqual(denied["status"], "denied")
        self.assertEqual(self.sent, [])

    def test_cards_render_and_list(self):
        card = validate_card({"title": "Sales", "body": "Q3",
                              "fields": {"Total": "100"},
                              "rows": [["A", 1]],
                              "actions": ["Open"]})
        self.assertEqual(card["actions"][0]["label"], "Open")
        with self.assertRaises(BuiltinToolsError):
            validate_card({"body": "no title"})
        out = self.store.call("localbotz", "cards", "render",
                              {"title": "Hello", "body": "World"})
        self.assertEqual(out["result"]["title"], "Hello")
        listed = self.store.call("localbotz", "cards", "list")
        self.assertEqual(len(listed["result"]["cards"]), 1)

    def test_test_button_and_mcp_definitions(self):
        probe = self.store.test_tool("localbotz", "calculator")
        self.assertTrue(probe["ok"])
        self.assertEqual(probe["result"]["result"], 14)
        self.store.set_agent_tool("localbotz", "calculator",
                                  {"enabled": False})
        self.assertFalse(
            self.store.test_tool("localbotz", "calculator")["ok"])
        names = [t["name"] for t in self.store.mcp_tools()]
        self.assertIn("builtin_memory_search", names)
        self.assertIn("builtin_message_send", names)
        self.assertNotIn("builtin_calculator_calculate", names)

    def test_unknown_tool_action_and_routes(self):
        with self.assertRaises(BuiltinToolsError):
            self.store.call("localbotz", "nope", "list")
        with self.assertRaises(BuiltinToolsError):
            self.store.call("localbotz", "goal", "explode")
        status, payload = builtin_tools_routes(
            self.store, "GET", "/builtin-tools/list", {}, None)
        self.assertEqual(status, 200)
        self.assertEqual(payload["count"], 19)
        status, payload = builtin_tools_routes(
            self.store, "POST", "/builtin-tools/call", {},
            {"tool": "calculator", "action": "calculate",
             "args": {"expression": "3*3"}})
        self.assertEqual(payload["result"]["result"], 9)
        self.assertIsNone(builtin_tools_routes(
            self.store, "GET", "/builtin-tools/nope", {}, None))

    def test_unavailable_module_is_honest(self):
        # No sidecar: module-backed tools say so, never fake data.
        probe = self.store.test_tool("localbotz", "memory")
        self.assertFalse(probe["ok"])
        self.assertIn("not available", probe["message"])

    def test_planner_tool_search_create_append_approval(self):
        from planner import PlannerStore
        planner = PlannerStore(self.tmp.name + "-planner")

        class FakeSidecar:
            def planner_store(self_inner):
                return planner
        store = BuiltinToolsStore(self.tmp.name + "-tools",
                                  sidecar=FakeSidecar())
        overview = store.call("content-planner", "planner", "overview")
        titles = [p["title"] for p in overview["result"]["pages"]]
        self.assertIn("Content plan", titles)
        found = store.call("content-planner", "planner", "search",
                           {"query": "Clients"})
        self.assertTrue(found["result"]["pages"])
        # Mutating actions ask first (default permission: ask).
        pending = store.call("content-planner", "planner",
                             "create_page", {"title": "Launch notes"})
        self.assertEqual(pending["status"], "needs_approval")
        self.assertEqual(planner.search("Launch notes"), [])
        decided = store.decide_approval(pending["approval_id"],
                                        "approve")
        page = decided["call"]["result"]["page"]
        store.set_agent_tool("content-planner", "planner",
                             {"permission": "allow"})
        added = store.call("content-planner", "planner", "append",
                           {"page_id": page["id"],
                            "text": "Post Part 5", "type": "todo"})
        self.assertEqual(added["status"], "ok")
        clients = planner.search("Clients")[0]
        row = store.call("content-planner", "planner", "add_row",
                         {"database_id": clients["id"],
                          "title": "New client"})
        self.assertEqual(row["result"]["row"]["title"], "New client")
        names = [t["name"] for t in store.mcp_tools()]
        self.assertIn("builtin_planner_search", names)


if __name__ == "__main__":
    unittest.main()
