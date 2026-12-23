"""Outreach / Lead Generation tests — discovery parsing, signals,
decision makers, email pattern/verification, pre-send guardrails,
approval gate, opt-out suppression, replies, inbound, funnel.
Offline only (injected http / MX / sender / clock).

Run:  python3 -m pytest sidecar/tests/test_outreach.py -v
  or: python3 -m unittest sidecar.tests.test_outreach
"""

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import outreach  # noqa: E402
from outreach import (  # noqa: E402
    OutreachError, OutreachStore, build_overpass_query,
    classify_reply, parse_overpass, pattern_of,
)

# Monday 2026-12-21 10:00 UTC — inside default office hours.
NOW = datetime(2026, 12, 21, 10, 0, tzinfo=timezone.utc)

OVERPASS = {
    "elements": [
        {"type": "node", "id": 1, "tags": {
            "name": "Bright Smiles Dental", "amenity": "dentist",
            "website": "https://brightsmiles.example",
            "contact:phone": "+1 555 0100",
            "addr:street": "Main St", "addr:housenumber": "12",
            "addr:city": "Austin"}},
        {"type": "way", "id": 2, "tags": {
            "name": "Bright Smiles Dental",
            "website": "https://www.brightsmiles.example/"}},
        {"type": "node", "id": 3, "tags": {"amenity": "dentist"}},
        {"type": "node", "id": 4, "tags": {
            "name": "City Dental Care",
            "contact:website": "citydental.example",
            "email": "hello@citydental.example"}},
    ]
}

SITE_HTML = """
<html><head><title>Bright Smiles Dental</title>
<script>fbq('init','123');</script></head>
<body><h1>Bright Smiles Dental</h1>
<p>Owner: Sarah Mitchell, our principal dentist.</p>
<p>Practice Manager - James Okafor</p>
<p>We're hiring a dental nurse! See careers.</p>
<p>Call us to book. Email sarah.mitchell@brightsmiles.example</p>
<p>© 2019 Bright Smiles</p>
<a href="/about">About</a> <a href="/team">Team</a>
</body></html>
"""


class OutreachTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sent = []
        self.store = OutreachStore(
            Path(self.tmp.name),
            http=self.fake_http,
            mx_lookup=lambda domain: domain.endswith(".example"),
            sender_fn=lambda to, subject, body: self.sent.append(
                (to, subject, body)),
            sleep=lambda seconds: None,
            now_fn=lambda: NOW,
            min_fetch_interval=0)
        self.store.update_settings({
            "sender_name": "David",
            "sender_company": "Webginet Enterprise Private Limited",
            "sender_address": "1 Office Road, Austin",
            "offer": "online booking for dental practices",
        })

    def fake_http(self, url, data=None, headers=None):
        if "overpass" in url:
            return {"status": 200, "body": json.dumps(OVERPASS)}
        if url.endswith("/robots.txt"):
            return {"status": 404, "body": ""}
        if "brightsmiles.example" in url:
            return {"status": 200, "body": SITE_HTML}
        return {"status": 404, "body": ""}

    def company_with_verified_person(self):
        result = self.store.add_companies([{
            "name": "Bright Smiles Dental", "category": "dentist",
            "city": "Austin",
            "website": "https://brightsmiles.example"}])
        company = result["companies"][0]
        person = self.store.add_person({
            "company_id": company["id"], "name": "Sarah Mitchell",
            "role": "Owner",
            "email": "sarah.mitchell@brightsmiles.example",
            "email_status": "verified", "confirmed": True})
        return company, person


