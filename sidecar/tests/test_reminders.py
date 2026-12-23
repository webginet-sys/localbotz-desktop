"""Reminders core tests — CRUD/repeat/snooze/due, auto generation
dedupe + toggles, NL fallback parsing, dashboard counts, MCP tools.

Run:  python -m pytest sidecar/tests/test_reminders.py -q
"""

import json
import sys
from datetime import datetime, timedelta
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from reminders import ReminderStore, parse_natural  # noqa: E402

NOW = datetime(2026, 12, 23, 8, 0)  # a Wednesday


@pytest.fixture()
def store(tmp_path):
    return ReminderStore(tmp_path, now_fn=lambda: NOW)


def at(days=0, hour=9, minute=0):
    return (NOW + timedelta(days=days)).replace(hour=hour, minute=minute)


# ------------------------------------------------------------------ CRUD
def test_create_get_list_update_delete(store, tmp_path):
    row = store.create({"title": "Call client", "note": "about CCTV",
                        "remind_at": at(1, 10).isoformat(),
                        "priority": "high", "linked_type": "client",
                        "linked_id": "c1", "client": "Acme"})
    assert row["id"].startswith("rem_")
    assert row["status"] == "pending" and row["source"] == "manual"
    assert row["repeat"] == "none" and row["snoozed_until"] is None
    assert row["last_fired"] is None and row["auto_key"] == ""
    assert store.get(row["id"])["title"] == "Call client"
    assert store.get("nope") is None
    assert [r["id"] for r in store.list_reminders()] == [row["id"]]
    assert store.list_reminders(linked_type="client")[0]["id"] == row["id"]
    assert store.list_reminders(status="done") == []

    updated = store.update(row["id"], {"title": "Call Acme",
                                       "priority": "urgent"})
    assert updated["title"] == "Call Acme"
    assert updated["priority"] == "urgent"
    assert updated["created"] == row["created"]

    # persisted atomically under office/, reload sees it
    on_disk = json.loads(
        (tmp_path / "office" / "reminders.json").read_text())
    assert on_disk["reminders"][0]["title"] == "Call Acme"
    assert ReminderStore(tmp_path).get(row["id"]) is not None

    assert store.delete(row["id"]) is True
    assert store.delete(row["id"]) is False
    assert store.list_reminders() == []


def test_validation(store):
    with pytest.raises(ValueError):
        store.create({"title": "  ", "remind_at": at(1).isoformat()})
    with pytest.raises(ValueError):
        store.create({"title": "X"})  # no remind_at
    with pytest.raises(ValueError):
        store.create({"title": "X", "remind_at": "not-a-date"})
    with pytest.raises(ValueError):
        store.create({"title": "X", "remind_at": at(1).isoformat(),
                       "repeat": "hourly"})
    with pytest.raises(ValueError):
        store.create({"title": "X", "remind_at": at(1).isoformat(),
                       "linked_type": "spaceship"})
    with pytest.raises(KeyError):
        store.update("missing", {"title": "Y"})
    with pytest.raises(KeyError):
        store.done("missing")
    # date-only remind_at lands at 09:00 local
    row = store.create({"title": "Date only", "remind_at": "2026-12-25"})
    assert row["remind_at"].startswith("2026-12-25T09:00")


def test_done_non_repeat_and_reopen(store):
    row = store.create({"title": "Once", "remind_at": at(0, 7).isoformat()})
    done = store.done(row["id"])
    assert done["status"] == "done" and done["last_fired"]
    assert store.due() == [] and store.badge_count() == 0
    assert store.reopen(row["id"])["status"] == "pending"


@pytest.mark.parametrize("repeat,remind,expected", [
    ("daily", datetime(2026, 12, 23, 9, 30), "2026-12-24T09:30"),
    ("weekly", datetime(2026, 12, 23, 9, 30), "2026-12-30T09:30"),
    # monthly edge: Jan 31 clamps to Feb 28 (2027 is not a leap year)
    ("monthly", datetime(2027, 1, 31, 9, 0), "2027-02-28T09:00"),
    # leap year: Jan 31 2028 -> Feb 29
    ("monthly", datetime(2028, 1, 31, 9, 0), "2028-02-29T09:00"),
])
def test_done_repeat_schedules_next(store, repeat, remind, expected):
    row = store.create({"title": "Repeat", "repeat": repeat,
                        "remind_at": remind.isoformat()})
    done = store.done(row["id"], now=remind)
    assert done["status"] == "pending"
    assert done["remind_at"].startswith(expected)
    assert done["snoozed_until"] is None


