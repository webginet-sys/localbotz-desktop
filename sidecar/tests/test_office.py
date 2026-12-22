"""Office hub core tests — fakes only, no network, no real mail.

Run:  python3 -m pytest sidecar/tests/test_office.py -v
  or: python3 -m unittest sidecar.tests.test_office
"""

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import office  # noqa: E402
from office import OfficeError, OfficeStore  # noqa: E402


class FakeSMTP:
    instances = []

    def __init__(self, host, port, timeout=None):
        self.host, self.port = host, port
        self.started_tls = False
        self.login_args = None
        self.sent = []
        self.closed = False
        FakeSMTP.instances.append(self)

    def starttls(self):
        self.started_tls = True

    def login(self, username, password):
        self.login_args = (username, password)

    def noop(self):
        return (250, b"OK")

    def send_message(self, message):
        self.sent.append(message)

    def quit(self):
        self.closed = True


class FailingSMTP(FakeSMTP):
    def send_message(self, message):
        raise OSError("mailbox unavailable")


RAW_MESSAGE = (
    b"From: client@example.com\r\n"
    b"To: office@example.com\r\n"
    b"Subject: Re: Quotation Q-1\r\n"
    b"Date: Tue, 22 Dec 2026 09:00:00 +0000\r\n"
    b"Content-Type: text/plain; charset=utf-8\r\n\r\n"
    b"Thanks, please proceed with the order.\r\n"
)


class FakeIMAP:
    instances = []

    def __init__(self, host, port):
        self.host, self.port = host, port
        self.login_args = None
        self.logged_out = False
        FakeIMAP.instances.append(self)

    def login(self, username, password):
        self.login_args = (username, password)
        return ("OK", [b"logged in"])

    def list(self):
        return ("OK", [b'(\\HasNoChildren) "/" INBOX'])

    def select(self, mailbox, readonly=False):
        assert mailbox == "INBOX" and readonly
        return ("OK", [b"2"])

    def search(self, charset, criterion):
        return ("OK", [b"1 2"])

    def fetch(self, uid, spec):
        raw = RAW_MESSAGE.replace(b"Q-1", f"Q-{uid}".encode())
        return ("OK", [(f"{uid} (RFC822 {{100}})".encode(), raw), b")"])

    def logout(self):
        self.logged_out = True
        return ("BYE", [b"bye"])


class OfficeTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)
        FakeSMTP.instances = []
        FakeIMAP.instances = []
        self.secrets = {}
        self.store = OfficeStore(
            self.data_dir,
            secret_getter=lambda name: self.secrets.get(name),
            smtp_factory=FakeSMTP,
            imap_factory=FakeIMAP)

    def configure_mail(self):
        self.store.update_settings({
            "smtp_host": "mail.example.com", "smtp_port": 587,
            "smtp_username": "office@example.com",
            "from": "office@example.com", "use_tls": True,
            "imap_host": "imap.example.com", "imap_port": 993,
            "imap_username": "office@example.com",
        })
        self.secrets[office.SMTP_SECRET] = "smtp-secret-value"
        self.secrets[office.IMAP_SECRET] = "imap-secret-value"


class EmptyStateTests(OfficeTestCase):
    def test_empty_state_no_fake_data(self):
        self.assertEqual(self.store.list_goals(), [])
        self.assertEqual(self.store.list_tasks(), [])
        self.assertEqual(self.store.list_meetings(), [])
        self.assertEqual(self.store.list_sales(), [])
        self.assertEqual(self.store.list_drafts(), [])
        dash = self.store.dashboard(today="2026-12-22")
        self.assertEqual(dash["meetings_today"], [])
        self.assertEqual(dash["tasks_today"], [])
        self.assertEqual(dash["overdue_tasks"], [])
        self.assertEqual(dash["goals_tracking"], 0)
        self.assertEqual(dash["goals"], [])
        self.assertEqual(dash["board_counts"],
                         {"todo": 0, "in_progress": 0,
                          "review": 0, "done": 0})
        self.assertEqual(dash["sales_this_month"]["count"], 0)

    def test_stores_written_under_office_dir_atomically(self):
        self.store.create_goal({"title": "Grow sales"})
        path = self.data_dir / "office" / "goals.json"
        self.assertTrue(path.exists())
        self.assertEqual(json.loads(path.read_text())[0]["title"],
                         "Grow sales")
        self.assertEqual(list(path.parent.glob("*.tmp")), [])
        # A fresh store over the same dir sees the same data.
        again = OfficeStore(self.data_dir)
        self.assertEqual(len(again.list_goals()), 1)

    def test_corrupt_store_is_plain_error_not_overwrite(self):
        office_dir = self.data_dir / "office"
        office_dir.mkdir(parents=True)
        (office_dir / "tasks.json").write_text("{not json")
        with self.assertRaises(OfficeError):
            self.store.list_tasks()
        self.assertEqual((office_dir / "tasks.json").read_text(),
                         "{not json")


