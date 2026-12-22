#!/usr/bin/env python3
"""LocalBotz Office hub — backend core (Webginet Team).

Goals, tasks, meetings, sales entries and email (templates, drafts,
SMTP send, IMAP inbox) for a small office, stored as plain JSON under
``<data_dir>/office/`` with atomic writes. Empty state is genuinely
empty — the only seeded content is the four editable email templates,
which are product defaults the user can change or delete.

AI helpers (goal agent plan, email AI draft) use an injectable
``chat_fn(messages) -> str | {"text": ...}`` and fall back to
Creator Hub's ``hub-cheap`` alias via ``hub_client.chat_once`` when a
sidecar is supplied. Offline / unconfigured raises a plain
:class:`OfficeError` — nothing is faked.

Email passwords are NEVER stored in settings and never returned.
They are read server-side through ``secret_getter`` under the names
``office-smtp-password`` / ``office-imap-password`` (the sidecar's
secret store) only at connect/send time. SMTP/IMAP clients are
injectable factories so the whole core is unit-testable offline.

Stdlib only.
"""

from __future__ import annotations

import copy
import csv
import email
import email.policy
import imaplib
import io
import json
import math
import os
import re
import smtplib
import threading
import uuid
from datetime import date, datetime, timezone
from email.message import EmailMessage
from pathlib import Path

GOAL_CATEGORIES = (
    "Sales", "Meetings", "Projects", "Finance", "Clients", "Team",
    "Productivity", "Something else",
)
GOAL_STATUSES = ("tracking", "completed", "archived")
TASK_TYPES = ("task", "meeting", "sales")
TASK_STATUSES = ("todo", "in_progress", "review", "done")
TASK_PRIORITIES = ("low", "normal", "high")
SALES_STATUSES = ("quote", "sent", "won", "lost", "paid")

SMTP_SECRET = "office-smtp-password"
IMAP_SECRET = "office-imap-password"

_STORES = ("goals", "tasks", "meetings", "sales", "email_drafts",
           "email_templates", "settings")

# Product-default email templates (editable/deletable; seeded only
# when the templates file does not exist yet, so deleting them all
# does not resurrect them).
DEFAULT_TEMPLATES = (
    {
        "id": "tpl_quotation",
        "name": "Quotation",
        "subject": "Quotation {{reference}} — {{product}}",
        "body": (
            "Dear {{client_name}},\n\n"
            "Thank you for your enquiry. Please find our quotation "
            "{{reference}} for {{product}} attached / below.\n\n"
            "Total: {{amount}} {{currency}}\n"
            "Validity: {{validity}}\n\n"
            "Please let us know if you would like any changes.\n\n"
            "Kind regards,\n{{sender_name}}\n{{company}}"
        ),
    },
    {
        "id": "tpl_follow_up",
        "name": "Follow-up",
        "subject": "Following up — {{subject_topic}}",
        "body": (
            "Dear {{client_name}},\n\n"
            "I hope you are well. I am following up on "
            "{{subject_topic}} from {{last_contact_date}}.\n\n"
            "Please let me know if you need anything else from our "
            "side.\n\nKind regards,\n{{sender_name}}\n{{company}}"
        ),
    },
    {
        "id": "tpl_meeting_invite",
        "name": "Meeting invite",
        "subject": "Meeting invitation — {{meeting_title}} on {{date}}",
        "body": (
            "Dear {{client_name}},\n\n"
            "You are invited to a meeting: {{meeting_title}}.\n\n"
            "Date: {{date}}\nTime: {{time}}\nLocation: {{location}}\n"
            "Agenda: {{agenda}}\n\n"
            "Please confirm if this time works for you.\n\n"
            "Kind regards,\n{{sender_name}}\n{{company}}"
        ),
    },
    {
        "id": "tpl_payment_reminder",
        "name": "Payment reminder",
        "subject": "Payment reminder — invoice {{invoice_number}}",
        "body": (
            "Dear {{client_name}},\n\n"
            "This is a friendly reminder that invoice "
            "{{invoice_number}} for {{amount}} {{currency}} was due "
            "on {{due_date}}.\n\n"
            "Please arrange payment at your earliest convenience, "
            "and let us know if you have any questions.\n\n"
            "Kind regards,\n{{sender_name}}\n{{company}}"
        ),
    },
)

_SETTINGS_DEFAULTS = {
    "smtp_host": "",
    "smtp_port": 587,
    "smtp_username": "",
    "from": "",
    "use_tls": True,
    "imap_host": "",
    "imap_port": 993,
    "imap_username": "",
    "imap_use_tls": True,
}
# Friendly aliases accepted on update, mapped to canonical keys.
_SETTINGS_ALIASES = {
    "port": "smtp_port",
    "username": "smtp_username",
    "from_address": "from",
    "sender": "from",
    "smtp_from": "from",
    "tls": "use_tls",
}
_PASSWORD_KEYS = {
    "password", "smtp_password", "imap_password", "pass", "secret",
    "office-smtp-password", "office-imap-password",
}