class TestDiscovery(OutreachTestCase):
    def test_overpass_query_and_parse(self):
        query = build_overpass_query("dentist", "Austin", 25)
        self.assertIn('amenity"="dentist"', query)
        self.assertIn("Austin", query)
        companies = parse_overpass(OVERPASS, "dentist", "Austin")
        self.assertEqual(len(companies), 3)  # nameless dropped
        self.assertEqual(companies[0]["domain"],
                         "brightsmiles.example")

    def test_discover_dedupes_by_domain(self):
        result = self.store.discover_osm("dentist", "Austin")
        self.assertEqual(result["found"], 3)
        self.assertEqual(result["added"], 2)
        self.assertEqual(result["duplicates"], 1)
        again = self.store.discover_osm("dentist", "Austin")
        self.assertEqual(again["added"], 0)
        self.assertEqual(again["duplicates"], 3)

    def test_csv_import_with_people(self):
        result = self.store.import_csv(
            "company,category,city,website,person,role,person email\n"
            "Acme Plumbing,plumber,Dallas,acme.example,"
            "Tom Reed,Owner,tom@acme.example\n"
            "Acme Plumbing,plumber,Dallas,acme.example,,,\n")
        self.assertEqual(result["added"], 1)
        self.assertEqual(result["duplicates"], 1)
        self.assertEqual(result["people_added"], 1)
        people = self.store.list_people()
        self.assertEqual(people[0]["name"], "Tom Reed")
        # Typed-in addresses are not auto-verified.
        self.assertNotEqual(people[0]["email_status"], "verified")

    def test_paid_source_cost_shown_before_run(self):
        quote = self.store.paid_source_quote("apollo", 100)
        self.assertTrue(quote["requires_confirmation"])
        self.assertEqual(quote["estimated_cost"], 5.0)
        with self.assertRaises(OutreachError):
            self.store.paid_source_run("apollo", "dentist",
                                       "Austin", 100)
        with self.assertRaises(OutreachError) as ctx:
            self.store.paid_source_run("apollo", "dentist",
                                       "Austin", 100,
                                       confirmed=True)
        self.assertIn("nothing was charged", str(ctx.exception))


class TestSignalsAndPeople(OutreachTestCase):
    def test_research_signals_and_decision_makers(self):
        company, _person = self.company_with_verified_person()
        result = self.store.research_company(company["id"])
        types = {s["type"] for s in result["signals"]}
        self.assertIn("no_online_booking", types)
        self.assertIn("hiring", types)
        self.assertIn("ads_pixel", types)
        self.assertIn("outdated_site", types)
        makers = result["decision_makers"]
        self.assertLessEqual(len(makers), 2)
        self.assertEqual(makers[0]["name"], "Sarah Mitchell")
        self.assertTrue(makers[0]["source_url"])
        # User confirmation sticks.
        updated = self.store.confirm_signal(
            company["id"], "no_online_booking", True)
        signal = next(s for s in updated["signals"]
                      if s["type"] == "no_online_booking")
        self.assertTrue(signal["confirmed"])

    def test_robots_txt_respected(self):
        store = OutreachStore(
            Path(self.tmp.name) / "robots",
            http=lambda url, data=None, headers=None: {
                "status": 200,
                "body": "User-agent: *\nDisallow: /\n"},
            sleep=lambda s: None, now_fn=lambda: NOW,
            min_fetch_interval=0)
        company = store.add_companies([{
            "name": "Private Co",
            "website": "https://private.example"}])["companies"][0]
        with self.assertRaises(OutreachError) as ctx:
            store.research_company(company["id"])
        self.assertIn("robots.txt", str(ctx.exception))


class TestEmailCheck(OutreachTestCase):
    def test_pattern_detection_and_suggestion(self):
        self.assertEqual(
            pattern_of("sarah.mitchell@x.example", "Sarah Mitchell"),
            "first.last")
        self.assertEqual(
            pattern_of("smitchell@x.example", "Sarah Mitchell"),
            "flast")
        company, _ = self.company_with_verified_person()
        person = self.store.add_person({
            "company_id": company["id"], "name": "James Okafor",
            "role": "Practice Manager"})
        suggestion = self.store.suggest_email(person["id"])
        # Learned the company pattern from Sarah's address.
        self.assertEqual(suggestion["suggested"],
                         "james.okafor@brightsmiles.example")
        self.assertEqual(suggestion["person"]["email_status"],
                         "guess")

    def test_verify_statuses(self):
        self.assertEqual(
            self.store.verify_email("not-an-email")["status"],
            "invalid")
        self.assertEqual(
            self.store.verify_email("a@no-mx.invalid")["status"],
            "invalid")
        self.assertEqual(
            self.store.verify_email("info@acme.example")["status"],
            "risky")
        # Syntax+MX alone never proves a mailbox.
        result = self.store.verify_email("tom@acme.example")
        self.assertEqual(result["status"], "risky")
        self.assertFalse(result["deliverable"])

    def test_verifier_api_can_verify(self):
        class FakeSidecar:
            @staticmethod
            def get_secret(name):
                return "test-key" if name == \
                    "outreach-verifier-api-key" else None

        store = OutreachStore(
            Path(self.tmp.name) / "verifier", sidecar=FakeSidecar(),
            http=lambda url, data=None, headers=None: {
                "status": 200,
                "body": json.dumps({"status": "safe"})},
            mx_lookup=lambda domain: True,
            sleep=lambda s: None, now_fn=lambda: NOW)
        store.update_settings({"verifier_provider": "reoon"})
        result = store.verify_email("tom@acme.example")
        self.assertEqual(result["status"], "verified")
        self.assertTrue(result["deliverable"])
        self.assertNotIn("test-key", json.dumps(
            store.get_settings()))