class GoalTests(OfficeTestCase):
    def test_crud_and_validation(self):
        goal = self.store.create_goal({
            "title": "Win 10 new clients", "category": "sales",
            "progress": 20, "due_date": "2027-03-31",
            "owner": "David", "project": "Growth",
            "status_note": "Pipeline building"})
        self.assertEqual(goal["category"], "Sales")  # canonicalised
        self.assertEqual(goal["status"], "tracking")
        self.assertTrue(goal["id"].startswith("goal_"))
        self.assertEqual(self.store.get_goal(goal["id"])["title"],
                         "Win 10 new clients")
        updated = self.store.update_goal(goal["id"], {"progress": 40})
        self.assertEqual(updated["progress"], 40)
        self.assertEqual(updated["title"], "Win 10 new clients")
        self.assertEqual(
            self.store.delete_goal(goal["id"]),
            {"deleted": True, "id": goal["id"]})
        with self.assertRaises(OfficeError):
            self.store.get_goal(goal["id"])

        with self.assertRaises(OfficeError):
            self.store.create_goal({"title": "  "})
        with self.assertRaises(OfficeError):
            self.store.create_goal({"title": "X", "category": "Nope"})
        with self.assertRaises(OfficeError):
            self.store.create_goal({"title": "X", "progress": 101})
        with self.assertRaises(OfficeError):
            self.store.create_goal({"title": "X",
                                    "due_date": "31-03-2027"})

    def test_milestones_drive_progress(self):
        goal = self.store.create_goal({
            "title": "Launch", "progress": 90,
            "milestones": [{"title": "Design", "done": True},
                           {"title": "Build"},
                           {"title": "Ship", "due": "2027-01-15"}]})
        self.assertEqual(goal["progress"], 33)  # auto from milestones
        goal = self.store.add_milestone(goal["id"], "Announce")
        self.assertEqual(goal["progress"], 25)
        build = next(m for m in goal["milestones"]
                     if m["title"] == "Build")
        goal = self.store.toggle_milestone(goal["id"], build["id"])
        self.assertEqual(goal["progress"], 50)
        goal = self.store.toggle_milestone(goal["id"], build["id"],
                                           done=False)
        self.assertEqual(goal["progress"], 25)
        with self.assertRaises(OfficeError):
            self.store.toggle_milestone(goal["id"], "ms_missing")

    def test_complete_archive_and_activity(self):
        goal = self.store.create_goal({"title": "Hire support"})
        goal = self.store.log_goal_activity(goal["id"],
                                            "Posted the job ad")
        self.assertEqual(goal["activity"][-1]["text"],
                         "Posted the job ad")
        self.assertIn("ts", goal["activity"][-1])
        with self.assertRaises(OfficeError):
            self.store.log_goal_activity(goal["id"], " ")
        done = self.store.complete_goal(goal["id"])
        self.assertEqual((done["status"], done["progress"]),
                         ("completed", 100))
        other = self.store.create_goal({"title": "Old idea"})
        archived = self.store.archive_goal(other["id"])
        self.assertEqual(archived["status"], "archived")
        self.assertEqual(
            [g["title"] for g in
             self.store.list_goals(status="tracking")], [])

    def test_agent_plan_saved_to_plan_and_activity(self):
        seen = {}

        def fake_chat(messages):
            seen["messages"] = messages
            return {"text": "1. Call five clients this week.\n"
                            "First step: build the call list."}

        store = OfficeStore(self.data_dir, chat_fn=fake_chat)
        goal = store.create_goal({"title": "Win clients",
                                  "category": "Sales"})
        planned = store.agent_plan(goal["id"])
        self.assertIn("First step:", planned["plan"])
        self.assertIn("Agent plan:", planned["activity"][-1]["text"])
        self.assertIn("First step:",
                      planned["activity"][-1]["text"])
        self.assertIn("Win clients",
                      seen["messages"][1]["content"])
        self.assertIn("plain-text", seen["messages"][0]["content"])

    def test_agent_plan_offline_graceful(self):
        goal = self.store.create_goal({"title": "Offline goal"})
        with self.assertRaises(OfficeError) as ctx:
            self.store.agent_plan(goal["id"])  # no chat_fn, no sidecar
        self.assertIn("model connection", str(ctx.exception))
        self.assertEqual(self.store.get_goal(goal["id"])["plan"], "")

        def broken_chat(messages):
            raise OSError("connection refused")

        store = OfficeStore(self.data_dir, chat_fn=broken_chat)
        with self.assertRaises(OfficeError):
            store.agent_plan(goal["id"])
        self.assertEqual(store.get_goal(goal["id"])["activity"], [])