class OfficeError(Exception):
    """User-facing Office error (message is safe to show as-is)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _today() -> date:
    return date.today()


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _clean_str(value) -> str:
    return str(value or "").strip()


def _check_date(value, field: str) -> str:
    """Validate an optional YYYY-MM-DD date; returns '' when empty."""
    text = _clean_str(value)
    if not text:
        return ""
    try:
        parsed = date.fromisoformat(text[:10])
    except ValueError:
        raise OfficeError(f"{field} must be a date like 2026-12-31.")
    if text[:10] != parsed.isoformat():
        raise OfficeError(f"{field} must be a date like 2026-12-31.")
    return parsed.isoformat()


def _check_time(value, field: str = "Time") -> str:
    text = _clean_str(value)
    if not text:
        return ""
    match = re.fullmatch(r"([01]?\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?", text)
    if not match:
        raise OfficeError(f"{field} must be a time like 14:30.")
    return f"{int(match.group(1)):02d}:{match.group(2)}"


def _check_choice(value, choices, field: str, default: str) -> str:
    text = _clean_str(value) or default
    if text not in choices:
        raise OfficeError(
            f"{field} must be one of: {', '.join(choices)}.")
    return text


def _check_int(value, field: str, lo=None, hi=None, default=0) -> int:
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise OfficeError(f"{field} must be a whole number.")
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise OfficeError(f"{field} must be a whole number.")
    if lo is not None and number < lo:
        raise OfficeError(f"{field} must be at least {lo}.")
    if hi is not None and number > hi:
        raise OfficeError(f"{field} must be at most {hi}.")
    return number


def _check_amount(value, field: str = "Amount") -> float:
    if value is None or value == "":
        return 0.0
    if isinstance(value, bool):
        raise OfficeError(f"{field} must be a number.")
    try:
        number = float(str(value).replace(",", ""))
    except (TypeError, ValueError):
        raise OfficeError(f"{field} must be a number.")
    if not math.isfinite(number):
        raise OfficeError(f"{field} must be a number.")
    if number < 0:
        raise OfficeError(f"{field} cannot be negative.")
    return round(number, 2)


def _check_currency(value) -> str:
    text = (_clean_str(value) or "USD").upper()
    if not re.fullmatch(r"[A-Z]{3}", text):
        raise OfficeError("Currency must be a 3-letter code like USD.")
    return text


def _merge(data, kwargs) -> dict:
    merged = dict(data) if isinstance(data, dict) else {}
    merged.update(kwargs)
    return merged


def _stamp(entity: dict, *, created: bool = False) -> dict:
    """Keep created/updated and created_at/updated_at in sync."""
    now = _now_iso()
    if created:
        entity.setdefault("created", now)
        entity.setdefault("created_at", entity["created"])
    entity["updated"] = now
    entity["updated_at"] = now
    return entity


class OfficeStore:
    """Office hub store. See module docstring for the contract.

    ``chat_fn(messages) -> str | {"text": ...}``,
    ``secret_getter(name) -> str | None``,
    ``smtp_factory(host, port, timeout=...) -> smtp client``,
    ``imap_factory(host, port) -> imap client`` — all injectable.
    """

    def __init__(self, data_dir, sidecar=None, chat_fn=None,
                 secret_getter=None, smtp_factory=None,
                 imap_factory=None):
        self.data_dir = Path(data_dir)
        self.dir = self.data_dir / "office"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self._secret_getter = secret_getter
        self.smtp_factory = smtp_factory
        self.imap_factory = imap_factory
        self._lock = threading.RLock()

    # ---------------------------------------------------------- storage
    def _path(self, store: str) -> Path:
        return self.dir / f"{store}.json"

    def _load(self, store: str):
        path = self._path(store)
        if not path.exists():
            if store == "email_templates":
                seeded = [self._seed_template(t) for t in DEFAULT_TEMPLATES]
                self._save(store, seeded)
                return copy.deepcopy(seeded)
            return {} if store == "settings" else []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise OfficeError(
                f"Office data file {path.name} could not be read. "
                "It has not been changed.")
        if store == "settings":
            return data if isinstance(data, dict) else {}
        return data if isinstance(data, list) else []

    def _save(self, store: str, data) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(store)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)  # atomic on the same filesystem

    def _seed_template(self, template: dict) -> dict:
        seeded = dict(template)
        seeded["is_default"] = True
        return _stamp(seeded, created=True)

    @staticmethod
    def _find(items: list, item_id, label: str) -> dict:
        wanted = _clean_str(item_id)
        for item in items:
            if isinstance(item, dict) and item.get("id") == wanted:
                return item
        raise OfficeError(f"{label} not found.")

    def _crud_delete(self, store: str, item_id, label: str) -> dict:
        with self._lock:
            items = self._load(store)
            item = self._find(items, item_id, label)
            items.remove(item)
            self._save(store, items)
            return {"deleted": True, "id": item["id"]}

    # ------------------------------------------------------------- chat
    def _chat(self, messages: list) -> str:
        """One hub-cheap (or injected) chat turn -> plain text."""
        try:
            if self.chat_fn is not None:
                result = self.chat_fn(messages)
            elif self.sidecar is not None:
                try:
                    import hub_client
                except ImportError:  # package-style import
                    from . import hub_client  # type: ignore
                result = hub_client.chat_once(
                    self.sidecar, "hub-cheap", messages)
            else:
                raise OfficeError(
                    "This needs a model connection. Open LocalBotz so "
                    "Creator Hub can run hub-cheap, then try again.")
        except OfficeError:
            raise
        except Exception as exc:  # hub offline, provider error, ...
            detail = _clean_str(exc)
            raise OfficeError(
                "The model could not be reached"
                + (f": {detail}" if detail else ".")
                + " Nothing was saved.")
        text = (str(result.get("text") or "") if isinstance(result, dict)
                else str(result or "")).strip()
        if not text:
            raise OfficeError(
                "The model returned an empty reply. Nothing was saved.")
        return text

    # ------------------------------------------------------------ goals
    def _normalise_milestones(self, raw) -> list:
        milestones = []
        for entry in raw or []:
            if isinstance(entry, str):
                entry = {"title": entry}
            if not isinstance(entry, dict):
                raise OfficeError("Each milestone needs a title.")
            title = _clean_str(entry.get("title"))
            if not title:
                raise OfficeError("Each milestone needs a title.")
            milestones.append({
                "id": _clean_str(entry.get("id")) or _new_id("ms"),
                "title": title,
                "done": bool(entry.get("done")),
                "due": _check_date(entry.get("due"), "Milestone due date"),
            })
        return milestones

    @staticmethod
    def _goal_progress(goal: dict) -> int:
        milestones = goal.get("milestones") or []
        if milestones:
            done = sum(1 for m in milestones if m.get("done"))
            return round(done * 100 / len(milestones))
        return goal.get("progress", 0)

    def _normalise_goal(self, data: dict, base: dict | None = None) -> dict:
        goal = dict(base or {})
        if "title" in data or base is None:
            title = _clean_str(data.get("title"))
            if not title:
                raise OfficeError("A goal needs a title.")
            goal["title"] = title
        for field in ("status_note", "owner", "space_id", "project"):
            if field in data or base is None:
                goal[field] = _clean_str(data.get(field))
        if "category" in data or base is None:
            category = _clean_str(data.get("category")) or "Something else"
            # Accept case-insensitive input, store canonical spelling.
            match = next((c for c in GOAL_CATEGORIES
                          if c.lower() == category.lower()), None)
            if match is None:
                raise OfficeError(
                    "Category must be one of: "
                    + ", ".join(GOAL_CATEGORIES) + ".")
            goal["category"] = match
        if "due_date" in data or base is None:
            goal["due_date"] = _check_date(data.get("due_date"), "Due date")
        if "status" in data or base is None:
            goal["status"] = _check_choice(
                data.get("status"), GOAL_STATUSES, "Goal status",
                "tracking")
        if "progress" in data or base is None:
            goal["progress"] = _check_int(
                data.get("progress"), "Progress", 0, 100, 0)
        if "milestones" in data or base is None:
            goal["milestones"] = self._normalise_milestones(
                data.get("milestones"))
        if "activity" in data and base is None:
            goal["activity"] = [
                {"ts": _clean_str(a.get("ts")) or _now_iso(),
                 "text": _clean_str(a.get("text"))}
                for a in (data.get("activity") or [])
                if isinstance(a, dict) and _clean_str(a.get("text"))]
        goal.setdefault("activity", [])
        goal.setdefault("plan", _clean_str(data.get("plan")))
        if goal["milestones"]:
            goal["progress"] = self._goal_progress(goal)
        return goal

    def list_goals(self, status=None, category=None, q=None,
                   space_id=None) -> list:
        goals = self._load("goals")
        if status:
            goals = [g for g in goals if g.get("status") == status]
        if category:
            goals = [g for g in goals
                     if str(g.get("category", "")).lower()
                     == str(category).lower()]
        if space_id:
            goals = [g for g in goals if g.get("space_id") == space_id]
        if q:
            needle = str(q).lower()
            goals = [g for g in goals if needle in " ".join(
                str(g.get(f, "")) for f in
                ("title", "status_note", "owner", "project",
                 "category")).lower()]
        order = {"tracking": 0, "completed": 1, "archived": 2}
        goals.sort(key=lambda g: (order.get(g.get("status"), 3),
                                  g.get("due_date") or "9999-12-31",
                                  g.get("created_at", "")))
        return copy.deepcopy(goals)

    def get_goal(self, goal_id) -> dict:
        return copy.deepcopy(
            self._find(self._load("goals"), goal_id, "Goal"))

    def create_goal(self, data=None, **kwargs) -> dict:
        with self._lock:
            goals = self._load("goals")
            goal = self._normalise_goal(_merge(data, kwargs))
            goal["id"] = _new_id("goal")
            _stamp(goal, created=True)
            goals.append(goal)
            self._save("goals", goals)
            return copy.deepcopy(goal)

    def update_goal(self, goal_id, data=None, **kwargs) -> dict:
        with self._lock:
            goals = self._load("goals")
            current = self._find(goals, goal_id, "Goal")
            updated = self._normalise_goal(_merge(data, kwargs),
                                           base=current)
            updated["id"] = current["id"]
            _stamp(updated)
            goals[goals.index(current)] = updated
            self._save("goals", goals)
            return copy.deepcopy(updated)

    def delete_goal(self, goal_id) -> dict:
        return self._crud_delete("goals", goal_id, "Goal")

    def complete_goal(self, goal_id) -> dict:
        with self._lock:
            goals = self._load("goals")
            goal = self._find(goals, goal_id, "Goal")
            goal["status"] = "completed"
            goal["progress"] = 100
            goal.setdefault("activity", []).append(
                {"ts": _now_iso(), "text": "Goal completed."})
            _stamp(goal)
            self._save("goals", goals)
            return copy.deepcopy(goal)

    def archive_goal(self, goal_id) -> dict:
        with self._lock:
            goals = self._load("goals")
            goal = self._find(goals, goal_id, "Goal")
            goal["status"] = "archived"
            goal.setdefault("activity", []).append(
                {"ts": _now_iso(), "text": "Goal archived."})
            _stamp(goal)
            self._save("goals", goals)
            return copy.deepcopy(goal)

    def add_milestone(self, goal_id, data=None, **kwargs) -> dict:
        payload = _merge(data, kwargs)
        if isinstance(data, str):
            payload = {"title": data, **kwargs}
        with self._lock:
            goals = self._load("goals")
            goal = self._find(goals, goal_id, "Goal")
            milestone = self._normalise_milestones([payload])[0]
            goal.setdefault("milestones", []).append(milestone)
            goal["progress"] = self._goal_progress(goal)
            _stamp(goal)
            self._save("goals", goals)
            return copy.deepcopy(goal)

    def toggle_milestone(self, goal_id, milestone_id, done=None) -> dict:
        with self._lock:
            goals = self._load("goals")
            goal = self._find(goals, goal_id, "Goal")
            milestone = self._find(goal.get("milestones") or [],
                                   milestone_id, "Milestone")
            milestone["done"] = (not milestone.get("done")
                                 if done is None else bool(done))
            goal["progress"] = self._goal_progress(goal)
            _stamp(goal)
            self._save("goals", goals)
            return copy.deepcopy(goal)

    def delete_milestone(self, goal_id, milestone_id) -> dict:
        with self._lock:
            goals = self._load("goals")
            goal = self._find(goals, goal_id, "Goal")
            milestone = self._find(goal.get("milestones") or [],
                                   milestone_id, "Milestone")
            goal["milestones"].remove(milestone)
            if goal["milestones"]:
                goal["progress"] = self._goal_progress(goal)
            _stamp(goal)
            self._save("goals", goals)
            return copy.deepcopy(goal)

    def log_goal_activity(self, goal_id, text) -> dict:
        entry_text = _clean_str(text)
        if not entry_text:
            raise OfficeError("Activity text cannot be empty.")
        with self._lock:
            goals = self._load("goals")
            goal = self._find(goals, goal_id, "Goal")
            goal.setdefault("activity", []).append(
                {"ts": _now_iso(), "text": entry_text})
            _stamp(goal)
            self._save("goals", goals)
            return copy.deepcopy(goal)

    log_activity = log_goal_activity

    def agent_plan(self, goal_id) -> dict:
        """Draft a plain-text plan for a goal via hub-cheap.

        Strict text draft: saved to the goal's ``plan`` field and
        logged in its activity. Raises OfficeError (saving nothing)
        when no model is reachable.
        """
        goal = self.get_goal(goal_id)
        milestones = "\n".join(
            f"- [{'x' if m.get('done') else ' '}] {m.get('title')}"
            + (f" (due {m['due']})" if m.get("due") else "")
            for m in goal.get("milestones") or []) or "(none yet)"
        messages = [
            {"role": "system", "content":
             "You are an office planning assistant. Reply with a "
             "strict plain-text draft plan only: no markdown tables, "
             "no JSON, no preamble. Use short numbered steps, each "
             "with an owner suggestion and a timeframe. End with "
             "one line starting 'First step:'."},
            {"role": "user", "content":
             f"Goal: {goal['title']}\n"
             f"Category: {goal.get('category')}\n"
             f"Status note: {goal.get('status_note') or '(none)'}\n"
             f"Progress: {goal.get('progress', 0)}%\n"
             f"Due date: {goal.get('due_date') or '(not set)'}\n"
             f"Owner: {goal.get('owner') or '(not set)'}\n"
             f"Project: {goal.get('project') or '(none)'}\n"
             f"Milestones:\n{milestones}\n\n"
             "Draft a practical plan to reach this goal."},
        ]
        plan = self._chat(messages)
        with self._lock:
            goals = self._load("goals")
            stored = self._find(goals, goal_id, "Goal")
            stored["plan"] = plan
            stored.setdefault("activity", []).append(
                {"ts": _now_iso(), "text": f"Agent plan:\n{plan}"})
            _stamp(stored)
            self._save("goals", goals)
            return copy.deepcopy(stored)

    # ------------------------------------------------------------ tasks
    def _normalise_task(self, data: dict, base: dict | None = None) -> dict:
        task = dict(base or {})
        if "title" in data or base is None:
            title = _clean_str(data.get("title"))
            if not title:
                raise OfficeError("A task needs a title.")
            task["title"] = title
        for field in ("description", "assignee", "goal_id", "meeting_id",
                      "client", "file_id"):
            if field in data or base is None:
                task[field] = _clean_str(data.get(field))
        if "type" in data or base is None:
            task["type"] = _check_choice(data.get("type"), TASK_TYPES,
                                         "Task type", "task")
        if "status" in data or base is None:
            task["status"] = _check_choice(data.get("status"),
                                           TASK_STATUSES, "Task status",
                                           "todo")
        if "priority" in data or base is None:
            task["priority"] = _check_choice(data.get("priority"),
                                             TASK_PRIORITIES, "Priority",
                                             "normal")
        if "due_date" in data or base is None:
            task["due_date"] = _check_date(data.get("due_date"),
                                           "Due date")
        return task

    @staticmethod
    def _task_sort_key(task: dict):
        priority = {"high": 0, "normal": 1, "low": 2}
        return (task.get("due_date") or "9999-12-31",
                priority.get(task.get("priority"), 1),
                task.get("created", ""))

    def list_tasks(self, today=False, overdue=False, mine=None,
                   assignee=None, status=None, q=None, goal_id=None,
                   meeting_id=None, type=None, today_date=None,
                   view=None, filter=None) -> list:
        """Filters: today / overdue / mine(assignee) / status / q.

        ``view``/``filter`` accept "today" | "overdue" | "mine" as a
        convenience for route query strings; ``today_date`` pins the
        reference date (tests, dashboard).
        """
        view = _clean_str(view or filter).lower()
        if view == "today":
            today = True
        elif view == "overdue":
            overdue = True
        elif view == "mine" and mine is None:
            mine = True
        elif view and view not in ("all", "board"):
            raise OfficeError(
                "Task filter must be today, overdue or mine.")
        reference = (_check_date(today_date, "Date") if today_date
                     else _today().isoformat())
        tasks = self._load("tasks")
        if today:
            tasks = [t for t in tasks if t.get("due_date") == reference]
        if overdue:
            tasks = [t for t in tasks
                     if t.get("due_date") and t["due_date"] < reference
                     and t.get("status") != "done"]
        who = assignee
        if isinstance(mine, str) and mine.strip():
            who = mine
        elif mine:
            if not who:
                raise OfficeError(
                    "The 'mine' filter needs an assignee name.")
        if who:
            tasks = [t for t in tasks
                     if str(t.get("assignee", "")).lower()
                     == str(who).strip().lower()]
        if status:
            if status not in TASK_STATUSES:
                raise OfficeError(
                    "Task status must be one of: "
                    + ", ".join(TASK_STATUSES) + ".")
            tasks = [t for t in tasks if t.get("status") == status]
        if goal_id:
            tasks = [t for t in tasks if t.get("goal_id") == goal_id]
        if meeting_id:
            tasks = [t for t in tasks
                     if t.get("meeting_id") == meeting_id]
        if type:
            tasks = [t for t in tasks if t.get("type") == type]
        if q:
            needle = str(q).lower()
            tasks = [t for t in tasks if needle in " ".join(
                str(t.get(f, "")) for f in
                ("title", "description", "assignee", "client")).lower()]
        tasks.sort(key=self._task_sort_key)
        return copy.deepcopy(tasks)

    def get_task(self, task_id) -> dict:
        return copy.deepcopy(
            self._find(self._load("tasks"), task_id, "Task"))

    def create_task(self, data=None, **kwargs) -> dict:
        with self._lock:
            tasks = self._load("tasks")
            task = self._normalise_task(_merge(data, kwargs))
            task["id"] = _new_id("task")
            _stamp(task, created=True)
            tasks.append(task)
            self._save("tasks", tasks)
            return copy.deepcopy(task)

    def update_task(self, task_id, data=None, **kwargs) -> dict:
        with self._lock:
            tasks = self._load("tasks")
            current = self._find(tasks, task_id, "Task")
            updated = self._normalise_task(_merge(data, kwargs),
                                           base=current)
            updated["id"] = current["id"]
            _stamp(updated)
            tasks[tasks.index(current)] = updated
            self._save("tasks", tasks)
            return copy.deepcopy(updated)

    def delete_task(self, task_id) -> dict:
        return self._crud_delete("tasks", task_id, "Task")

    def board(self) -> dict:
        grouped = {status: [] for status in TASK_STATUSES}
        for task in self.list_tasks():
            grouped.setdefault(task.get("status", "todo"), []).append(task)
        grouped["counts"] = {status: len(grouped[status])
                             for status in TASK_STATUSES}
        return grouped

    task_board = board

    def move_task(self, task_id, status) -> dict:
        checked = _check_choice(status, TASK_STATUSES, "Task status",
                                "todo")
        if not _clean_str(status):
            raise OfficeError(
                "Task status must be one of: "
                + ", ".join(TASK_STATUSES) + ".")
        return self.update_task(task_id, {"status": checked})

    move = move_task

    # --------------------------------------------------------- meetings
    def _normalise_action_items(self, raw) -> list:
        items = []
        for entry in raw or []:
            if isinstance(entry, str):
                entry = {"text": entry}
            if not isinstance(entry, dict):
                raise OfficeError("Each action item needs text.")
            text = _clean_str(entry.get("text") or entry.get("title"))
            if not text:
                raise OfficeError("Each action item needs text.")
            items.append({
                "id": _clean_str(entry.get("id")) or _new_id("act"),
                "text": text,
                "assignee": _clean_str(entry.get("assignee")),
                "due": _check_date(entry.get("due"), "Action due date"),
                "done": bool(entry.get("done")),
                "task_id": _clean_str(entry.get("task_id")),
            })
        return items

    def _normalise_meeting(self, data: dict,
                           base: dict | None = None) -> dict:
        meeting = dict(base or {})
        if "title" in data or base is None:
            title = _clean_str(data.get("title"))
            if not title:
                raise OfficeError("A meeting needs a title.")
            meeting["title"] = title
        if "date" in data or base is None:
            meeting["date"] = _check_date(data.get("date"),
                                          "Meeting date")
        if "time" in data or base is None:
            meeting["time"] = _check_time(data.get("time"),
                                          "Meeting time")
        if "attendees" in data or base is None:
            raw = data.get("attendees") or []
            if isinstance(raw, str):
                raw = raw.split(",")
            meeting["attendees"] = [_clean_str(a) for a in raw
                                    if _clean_str(a)]
        for field in ("agenda", "notes", "space_id"):
            if field in data or base is None:
                meeting[field] = _clean_str(data.get(field))
        if "action_items" in data or base is None:
            meeting["action_items"] = self._normalise_action_items(
                data.get("action_items"))
        if "reminder_minutes" in data or base is None:
            meeting["reminder_minutes"] = _check_int(
                data.get("reminder_minutes"), "Reminder minutes",
                0, 10080, 15)
        return meeting

    def list_meetings(self, date=None, q=None, space_id=None) -> list:
        meetings = self._load("meetings")
        if date:
            wanted = _check_date(date, "Meeting date")
            meetings = [m for m in meetings if m.get("date") == wanted]
        if space_id:
            meetings = [m for m in meetings
                        if m.get("space_id") == space_id]
        if q:
            needle = str(q).lower()
            meetings = [m for m in meetings if needle in " ".join(
                [str(m.get(f, "")) for f in ("title", "agenda", "notes")]
                + list(m.get("attendees") or [])).lower()]
        meetings.sort(key=lambda m: (m.get("date") or "9999-12-31",
                                     m.get("time") or "99:99",
                                     m.get("created", "")))
        return copy.deepcopy(meetings)

    def get_meeting(self, meeting_id) -> dict:
        return copy.deepcopy(
            self._find(self._load("meetings"), meeting_id, "Meeting"))

    def create_meeting(self, data=None, **kwargs) -> dict:
        with self._lock:
            meetings = self._load("meetings")
            meeting = self._normalise_meeting(_merge(data, kwargs))
            meeting["id"] = _new_id("meet")
            _stamp(meeting, created=True)
            meetings.append(meeting)
            self._save("meetings", meetings)
            return copy.deepcopy(meeting)

    def update_meeting(self, meeting_id, data=None, **kwargs) -> dict:
        with self._lock:
            meetings = self._load("meetings")
            current = self._find(meetings, meeting_id, "Meeting")
            updated = self._normalise_meeting(_merge(data, kwargs),
                                              base=current)
            updated["id"] = current["id"]
            _stamp(updated)
            meetings[meetings.index(current)] = updated
            self._save("meetings", meetings)
            return copy.deepcopy(updated)

    def delete_meeting(self, meeting_id) -> dict:
        return self._crud_delete("meetings", meeting_id, "Meeting")

    def add_action_item(self, meeting_id, data=None, **kwargs) -> dict:
        payload = _merge(data, kwargs)
        if isinstance(data, str):
            payload = {"text": data, **kwargs}
        with self._lock:
            meetings = self._load("meetings")
            meeting = self._find(meetings, meeting_id, "Meeting")
            item = self._normalise_action_items([payload])[0]
            meeting.setdefault("action_items", []).append(item)
            _stamp(meeting)
            self._save("meetings", meetings)
            return copy.deepcopy(meeting)

    def toggle_action_item(self, meeting_id, action_id, done=None) -> dict:
        with self._lock:
            meetings = self._load("meetings")
            meeting = self._find(meetings, meeting_id, "Meeting")
            item = self._find(meeting.get("action_items") or [],
                              action_id, "Action item")
            item["done"] = (not item.get("done")
                            if done is None else bool(done))
            _stamp(meeting)
            self._save("meetings", meetings)
            return copy.deepcopy(meeting)

    def action_to_task(self, meeting_id, action_id) -> dict:
        """Turn a meeting action item into a task (idempotent)."""
        with self._lock:
            meetings = self._load("meetings")
            meeting = self._find(meetings, meeting_id, "Meeting")
            item = self._find(meeting.get("action_items") or [],
                              action_id, "Action item")
            if item.get("task_id"):
                try:
                    return self.get_task(item["task_id"])
                except OfficeError:
                    pass  # linked task was deleted; recreate below
            task = self.create_task({
                "title": item["text"],
                "description": f"From meeting: {meeting['title']}",
                "type": "task",
                "assignee": item.get("assignee", ""),
                "due_date": item.get("due", ""),
                "meeting_id": meeting["id"],
            })
            item["task_id"] = task["id"]
            _stamp(meeting)
            self._save("meetings", meetings)
            return task

    def minutes_markdown(self, meeting_id) -> str:
        meeting = self.get_meeting(meeting_id)
        lines = [f"# {meeting['title']}", ""]
        when = " ".join(p for p in (meeting.get("date"),
                                    meeting.get("time")) if p)
        if when:
            lines.append(f"**When:** {when}")
        if meeting.get("attendees"):
            lines.append("**Attendees:** "
                         + ", ".join(meeting["attendees"]))
        if when or meeting.get("attendees"):
            lines.append("")
        if meeting.get("agenda"):
            lines += ["## Agenda", "", meeting["agenda"], ""]
        if meeting.get("notes"):
            lines += ["## Notes", "", meeting["notes"], ""]
        lines += ["## Action items", ""]
        if meeting.get("action_items"):
            for item in meeting["action_items"]:
                box = "x" if item.get("done") else " "
                suffix = ""
                if item.get("assignee"):
                    suffix += f" — {item['assignee']}"
                if item.get("due"):
                    suffix += f" (due {item['due']})"
                lines.append(f"- [{box}] {item['text']}{suffix}")
        else:
            lines.append("- (none)")
        lines.append("")
        return "\n".join(lines)

    # ------------------------------------------------------------ sales
    def _normalise_sale(self, data: dict, base: dict | None = None) -> dict:
        sale = dict(base or {})
        if "client" in data or base is None:
            client = _clean_str(data.get("client"))
            if not client:
                raise OfficeError("A sales entry needs a client.")
            sale["client"] = client
        for field in ("product", "salesperson", "document_id", "notes"):
            if field in data or base is None:
                sale[field] = _clean_str(data.get(field))
        if "date" in data or base is None:
            sale["date"] = (_check_date(data.get("date"), "Date")
                            or _today().isoformat())
        if "amount" in data or base is None:
            sale["amount"] = _check_amount(data.get("amount"))
        if "currency" in data or base is None:
            sale["currency"] = _check_currency(data.get("currency"))
        if "status" in data or base is None:
            sale["status"] = _check_choice(data.get("status"),
                                           SALES_STATUSES,
                                           "Sales status", "quote")
        return sale

    def list_sales(self, month=None, status=None, salesperson=None,
                   client=None, q=None) -> list:
        sales = self._load("sales")
        if month:
            wanted = self._check_month(month)
            sales = [s for s in sales
                     if str(s.get("date", ""))[:7] == wanted]
        if status:
            if status not in SALES_STATUSES:
                raise OfficeError(
                    "Sales status must be one of: "
                    + ", ".join(SALES_STATUSES) + ".")
            sales = [s for s in sales if s.get("status") == status]
        if salesperson:
            sales = [s for s in sales
                     if str(s.get("salesperson", "")).lower()
                     == str(salesperson).strip().lower()]
        if client:
            sales = [s for s in sales
                     if str(s.get("client", "")).lower()
                     == str(client).strip().lower()]
        if q:
            needle = str(q).lower()
            sales = [s for s in sales if needle in " ".join(
                str(s.get(f, "")) for f in
                ("client", "product", "salesperson", "notes")).lower()]
        sales.sort(key=lambda s: (s.get("date", ""),
                                  s.get("created_at", "")), reverse=True)
        return copy.deepcopy(sales)

    list_sales_entries = list_sales

    def get_sale(self, sale_id) -> dict:
        return copy.deepcopy(
            self._find(self._load("sales"), sale_id, "Sales entry"))

    get_sales_entry = get_sale

    def create_sale(self, data=None, **kwargs) -> dict:
        with self._lock:
            sales = self._load("sales")
            sale = self._normalise_sale(_merge(data, kwargs))
            sale["id"] = _new_id("sale")
            _stamp(sale, created=True)
            sales.append(sale)
            self._save("sales", sales)
            return copy.deepcopy(sale)

    create_sales_entry = create_sale
    add_sale = create_sale

    def update_sale(self, sale_id, data=None, **kwargs) -> dict:
        with self._lock:
            sales = self._load("sales")
            current = self._find(sales, sale_id, "Sales entry")
            updated = self._normalise_sale(_merge(data, kwargs),
                                           base=current)
            updated["id"] = current["id"]
            _stamp(updated)
            sales[sales.index(current)] = updated
            self._save("sales", sales)
            return copy.deepcopy(updated)

    update_sales_entry = update_sale

    def delete_sale(self, sale_id) -> dict:
        return self._crud_delete("sales", sale_id, "Sales entry")

    delete_sales_entry = delete_sale

    @staticmethod
    def _check_month(month) -> str:
        text = _clean_str(month)
        if not re.fullmatch(r"\d{4}-(0[1-9]|1[0-2])", text):
            raise OfficeError("Month must look like 2026-12.")
        return text

    @staticmethod
    def _bucket() -> dict:
        return {"count": 0, "total": 0.0}

    def sales_report(self, month=None) -> dict:
        """Totals by month / status / salesperson + won/paid pipeline.

        With ``month`` (YYYY-MM) every total is scoped to that month.
        Amounts are summed as recorded; ``currency_breakdown`` keeps
        currencies separate so mixed-currency totals are never hidden.
        """
        entries = self.list_sales(month=month) if month \
            else self.list_sales()
        by_month, by_status, by_salesperson = {}, {}, {}
        currency_breakdown = {}
        for entry in entries:
            amount = float(entry.get("amount") or 0)
            month_key = str(entry.get("date", ""))[:7]
            for table, key in ((by_month, month_key),
                               (by_status, entry.get("status", "")),
                               (by_salesperson,
                                entry.get("salesperson") or "(unassigned)")):
                bucket = table.setdefault(key, self._bucket())
                bucket["count"] += 1
                bucket["total"] = round(bucket["total"] + amount, 2)
            cur = currency_breakdown.setdefault(
                entry.get("currency") or "USD",
                {"count": 0, "total": 0.0, "total_won": 0.0,
                 "total_paid": 0.0})
            cur["count"] += 1
            cur["total"] = round(cur["total"] + amount, 2)
            if entry.get("status") == "won":
                cur["total_won"] = round(cur["total_won"] + amount, 2)
            if entry.get("status") == "paid":
                cur["total_paid"] = round(cur["total_paid"] + amount, 2)
        for status in SALES_STATUSES:
            by_status.setdefault(status, self._bucket())

        def pipeline_bucket(statuses):
            picked = [e for e in entries if e.get("status") in statuses]
            return {"count": len(picked),
                    "total": round(sum(float(e.get("amount") or 0)
                                       for e in picked), 2)}

        won, paid = pipeline_bucket({"won"}), pipeline_bucket({"paid"})
        return {
            "month": self._check_month(month) if month else None,
            "count": len(entries),
            "total": round(sum(float(e.get("amount") or 0)
                               for e in entries), 2),
            "by_month": dict(sorted(by_month.items())),
            "by_status": by_status,
            "by_salesperson": by_salesperson,
            "currency_breakdown": currency_breakdown,
            "pipeline": {
                "open": pipeline_bucket({"quote", "sent"}),
                "won": won,
                "paid": paid,
                "won_paid_total": round(won["total"] + paid["total"], 2),
                "lost": pipeline_bucket({"lost"}),
            },
        }

    report = sales_report

    def sales_csv_export(self, month=None) -> str:
        entries = self.list_sales(month=month) if month \
            else self.list_sales()
        entries.sort(key=lambda s: (s.get("date", ""),
                                    s.get("created_at", "")))
        buffer = io.StringIO()
        writer = csv.writer(buffer, lineterminator="\n")
        writer.writerow(["id", "date", "client", "product", "amount",
                         "currency", "status", "salesperson",
                         "document_id", "notes"])
        for entry in entries:
            writer.writerow([
                entry.get("id", ""), entry.get("date", ""),
                entry.get("client", ""), entry.get("product", ""),
                f"{float(entry.get('amount') or 0):.2f}",
                entry.get("currency", ""), entry.get("status", ""),
                entry.get("salesperson", ""),
                entry.get("document_id", ""), entry.get("notes", ""),
            ])
        return buffer.getvalue()

    csv_export = sales_csv_export

    # ------------------------------------------------- email: templates
    def list_templates(self) -> list:
        return copy.deepcopy(self._load("email_templates"))

    list_email_templates = list_templates

    def get_template(self, template_id) -> dict:
        return copy.deepcopy(self._find(self._load("email_templates"),
                                        template_id, "Email template"))

    def _normalise_template(self, data: dict,
                            base: dict | None = None) -> dict:
        template = dict(base or {})
        if "name" in data or base is None:
            name = _clean_str(data.get("name"))
            if not name:
                raise OfficeError("An email template needs a name.")
            template["name"] = name
        for field in ("subject", "body"):
            if field in data or base is None:
                template[field] = str(data.get(field) or "")
        template.setdefault("is_default", False)
        return template

    def create_template(self, data=None, **kwargs) -> dict:
        with self._lock:
            templates = self._load("email_templates")
            template = self._normalise_template(_merge(data, kwargs))
            template["id"] = _new_id("tpl")
            template["is_default"] = False
            _stamp(template, created=True)
            templates.append(template)
            self._save("email_templates", templates)
            return copy.deepcopy(template)

    create_email_template = create_template

    def update_template(self, template_id, data=None, **kwargs) -> dict:
        with self._lock:
            templates = self._load("email_templates")
            current = self._find(templates, template_id,
                                 "Email template")
            updated = self._normalise_template(_merge(data, kwargs),
                                               base=current)
            updated["id"] = current["id"]
            _stamp(updated)
            templates[templates.index(current)] = updated
            self._save("email_templates", templates)
            return copy.deepcopy(updated)

    update_email_template = update_template

    def delete_template(self, template_id) -> dict:
        return self._crud_delete("email_templates", template_id,
                                 "Email template")

    delete_email_template = delete_template

    @staticmethod
    def _render_text(text: str, values: dict) -> str:
        def replace(match):
            key = match.group(1).strip()
            # Unknown placeholders stay visible so the user spots
            # what still needs filling in.
            return str(values[key]) if key in values else match.group(0)
        return re.sub(r"\{\{\s*([A-Za-z0-9_]+)\s*\}\}", replace,
                      str(text or ""))

    def render_template(self, template, values=None, **kwargs) -> dict:
        """Render a template (id or dict) with {{placeholder}} values."""
        if isinstance(template, dict):
            source = template
        else:
            source = self.get_template(template)
        merged = dict(values or {})
        merged.update(kwargs)
        return {
            "template_id": source.get("id", ""),
            "name": source.get("name", ""),
            "subject": self._render_text(source.get("subject"), merged),
            "body": self._render_text(source.get("body"), merged),
        }

    # ---------------------------------------------------- email: drafts
    def _normalise_draft(self, data: dict,
                         base: dict | None = None) -> dict:
        draft = dict(base or {})
        for field in ("to", "subject", "template_id"):
            if field in data or base is None:
                draft[field] = _clean_str(data.get(field))
        if "body" in data or base is None:
            draft["body"] = str(data.get("body") or "")
        if draft.get("to"):
            for address in re.split(r"[,;]", draft["to"]):
                address = address.strip()
                if address and "@" not in address:
                    raise OfficeError(
                        f"'{address}' does not look like an email "
                        "address.")
        if "status" in data or base is None:
            draft["status"] = _check_choice(data.get("status"),
                                            ("draft", "sent"),
                                            "Draft status", "draft")
        draft.setdefault("sent_at", "")
        return draft

    def list_drafts(self, status=None, q=None) -> list:
        drafts = self._load("email_drafts")
        if status:
            if status not in ("draft", "sent"):
                raise OfficeError("Draft status must be draft or sent.")
            drafts = [d for d in drafts if d.get("status") == status]
        if q:
            needle = str(q).lower()
            drafts = [d for d in drafts if needle in " ".join(
                str(d.get(f, "")) for f in
                ("to", "subject", "body")).lower()]
        drafts.sort(key=lambda d: d.get("updated", ""), reverse=True)
        return copy.deepcopy(drafts)

    list_email_drafts = list_drafts

    def get_draft(self, draft_id) -> dict:
        return copy.deepcopy(self._find(self._load("email_drafts"),
                                        draft_id, "Email draft"))

    get_email_draft = get_draft

    def create_draft(self, data=None, **kwargs) -> dict:
        with self._lock:
            drafts = self._load("email_drafts")
            draft = self._normalise_draft(_merge(data, kwargs))
            draft["id"] = _new_id("draft")
            _stamp(draft, created=True)
            drafts.append(draft)
            self._save("email_drafts", drafts)
            return copy.deepcopy(draft)

    create_email_draft = create_draft

    def update_draft(self, draft_id, data=None, **kwargs) -> dict:
        with self._lock:
            drafts = self._load("email_drafts")
            current = self._find(drafts, draft_id, "Email draft")
            updated = self._normalise_draft(_merge(data, kwargs),
                                            base=current)
            updated["id"] = current["id"]
            _stamp(updated)
            drafts[drafts.index(current)] = updated
            self._save("email_drafts", drafts)
            return copy.deepcopy(updated)

    update_email_draft = update_draft

    def delete_draft(self, draft_id) -> dict:
        return self._crud_delete("email_drafts", draft_id, "Email draft")

    delete_email_draft = delete_draft

    def ai_draft(self, prompt, template=None, values=None, to="",
                 save=True) -> dict:
        """Draft an email with hub-cheap; saved as a draft by default.

        ``template`` may be a template id or dict — its rendered
        subject/body guide the model. Raises OfficeError (saving
        nothing) when no model is reachable.
        """
        prompt_text = _clean_str(prompt)
        if not prompt_text:
            raise OfficeError("Describe the email you want drafted.")
        template_id, guide = "", ""
        if template:
            rendered = self.render_template(template, values)
            template_id = rendered["template_id"]
            guide = (f"\n\nBase it on this template.\n"
                     f"Subject: {rendered['subject']}\n"
                     f"Body:\n{rendered['body']}")
        messages = [
            {"role": "system", "content":
             "You draft professional office emails. Reply with "
             "strict plain text only: first line 'Subject: ...', "
             "then a blank line, then the email body. No markdown, "
             "no JSON, no commentary."},
            {"role": "user", "content": prompt_text + guide},
        ]
        text = self._chat(messages)
        subject, body = "", text
        first, _, rest = text.partition("\n")
        if first.lower().startswith("subject:"):
            subject = first.split(":", 1)[1].strip()
            body = rest.strip()
        draft = {"to": _clean_str(to), "subject": subject, "body": body,
                 "template_id": template_id, "status": "draft"}
        if not save:
            return draft
        return self.create_draft(draft)

    def export_eml(self, draft_id) -> str:
        draft = self.get_draft(draft_id)
        settings = self._raw_settings()
        message = EmailMessage()
        if settings.get("from"):
            message["From"] = settings["from"]
        if draft.get("to"):
            message["To"] = draft["to"]
        message["Subject"] = draft.get("subject") or "(no subject)"
        message["Date"] = email.utils.format_datetime(
            datetime.now(timezone.utc))
        message.set_content(draft.get("body") or "")
        return message.as_string(policy=email.policy.SMTP)

    # -------------------------------------------------- email: settings
    def _raw_settings(self) -> dict:
        settings = dict(_SETTINGS_DEFAULTS)
        stored = self._load("settings")
        for key in _SETTINGS_DEFAULTS:
            if key in stored:
                settings[key] = stored[key]
        return settings

    def _secret(self, name: str):
        getter = self._secret_getter
        if getter is None and self.sidecar is not None:
            getter = getattr(self.sidecar, "get_secret", None)
        if getter is None:
            return None
        try:
            value = getter(name)
        except Exception:
            return None
        return value or None

    def get_settings(self) -> dict:
        """Email settings. Passwords are never included — only
        whether one is saved in the secret store."""
        settings = self._raw_settings()
        settings["from_address"] = settings["from"]
        settings["smtp_configured"] = bool(settings["smtp_host"]
                                           and settings["from"])
        settings["imap_configured"] = bool(settings["imap_host"])
        settings["smtp_password_set"] = bool(self._secret(SMTP_SECRET))
        settings["imap_password_set"] = bool(self._secret(IMAP_SECRET))
        return settings

    email_settings = get_settings

    def update_settings(self, data=None, **kwargs) -> dict:
        payload = _merge(data, kwargs)
        for key in list(payload):
            if key.lower() in _PASSWORD_KEYS:
                if _clean_str(payload[key]):
                    raise OfficeError(
                        "Passwords are not stored in Office settings. "
                        "Save them in the LocalBotz secret store as "
                        f"'{SMTP_SECRET}' / '{IMAP_SECRET}'.")
                payload.pop(key)  # blank password field: ignore
        normalised = {}
        for key, value in payload.items():
            canonical = _SETTINGS_ALIASES.get(key, key)
            if canonical not in _SETTINGS_DEFAULTS:
                continue  # ignore unknown / derived keys
            normalised[canonical] = value
        with self._lock:
            settings = self._raw_settings()
            for key, value in normalised.items():
                if key in ("smtp_port", "imap_port"):
                    settings[key] = _check_int(value, "Port", 1, 65535,
                                               settings[key])
                elif key in ("use_tls", "imap_use_tls"):
                    settings[key] = bool(value)
                else:
                    settings[key] = _clean_str(value)
            if settings["from"] and "@" not in settings["from"]:
                raise OfficeError(
                    "The From address does not look like an email "
                    "address.")
            self._save("settings", settings)
        return self.get_settings()

    put_settings = update_settings

    # ---------------------------------------------- email: smtp / imap
    def _smtp_client(self, settings: dict):
        host, port = settings["smtp_host"], int(settings["smtp_port"])
        if self.smtp_factory is not None:
            return self.smtp_factory(host, port, timeout=30)
        return smtplib.SMTP(host, port, timeout=30)

    def _imap_client(self, settings: dict):
        host, port = settings["imap_host"], int(settings["imap_port"])
        if self.imap_factory is not None:
            return self.imap_factory(host, port)
        if settings.get("imap_use_tls", True):
            return imaplib.IMAP4_SSL(host, port, timeout=30)
        return imaplib.IMAP4(host, port, timeout=30)

    @staticmethod
    def _close_quietly(client, *methods):
        for method in methods:
            fn = getattr(client, method, None)
            if callable(fn):
                try:
                    fn()
                    return
                except Exception:
                    continue

    def _connect_smtp(self, settings: dict):
        if not settings["smtp_host"]:
            raise OfficeError(
                "SMTP is not set up yet. Add the SMTP host in Office "
                "email settings first.")
        try:
            client = self._smtp_client(settings)
            if settings.get("use_tls", True):
                starttls = getattr(client, "starttls", None)
                if callable(starttls):
                    starttls()
            username = settings.get("smtp_username")
            if username:
                password = self._secret(SMTP_SECRET)
                if not password:
                    self._close_quietly(client, "quit", "close")
                    raise OfficeError(
                        "No SMTP password is saved. Save it in the "
                        f"secret store as '{SMTP_SECRET}'.")
                client.login(username, password)
            return client
        except OfficeError:
            raise
        except Exception as exc:
            raise OfficeError(
                f"Could not connect to the SMTP server: "
                f"{_clean_str(exc) or exc.__class__.__name__}")

    def _connect_imap(self, settings: dict):
        if not settings["imap_host"]:
            raise OfficeError(
                "IMAP is not set up yet. Add the IMAP host in Office "
                "email settings first.")
        username = settings.get("imap_username")
        if not username:
            raise OfficeError(
                "IMAP is not set up yet. Add the IMAP username in "
                "Office email settings first.")
        password = self._secret(IMAP_SECRET)
        if not password:
            raise OfficeError(
                "No IMAP password is saved. Save it in the secret "
                f"store as '{IMAP_SECRET}'.")
        try:
            client = self._imap_client(settings)
            client.login(username, password)
            return client
        except OfficeError:
            raise
        except Exception as exc:
            raise OfficeError(
                f"Could not connect to the IMAP server: "
                f"{_clean_str(exc) or exc.__class__.__name__}")

    def test_connection(self, kind) -> dict:
        kind = _clean_str(kind).lower()
        if kind not in ("smtp", "imap"):
            raise OfficeError("Connection kind must be smtp or imap.")
        settings = self._raw_settings()
        if kind == "smtp":
            client = self._connect_smtp(settings)
            try:
                noop = getattr(client, "noop", None)
                if callable(noop):
                    noop()
            except Exception as exc:
                raise OfficeError(
                    f"SMTP test failed: "
                    f"{_clean_str(exc) or exc.__class__.__name__}")
            finally:
                self._close_quietly(client, "quit", "close")
            return {"ok": True, "kind": "smtp",
                    "message": f"SMTP connection to "
                               f"{settings['smtp_host']} works."}
        client = self._connect_imap(settings)
        try:
            list_fn = getattr(client, "list", None)
            if callable(list_fn):
                list_fn()
        except Exception as exc:
            raise OfficeError(
                f"IMAP test failed: "
                f"{_clean_str(exc) or exc.__class__.__name__}")
        finally:
            self._close_quietly(client, "logout", "close")
        return {"ok": True, "kind": "imap",
                "message": f"IMAP connection to "
                           f"{settings['imap_host']} works."}

    def send_draft(self, draft_id) -> dict:
        draft = self.get_draft(draft_id)
        if not draft.get("to"):
            raise OfficeError("Add a recipient before sending.")
        if not draft.get("subject") and not _clean_str(draft.get("body")):
            raise OfficeError("This draft is empty — nothing to send.")
        settings = self._raw_settings()
        if not settings["from"]:
            raise OfficeError(
                "Set the From address in Office email settings "
                "before sending.")
        message = EmailMessage()
        message["From"] = settings["from"]
        message["To"] = draft["to"]
        message["Subject"] = draft.get("subject") or "(no subject)"
        message["Date"] = email.utils.format_datetime(
            datetime.now(timezone.utc))
        message.set_content(draft.get("body") or "")
        client = self._connect_smtp(settings)
        try:
            send_message = getattr(client, "send_message", None)
            if callable(send_message):
                send_message(message)
            else:
                client.sendmail(settings["from"],
                                [a.strip() for a in
                                 re.split(r"[,;]", draft["to"])
                                 if a.strip()],
                                message.as_string())
        except Exception as exc:
            raise OfficeError(
                f"Sending failed: "
                f"{_clean_str(exc) or exc.__class__.__name__} "
                "The draft is still saved.")
        finally:
            self._close_quietly(client, "quit", "close")
        return self._mark_sent(draft_id)

    def _mark_sent(self, draft_id) -> dict:
        with self._lock:
            drafts = self._load("email_drafts")
            draft = self._find(drafts, draft_id, "Email draft")
            draft["status"] = "sent"
            draft["sent_at"] = _now_iso()
            _stamp(draft)
            self._save("email_drafts", drafts)
            return copy.deepcopy(draft)

    @staticmethod
    def _parse_inbox_message(raw: bytes, uid: str) -> dict:
        parsed = email.message_from_bytes(
            raw, policy=email.policy.default)
        body = ""
        try:
            part = parsed.get_body(preferencelist=("plain",))
            if part is not None:
                body = part.get_content()
            elif not parsed.is_multipart():
                payload = parsed.get_payload(decode=True)
                if payload:
                    body = payload.decode("utf-8", "replace")
        except Exception:
            body = ""
        return {
            "id": uid,
            "from": str(parsed.get("From") or ""),
            "to": str(parsed.get("To") or ""),
            "subject": str(parsed.get("Subject") or "(no subject)"),
            "date": str(parsed.get("Date") or ""),
            "snippet": " ".join(body.split())[:200],
        }

    def inbox_list(self, limit=20) -> list:
        """Most recent inbox messages (newest first), headers+snippet.

        Plain OfficeError when IMAP is not configured.
        """
        limit = _check_int(limit, "Limit", 1, 200, 20)
        settings = self._raw_settings()
        client = self._connect_imap(settings)
        try:
            status, _ = client.select("INBOX", readonly=True)
            if str(status).upper() not in ("OK", "B'OK'"):
                raise OfficeError("Could not open the inbox.")
            status, data = client.search(None, "ALL")
            if str(status).upper() not in ("OK", "B'OK'") or not data:
                return []
            ids = data[0].split() if isinstance(data[0], (bytes, str)) \
                else []
            ids = [i.decode() if isinstance(i, bytes) else str(i)
                   for i in ids]
            messages = []
            for uid in reversed(ids[-limit:]):
                status, fetched = client.fetch(uid, "(RFC822)")
                if str(status).upper() not in ("OK", "B'OK'") \
                        or not fetched:
                    continue
                raw = None
                for part in fetched:
                    if isinstance(part, tuple) and len(part) > 1 \
                            and isinstance(part[1], (bytes, bytearray)):
                        raw = bytes(part[1])
                        break
                    if isinstance(part, (bytes, bytearray)) \
                            and b"\n" in bytes(part) \
                            and b":" in bytes(part).split(b"\n", 1)[0]:
                        raw = bytes(part)
                if raw:
                    messages.append(self._parse_inbox_message(raw, uid))
            return messages
        except OfficeError:
            raise
        except Exception as exc:
            raise OfficeError(
                f"Could not read the inbox: "
                f"{_clean_str(exc) or exc.__class__.__name__}")
        finally:
            self._close_quietly(client, "logout", "close")

    list_inbox = inbox_list

    # -------------------------------------------------------- dashboard
    def dashboard(self, today=None) -> dict:
        if today is None:
            reference = _today()
        elif isinstance(today, datetime):
            reference = today.date()
        elif isinstance(today, date):
            reference = today
        else:
            reference = date.fromisoformat(
                _check_date(today, "Date") or _today().isoformat())
        ref = reference.isoformat()
        month = ref[:7]

        meetings_today = self.list_meetings(date=ref)
        tasks_today = self.list_tasks(today=True, today_date=ref)
        overdue_tasks = self.list_tasks(overdue=True, today_date=ref)

        month_sales = self.list_sales(month=month)
        currency_breakdown = {}
        for entry in month_sales:
            cur = currency_breakdown.setdefault(
                entry.get("currency") or "USD",
                {"count": 0, "total_won": 0.0, "total_paid": 0.0})
            cur["count"] += 1
            if entry.get("status") == "won":
                cur["total_won"] = round(
                    cur["total_won"] + float(entry.get("amount") or 0), 2)
            if entry.get("status") == "paid":
                cur["total_paid"] = round(
                    cur["total_paid"] + float(entry.get("amount") or 0), 2)
        sales_this_month = {
            "month": month,
            "count": len(month_sales),
            "total_won": round(sum(
                float(e.get("amount") or 0) for e in month_sales
                if e.get("status") == "won"), 2),
            "total_paid": round(sum(
                float(e.get("amount") or 0) for e in month_sales
                if e.get("status") == "paid"), 2),
            "currency_breakdown": currency_breakdown,
        }

        tracking = self.list_goals(status="tracking")
        board = self.board()
        return {
            "date": ref,
            "meetings_today": meetings_today,
            "tasks_today": tasks_today,
            "overdue_tasks": overdue_tasks,
            "sales_this_month": sales_this_month,
            "goals_tracking": len(tracking),
            "goals": tracking[:5],
            "board_counts": board["counts"],
        }

    get_dashboard = dashboard

    # ------------------------------------------------------------ files
    def office_files(self, space_id=None) -> dict:
        """Document items from the sidecar file library, if present."""
        library = getattr(self.sidecar, "file_library", None) \
            if self.sidecar is not None else None
        if not callable(library):
            return {"items": [],
                    "note": "File library is not available yet."}
        try:
            result = library()
            # The real sidecar returns the FileLibrary store; ask it
            # for documents (and the space) directly.
            list_items = getattr(result, "list_items", None)
            if callable(list_items):
                try:
                    result = list_items(kind="document",
                                        space=space_id or "")
                except TypeError:
                    result = list_items()
        except Exception:
            return {"items": [],
                    "note": "File library is not available yet."}
        if isinstance(result, dict):
            items = result.get("items") or []
            note = result.get("note")
        elif isinstance(result, list):
            items, note = result, None
        else:
            items, note = [], None
        documents = []
        for item in items:
            if not isinstance(item, dict):
                continue
            if item.get("kind") != "document":
                continue
            if space_id and item.get("space_id") not in (None, space_id) \
                    and item.get("space") not in (None, space_id):
                continue
            if space_id and not (item.get("space_id") == space_id
                                 or item.get("space") == space_id):
                # Item carries a different/no space: only keep exact
                # matches when a space filter was requested and the
                # item declares a space at all.
                if item.get("space_id") or item.get("space"):
                    continue
            documents.append(copy.deepcopy(item))
        return {"items": documents, "note": note}

    files = office_files