def test_done_repeat_monthly_anchor_and_long_overdue(store):
    # Jan 31 monthly, done late on Mar 15: occurrences Feb 28 then
    # Mar 31 (anchor day 31 kept, not Mar 28).
    row = store.create({"title": "Rent", "repeat": "monthly",
                        "remind_at": "2027-01-31T09:00:00"})
    done = store.done(row["id"], now=datetime(2027, 3, 15, 10, 0))
    assert done["remind_at"].startswith("2027-03-31T09:00")
    # daily long overdue rolls past now, keeping time of day
    row2 = store.create({"title": "Standup", "repeat": "daily",
                         "remind_at": "2026-12-20T09:30:00"})
    done2 = store.done(row2["id"])  # now = Dec 23 08:00
    assert done2["remind_at"].startswith("2026-12-23T09:30")


# ------------------------------------------------------- snooze/due/lists
def test_snooze_presets_and_minutes(store):
    row = store.create({"title": "Due", "remind_at": at(0, 7).isoformat()})
    assert [r["id"] for r in store.due()] == [row["id"]]
    snoozed = store.snooze(row["id"], preset="10m")
    assert snoozed["snoozed_until"].startswith("2026-12-23T08:10")
    assert store.due() == [] and store.badge_count() == 0
    # still listed today, and due again once the snooze passes
    assert [r["id"] for r in store.today()] == [row["id"]]
    assert [r["id"] for r in store.due(now=NOW + timedelta(minutes=11))] \
        == [row["id"]]

    assert store.snooze(row["id"], "1h")["snoozed_until"] \
        .startswith("2026-12-23T09:00")
    assert store.snooze(row["id"], 45)["snoozed_until"] \
        .startswith("2026-12-23T08:45")
    assert store.snooze(row["id"], preset="tomorrow")["snoozed_until"] \
        .startswith("2026-12-24T09:00")
    with pytest.raises(ValueError):
        store.snooze(row["id"], preset="next-year")
    with pytest.raises(ValueError):
        store.snooze(row["id"], 0)
    with pytest.raises(ValueError):
        store.snooze(row["id"])


def test_due_today_overdue_badge(store):
    store.create({"title": "Past", "remind_at": at(-2).isoformat()})
    store.create({"title": "Earlier today",
                  "remind_at": at(0, 7).isoformat()})
    store.create({"title": "Later today",
                  "remind_at": at(0, 18).isoformat()})
    store.create({"title": "Tomorrow", "remind_at": at(1).isoformat()})
    done = store.create({"title": "Done past",
                         "remind_at": at(-1).isoformat()})
    store.done(done["id"])

    assert [r["title"] for r in store.due()] == ["Past", "Earlier today"]
    assert [r["title"] for r in store.overdue()] == \
        ["Past", "Earlier today"]
    assert [r["title"] for r in store.today()] == \
        ["Earlier today", "Later today"]
    assert store.badge_count() == 2


def test_dashboard_counts(store):
    store.create({"title": "Past", "remind_at": at(-2).isoformat()})
    store.create({"title": "Today later",
                  "remind_at": at(0, 18).isoformat()})
    store.create({"title": "In 3 days", "remind_at": at(3).isoformat()})
    store.create({"title": "In 30 days", "remind_at": at(30).isoformat()})
    done = store.create({"title": "Done", "remind_at": at(-1).isoformat()})
    store.done(done["id"])

    dash = store.dashboard()
    assert dash["badge"] == 1 and dash["due"] == 1
    assert dash["today"] == 1 and dash["overdue"] == 1
    assert dash["pending"] == 4 and dash["done"] == 1
    assert dash["upcoming_7d"] == 2
    assert dash["next_reminder"]["title"] == "Today later"


