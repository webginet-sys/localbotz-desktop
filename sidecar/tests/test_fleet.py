"""Fleet / Agent IDE tests — trigger logic (time/weekday, webhook,
GitHub PR/check events), layout save/restore validation, orchestration
mock split/merge, design-mode selector extraction, pairing expiry/hash,
automation run history, terminal + transcript transfer, SSH argv,
reviews, issues and the mobile approval flow. All mocked: no model,
no network, no real SSH/GitHub."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from fleet import (  # noqa: E402
    FleetError, FleetStore, _fleet_routes, draft_commit_message,
    draft_pr_body, extract_design, match_github_event, match_webhook,
    mobile_html, next_run_at, parse_diff, parse_weekdays, qr_matrix,
    qr_svg_data_url, schedule_due, split_task, text_to_messages,
    transcript_to_text, validate_layout, validate_trigger,
)

MON_9AM = datetime(2026, 12, 21, 9, 0, tzinfo=timezone.utc)  # Monday
SAT_9AM = datetime(2026, 12, 26, 9, 0, tzinfo=timezone.utc)  # Saturday


def make_store(tmp, runner=None, now=None):
    calls = []

    def default_runner(agent, prompt, context):
        calls.append((agent, prompt, context))
        return {"text": f"done by {agent}", "diff": ""}

    store = FleetStore(
        tmp, runner=runner or default_runner,
        now_fn=(lambda: now) if now else None,
        which=lambda cmd: f"/usr/bin/{cmd}" if cmd in (
            "claude", "codex") else None)
    return store, calls


class TriggerLogicTest(unittest.TestCase):
    def test_weekday_parsing(self):
        self.assertEqual(parse_weekdays("weekdays"), [0, 1, 2, 3, 4])
        self.assertEqual(parse_weekdays(["Mon", "fri"]), [0, 4])
        self.assertEqual(parse_weekdays("daily"), list(range(7)))
        with self.assertRaises(FleetError):
            parse_weekdays(["funday"])

    def test_time_trigger_validation(self):
        trigger = validate_trigger(
            {"kind": "time", "weekdays": "weekdays", "time": "09:00"})
        self.assertEqual(trigger["weekdays"], [0, 1, 2, 3, 4])
        with self.assertRaises(FleetError):
            validate_trigger({"kind": "time", "time": "9am"})
        with self.assertRaises(FleetError):
            validate_trigger({"kind": "carrier-pigeon"})

    def test_schedule_due_weekday_and_time(self):
        schedule = {"enabled": True, "last_fired_key": "",
                    "trigger": validate_trigger(
                        {"kind": "time", "weekdays": "weekdays",
                         "time": "09:00"})}
        self.assertTrue(schedule_due(schedule, MON_9AM))
        self.assertTrue(schedule_due(
            schedule, MON_9AM + timedelta(hours=3)))
        self.assertFalse(schedule_due(
            schedule, MON_9AM - timedelta(minutes=1)))
        self.assertFalse(schedule_due(schedule, SAT_9AM))
        schedule["last_fired_key"] = "2026-12-21"
        self.assertFalse(schedule_due(schedule, MON_9AM))
        schedule["enabled"] = False
        schedule["last_fired_key"] = ""
        self.assertFalse(schedule_due(schedule, MON_9AM))

    def test_next_run_skips_weekend(self):
        schedule = {"enabled": True, "trigger": validate_trigger(
            {"kind": "time", "weekdays": "weekdays", "time": "09:00"})}
        friday_evening = datetime(2026, 12, 25, 18, 0,
                                  tzinfo=timezone.utc)
        self.assertEqual(next_run_at(schedule, friday_evening),
                         "2026-12-28T09:00:00+00:00")

    def test_webhook_match_event_and_filters(self):
        trigger = validate_trigger(
            {"kind": "webhook", "event": "order.created",
             "filters": {"data.plan": "pro"}})
        self.assertTrue(match_webhook(
            trigger, {"event": "order.created",
                      "data": {"plan": "pro"}}))
        self.assertFalse(match_webhook(
            trigger, {"event": "order.created",
                      "data": {"plan": "free"}}))
        self.assertFalse(match_webhook(
            trigger, {"event": "order.deleted",
                      "data": {"plan": "pro"}}))

    def test_github_pr_opened_and_repo_branch_filters(self):
        trigger = validate_trigger(
            {"kind": "github", "event": "pull_request.opened",
             "repo": "webginet/localbotz", "branch": "main"})
        payload = {"action": "opened",
                   "repository": {"full_name": "Webginet/LocalBotz"},
                   "pull_request": {"number": 7, "title": "Fix",
                                    "base": {"ref": "main"}}}
        self.assertTrue(match_github_event(trigger, payload))
        payload["action"] = "closed"
        self.assertFalse(match_github_event(trigger, payload))
        payload["action"] = "opened"
        payload["pull_request"]["base"]["ref"] = "dev"
        self.assertFalse(match_github_event(trigger, payload))

    def test_github_check_fails(self):
        trigger = validate_trigger(
            {"kind": "github", "event": "check_run.failed"})
        failed = {"action": "completed",
                  "check_run": {"name": "tests",
                                "conclusion": "failure"}}
        passed = {"action": "completed",
                  "check_run": {"name": "tests",
                                "conclusion": "success"}}
        self.assertTrue(match_github_event(trigger, failed))
        self.assertFalse(match_github_event(trigger, passed))


class ScheduleRunHistoryTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, self.calls = make_store(self.tmp, now=MON_9AM)

    def test_template_schedule_runs_and_history(self):
        schedule = self.store.create_from_template(
            "morning-brief", "maya")
        self.assertEqual(schedule["trigger"]["time"], "09:00")
        runs = self.store.run_due(now=MON_9AM)
        self.assertEqual(len(runs), 1)
        self.assertEqual(runs[0]["status"], "done")
        self.assertEqual(runs[0]["source"], "schedule")
        # Once per day: a second sweep does not re-fire.
        self.assertEqual(self.store.run_due(now=MON_9AM), [])
        history = self.store.list_runs()
        self.assertEqual(len(history), 1)
        self.assertIn("morning brief", history[0]["prompt"].lower())
        listed = self.store.list_schedules()[0]
        self.assertEqual(listed["last_status"], "done")
        self.assertTrue(listed["next_run_at"].startswith("2026-12-22"))

    def test_webhook_secret_hashed_and_checked(self):
        schedule = self.store.create_schedule({
            "name": "Orders", "agent": "maya", "prompt": "Handle it",
            "trigger": {"kind": "webhook", "event": "order.created"}})
        secret = schedule["webhook_secret"]
        on_disk = (Path(self.tmp) / "fleet" / "fleet.json").read_text()
        self.assertNotIn(secret, on_disk)
        with self.assertRaises(FleetError):
            self.store.handle_webhook(schedule["id"], "wrong",
                                      {"event": "order.created"})
        missed = self.store.handle_webhook(
            schedule["id"], secret, {"event": "other"})
        self.assertFalse(missed["matched"])
        hit = self.store.handle_webhook(
            schedule["id"], secret, {"event": "order.created"})
        self.assertTrue(hit["matched"])
        self.assertEqual(hit["run"]["source"], "webhook")

    def test_github_event_runs_matching_only(self):
        self.store.create_from_template("pr-review", "dev")
        self.store.create_from_template("failing-checks", "dev")
        result = self.store.handle_github_event({
            "action": "opened",
            "pull_request": {"number": 3, "title": "Add fleet",
                             "base": {"ref": "main"}}})
        self.assertEqual(result["matched"], 1)
        self.assertIn("PR #3", result["runs"][0]["prompt"])
        result = self.store.handle_github_event({
            "action": "completed",
            "check_run": {"name": "ci", "conclusion": "failure"}})
        self.assertEqual(result["matched"], 1)

    def test_github_poll_dedupes_events(self):
        schedule = self.store.create_from_template("pr-review", "dev")
        event = {"id": "evt-1", "payload": {
            "action": "opened",
            "pull_request": {"number": 1, "title": "One",
                             "base": {"ref": "main"}}}}
        first = self.store.poll_github(
            schedule["id"], fetch_fn=lambda trigger: [event])
        second = self.store.poll_github(
            schedule["id"], fetch_fn=lambda trigger: [event])
        self.assertEqual(first["matched"], 1)
        self.assertEqual(second["matched"], 0)

    def test_require_approval_then_mobile_approve(self):
        schedule = self.store.create_schedule({
            "name": "Risky", "agent": "maya", "prompt": "Do it",
            "require_approval": True,
            "trigger": {"kind": "time", "weekdays": "daily",
                        "time": "09:00"}})
        run = self.store.run_schedule(schedule["id"])
        self.assertEqual(run["status"], "needs_approval")
        self.assertEqual(self.calls, [])
        approvals = self.store.list_approvals()
        self.assertEqual(len(approvals), 1)
        decided = self.store.decide_approval(
            approvals[0]["id"], "approve", decided_by="phone")
        self.assertEqual(decided["status"], "approved")
        self.assertEqual(len(self.calls), 1)

    def test_runner_failure_recorded_as_error_run(self):
        def boom(agent, prompt, context):
            raise RuntimeError("model offline")
        store, _ = make_store(self.tmp, runner=boom, now=MON_9AM)
        schedule = store.create_from_template("weekly-triage", "maya")
        run = store.run_schedule(schedule["id"])
        self.assertEqual(run["status"], "error")
        self.assertIn("model offline", run["error"])


class LayoutTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, _ = make_store(self.tmp)

    def test_save_restore_roundtrip(self):
        saved = self.store.save_layout({
            "name": "IDE", "direction": "row",
            "panes": [{"kind": "agent", "title": "Maya",
                       "ref": "maya"},
                      {"kind": "terminal", "title": "Claude Code"},
                      {"kind": "diff", "title": "Review"}],
            "ratios": [0.4, 0.35, 0.25]})
        restored = self.store.get_layout(saved["id"])
        self.assertEqual([p["kind"] for p in restored["panes"]],
                         ["agent", "terminal", "diff"])
        self.assertAlmostEqual(sum(restored["ratios"]), 1.0, places=3)
        updated = self.store.save_layout({
            "id": saved["id"], "name": "IDE 2",
            "panes": [{"kind": "browser", "title": "Preview",
                       "ref": "http://localhost:3000"}],
            "ratios": [1.0]})
        self.assertEqual(updated["name"], "IDE 2")
        self.assertEqual(len(self.store.list_layouts()), 1)

    def test_layout_validation(self):
        with self.assertRaises(FleetError):
            validate_layout({"panes": []})
        with self.assertRaises(FleetError):
            validate_layout({"panes": [{"kind": "spaceship"}]})
        with self.assertRaises(FleetError):
            validate_layout({"panes": [{"kind": "agent"},
                                       {"kind": "diff"}],
                             "ratios": [0.5]})
        with self.assertRaises(FleetError):
            validate_layout({"panes": [{"id": "a", "kind": "agent"},
                                       {"id": "a", "kind": "diff"}],
                             "ratios": [0.5, 0.5]})
        with self.assertRaises(FleetError):
            validate_layout({"panes": [{"kind": "agent"}] * 9})


class OrchestrationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

    def test_rule_split_bullets_and_overflow(self):
        subtasks = split_task(
            "- Build the API\n- Build the UI\n- Write tests\n"
            "- Ship it", ["ana", "ben"])
        self.assertEqual(len(subtasks), 2)
        self.assertEqual(subtasks[0]["worker"], "ana")
        self.assertIn("Write tests", subtasks[1]["prompt"])
        self.assertIn("Ship it", subtasks[1]["prompt"])

    def test_coordinator_split_and_fallback(self):
        subtasks = split_task(
            "Big job", ["ana", "ben"],
            coordinator_fn=lambda task, workers: [
                {"prompt": "Part A"}, {"prompt": "Part B"}])
        self.assertEqual([s["prompt"] for s in subtasks],
                         ["Part A", "Part B"])

        def broken(task, workers):
            raise RuntimeError("no hub model")
        subtasks = split_task("Big job", ["ana"],
                              coordinator_fn=broken)
        self.assertEqual(len(subtasks), 1)

    def test_orchestrate_mock_workers_and_merge_review(self):
        diff = ("diff --git a/app.py b/app.py\n--- a/app.py\n"
                "+++ b/app.py\n@@ -1 +1 @@\n-old\n+new\n")

        def runner(agent, prompt, context):
            return {"text": f"{agent} finished",
                    "diff": diff if agent == "ana" else ""}
        store, _ = make_store(self.tmp, runner=runner)
        orch = store.create_orchestration({
            "title": "Ship feature",
            "task": "- Backend work\n- Frontend work",
            "workers": ["ana", "ben"]})
        self.assertEqual(orch["status"], "needs_review")
        self.assertEqual(len(orch["subtasks"]), 2)
        self.assertIn("app.py", orch["subtasks"][0]["diff"])
        decisions = {orch["subtasks"][0]["id"]: "accept",
                     orch["subtasks"][1]["id"]: "reject"}
        reviewed = store.review_orchestration(orch["id"], decisions)
        self.assertEqual(reviewed["status"], "done")
        self.assertEqual(reviewed["subtasks"][0]["status"], "accepted")
        self.assertEqual(reviewed["subtasks"][1]["status"], "rejected")
        self.assertEqual(store.list_runs()[0]["source"],
                         "orchestrate")

    def test_orchestrate_worktrees_via_coding_duck_type(self):
        created, merged = [], []

        class FakeCoding:
            def create_worktree(self, project, name):
                created.append(name)
                return {"name": name, "path": f"/tmp/wt/{name}",
                        "branch": f"localbotz/{name}"}

            def compare_worktrees(self, project):
                return [{"branch": f"localbotz/{created[-1]}",
                         "stat": " app.py | 2 +-", "files": []}]

            def merge_worktree(self, project, name, approved=False):
                assert approved
                merged.append(name)
                return {"name": name, "commit": "abc123"}

        class FakeSidecar:
            data_dir = Path(self.tmp)

            def coding_store(self):
                return FakeCoding()

        store = FleetStore(self.tmp, sidecar=FakeSidecar(),
                           runner=lambda a, p, c: "ok")
        orch = store.create_orchestration({
            "task": "- One thing", "workers": ["ana"],
            "project": "/tmp/proj", "use_worktrees": True})
        subtask = orch["subtasks"][0]
        self.assertTrue(subtask["worktree"].startswith("/tmp/wt/"))
        # Accept without approval: held, not merged.
        held = store.review_orchestration(
            orch["id"], {subtask["id"]: "accept"}, approved=False)
        self.assertEqual(held["subtasks"][0]["status"],
                         "needs_approval")
        self.assertEqual(merged, [])
        done = store.review_orchestration(
            orch["id"], {subtask["id"]: "accept"}, approved=True)
        self.assertEqual(done["subtasks"][0]["status"], "merged")
        self.assertEqual(len(merged), 1)


class ReviewTest(unittest.TestCase):
    DIFF = ("diff --git a/src/app.py b/src/app.py\n"
            "--- a/src/app.py\n+++ b/src/app.py\n"
            "@@ -10,3 +10,3 @@ def main():\n"
            " keep\n-old line\n+new line\n")

    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, self.calls = make_store(self.tmp)

    def test_parse_diff_and_drafts(self):
        parsed = parse_diff(self.DIFF)
        self.assertEqual(parsed["changed_files"], 1)
        self.assertEqual((parsed["additions"],
                          parsed["deletions"]), (1, 1))
        lines = parsed["files"][0]["hunks"][0]["lines"]
        added = [line for line in lines if line["kind"] == "add"][0]
        self.assertEqual(added["new_line"], 11)
        self.assertIn("src/app.py", draft_commit_message(self.DIFF))
        self.assertIn("Test plan", draft_pr_body(self.DIFF, "Fix"))

    def test_line_comments_sent_as_feedback(self):
        review = self.store.create_review(
            {"title": "Fix", "agent": "ana", "diff": self.DIFF})
        self.store.add_review_comment(
            review["id"], "src/app.py", 11, "Use a constant here.")
        sent = self.store.send_review_feedback(review["id"])
        self.assertEqual(sent["status"], "feedback_sent")
        self.assertIn("src/app.py:11", sent["feedback_prompt"])
        self.assertEqual(self.calls[0][0], "ana")
        with self.assertRaises(FleetError):
            self.store.send_review_feedback(review["id"])

    def test_failing_checks_back_to_agent(self):
        run = self.store.failing_checks_to_agent(
            {"repository": {"full_name": "webginet/localbotz"},
             "check_run": {"name": "tests", "conclusion": "failure",
                           "html_url": "https://example.invalid/1",
                           "output": {"summary": "2 failed"}}},
            "ana")
        self.assertEqual(run["status"], "done")
        self.assertIn("tests", run["prompt"])
        self.assertIn("2 failed", run["prompt"])


class IssuesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, _ = make_store(self.tmp)

    def test_list_issues_mock_and_no_token_note(self):
        note = self.store.list_issues(provider="github",
                                      repo="a/b")
        self.assertEqual(note["issues"], [])
        self.assertIn("token", note["note"])
        mocked = self.store.list_issues(
            provider="linear", team="Eng",
            fetch_fn=lambda p, r, t, tok: [
                {"id": "1", "number": "ENG-1", "title": "Bug",
                 "body": "Broken", "url": "", "labels": []}])
        self.assertEqual(mocked["issues"][0]["number"], "ENG-1")

    def test_issue_workspace_branch_and_prompt(self):
        workspace = self.store.start_issue_workspace(
            {"number": 42, "title": "Fix login redirect!",
             "body": "Loops forever"}, project="", agent="ana")
        self.assertEqual(workspace["worktree"]["branch"],
                         "localbotz/issue-42-fix-login-redirect")
        self.assertIn("Loops forever", workspace["prompt"])


class DesignModeTest(unittest.TestCase):
    HTML = """<html><head><style>
      .card { padding: 16px; color: #111; }
      #buy { background: teal; }
      div.card > button { font-weight: 600; }
    </style></head><body>
    <div class="card featured"><h2>Plan</h2>
      <button id="buy" class="cta big" style="border-radius: 8px">
        Buy now</button>
      <button class="cta">Later</button>
    </div></body></html>"""

    def test_selector_extraction_by_id(self):
        capture = extract_design(self.HTML, "#buy")
        self.assertEqual(capture["tag"], "button")
        self.assertEqual(capture["selector"], "button#buy")
        self.assertIn("Buy now", capture["html"])
        self.assertEqual(capture["styles"]["background"], "teal")
        self.assertEqual(capture["styles"]["border-radius"], "8px")
        self.assertEqual(capture["styles"]["font-weight"], "600")

    def test_selector_extraction_by_class_and_text(self):
        capture = extract_design(self.HTML, ".card")
        self.assertEqual(capture["selector"], "div.card.featured")
        self.assertEqual(capture["styles"]["padding"], "16px")
        by_text = extract_design(self.HTML, text_hint="Later")
        self.assertIn("button.cta:nth-of-type(2)",
                      by_text["selector"])


class PairingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.clock = [MON_9AM]
        self.store = FleetStore(self.tmp,
                                now_fn=lambda: self.clock[0])

    def test_code_hashed_single_use_and_token(self):
        pairing = self.store.create_pairing(
            "mobile", base_url="http://192.168.1.5:18721")
        self.assertRegex(pairing["code"], r"^\d{6}$")
        self.assertTrue(pairing["qr_data_url"].startswith(
            "data:image/svg+xml;base64,"))
        on_disk = (Path(self.tmp) / "fleet" / "fleet.json").read_text()
        self.assertNotIn(f'"{pairing["code"]}"', on_disk)
        redeemed = self.store.redeem_pairing(pairing["code"],
                                             "David phone")
        self.assertTrue(redeemed["token"])
        device = self.store.verify_device_token(redeemed["token"])
        self.assertEqual(device["name"], "David phone")
        with self.assertRaises(FleetError):
            self.store.redeem_pairing(pairing["code"], "Again")

    def test_code_expiry(self):
        pairing = self.store.create_pairing("server")
        self.clock[0] = MON_9AM + timedelta(minutes=11)
        with self.assertRaises(FleetError) as caught:
            self.store.redeem_pairing(pairing["code"], "Server")
        self.assertEqual(caught.exception.status, 410)

    def test_wrong_codes_burn_pairing(self):
        pairing = self.store.create_pairing("mobile")
        wrong = "000000" if pairing["code"] != "000000" else "111111"
        for _ in range(5):
            with self.assertRaises(FleetError):
                self.store.redeem_pairing(wrong, "Guess")
        with self.assertRaises(FleetError):
            self.store.redeem_pairing(pairing["code"], "Real")

    def test_qr_matrix_shape_and_svg(self):
        matrix = qr_matrix("http://192.168.1.5:18721/fleet/mobile")
        self.assertEqual(len(matrix), len(matrix[0]))
        self.assertTrue(matrix[0][0])          # finder pattern
        self.assertTrue(qr_svg_data_url("x").startswith(
            "data:image/svg+xml;base64,"))


class TerminalConversationTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, _ = make_store(self.tmp)

    def test_transcript_roundtrip(self):
        messages = [{"role": "user", "content": "hello\nthere"},
                    {"role": "assistant", "content": "hi"}]
        self.assertEqual(
            text_to_messages(transcript_to_text(messages)),
            messages)

    def test_chat_to_terminal_and_back_preserves_transcript(self):
        conversation = self.store.create_conversation({
            "title": "Debug", "agent": "ana",
            "messages": [{"role": "user", "content": "fix it"}]})
        moved = self.store.convert_conversation(
            conversation["id"], "terminal",
            command=[sys.executable, "-c",
                     "print('terminal ready')"])
        self.assertEqual(moved["mode"], "terminal")
        self.assertIn("[user] fix it", moved["transcript"])
        terminal_id = moved["terminal_id"]
        self.assertTrue(terminal_id)
        session = self.store.terminal(terminal_id)
        session._reader.join(timeout=5)
        back = self.store.convert_conversation(
            conversation["id"], "chat")
        self.assertEqual(back["mode"], "chat")
        roles = [m["role"] for m in back["messages"]]
        self.assertIn("terminal", roles)
        self.assertIn("terminal ready",
                      back["messages"][-1]["content"])
        session.close()

    def test_cli_agent_detection_and_unknown(self):
        agents = {a["id"]: a for a in self.store.cli_agents()}
        self.assertTrue(agents["claude-code"]["installed"])
        self.assertEqual(agents["claude-code"]["command"], "claude")
        self.assertTrue(agents["codex"]["installed"])
        with self.assertRaises(FleetError):
            self.store.start_terminal("", agent_id="opencode")


class HostApprovalSearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, _ = make_store(self.tmp)

    def test_ssh_argv_key_path_only_and_approval_gate(self):
        host = self.store.add_host({
            "name": "Build box", "host": "build.example.com",
            "user": "david", "port": 2222,
            "key_path": "~/.ssh/id_ed25519",
            "remote_dir": "/srv/app"})
        argv = FleetStore.ssh_argv(host, "claude -p 'fix tests'")
        self.assertEqual(argv[0], "ssh")
        self.assertIn("david@build.example.com", argv)
        self.assertIn("-i", argv)
        self.assertIn("cd /srv/app &&", argv[-1])
        gated = self.store.run_remote(host["id"], "codex exec fix")
        self.assertEqual(gated["status"], "needs_approval")
        seen = []

        def fake_ssh(argv):
            seen.append(argv)
            return {"output": "ok", "exit_code": 0}
        tested = self.store.test_host(host["id"], runner=fake_ssh)
        self.assertTrue(tested["ok"])
        ran = self.store.run_remote(host["id"], "codex exec fix",
                                    approved=True, runner=fake_ssh)
        self.assertTrue(ran["ok"])
        self.assertEqual(ran["run"]["source"], "ssh")
        with self.assertRaises(FleetError):
            self.store.add_host({"host": "evil; rm -rf /"})

    def test_search_covers_agents_layouts_hosts(self):
        self.store.save_layout({
            "name": "Morning IDE",
            "panes": [{"kind": "agent", "title": "Maya"}]})
        self.store.add_host({"name": "Build box",
                             "host": "build.example.com"})
        self.store.create_from_template("morning-brief", "maya")
        kinds = {item["kind"] for item
                 in self.store.search("")["items"]}
        self.assertTrue({"layout", "host", "automation",
                         "cli-agent"} <= kinds)
        hits = self.store.search("morning")["items"]
        self.assertTrue(any(h["title"] == "Morning IDE"
                            for h in hits))

    def test_overview_shape(self):
        overview = self.store.overview()
        self.assertEqual(set(overview["counts"]),
                         {"idle", "running", "needs_approval",
                          "error"})
        self.assertIn("SpeechRecognition",
                      overview["dictation"]["browser"])
        self.assertTrue(overview["templates"])


class RoutesTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()

        class FakeSidecar:
            data_dir = Path(self.tmp)
            _fleet_store = None
        self.sidecar = FakeSidecar()
        # Pre-seed a store with a mock runner.
        store, _ = make_store(self.tmp, now=MON_9AM)
        self.sidecar._fleet_store = store
        self.store = store

    def test_routes_overview_schedule_and_mobile_flow(self):
        status, payload = _fleet_routes(
            self.sidecar, "GET", "/fleet/overview", {}, {})
        self.assertEqual(status, 200)
        self.assertIn("agents", payload)
        status, payload = _fleet_routes(
            self.sidecar, "POST", "/fleet/schedules/create", {},
            {"template_id": "morning-brief", "agent": "maya"})
        self.assertEqual(status, 200)
        status, payload = _fleet_routes(
            self.sidecar, "POST", "/fleet/pairing/create", {},
            {"kind": "mobile",
             "base_url": "http://192.168.1.5:18721"})
        code = payload["code"]
        status, payload = _fleet_routes(
            self.sidecar, "POST", "/fleet/mobile/pair", {},
            {"code": code, "device_name": "Phone"})
        self.assertEqual(status, 200)
        token = payload["token"]
        status, payload = _fleet_routes(
            self.sidecar, "POST", "/fleet/mobile/approvals", {},
            {"_fleet_token": token})
        self.assertEqual(status, 200)
        status, payload = _fleet_routes(
            self.sidecar, "POST", "/fleet/mobile/approvals", {},
            {"_fleet_token": "nope"})
        self.assertEqual(status, 401)
        self.assertIn("LocalBotz Fleet", mobile_html())
        self.assertIsNone(_fleet_routes(
            self.sidecar, "GET", "/employees/list", {}, {}))
        status, payload = _fleet_routes(
            self.sidecar, "GET", "/fleet/nope", {}, {})
        self.assertEqual(status, 404)

    def test_webhook_route_token_from_header_field(self):
        schedule = self.store.create_schedule({
            "name": "Hook", "agent": "maya", "prompt": "Go",
            "trigger": {"kind": "webhook"}})
        status, payload = _fleet_routes(
            self.sidecar, "POST", f"/fleet/webhook/{schedule['id']}",
            {}, {"_fleet_token": schedule["webhook_secret"],
                 "event": "ping"})
        self.assertEqual(status, 202)
        self.assertTrue(payload["matched"])


if __name__ == "__main__":
    unittest.main()