class TestSending(OutreachTestCase):
    def draft_one(self):
        _company, person = self.company_with_verified_person()
        result = self.store.draft_sequence(person["id"],
                                           use_model=False)
        return result["messages"][0]

    def test_nothing_sends_without_approval(self):
        message = self.draft_one()
        with self.assertRaises(OutreachError) as ctx:
            self.store.send_message(message["id"], now=NOW)
        self.assertIn("approval", str(ctx.exception))
        self.assertEqual(self.sent, [])
        self.store.approve_message(message["id"])
        sent = self.store.send_message(message["id"], now=NOW)
        self.assertEqual(sent["status"], "sent")
        self.assertEqual(len(self.sent), 1)
        body = self.sent[0][2]
        self.assertIn("unsubscribe", body.lower())
        self.assertIn("1 Office Road", body)

    def test_pre_send_check_blocks(self):
        message = self.draft_one()
        bad = dict(message)
        bad["body"] = ("Hi {{first_name}}, guaranteed results! "
                       "https://bit.ly/x https://a.example "
                       "https://b.example https://c.example")
        codes = {i["code"] for i in
                 self.store.pre_send_check(bad, now=NOW)
                 if i["level"] == "block"}
        self.assertIn("merge_tags", codes)
        self.assertIn("banned_phrase", codes)
        self.assertIn("shortened_link", codes)
        self.assertIn("too_many_links", codes)

    def test_unverified_and_paused_and_limits_block(self):
        company, person = self.company_with_verified_person()
        guess = self.store.add_person({
            "company_id": company["id"], "name": "James Okafor",
            "email": "james.okafor@brightsmiles.example",
            "email_status": "guess"})
        # add_person keeps guess only via suggest; force status:
        self.store._save("people", [
            {**p, "email_status": "guess"}
            if p["id"] == guess["id"] else p
            for p in self.store._rows("people")])
        drafted = self.store.draft_sequence(guess["id"],
                                            use_model=False)
        message = drafted["messages"][0]
        self.store.approve_message(message["id"])
        with self.assertRaises(OutreachError) as ctx:
            self.store.send_message(message["id"], now=NOW)
        self.assertIn("verified", str(ctx.exception))

        ok = self.store.draft_sequence(
            person["id"], use_model=False)["messages"][0]
        self.store.approve_message(ok["id"])
        self.store.set_paused(True)
        with self.assertRaises(OutreachError) as ctx:
            self.store.send_message(ok["id"], now=NOW)
        self.assertIn("paused", str(ctx.exception))
        self.store.set_paused(False)
        self.store.approve_message(ok["id"])
        # Outside office hours (Sunday) blocks too.
        sunday = datetime(2026, 12, 20, 10, 0,
                          tzinfo=timezone.utc)
        with self.assertRaises(OutreachError) as ctx:
            self.store.send_message(ok["id"], now=sunday)
        self.assertIn("office-hours", str(ctx.exception))
        # Daily limit.
        self.store.approve_message(ok["id"])
        self.store.update_settings({"daily_limit": 0})
        with self.assertRaises(OutreachError) as ctx:
            self.store.send_message(ok["id"], now=NOW)
        self.assertIn("Daily limit", str(ctx.exception))

    def test_autopilot_is_opt_in(self):
        message = self.draft_one()
        result = self.store.run_due(now=NOW)
        self.assertEqual(result["sent"], 0)  # autopilot off
        self.store.update_settings(
            {"autopilot": True, "autopilot_max_per_day": 5})
        result = self.store.run_due(now=NOW)
        self.assertEqual(result["sent"], 1)
        self.assertEqual(len(self.sent), 1)