class TaskTests(OfficeTestCase):
    def setUp(self):
        super().setUp()
        self.today_task = self.store.create_task({
            "title": "Send quotation", "assignee": "David",
            "due_date": "2026-12-22", "priority": "high",
            "client": "Acme"})
        self.overdue = self.store.create_task({
            "title": "Chase invoice", "assignee": "Sara",
            "due_date": "2026-12-20", "type": "sales"})
        self.done_old = self.store.create_task({
            "title": "Old done", "due_date": "2026-12-01",
            "status": "done"})
        self.future = self.store.create_task({
            "title": "Plan January", "due_date": "2027-01-10",
            "assignee": "David"})

    def test_crud_move_board(self):
        board = self.store.board()
        self.assertEqual(board["counts"],
                         {"todo": 3, "in_progress": 0,
                          "review": 0, "done": 1})
        moved = self.store.move_task(self.today_task["id"],
                                     "in_progress")
        self.assertEqual(moved["status"], "in_progress")
        self.assertEqual(self.store.board()["counts"]["in_progress"], 1)
        with self.assertRaises(OfficeError):
            self.store.move_task(self.today_task["id"], "doing")
        updated = self.store.update_task(
            self.future["id"], {"priority": "low"})
        self.assertEqual(updated["priority"], "low")
        self.store.delete_task(self.future["id"])
        with self.assertRaises(OfficeError):
            self.store.get_task(self.future["id"])
        with self.assertRaises(OfficeError):
            self.store.create_task({"title": ""})
        with self.assertRaises(OfficeError):
            self.store.create_task({"title": "X", "type": "chore"})

    def test_filters(self):
        ref = {"today_date": "2026-12-22"}
        self.assertEqual(
            [t["title"] for t in self.store.list_tasks(today=True, **ref)],
            ["Send quotation"])
        # Overdue excludes done tasks.
        self.assertEqual(
            [t["title"] for t in
             self.store.list_tasks(overdue=True, **ref)],
            ["Chase invoice"])
        self.assertEqual(
            {t["title"] for t in self.store.list_tasks(mine="david")},
            {"Send quotation", "Plan January"})
        self.assertEqual(
            {t["title"] for t in
             self.store.list_tasks(view="mine", assignee="Sara")},
            {"Chase invoice"})
        with self.assertRaises(OfficeError):
            self.store.list_tasks(mine=True)
        self.assertEqual(
            [t["title"] for t in self.store.list_tasks(status="done")],
            ["Old done"])
        self.assertEqual(
            [t["title"] for t in self.store.list_tasks(q="acme")],
            ["Send quotation"])
        with self.assertRaises(OfficeError):
            self.store.list_tasks(status="doing")