# ---------------------------------------------------------------- settings
def test_settings_defaults_and_update(store, tmp_path):
    settings = store.get_settings()
    assert {k: settings[k] for k in
            ("auto_meeting", "auto_task", "auto_invoice",
             "auto_quotation", "auto_goal", "sound")} == \
        {"auto_meeting": True, "auto_task": True,
         "auto_invoice": True, "auto_quotation": True,
         "auto_goal": True, "sound": False}
    # frontend aliases mirror the canonical keys
    assert settings["sound_enabled"] is False
    assert settings["auto_tasks"] is True
    assert settings["auto_meetings"] is True
    # alias keys are accepted on update too
    assert store.update_settings({"sound_enabled": True})["sound"] is True
    store.update_settings({"sound": False})
    updated = store.update_settings({"sound": True, "bogus": True})
    assert updated["sound"] is True and "bogus" not in updated
    on_disk = json.loads(
        (tmp_path / "office" / "reminder_settings.json").read_text())
    assert on_disk["sound"] is True
    assert ReminderStore(tmp_path).get_settings()["sound"] is True


# ------------------------------------------------------------ auto sync
def sources():
    return {
        "meetings": [{"id": "m1", "title": "Site survey",
                      "starts_at": at(1, 11).isoformat(),
                      "client": "Acme", "status": "scheduled"}],
        "tasks": [{"id": "t1", "title": "Send BOQ",
                   "due_date": "2026-12-23", "status": "open"},
                  {"id": "t2", "title": "Old task",
                   "due_date": "2026-12-20", "status": "open"},
                  {"id": "t3", "title": "Finished",
                   "due_date": "2026-12-23", "status": "done"}],
        "invoices": [{"id": "i1", "number": "INV-7", "client": "Acme",
                      "due_date": "2026-12-21", "amount": 500,
                      "currency": "QAR", "status": "sent"},
                     {"id": "i2", "number": "INV-8",
                      "due_date": "2026-12-24", "status": "paid"}],
        "quotations": [{"id": "q1", "number": "QT-3", "client": "Beta",
                        "valid_until": "2026-12-27", "status": "sent"}],
        "goals": [{"id": "g1", "title": "Launch LocalBotz",
                   "due_date": "2026-12-31", "status": "active"}],
    }


def test_sync_auto_creates_expected(store):
    result = store.sync_auto(sources())
    assert result == {"created": 6, "updated": 0, "removed": 0,
                      "skipped": 2, "total_auto": 6}
    by_key = {r["auto_key"]: r for r in store.list_reminders()}
    meeting = by_key["meeting:m1"]
    assert meeting["remind_at"].startswith("2026-12-24T10:30")  # -30m
    assert meeting["title"] == "Meeting: Site survey"
    assert meeting["linked_type"] == "meeting"
    assert meeting["source"] == "auto" and meeting["client"] == "Acme"

    task_today = by_key["task:t1"]
    assert task_today["remind_at"].startswith("2026-12-23T09:00")
    assert task_today["title"] == "Task due: Send BOQ"
    task_old = by_key["task:t2"]
    assert task_old["title"].startswith("Task overdue:")
    assert task_old["priority"] == "high"
    assert "task:t3" not in by_key  # done task

    invoice = by_key["invoice:i1"]
    assert invoice["title"] == "Invoice INV-7 overdue — Acme"
    assert invoice["remind_at"].startswith("2026-12-21T09:00")
    assert "QAR 500" in invoice["note"]
    assert "invoice:i2" not in by_key  # paid

    assert by_key["quotation:q1"]["remind_at"] \
        .startswith("2026-12-27T09:00")
    assert by_key["quotation:q1"]["title"] == \
        "Quotation QT-3 expires — Beta"
    assert by_key["goal:g1"]["remind_at"].startswith("2026-12-31T09:00")


