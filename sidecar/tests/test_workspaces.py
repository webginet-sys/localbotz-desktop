"""Workspaces: isolation, switching, members/roles, stats/usage."""
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from workspaces import (  # noqa: E402
    PERSONAL_ID, WorkspacesError, WorkspacesStore, workspaces_routes,
)


class FakeSidecar:
    """Real-shaped counts without the full sidecar."""

    def employees_store(self):
        class S:
            def list_employees(self):
                return [{"handle": "maya"}, {"handle": "ravi"},
                        {"handle": "june"}]
        return S()

    def office_store(self):
        class S:
            def list_tasks(self):
                return [{"id": "t1"}, {"id": "t2"}]
        return S()

    def file_library(self):
        class S:
            def list_items(self):
                return {"items": [{"id": "f1"}]}
        return S()

    def agent_memory(self):
        class S:
            def stats(self):
                return {"total": 5}
        return S()

    def profile_store(self):
        class S:
            def public(self):
                return {"fullname": "David",
                        "email": "david@example.com"}
        return S()


class WorkspacesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.store = WorkspacesStore(self.tmp.name,
                                     sidecar=FakeSidecar())

    def tearDown(self):
        self.tmp.cleanup()

    def test_personal_default_and_real_stats(self):
        overview = self.store.overview()
        self.assertEqual(overview["active_id"], PERSONAL_ID)
        stats = overview["active"]["stats"]
        self.assertEqual(stats["agents"], 3)
        self.assertEqual(stats["tasks"], 2)
        self.assertEqual(stats["library"], 1)
        self.assertEqual(stats["memories"], 5)
        self.assertEqual(overview["active"]["members"][0]["name"],
                         "David")

    def test_create_switch_rename_delete(self):
        team = self.store.create_workspace(
            {"name": "Webginet Team", "kind": "team"})
        self.assertTrue(team["active"])  # switches on create
        self.assertEqual(self.store.active_workspace()["id"],
                         team["id"])
        renamed = self.store.update_workspace(
            team["id"], {"name": "Office Team"})
        self.assertEqual(renamed["name"], "Office Team")
        back = self.store.switch_workspace(PERSONAL_ID)
        self.assertTrue(back["active"])
        result = self.store.delete_workspace(team["id"])
        self.assertEqual(result["active_id"], PERSONAL_ID)
        with self.assertRaises(WorkspacesError):
            self.store.delete_workspace(PERSONAL_ID)
        with self.assertRaises(WorkspacesError):
            self.store.create_workspace({"name": "Personal"})

    def test_isolation_assign_moves_entity(self):
        team = self.store.create_workspace({"name": "Team A"})
        other = self.store.create_workspace({"name": "Team B"})
        self.store.assign(team["id"], "agent", ["maya"])
        self.assertEqual(self.store.workspace_of("agent", "maya"),
                         team["id"])
        self.assertEqual(
            self.store.contents(team["id"])["contents"]["agent"],
            ["maya"])
        self.assertEqual(
            self.store.contents(other["id"])["contents"]["agent"], [])
        # Personal stats drop the moved agent (3 real - 1 moved).
        personal = self.store.switch_workspace(PERSONAL_ID)
        self.assertEqual(personal["stats"]["agents"], 2)
        self.assertEqual(team["stats"]["agents"], 0)  # before assign
        moved = self.store.assign(other["id"], "agent", ["maya"])
        self.assertEqual(moved["workspace"]["stats"]["agents"], 1)
        self.assertEqual(
            self.store.contents(team["id"])["contents"]["agent"], [])
        # Moving back to Personal clears the assignment.
        self.store.assign(PERSONAL_ID, "agent", ["maya"])
        self.assertEqual(self.store.workspace_of("agent", "maya"),
                         PERSONAL_ID)
        self.assertEqual(
            self.store.filter_ids(PERSONAL_ID, "agent",
                                  ["maya", "ravi"]),
            ["maya", "ravi"])
        self.store.assign(team["id"], "task", ["t1"])
        self.assertEqual(
            self.store.filter_ids(PERSONAL_ID, "task", ["t1", "t2"]),
            ["t2"])

    def test_delete_releases_content_to_personal(self):
        team = self.store.create_workspace({"name": "Temp"})
        self.store.assign(team["id"], "memory", ["m1", "m2"])
        result = self.store.delete_workspace(team["id"])
        self.assertEqual(result["released_to_personal"], 2)
        self.assertEqual(self.store.workspace_of("memory", "m1"),
                         PERSONAL_ID)

    def test_invite_roles_and_permissions(self):
        team = self.store.create_workspace({"name": "Crew"})
        invite = self.store.invite_member(
            team["id"],
            {"email": "sam@example.com", "role": "viewer"})
        self.assertIn(invite["invite_code"], invite["invite_text"])
        # Code hash is never exposed in the public view.
        member = [m for m in invite["workspace"]["members"]
                  if m["email"] == "sam@example.com"][0]
        self.assertNotIn("invite_code_hash", member)
        self.assertTrue(member["invite_pending"])
        # Pending member cannot act yet.
        with self.assertRaises(WorkspacesError):
            self.store.assign(team["id"], "agent", ["maya"],
                              actor="sam@example.com")
        accepted = self.store.accept_invite(
            team["id"], invite["invite_code"], name="Sam")
        sam = [m for m in accepted["members"]
               if m["email"] == "sam@example.com"][0]
        self.assertEqual(sam["status"], "active")
        # Viewer is read-only.
        with self.assertRaises(WorkspacesError):
            self.store.assign(team["id"], "agent", ["maya"],
                              actor="sam@example.com")
        self.store.contents(team["id"], actor="sam@example.com")
        # Promote to member: can move content, still cannot invite.
        self.store.update_member(team["id"], sam["id"],
                                 {"role": "member"})
        self.store.assign(team["id"], "agent", ["maya"],
                          actor="sam@example.com")
        with self.assertRaises(WorkspacesError):
            self.store.invite_member(
                team["id"], {"email": "x@example.com"},
                actor="sam@example.com")
        # Wrong code and personal invites are refused.
        with self.assertRaises(WorkspacesError):
            self.store.accept_invite(team["id"], "nope")
        with self.assertRaises(WorkspacesError):
            self.store.invite_member(
                PERSONAL_ID, {"email": "x@example.com"})

    def test_last_owner_guard(self):
        team = self.store.create_workspace({"name": "Solo"})
        owner = team["members"][0]
        with self.assertRaises(WorkspacesError):
            self.store.remove_member(team["id"], owner["id"])
        with self.assertRaises(WorkspacesError):
            self.store.update_member(team["id"], owner["id"],
                                     {"role": "admin"})

    def test_usage_and_trial_credits_per_workspace(self):
        team = self.store.create_workspace({"name": "Metered"})
        updated = self.store.record_usage(
            team["id"], messages=4, tokens=250_000)
        stats = updated["stats"]
        self.assertEqual(stats["messages"], 4)
        self.assertEqual(stats["tokens"], 250_000)
        self.assertEqual(stats["trial_credits_used"], 250)
        self.assertEqual(stats["trial_credits_percent"], 25.0)
        # Personal usage is separate.
        personal = self.store.switch_workspace(PERSONAL_ID)
        self.assertEqual(personal["stats"]["trial_credits_used"], 0)
        self.store.record_usage("", messages=1, tokens=1000)
        active = self.store.active_workspace()
        self.assertEqual(active["stats"]["trial_credits_percent"], 0.1)

    def test_routes(self):
        status, payload = workspaces_routes(
            self.store, "GET", "/workspaces/overview", {}, {})
        self.assertEqual(status, 200)
        self.assertEqual(payload["active_id"], PERSONAL_ID)
        status, payload = workspaces_routes(
            self.store, "POST", "/workspaces/create", {},
            {"name": "Routed"})
        self.assertEqual(status, 200)
        ws_id = payload["workspace"]["id"]
        status, payload = workspaces_routes(
            self.store, "POST", "/workspaces/assign", {},
            {"workspace_id": ws_id, "entity_type": "topic",
             "entity_id": "s1"})
        self.assertEqual(payload["moved"], ["s1"])
        status, payload = workspaces_routes(
            self.store, "GET", "/workspaces/contents",
            {"workspace_id": ws_id}, {})
        self.assertEqual(payload["contents"]["topic"], ["s1"])
        self.assertIsNone(workspaces_routes(
            self.store, "GET", "/workspaces/nope", {}, {}))


if __name__ == "__main__":
    unittest.main()