class MeetingTests(OfficeTestCase):
    def test_crud_action_to_task_and_minutes(self):
        meeting = self.store.create_meeting({
            "title": "Weekly sales review", "date": "2026-12-22",
            "time": "10:30", "attendees": "David, Sara",
            "agenda": "Pipeline", "notes": "Good progress",
            "reminder_minutes": 30,
            "action_items": [
                {"text": "Send Acme quotation", "assignee": "David",
                 "due": "2026-12-23"},
                {"text": "Book demo", "done": True}]})
        self.assertEqual(meeting["attendees"], ["David", "Sara"])
        self.assertEqual(
            [m["id"] for m in
             self.store.list_meetings(date="2026-12-22")],
            [meeting["id"]])
        updated = self.store.update_meeting(meeting["id"],
                                            {"time": "11:00"})
        self.assertEqual(updated["time"], "11:00")

        action = meeting["action_items"][0]
        task = self.store.action_to_task(meeting["id"], action["id"])
        self.assertEqual(task["title"], "Send Acme quotation")
        self.assertEqual(task["assignee"], "David")
        self.assertEqual(task["due_date"], "2026-12-23")
        self.assertEqual(task["meeting_id"], meeting["id"])
        # Idempotent: second call returns the same task.
        again = self.store.action_to_task(meeting["id"], action["id"])
        self.assertEqual(again["id"], task["id"])
        self.assertEqual(len(self.store.list_tasks()), 1)

        minutes = self.store.minutes_markdown(meeting["id"])
        self.assertIn("# Weekly sales review", minutes)
        self.assertIn("2026-12-22 11:00", minutes)
        self.assertIn("David, Sara", minutes)
        self.assertIn("- [ ] Send Acme quotation — David "
                      "(due 2026-12-23)", minutes)
        self.assertIn("- [x] Book demo", minutes)

        self.store.delete_meeting(meeting["id"])
        with self.assertRaises(OfficeError):
            self.store.minutes_markdown(meeting["id"])
        with self.assertRaises(OfficeError):
            self.store.create_meeting({"title": "X", "time": "25:99"})


class SalesTests(OfficeTestCase):
    def setUp(self):
        super().setUp()
        self.store.create_sale({
            "date": "2026-12-05", "client": "Acme", "product": "CCTV",
            "amount": 1000, "currency": "qar", "status": "won",
            "salesperson": "David"})
        self.store.create_sale({
            "date": "2026-12-10", "client": "Beta", "product": "CCTV",
            "amount": 500.50, "currency": "QAR", "status": "paid",
            "salesperson": "Sara"})
        self.store.create_sale({
            "date": "2026-12-12", "client": "Gamma",
            "product": "Support", "amount": 200, "currency": "USD",
            "status": "sent", "salesperson": "David"})
        self.store.create_sale({
            "date": "2026-11-20", "client": "Delta",
            "product": "CCTV", "amount": 300, "currency": "QAR",
            "status": "lost", "salesperson": "Sara"})

    def test_crud_and_validation(self):
        sale = self.store.list_sales(client="acme")[0]
        self.assertEqual(sale["currency"], "QAR")
        updated = self.store.update_sale(sale["id"],
                                         {"status": "paid"})
        self.assertEqual(updated["status"], "paid")
        self.store.delete_sale(sale["id"])
        with self.assertRaises(OfficeError):
            self.store.get_sale(sale["id"])
        with self.assertRaises(OfficeError):
            self.store.create_sale({"client": "", "amount": 10})
        with self.assertRaises(OfficeError):
            self.store.create_sale({"client": "X", "amount": -5})
        with self.assertRaises(OfficeError):
            self.store.create_sale({"client": "X", "status": "maybe"})
        with self.assertRaises(OfficeError):
            self.store.create_sale({"client": "X",
                                    "currency": "dollars"})

    def test_report(self):
        report = self.store.sales_report()
        self.assertEqual(report["count"], 4)
        self.assertEqual(report["by_month"]["2026-12"],
                         {"count": 3, "total": 1700.50})
        self.assertEqual(report["by_status"]["won"],
                         {"count": 1, "total": 1000.0})
        self.assertEqual(report["by_status"]["quote"],
                         {"count": 0, "total": 0.0})
        self.assertEqual(report["by_salesperson"]["David"],
                         {"count": 2, "total": 1200.0})
        self.assertEqual(report["pipeline"]["won"]["total"], 1000.0)
        self.assertEqual(report["pipeline"]["paid"]["total"], 500.50)
        self.assertEqual(report["pipeline"]["won_paid_total"], 1500.50)
        self.assertEqual(report["pipeline"]["open"],
                         {"count": 1, "total": 200.0})
        self.assertEqual(
            report["currency_breakdown"]["QAR"]["total_won"], 1000.0)
        december = self.store.sales_report(month="2026-12")
        self.assertEqual(december["count"], 3)
        self.assertEqual(list(december["by_month"]), ["2026-12"])
        with self.assertRaises(OfficeError):
            self.store.sales_report(month="Dec 2026")

    def test_csv_export(self):
        csv_text = self.store.csv_export()
        lines = csv_text.strip().split("\n")
        self.assertEqual(
            lines[0],
            "id,date,client,product,amount,currency,status,"
            "salesperson,document_id,notes")
        self.assertEqual(len(lines), 5)
        self.assertIn("2026-12-05,Acme,CCTV,1000.00,QAR,won,David",
                      csv_text)
        december = self.store.csv_export(month="2026-12")
        self.assertEqual(len(december.strip().split("\n")), 4)