def test_sync_auto_dedupe_update_and_removal(store):
    store.create({"title": "Manual", "remind_at": at(1).isoformat()})
    first = store.sync_auto(sources())
    ids_before = {r["auto_key"]: r["id"]
                  for r in store.list_reminders(source="auto")}
    second = store.sync_auto(sources())
    assert second["created"] == 0 and second["updated"] == 0
    assert second["removed"] == 0
    assert {r["auto_key"]: r["id"]
            for r in store.list_reminders(source="auto")} == ids_before
    assert first["created"] == 6

    # source date moves -> same reminder updated, time follows
    changed = sources()
    changed["tasks"][0]["due_date"] = "2026-12-25"
    result = store.sync_auto(changed)
    assert result["updated"] == 1 and result["created"] == 0
    task = [r for r in store.list_reminders()
            if r["auto_key"] == "task:t1"][0]
    assert task["id"] == ids_before["task:t1"]
    assert task["remind_at"].startswith("2026-12-25T09:00")

    # invoice gets paid + meeting vanishes -> both auto rows removed,
    # manual reminder untouched; absent categories are not synced
    changed["invoices"][0]["status"] = "paid"
    changed["meetings"] = []
    result = store.sync_auto({"invoices": changed["invoices"],
                              "meetings": []})
    assert result["removed"] == 2
    keys = {r["auto_key"] for r in store.list_reminders()}
    assert "invoice:i1" not in keys and "meeting:m1" not in keys
    assert "task:t1" in keys  # tasks category absent: left alone
    assert any(r["title"] == "Manual" for r in store.list_reminders())


def test_sync_auto_done_or_snoozed_not_resurrected(store):
    store.sync_auto(sources())
    task = [r for r in store.list_reminders()
            if r["auto_key"] == "task:t1"][0]
    store.done(task["id"])
    store.sync_auto(sources())  # same occurrence: stays done
    task = store.get(task["id"])
    assert task["status"] == "done"
    # ...but a moved due date revives it as pending
    changed = sources()
    changed["tasks"][0]["due_date"] = "2026-12-28"
    store.sync_auto(changed)
    task = store.get(task["id"])
    assert task["status"] == "pending"
    assert task["remind_at"].startswith("2026-12-28T09:00")


def test_sync_auto_toggles(store):
    store.update_settings({"auto_invoice": False})
    result = store.sync_auto(sources())
    assert result["created"] == 5
    assert not any(r["linked_type"] == "invoice"
                   for r in store.list_reminders())

    # turning a toggle off purges existing auto rows immediately
    store.update_settings({"auto_invoice": True})
    store.sync_auto(sources())
    assert any(r["linked_type"] == "invoice"
               for r in store.list_reminders())
    store.update_settings({"auto_invoice": False})
    assert not any(r["linked_type"] == "invoice"
                   for r in store.list_reminders())
    # and a later sync does not bring them back
    store.sync_auto(sources())
    assert not any(r["linked_type"] == "invoice"
                   for r in store.list_reminders())


def test_sync_auto_past_meeting_and_missing_id_skipped(store):
    result = store.sync_auto({"meetings": [
        {"id": "past", "title": "Gone",
         "starts_at": at(-1, 11).isoformat()},
        {"title": "No id", "starts_at": at(1, 11).isoformat()},
        {"id": "soon", "title": "In 10 minutes",
         "starts_at": (NOW + timedelta(minutes=10)).isoformat()},
    ]})
    assert result["created"] == 1 and result["skipped"] == 2
    soon = store.list_reminders()[0]
    assert soon["auto_key"] == "meeting:soon"
    assert store.due()[0]["id"] == soon["id"]  # 30m-before already past


# ------------------------------------------------------------- NL parsing
@pytest.mark.parametrize("text,title,remind", [
    ("remind me to call the client tomorrow at 10am",
     "Call the client", "2026-12-24T10:00"),
    ("remind me tomorrow to pay rent", "Pay rent", "2026-12-24T09:00"),
    ("call mom in 2 hours", "Call mom", "2026-12-23T10:00"),
    ("remind me in 30 minutes to check the oven",
     "Check the oven", "2026-12-23T08:30"),
    ("in an hour submit the report", "Submit the report",
     "2026-12-23T09:00"),
    ("remind me today at 14:30 to send the invoice",
     "Send the invoice", "2026-12-23T14:30"),
    ("team meeting next week", "Team meeting", "2026-12-30T09:00"),
    ("remind me on friday at 9am to review quotes",
     "Review quotes", "2026-12-25T09:00"),
    ("dentist on 2026-12-28 at 2:30pm", "Dentist",
     "2026-12-28T14:30"),
    ("pay supplier 25/12/2026", "Pay supplier", "2026-12-25T09:00"),
    ("remind me to renew licence on 5 Jan", "Renew licence",
     "2027-01-05T09:00"),
    ("call bank at 10am", "Call bank", "2026-12-23T10:00"),
    # time already past today -> tomorrow
    ("call bank at 7am", "Call bank", "2026-12-24T07:00"),
    ("water the plants tonight", "Water the plants",
     "2026-12-23T20:00"),
])
def test_parse_natural_cases(text, title, remind):
    parsed = parse_natural(text, NOW)
    assert parsed["title"] == title
    assert parsed["remind_at"].startswith(remind)
    assert parsed["confidence"] >= 0.7