class TestRepliesInboundNumbers(OutreachTestCase):
    def test_classify_and_opt_out_suppression(self):
        self.assertEqual(classify_reply("Please unsubscribe me"),
                         "opt_out")
        self.assertEqual(classify_reply("Out of office until Mon"),
                         "auto_reply")
        self.assertEqual(
            classify_reply("Sounds good, let's book a call"),
            "interested")
        self.assertEqual(classify_reply("Not interested, thanks"),
                         "objection")
        _company, person = self.company_with_verified_person()
        drafted = self.store.draft_sequence(person["id"],
                                            use_model=False)
        reply = self.store.add_reply({
            "from_email": person["email"],
            "subject": "Re: Quick idea",
            "body": "Please unsubscribe and remove me."})
        self.assertEqual(reply["classification"], "opt_out")
        self.assertTrue(self.store.is_suppressed(person["email"]))
        # Pending sequence steps were cancelled.
        statuses = {m["status"]
                    for m in self.store.list_messages()}
        self.assertEqual(statuses, {"cancelled"})
        self.assertEqual(len(drafted["messages"]), 3)
        with self.assertRaises(OutreachError):
            self.store.send_reply_answer(reply["id"], approved=True)

    def test_interested_reply_draft_and_meeting(self):
        _company, person = self.company_with_verified_person()
        reply = self.store.add_reply({
            "from_email": person["email"], "subject": "Re: idea",
            "body": "Interested — send pricing and let's talk."})
        self.assertEqual(reply["classification"], "interested")
        drafted = self.store.draft_reply_answer(reply["id"],
                                                use_model=False)
        self.assertTrue(drafted["draft_answer"])
        with self.assertRaises(OutreachError):
            self.store.send_reply_answer(reply["id"])
        answered = self.store.send_reply_answer(reply["id"],
                                                approved=True)
        self.assertEqual(answered["status"], "answered")
        meeting = self.store.book_meeting({
            "title": "Call with Sarah", "person_id": person["id"],
            "company_id": person["company_id"],
            "starts_at": "2026-12-22T10:00:00+00:00"})
        self.assertTrue(meeting["id"])
        events = self.store.calendar(days=7, now=NOW)
        self.assertTrue(any(e["kind"] == "meeting"
                            for e in events))

    def test_inbound_token_and_funnel_numbers(self):
        token = self.store.generate_inbound_token()["token"]
        with self.assertRaises(OutreachError):
            self.store.add_inbound({"name": "Eve"}, token="wrong")
        lead = self.store.add_inbound(
            {"name": "Eve", "email": "eve@shop.example",
             "company": "Eve's Shop", "message": "Need a quote"},
            token=token)
        self.assertEqual(lead["status"], "new")
        _company, person = self.company_with_verified_person()
        message = self.store.draft_sequence(
            person["id"], use_model=False)["messages"][0]
        self.store.approve_message(message["id"])
        self.store.send_message(message["id"], now=NOW)
        self.store.add_reply({
            "from_email": person["email"], "subject": "Re",
            "body": "Interested, tell me more"})
        numbers = self.store.numbers(days=7, now=NOW)
        funnel = numbers["funnel"]
        self.assertEqual(funnel["found"], 1)
        self.assertEqual(funnel["verified"], 1)
        self.assertEqual(funnel["sent"], 1)
        self.assertEqual(funnel["replies"], 1)
        self.assertEqual(funnel["interested"], 1)
        self.assertEqual(funnel["inbound_leads"], 1)
        self.assertEqual(len(numbers["series"]), 7)
        today = self.store.today(now=NOW)
        self.assertEqual(today["sent_today"], 1)
        self.assertEqual(today["new_inbound"], 1)
        csv_text = self.store.export_csv("companies")
        self.assertIn("Bright Smiles Dental", csv_text)

    def test_unsubscribe_link_token(self):
        token = self.store.unsubscribe_token("a@b.example")
        with self.assertRaises(OutreachError):
            self.store.handle_unsubscribe("a@b.example", "nope")
        result = self.store.handle_unsubscribe("a@b.example", token)
        self.assertTrue(result["ok"])
        self.assertTrue(self.store.is_suppressed("a@b.example"))


if __name__ == "__main__":
    unittest.main()