class EmailTemplateDraftTests(OfficeTestCase):
    def test_seeded_templates_editable_and_not_resurrected(self):
        templates = self.store.list_templates()
        self.assertEqual([t["name"] for t in templates],
                         ["Quotation", "Follow-up", "Meeting invite",
                          "Payment reminder"])
        self.assertTrue(all("{{" in t["body"] for t in templates))
        edited = self.store.update_template(
            templates[0]["id"], {"subject": "Quote {{reference}}"})
        self.assertEqual(edited["subject"], "Quote {{reference}}")
        for template in self.store.list_templates():
            self.store.delete_template(template["id"])
        self.assertEqual(self.store.list_templates(), [])
        self.assertEqual(OfficeStore(self.data_dir).list_templates(), [])

    def test_render_template(self):
        rendered = self.store.render_template(
            "tpl_quotation",
            {"client_name": "Acme", "reference": "Q-9",
             "product": "CCTV", "amount": "1,000", "currency": "QAR"})
        self.assertEqual(rendered["subject"], "Quotation Q-9 — CCTV")
        self.assertIn("Dear Acme,", rendered["body"])
        # Unfilled placeholders stay visible.
        self.assertIn("{{validity}}", rendered["body"])
        with self.assertRaises(OfficeError):
            self.store.render_template("tpl_missing", {})

    def test_draft_crud_and_eml_export(self):
        self.configure_mail()
        draft = self.store.create_draft({
            "to": "client@example.com", "subject": "Hello",
            "body": "Line one\nLine two"})
        self.assertEqual(draft["status"], "draft")
        updated = self.store.update_draft(draft["id"],
                                          {"subject": "Hello again"})
        self.assertEqual(updated["subject"], "Hello again")
        eml = self.store.export_eml(draft["id"])
        self.assertIn("From: office@example.com", eml)
        self.assertIn("To: client@example.com", eml)
        self.assertIn("Subject: Hello again", eml)
        self.assertIn("Line one", eml)
        self.assertNotIn("smtp-secret-value", eml)
        self.store.delete_draft(draft["id"])
        self.assertEqual(self.store.list_drafts(), [])
        with self.assertRaises(OfficeError):
            self.store.create_draft({"to": "not-an-address"})

    def test_ai_draft_with_template(self):
        def fake_chat(messages):
            assert "Base it on this template" in \
                messages[1]["content"]
            return ("Subject: Quotation Q-9 for Acme\n\n"
                    "Dear Acme,\n\nPlease find our quotation attached.")

        store = OfficeStore(self.data_dir, chat_fn=fake_chat)
        draft = store.ai_draft(
            "Send the quotation to Acme",
            template="tpl_quotation",
            values={"client_name": "Acme", "reference": "Q-9"},
            to="client@example.com")
        self.assertEqual(draft["subject"], "Quotation Q-9 for Acme")
        self.assertIn("Dear Acme,", draft["body"])
        self.assertEqual(draft["template_id"], "tpl_quotation")
        self.assertEqual(draft["status"], "draft")
        self.assertEqual(len(store.list_drafts()), 1)

    def test_ai_draft_offline(self):
        with self.assertRaises(OfficeError):
            self.store.ai_draft("Write something")
        self.assertEqual(self.store.list_drafts(), [])