def test_parse_natural_no_time_low_confidence_and_repeat():
    parsed = parse_natural("buy printer paper", NOW)
    assert parsed["title"] == "Buy printer paper"
    assert parsed["remind_at"].startswith("2026-12-24T09:00")
    assert parsed["confidence"] == 0.3

    parsed = parse_natural("remind me every day at 9am to take medicine",
                           NOW)
    assert parsed["title"] == "Take medicine"
    assert parsed["repeat"] == "daily"
    assert parsed["remind_at"].startswith("2026-12-23T09:00")
    with pytest.raises(ValueError):
        parse_natural("   ", NOW)


def test_quick_add_manual_fallback(store):
    row = store.quick_add("remind me to call Acme tomorrow at 10am")
    assert row["source"] == "agent" and row["parsed_via"] == "manual"
    assert row["title"] == "Call Acme"
    assert row["remind_at"].startswith("2026-12-24T10:00")
    assert store.get(row["id"])["title"] == "Call Acme"
    assert "parsed_via" not in store.get(row["id"])  # not persisted


def test_quick_add_chat_fn_strict_json(tmp_path):
    calls = []

    def chat_fn(messages):
        calls.append(messages)
        return ('```json\n{"title": "Send quotation", '
                '"remind_at": "2026-12-24T11:00:00", "repeat": "none", '
                '"priority": "high", "confidence": 0.92}\n```')

    store = ReminderStore(tmp_path, chat_fn=chat_fn, now_fn=lambda: NOW)
    row = store.quick_add("quotation for Beta tomorrow late morning")
    assert row["parsed_via"] == "ai" and row["confidence"] == 0.92
    assert row["title"] == "Send quotation"
    assert row["priority"] == "high" and row["source"] == "agent"
    assert "2026-12-23" in calls[0][1]["content"]  # now given to model


def test_quick_add_chat_failure_falls_back(tmp_path):
    def broken(messages):
        raise RuntimeError("hub down")

    store = ReminderStore(tmp_path, chat_fn=broken, now_fn=lambda: NOW)
    row = store.quick_add("call mom in 1 hour")
    assert row["parsed_via"] == "manual"
    assert row["remind_at"].startswith("2026-12-23T09:00")

    garbage = ReminderStore(tmp_path / "b",
                            chat_fn=lambda messages: "no json here",
                            now_fn=lambda: NOW)
    row = garbage.quick_add("call mom in 1 hour")
    assert row["parsed_via"] == "manual"


# -------------------------------------------------------------------- MCP
def test_mcp_tools_and_call_tool(store):
    tools = store.mcp_tools()
    assert [t["name"] for t in tools] == ["reminders_list",
                                          "reminders_add"]
    assert tools[1]["inputSchema"]["type"] == "object"

    added = store.call_tool("reminders_add", {
        "title": "From agent", "remind_at": at(0, 7).isoformat()})
    assert added["reminder"]["source"] == "agent"

    added2 = store.call_tool("reminders_add", {
        "text": "remind me to water plants tomorrow at 8am"})
    assert added2["reminder"]["title"] == "Water plants"

    listed = store.call_tool("reminders_list", {})
    assert listed["count"] == 2 and listed["badge_count"] == 1
    assert listed["dashboard"]["pending"] == 2
    assert [r["title"] for r in listed["reminders"]] == \
        ["From agent", "Water plants"]

    with pytest.raises(ValueError):
        store.call_tool("reminders_delete", {})
    with pytest.raises(ValueError):
        store.call_tool("reminders_add", {"title": "No time"})
