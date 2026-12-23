"""Super-Agents tests — onboarding, expertise decay, lesson review,
channel webhook signatures + mocked official-API replies, speak-up
rules, proactive approval gate, Pages versioning, Library RAG
citations, iterative/debate team modes. All model/HTTP mocked."""
import hashlib
import hmac
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from super_agents import (SuperAgentsError, SuperAgentsStore,
                          superagents_routes)


def make_store(tmp, chat=None, http=None, now=None):
    secrets = {}
    calls = []

    def chat_fn(model, messages):
        calls.append((model, messages))
        if chat:
            return chat(model, messages)
        return {"text": f"mock reply to: {messages[-1]['content'][:60]}"}

    store = SuperAgentsStore(
        tmp, chat_fn=chat_fn,
        secret_getter=lambda n: secrets.get(n),
        secret_setter=lambda n, v: secrets.__setitem__(n, v),
        http_fn=http, now_fn=(lambda: now) if now else None)
    return store, secrets, calls


class OnboardingExpertiseLessonsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, self.secrets, _ = make_store(self.tmp)

    def test_onboarding_journey_and_progress(self):
        journey = self.store.start_onboarding("maya", sources=[
            {"kind": "document", "title": "Brand guide",
             "content": "Our brand voice is warm and plain. "
                        "Campaigns focus on local shops."},
            {"kind": "history", "title": "Team history",
             "content": "The team launched three campaigns for "
                        "local shops last year."}])
        self.assertEqual(journey["progress"]["done"], 2)
        self.assertIn("maya".title(), journey["intro_draft"]
                      + journey["employee"]["name"])
        self.assertTrue(journey["first_task_suggestion"])
        step = self.store.complete_onboarding_step(
            "maya", "week1_first_task")
        self.assertEqual(step["progress"]["done"], 3)
        with self.assertRaises(SuperAgentsError):
            self.store.complete_onboarding_step("maya", "nope")
        with self.assertRaises(SuperAgentsError):
            self.store.start_onboarding(
                "maya", sources=[{"path": "/tmp/evil.exe"}])

    def test_expertise_scoring_and_decay(self):
        for _ in range(6):
            self.store.record_work_event("leo", "writing", "accepted")
        self.store.record_work_event("leo", "writing", "rejected")
        score = self.store.expertise("leo")["areas"]["writing"]
        self.assertGreater(score["score"], 65)
        self.assertEqual(score["accepted"], 6)
        # Same history 360 days later decays toward neutral 50.
        later = datetime.now(timezone.utc) + timedelta(days=360)
        old, _, _ = make_store(self.tmp, now=later)
        decayed = old.expertise("leo")["areas"]["writing"]["score"]
        self.assertLess(decayed, score["score"])
        self.assertGreater(decayed, 50)
        with self.assertRaises(SuperAgentsError):
            self.store.record_work_event("leo", "writing", "meh")

    def test_lesson_capture_review_and_prompt(self):
        result = self.store.record_work_event(
            "leo", "writing", "corrected",
            correction="Always put the price before the features.")
        lesson = result["lesson_candidate"]
        self.assertEqual(lesson["status"], "pending")
        self.assertEqual(self.store.lessons_prompt_block("leo"), "")
        self.store.review_lesson(lesson["id"], "approved")
        block = self.store.lessons_prompt_block("leo")
        self.assertIn("price before the features", block)
        other = self.store.record_work_event(
            "leo", "writing", "rejected",
            correction="Never use exclamation marks.")[
            "lesson_candidate"]
        self.store.review_lesson(other["id"], "rejected")
        self.assertNotIn("exclamation",
                         self.store.lessons_prompt_block("leo"))


class ChannelTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.http_calls = []

        def http(method, url, headers, body):
            self.http_calls.append((method, url, headers, body))
            return {"status": 200, "json": {"ok": True}}

        self.store, self.secrets, _ = make_store(self.tmp, http=http)

    def _slack_channel(self):
        return self.store.save_channel({
            "id": "slack-main", "platform": "slack", "name": "Team",
            "agent_handle": "maya", "bot_token": "xoxb-test-token",
            "signing_secret": "signing-secret-value",
            "rules": {"mention_only": True,
                      "keywords": ["campaign"],
                      "confidence_threshold": 0.5}})

    def test_secrets_never_echoed_or_stored_in_state(self):
        view = self._slack_channel()
        self.assertTrue(view["has_secret"]["bot_token"])
        self.assertNotIn("xoxb-test-token", json.dumps(view))
        state_text = (Path(self.tmp) / "super_agents" /
                      "state.json").read_text()
        self.assertNotIn("xoxb-test-token", state_text)
        self.assertNotIn("signing-secret-value", state_text)

    def test_slack_webhook_signature_and_thread_reply(self):
        self._slack_channel()
        payload = {"event": {"text": "@maya campaign idea?",
                             "channel": "C123", "ts": "111.222",
                             "user": "U1"}}
        raw = json.dumps(payload).encode()
        ts = "1700000000"
        sig = "v0=" + hmac.new(
            b"signing-secret-value",
            f"v0:{ts}:".encode() + raw, hashlib.sha256).hexdigest()
        headers = {"X-Slack-Request-Timestamp": ts,
                   "X-Slack-Signature": sig}
        result = self.store.handle_webhook(
            "slack-main", payload, headers=headers, raw_body=raw,
            send=True)
        self.assertTrue(result["sent"])
        method, url, sent_headers, body = self.http_calls[0]
        self.assertEqual(url, "https://slack.com/api/chat.postMessage")
        self.assertEqual(body["thread_ts"], "111.222")
        self.assertEqual(sent_headers["Authorization"],
                         "Bearer xoxb-test-token")
        # Redacted copy returned to the caller.
        self.assertEqual(
            result["send_result"]["request"]["headers"]
            ["Authorization"], "***")
        with self.assertRaises(SuperAgentsError):
            self.store.handle_webhook(
                "slack-main", payload,
                headers={"X-Slack-Request-Timestamp": ts,
                         "X-Slack-Signature": "v0=bad"},
                raw_body=raw)

    def test_telegram_secret_and_reply_shape(self):
        self.store.save_channel({
            "id": "tg-main", "platform": "telegram",
            "agent_handle": "leo", "bot_token": "123:abc-token",
            "webhook_secret": "tg-secret",
            "rules": {"mention_only": False}})
        payload = {"message": {"message_id": 7, "text": "hello",
                               "chat": {"id": 42},
                               "from": {"username": "david"}}}
        result = self.store.handle_webhook(
            "tg-main", payload,
            headers={"X-Telegram-Bot-Api-Secret-Token": "tg-secret"},
            send=True)
        self.assertTrue(result["sent"])
        _, url, _, body = self.http_calls[0]
        self.assertIn("/bot123:abc-token/sendMessage", url)
        self.assertEqual(body["reply_to_message_id"], 7)
        self.assertNotIn("123:abc-token",
                         json.dumps(result["send_result"]))
        with self.assertRaises(SuperAgentsError):
            self.store.handle_webhook(
                "tg-main", payload,
                headers={"X-Telegram-Bot-Api-Secret-Token": "wrong"})

    def test_speak_up_rules(self):
        rules = {"mention_only": True, "keywords": ["invoice"],
                 "quiet_hours": {"start": "22:00", "end": "07:00"},
                 "confidence_threshold": 0.6}
        noon = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)
        night = datetime(2026, 12, 22, 23, 30, tzinfo=timezone.utc)
        self.assertFalse(self.store.evaluate_speak_up(
            rules, "random chat", at=noon)["speak"])
        self.assertTrue(self.store.evaluate_speak_up(
            rules, "the invoice is ready", at=noon)["speak"])
        self.assertTrue(self.store.evaluate_speak_up(
            rules, "hi", mentioned=True, at=noon)["speak"])
        self.assertFalse(self.store.evaluate_speak_up(
            rules, "invoice", mentioned=True, at=night)["speak"])
        self.assertFalse(self.store.evaluate_speak_up(
            rules, "invoice", confidence=0.4, at=noon)["speak"])


class BriefProactiveTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, _, _ = make_store(self.tmp)

    def test_morning_brief_fallback(self):
        def broken(model, messages):
            raise RuntimeError("hub offline")
        store, _, _ = make_store(tempfile.mkdtemp(), chat=broken)
        brief = store.morning_brief(
            tasks=[{"title": "Ship quotation", "status": "open"}],
            meetings=[{"title": "Team standup", "when": "09:00"}],
            reminders=["Call supplier"],
            feed=[{"title": "Local AI news"}])
        self.assertEqual(brief["source"], "template")
        for text in ("Ship quotation", "Team standup",
                     "Call supplier", "Local AI news"):
            self.assertIn(text, brief["text"])

    def test_proactive_proposal_approval_gate(self):
        for _ in range(4):
            self.store.record_work_event("maya", "marketing",
                                         "accepted")
        result = self.store.scan_unassigned(
            [{"id": "T1", "title": "Marketing plan for launch"},
             {"id": "T2", "title": "Marketing audit",
              "assignee": "leo"}],
            agents=[{"handle": "maya", "skills": ["marketing"],
                     "active_tasks": 0}])
        self.assertEqual(len(result["proposals"]), 1)
        proposal = result["proposals"][0]
        self.assertEqual(proposal["status"], "pending")
        decided = self.store.decide_proposal(proposal["id"],
                                             "approved")
        self.assertEqual(decided["assignment"]["assignee"], "maya")
        with self.assertRaises(SuperAgentsError):
            self.store.decide_proposal(proposal["id"], "approved")

    def test_proactive_parallel_limit_and_opt_in(self):
        self.store.update_settings({"parallel_limit": 1})
        result = self.store.scan_unassigned(
            [{"id": "T1", "title": "SEO writing task"},
             {"id": "T2", "title": "SEO writing follow-up"}],
            agents=[{"handle": "leo", "skills": ["seo"],
                     "active_tasks": 0}])
        self.assertEqual(len(result["proposals"]), 1)
        self.store.update_settings({"auto_assign_opt_in": True})
        result = self.store.scan_unassigned(
            [{"id": "T3", "title": "SEO writing again"}],
            agents=[{"handle": "leo", "skills": ["seo"],
                     "active_tasks": 0}])
        self.assertEqual(result["proposals"][0]["status"],
                         "auto_assigned")


class PagesLibraryTeamTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.store, _, _ = make_store(self.tmp)

    def test_pages_proposals_versions_restore(self):
        page = self.store.create_page("Launch plan", sections=[
            {"heading": "Goal", "body": "Ship in January."},
            {"heading": "Risks", "body": "Supplier delays."}])
        goal = page["sections"][0]
        proposal = self.store.propose_page_edit(
            page["id"], goal["id"], "Ship in February.",
            agent_handle="maya", rationale="Supplier confirmed.")
        self.assertIn("February", proposal["diff"])
        rejected = self.store.decide_page_edit(
            page["id"], proposal["id"], "rejected")
        self.assertIn("January", rejected["page"]["markdown"])
        proposal2 = self.store.propose_page_edit(
            page["id"], goal["id"], "Ship in February.",
            agent_handle="maya")
        accepted = self.store.decide_page_edit(
            page["id"], proposal2["id"], "accepted")
        self.assertIn("February", accepted["page"]["markdown"])
        versions = self.store.page_versions(page["id"])
        self.assertGreaterEqual(len(versions), 2)
        diff = self.store.page_diff(page["id"], 1)
        self.assertIn("February", diff["diff"])
        restored = self.store.restore_page_version(page["id"], 1)
        self.assertIn("January", restored["markdown"])

    def test_library_rag_citation(self):
        self.store.add_library_document(
            "Refund policy",
            "Refunds are issued within 14 days of approval. "
            "Digital downloads are refunded only when the file "
            "is faulty.", kind="document")
        self.store.add_library_document(
            "Office photo", "A photo of the whiteboard showing "
            "the Q1 roadmap and hiring plan.", kind="image")
        answer = self.store.library_ask(
            "How long do refunds take?", use_model=False)
        self.assertTrue(answer["citations"])
        self.assertEqual(answer["citations"][0]["title"],
                         "Refund policy")
        self.assertIn("[1]", answer["answer"])
        empty = self.store.library_ask("quantum tunnelling zebra",
                                       use_model=False)
        self.assertEqual(empty["citations"], [])

    def test_team_modes_iterative_and_debate(self):
        agents = [{"name": "Ada", "role": "Lead"},
                  {"name": "Ben", "role": "Critic"},
                  {"name": "Kim", "role": "Judge"}]
        iterative = self.store.run_team_mode(
            "iterative", "Plan the launch", agents, rounds=2)
        kinds = [m["kind"] for m in iterative["messages"]]
        self.assertEqual(kinds[0], "draft")
        self.assertIn("critique-1", kinds)
        self.assertIn("revise-2", kinds)
        debate = self.store.run_team_mode(
            "debate", "Remote or office?", agents, rounds=1)
        kinds = [m["kind"] for m in debate["messages"]]
        self.assertIn("position", kinds)
        self.assertIn("rebuttal-1", kinds)
        self.assertEqual(kinds[-1], "judgement")
        self.assertTrue(debate["final"])
        sequential = self.store.run_team_mode(
            "sequential", "Write a summary", agents[:2])
        self.assertEqual(len(sequential["messages"]), 2)
        with self.assertRaises(SuperAgentsError):
            self.store.run_team_mode("telepathy", "x", agents)

    def test_routes(self):
        status, payload = superagents_routes(
            self.store, "GET", "/superagents/overview", {}, {})
        self.assertEqual(status, 200)
        self.assertIn("discord", payload["platforms"])
        self.assertIsNone(superagents_routes(
            self.store, "GET", "/superagents/nope", {}, {}))


if __name__ == "__main__":
    unittest.main()