class EmailSettingsTests(OfficeTestCase):
    def test_settings_no_passwords_stored_or_returned(self):
        self.configure_mail()
        settings = self.store.get_settings()
        self.assertEqual(settings["smtp_host"], "mail.example.com")
        self.assertEqual(settings["from"], "office@example.com")
        self.assertTrue(settings["smtp_configured"])
        self.assertTrue(settings["imap_configured"])
        self.assertTrue(settings["smtp_password_set"])
        self.assertTrue(settings["imap_password_set"])
        blob = json.dumps(settings)
        self.assertNotIn("smtp-secret-value", blob)
        self.assertNotIn("imap-secret-value", blob)
        on_disk = (self.data_dir / "office" / "settings.json") \
            .read_text()
        self.assertNotIn("secret-value", on_disk)
        self.assertNotIn("password", on_disk)

    def test_password_in_settings_rejected_blank_ignored(self):
        with self.assertRaises(OfficeError) as ctx:
            self.store.update_settings({"smtp_password": "hunter2"})
        self.assertIn(office.SMTP_SECRET, str(ctx.exception))
        settings = self.store.update_settings(
            {"smtp_host": "mail.example.com", "password": ""})
        self.assertEqual(settings["smtp_host"], "mail.example.com")
        with self.assertRaises(OfficeError):
            self.store.update_settings({"smtp_port": 99999})
        with self.assertRaises(OfficeError):
            self.store.update_settings({"from": "not-an-address"})


class EmailSendInboxTests(OfficeTestCase):
    def test_send_draft_via_fake_smtp(self):
        self.configure_mail()
        draft = self.store.create_draft({
            "to": "client@example.com", "subject": "Quotation",
            "body": "Attached."})
        sent = self.store.send_draft(draft["id"])
        self.assertEqual(sent["status"], "sent")
        self.assertTrue(sent["sent_at"])
        client = FakeSMTP.instances[-1]
        self.assertEqual((client.host, client.port),
                         ("mail.example.com", 587))
        self.assertTrue(client.started_tls)
        self.assertEqual(client.login_args,
                         ("office@example.com", "smtp-secret-value"))
        self.assertEqual(len(client.sent), 1)
        self.assertEqual(client.sent[0]["To"], "client@example.com")
        self.assertTrue(client.closed)

    def test_send_failures_keep_draft(self):
        draft = self.store.create_draft({
            "to": "client@example.com", "subject": "Hi", "body": "x"})
        with self.assertRaises(OfficeError):  # nothing configured
            self.store.send_draft(draft["id"])
        self.configure_mail()
        failing = OfficeStore(
            self.data_dir,
            secret_getter=lambda name: self.secrets.get(name),
            smtp_factory=FailingSMTP, imap_factory=FakeIMAP)
        with self.assertRaises(OfficeError) as ctx:
            failing.send_draft(draft["id"])
        self.assertIn("still saved", str(ctx.exception))
        self.assertEqual(self.store.get_draft(draft["id"])["status"],
                         "draft")
        empty = self.store.create_draft({"subject": "No recipient"})
        with self.assertRaises(OfficeError):
            self.store.send_draft(empty["id"])

    def test_test_connection(self):
        with self.assertRaises(OfficeError):
            self.store.test_connection("smtp")
        with self.assertRaises(OfficeError):
            self.store.test_connection("pop3")
        self.configure_mail()
        smtp = self.store.test_connection("smtp")
        self.assertTrue(smtp["ok"])
        self.assertNotIn("secret-value", json.dumps(smtp))
        imap = self.store.test_connection("imap")
        self.assertTrue(imap["ok"])
        self.assertEqual(FakeIMAP.instances[-1].login_args,
                         ("office@example.com", "imap-secret-value"))
        self.assertTrue(FakeIMAP.instances[-1].logged_out)

    def test_inbox_list(self):
        with self.assertRaises(OfficeError) as ctx:
            self.store.inbox_list()  # IMAP not configured
        self.assertIn("IMAP is not set up", str(ctx.exception))
        self.configure_mail()
        messages = self.store.inbox_list(limit=1)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["subject"],
                         "Re: Quotation Q-2")  # newest first
        self.assertEqual(messages[0]["from"], "client@example.com")
        self.assertIn("please proceed", messages[0]["snippet"])
        self.assertNotIn("secret-value", json.dumps(messages))
        both = self.store.inbox_list(limit=20)
        self.assertEqual([m["id"] for m in both], ["2", "1"])


