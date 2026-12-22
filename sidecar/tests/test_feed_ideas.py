"""Feed & Ideas core tests — fakes only, no network, no real model.

Run:  python3 -m pytest sidecar/tests/test_feed_ideas.py -v
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from feed_ideas import (FeedIdeasError, FeedIdeasStore,  # noqa: E402
                        parse_rss_xml)

RSS_XML = """<?xml version="1.0"?>
<rss version="2.0"><channel>
<title>Tech Daily</title><link>https://example.com</link>
<item><title>AI cameras get smarter</title>
<link>https://example.com/a</link><guid>post-a</guid>
<description>&lt;p&gt;New &lt;b&gt;camera&lt;/b&gt; models land.&lt;/p&gt;</description>
<pubDate>Tue, 22 Dec 2026 08:00:00 GMT</pubDate>
<category>AI</category><category>Hardware</category></item>
<item><title>Crypto prices swing again</title>
<link>https://example.com/b</link><guid>post-b</guid>
<description>Markets move.</description>
<pubDate>Tue, 22 Dec 2026 09:00:00 GMT</pubDate>
<category>Markets</category></item>
</channel></rss>"""

ATOM_XML = """<?xml version="1.0"?>
<feed xmlns="http://www.w3.org/2005/Atom">
<title>Atom Blog</title>
<entry><title>Local models roundup</title>
<link rel="alternate" href="https://example.com/atom-1"/>
<id>urn:1</id><summary>Small models, big wins.</summary>
<updated>2026-12-22T07:30:00Z</updated>
<category term="Models"/></entry>
</feed>"""


def office_context():
    return {
        "goals": [{"id": "g1", "title": "Grow CCTV sales",
                   "category": "Sales", "status": "tracking",
                   "progress": 40, "due_date": "2027-01-15"}],
        "tasks": [{"id": "t1", "title": "Send quotation to hotel",
                   "status": "todo", "priority": "high",
                   "due_date": "2026-12-20"},
                  {"id": "t2", "title": "Finished chore",
                   "status": "done", "due_date": "2026-12-20"}],
        "meetings": [{"id": "m1", "title": "Client site visit",
                      "date": "2026-12-22", "client": "Hotel Group"}],
        "sales": [{"id": "s1", "client": "Hotel Group", "amount": 12000,
                   "currency": "QAR", "status": "sent"}],
        "reminders": [{"id": "r1", "title": "Renew trade licence",
                       "status": "pending",
                       "remind_at": "2026-12-22T09:00:00"}],
        "memory": [{"text": "David prefers narration-only videos."}],
        "skills": [{"name": "Quotation builder",
                    "description": "Builds CCTV quotations."}],
    }


class FakeOffice:
    def __init__(self):
        self.goals, self.tasks = [], []

    def create_goal(self, data):
        goal = {**data, "id": f"goal_{len(self.goals) + 1}"}
        self.goals.append(goal)
        return goal

    def create_task(self, data):
        task = {**data, "id": f"task_{len(self.tasks) + 1}"}
        self.tasks.append(task)
        return task


class FeedIdeasTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)

    def store(self, **kwargs):
        return FeedIdeasStore(self.dir, **kwargs)

    # ---------------------------------------------------------- preferences
    def test_preferences_roundtrip_and_quiet_hours(self):
        store = self.store()
        prefs = store.get_preferences()
        self.assertEqual(prefs["quiet_start"], "22:00")
        self.assertTrue(prefs["schedule"]["morning"])
        store.update_preferences(
            topics_include=["CCTV", "cctv", "AI"],
            topics_avoid="crypto, politics",
            schedule={"afternoon": True},
            ai_summary=False)
        prefs = self.store().get_preferences()  # persisted
        self.assertEqual(prefs["topics_include"], ["CCTV", "AI"])
        self.assertEqual(prefs["topics_avoid"], ["crypto", "politics"])
        self.assertTrue(prefs["schedule"]["afternoon"])
        self.assertFalse(prefs["ai_summary"])
        on_disk = json.loads(
            (self.dir / "feed" / "preferences.json").read_text())
        self.assertEqual(on_disk["topics_avoid"], ["crypto", "politics"])
        # Overnight quiet window 22:00-07:00.
        self.assertTrue(store.is_quiet_hours(datetime(2026, 12, 22, 23, 30)))
        self.assertTrue(store.is_quiet_hours(datetime(2026, 12, 22, 6, 0)))
        self.assertFalse(store.is_quiet_hours(datetime(2026, 12, 22, 12, 0)))
        self.assertIsNone(store.schedule_due(datetime(2026, 12, 22, 23, 30)))
        self.assertEqual(store.schedule_due(datetime(2026, 12, 22, 8, 0)),
                         "morning")
        with self.assertRaises(FeedIdeasError):
            store.update_preferences(quiet_start="25:99")

    # ------------------------------------------------------------------ RSS
    def test_rss_parse_fixtures(self):
        parsed = parse_rss_xml(RSS_XML, {"id": "f1", "url": "https://x/feed"})
        self.assertEqual(parsed["title"], "Tech Daily")
        self.assertEqual(len(parsed["items"]), 2)
        first = parsed["items"][0]
        self.assertEqual(first["summary"], "New camera models land.")
        self.assertEqual(first["categories"], ["AI", "Hardware"])
        self.assertEqual(first["category"], "AI")
        self.assertTrue(first["published"].startswith("2026-12-22T08:00"))
        atom = parse_rss_xml(ATOM_XML, {"id": "f2"})
        self.assertEqual(atom["items"][0]["link"],
                         "https://example.com/atom-1")
        self.assertEqual(atom["items"][0]["category"], "Models")
        with self.assertRaises(FeedIdeasError):
            parse_rss_xml("<rss><channel><item>")

    def test_rss_add_refresh_dedupe_delete(self):
        calls = []

        def fake_http(url):
            calls.append(url)
            return RSS_XML

        store = self.store(http=fake_http)
        feed = store.add_rss("https://example.com/feed.xml",
                             category="Tech")
        self.assertEqual(store.add_rss("https://example.com/feed.xml")["id"],
                         feed["id"])  # idempotent
        with self.assertRaises(FeedIdeasError):
            store.add_rss("ftp://example.com/feed")
        result = store.refresh_rss()
        self.assertEqual((result["refreshed"], result["added"],
                          result["total_items"]), (1, 2, 2))
        again = store.refresh_rss(feed["id"])
        self.assertEqual(again["added"], 0)  # deduped by guid
        self.assertEqual(store.list_rss()[0]["title"], "Tech Daily")
        self.assertEqual(store.list_rss()[0]["item_count"], 2)
        # Feed category wins over item categories.
        self.assertEqual({i["category"] for i in store.list_rss_items()},
                         {"Tech"})
        self.assertEqual(len(store.list_rss_items(category="AI")), 1)
        self.assertIn("Markets", store.rss_categories())
        self.assertTrue((self.dir / "feed" / "rss.json").exists())
        self.assertEqual(store.delete_rss(feed["id"]),
                         {"deleted": True, "id": feed["id"]})
        self.assertEqual(store.list_rss_items(), [])
        with self.assertRaises(FeedIdeasError):
            store.delete_rss(feed["id"])

    def test_rss_refresh_failure_is_reported_not_raised(self):
        store = self.store(http=lambda url: {"status": 503, "body": ""})
        feed = store.add_rss("https://example.com/down.xml")
        result = store.refresh_rss()
        self.assertEqual(result["refreshed"], 0)
        self.assertEqual(len(result["errors"]), 1)
        self.assertIn("503", store.list_rss()[0]["last_error"])
        self.assertEqual(feed["url"], "https://example.com/down.xml")

    # ----------------------------------------------------------------- feed
    def test_feed_from_office_context_and_avoid_filter(self):
        store = self.store(http=lambda url: RSS_XML)
        store.add_rss("https://example.com/feed.xml")
        store.refresh_rss()
        store.update_preferences(topics_avoid=["crypto"],
                                 topics_include=["quotation"])
        result = store.generate_feed(office_context(),
                                     now=datetime(2026, 12, 22, 23, 0))
        headlines = [c["headline"] for c in result["items"]]
        self.assertTrue(any("Overdue task" in h for h in headlines))
        self.assertTrue(any("Goal: Grow CCTV sales" in h for h in headlines))
        self.assertTrue(any("Meeting: Client site visit" in h
                            for h in headlines))
        self.assertTrue(any("Sale: Hotel Group" in h for h in headlines))
        self.assertTrue(any("AI cameras" in h for h in headlines))
        self.assertFalse(any("Crypto" in h for h in headlines))  # avoided
        self.assertFalse(any("Finished chore" in h for h in headlines))
        self.assertTrue(result["quiet_hours"])  # 23:00 in 22:00-07:00
        self.assertFalse(result["ai"])  # no model -> labelled fallback
        for card in result["items"]:
            for field in ("id", "headline", "summary", "source", "time",
                          "category", "actions"):
                self.assertIn(field, card)
            self.assertFalse(card["ai"])
            self.assertEqual(card["summary_source"], "fallback")
        # Include-topic boost puts the quotation task first.
        self.assertIn("quotation", result["items"][0]["headline"].lower())
        self.assertTrue((self.dir / "feed" / "feed_items.json").exists())

    def test_feed_ai_summary_labelled_and_fallback_on_bad_reply(self):
        def chat(messages):
            payload = json.loads(messages[1]["content"])
            return json.dumps([{"id": c["id"],
                                "summary": f"AI: {c['headline']}"}
                               for c in payload])

        store = self.store(chat_fn=chat)
        result = store.generate_feed(office_context(),
                                     now=datetime(2026, 12, 22, 9, 0))
        self.assertTrue(result["ai"])
        self.assertFalse(result["quiet_hours"])
        self.assertTrue(all(c["ai"] and c["summary"].startswith("AI: ")
                            for c in result["items"]))

        bad = FeedIdeasStore(self.dir / "bad",
                             chat_fn=lambda messages: "not json at all")
        result = bad.generate_feed(office_context())
        self.assertFalse(result["ai"])
        self.assertTrue(all(c["summary_source"] == "fallback"
                            for c in result["items"]))

    def test_feed_dismiss_save_persist_across_regeneration(self):
        store = self.store()
        first = store.generate_feed(office_context())["items"]
        dismissed, saved = first[0], first[1]
        store.dismiss_feed_item(dismissed["id"])
        store.save_feed_item(saved["id"])
        second = store.generate_feed(office_context())["items"]
        ids = [c["id"] for c in second]
        self.assertNotIn(dismissed["id"], ids)
        kept = next(c for c in second if c["id"] == saved["id"])
        self.assertTrue(kept["saved"])
        self.assertEqual(kept["status"], "saved")
        self.assertEqual([c["id"] for c in store.list_feed(status="saved")],
                         [saved["id"]])
        preview = store.feed_preview(limit=3)
        self.assertEqual(len(preview["items"]), 3)
        self.assertEqual(preview["saved_count"], 1)
        with self.assertRaises(FeedIdeasError):
            store.dismiss_feed_item("card_missing")

    # ---------------------------------------------------------------- ideas
    def test_generate_ideas_heuristic_from_context(self):
        store = self.store()
        result = store.generate_ideas(office_context(), count=6)
        self.assertEqual(result["count"], 6)
        self.assertFalse(result["ai"])
        categories = {i["category"] for i in result["ideas"]}
        self.assertIn("Sales", categories)  # open quote follow-up
        for idea in result["ideas"]:
            for field in ("id", "title", "why", "effort", "impact", "steps"):
                self.assertIn(field, idea)
            self.assertIn(idea["category"],
                          ("Sales", "Video", "Product", "Office",
                           "Marketing", "Something else"))
            self.assertTrue(idea["steps"])
        # Regeneration dedupes instead of piling up copies.
        store.generate_ideas(office_context(), count=6)
        titles = [i["title"] for i in store.list_ideas(limit=100)]
        self.assertEqual(len(titles), len(set(titles)))
        preview = store.ideas_preview(limit=2)
        self.assertEqual(len(preview["ideas"]), 2)
        self.assertGreaterEqual(preview["count"], 6)

    def test_generate_ideas_ai_validated(self):
        def chat(messages):
            return json.dumps([
                {"title": "Bundle cameras with a maintenance plan",
                 "why": "Recurring revenue.", "category": "sales",
                 "effort": "low", "impact": "high",
                 "steps": ["Price the plan", "Add it to quotes"]},
                {"title": "", "category": "Sales"},  # invalid: dropped
                {"title": "Crypto giveaway stunt", "why": "Hype",
                 "category": "Marketing", "effort": "low",
                 "impact": "low", "steps": ["Post it"]},  # avoided topic
            ])

        store = self.store(chat_fn=chat)
        store.update_preferences(topics_avoid=["crypto"])
        result = store.generate_ideas(office_context(), count=3)
        self.assertTrue(result["ai"])
        ai_ideas = [i for i in result["ideas"] if i["ai"]]
        self.assertEqual(len(ai_ideas), 1)
        self.assertEqual(ai_ideas[0]["category"], "Sales")  # canonicalised
        self.assertFalse(any("Crypto" in i["title"]
                             for i in result["ideas"]))
        self.assertEqual(result["count"], 3)  # heuristic top-up

    def test_idea_crud_quick_add_save_dismiss_more_like_this(self):
        store = self.store()
        idea = store.quick_add_idea("Video: film the warehouse tour")
        self.assertEqual(idea["category"], "Video")
        self.assertEqual(idea["title"], "film the warehouse tour")
        plain = store.quick_add_idea("Call the hotel about the quote")
        self.assertEqual(plain["category"], "Something else")
        updated = store.update_idea(plain["id"], effort="low",
                                    impact="high")
        self.assertEqual(updated["effort"], "low")
        self.assertEqual(store.save_idea(idea["id"])["status"], "saved")
        similar = store.more_like_this(idea["id"], count=3)
        self.assertEqual(similar["count"], 3)
        self.assertTrue(all(i["category"] == "Video"
                            for i in similar["ideas"]))
        self.assertNotIn(idea["id"], [i["id"] for i in similar["ideas"]])
        store.dismiss_idea(plain["id"])
        self.assertNotIn(plain["id"],
                         [i["id"] for i in store.list_ideas()])
        self.assertIn(plain["id"], [i["id"] for i in
                                    store.list_ideas(include_dismissed=True)])
        self.assertEqual(store.delete_idea(plain["id"])["deleted"], True)
        with self.assertRaises(FeedIdeasError):
            store.get_idea(plain["id"])
        with self.assertRaises(FeedIdeasError):
            store.quick_add_idea("   ")

    def test_run_idea_with_fake_office_and_plan_only(self):
        store = self.store()
        idea = store.create_idea(
            title="Launch maintenance plan", category="Sales",
            why="Recurring revenue", impact="high",
            steps=["Price it", "Pitch three clients"])
        plan_only = store.run_idea(idea["id"])
        self.assertFalse(plan_only["executed"])
        self.assertEqual(plan_only["plan"]["goal"]["category"], "Sales")
        self.assertEqual(len(plan_only["plan"]["tasks"]), 2)
        self.assertEqual(store.get_idea(idea["id"])["status"], "new")

        office = FakeOffice()
        result = store.run_idea(idea["id"], office_store=office)
        self.assertTrue(result["executed"])
        self.assertEqual(len(office.goals), 1)
        self.assertEqual(office.goals[0]["title"], "Launch maintenance plan")
        self.assertEqual(len(office.tasks), 2)
        self.assertTrue(all(t["goal_id"] == office.goals[0]["id"]
                            for t in office.tasks))
        stored = store.get_idea(idea["id"])
        self.assertEqual(stored["status"], "running")
        self.assertEqual(stored["run_result"]["goal_id"],
                         office.goals[0]["id"])
        self.assertEqual(len(stored["run_result"]["task_ids"]), 2)


if __name__ == "__main__":
    unittest.main()