class DashboardAndFilesTests(OfficeTestCase):
    def test_dashboard(self):
        self.store.create_meeting({"title": "Standup",
                                   "date": "2026-12-22",
                                   "time": "09:00"})
        self.store.create_meeting({"title": "Tomorrow",
                                   "date": "2026-12-23"})
        self.store.create_task({"title": "Today task",
                                "due_date": "2026-12-22"})
        self.store.create_task({"title": "Late task",
                                "due_date": "2026-12-21"})
        self.store.create_task({"title": "Doing",
                                "status": "in_progress"})
        self.store.create_sale({"date": "2026-12-03", "client": "Acme",
                                "amount": 1000, "currency": "QAR",
                                "status": "won"})
        self.store.create_sale({"date": "2026-12-04", "client": "Beta",
                                "amount": 400, "currency": "QAR",
                                "status": "paid"})
        self.store.create_sale({"date": "2026-11-04", "client": "Old",
                                "amount": 999, "currency": "QAR",
                                "status": "won"})
        for i in range(7):
            self.store.create_goal({"title": f"Goal {i}"})
        self.store.create_goal({"title": "Done goal",
                                "status": "completed"})

        dash = self.store.dashboard(today="2026-12-22")
        self.assertEqual([m["title"] for m in dash["meetings_today"]],
                         ["Standup"])
        self.assertEqual([t["title"] for t in dash["tasks_today"]],
                         ["Today task"])
        self.assertEqual([t["title"] for t in dash["overdue_tasks"]],
                         ["Late task"])
        month = dash["sales_this_month"]
        self.assertEqual(month["month"], "2026-12")
        self.assertEqual(month["count"], 2)
        self.assertEqual(month["total_won"], 1000.0)
        self.assertEqual(month["total_paid"], 400.0)
        self.assertEqual(month["currency_breakdown"]["QAR"]
                         ["total_won"], 1000.0)
        self.assertEqual(dash["goals_tracking"], 7)
        self.assertEqual(len(dash["goals"]), 5)  # top 5 only
        self.assertEqual(dash["board_counts"]["todo"], 2)
        self.assertEqual(dash["board_counts"]["in_progress"], 1)

    def test_office_files_delegates_and_filters(self):
        self.assertEqual(self.store.office_files()["items"], [])
        self.assertIn("not available",
                      self.store.office_files()["note"])

        class FakeSidecar:
            def file_library(self):
                return {"items": [
                    {"id": "f1", "kind": "document",
                     "name": "Quote.pdf", "space_id": "sales"},
                    {"id": "f2", "kind": "image", "name": "Logo.png",
                     "space_id": "sales"},
                    {"id": "f3", "kind": "document",
                     "name": "Notes.docx", "space_id": "ops"},
                    {"id": "f4", "kind": "document",
                     "name": "Loose.txt"},
                ]}

        store = OfficeStore(self.data_dir, sidecar=FakeSidecar())
        all_docs = store.office_files()
        self.assertEqual([i["id"] for i in all_docs["items"]],
                         ["f1", "f3", "f4"])
        sales_docs = store.office_files(space_id="sales")
        self.assertEqual([i["id"] for i in sales_docs["items"]],
                         ["f1", "f4"])  # unspaced docs still shown

        class LibraryStore:
            def list_items(self, kind="", space="", q=""):
                assert kind == "document"
                items = [{"id": "d1", "kind": "document",
                          "space_id": "sales"}]
                if space and space != "sales":
                    items = []
                return {"items": items, "spaces": []}

        class StoreSidecar:
            def file_library(self):
                return LibraryStore()

        via_store = OfficeStore(self.data_dir, sidecar=StoreSidecar())
        self.assertEqual(
            [i["id"] for i in
             via_store.office_files(space_id="sales")["items"]], ["d1"])
        self.assertEqual(
            via_store.office_files(space_id="ops")["items"], [])

        class BrokenSidecar:
            def file_library(self):
                raise RuntimeError("boom")

        broken = OfficeStore(self.data_dir, sidecar=BrokenSidecar())
        self.assertEqual(broken.office_files()["items"], [])


if __name__ == "__main__":
    unittest.main()
