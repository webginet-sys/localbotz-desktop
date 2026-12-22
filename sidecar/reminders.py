"""Reminders — office reminders core (backend only, no HTTP here).

The coordinator wires ``/office/reminders/*`` routes and the MCP
server on top of :class:`ReminderStore`; this module owns storage,
scheduling maths, auto-generation from office/billing records,
natural-language quick-add and the MCP tool handlers.

Storage (atomic JSON writes, tmp file + ``os.replace``):
    <data_dir>/office/reminders.json         {"reminders": [...]}
    <data_dir>/office/reminder_settings.json {auto_*, sound}

Reminder dict:
    {id, title, note, remind_at (ISO, local offset), repeat
     (none|daily|weekly|monthly), priority (low|normal|medium|high|
     urgent), linked_type (goal|task|meeting|invoice|quotation|
     client|""), linked_id, client, status (pending|done),
     snoozed_until (ISO|None), source (manual|auto|agent),
     auto_key, created, updated, last_fired (ISO|None)}

Semantics worth knowing when wiring:
  * ``done(id)`` on a repeating reminder keeps it pending and moves
    ``remind_at`` to the next occurrence computed *from the old
    ``remind_at``* (time-of-day / monthly anchor preserved; advanced
    past ``now`` if it was long overdue). Monthly clamps to month
    end: Jan 31 -> Feb 28 -> Mar 31 (anchor day kept).
  * ``due(now)`` = pending, ``remind_at <= now``, not actively
    snoozed. ``badge_count`` = ``len(due())``.
  * ``today(now)`` = pending scheduled on today's local date
    (snoozed ones included, so the UI can show them as snoozed).
  * ``overdue(now)`` = pending, ``remind_at < now``, not snoozed.
  * Missing ids raise ``KeyError``; bad fields raise ``ValueError``
    (map to 404 / 400 in the routes).
  * ``sync_auto(sources)`` only touches categories present in
    ``sources`` (meetings/tasks/invoices/quotations/goals), except
    that a category whose auto toggle is off is always purged.
    Turning a toggle off via ``update_settings`` also purges that
    category's auto reminders immediately. Manual/agent reminders
    are never touched by sync.
  * ``quick_add(text)`` tries hub-cheap (injected ``chat_fn`` first,
    else ``hub_client.chat_once(sidecar, "hub-cheap", ...)`` when a
    sidecar was given) for strict JSON, and always falls back to the
    offline regex parser on any failure. Created source is "agent";
    the returned dict carries extra ``confidence`` / ``parsed_via``
    keys that are not persisted.
"""

from __future__ import annotations

import calendar
import json
import os
import re
import threading
import uuid
from datetime import date, datetime, time, timedelta
from pathlib import Path

REPEATS = ("none", "daily", "weekly", "monthly")
PRIORITIES = ("low", "normal", "medium", "high", "urgent")
LINKED_TYPES = ("goal", "task", "meeting", "invoice", "quotation",
                "client", "")
STATUSES = ("pending", "done")
SOURCES = ("manual", "auto", "agent")

DEFAULT_SETTINGS = {
    "auto_meeting": True,
    "auto_task": True,
    "auto_invoice": True,
    "auto_quotation": True,
    "auto_goal": True,
    "sound": False,
}

# sync_auto category -> (settings toggle, linked_type)
_CATEGORIES = {
    "meetings": ("auto_meeting", "meeting"),
    "tasks": ("auto_task", "task"),
    "invoices": ("auto_invoice", "invoice"),
    "quotations": ("auto_quotation", "quotation"),
    "goals": ("auto_goal", "goal"),
}
_CATEGORY_ALIASES = {
    "meeting": "meetings", "task": "tasks", "invoice": "invoices",
    "quotation": "quotations", "quote": "quotations",
    "quotes": "quotations", "goal": "goals",
}

_FIELDS = ("title", "note", "remind_at", "repeat", "priority",
           "linked_type", "linked_id", "client", "status",
           "snoozed_until", "source", "auto_key", "last_fired")

_SNOOZE_PRESETS = {
    "10m": 10, "10min": 10, "10mins": 10, "10minutes": 10,
    "1h": 60, "1hr": 60, "1hour": 60, "60m": 60,
}


# ------------------------------------------------------------------ time
def _local_tz():
    return datetime.now().astimezone().tzinfo


def _parse_dt(value, default_hour: int = 9) -> datetime:
    """Parse ISO / date / datetime / epoch into an aware local dt.

    Date-only values land at ``default_hour``:00 local. Naive values
    are assumed local. Raises ValueError on anything unreadable.
    """
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime.combine(value, time(default_hour, 0))
    elif isinstance(value, (int, float)) and not isinstance(value, bool):
        ts = float(value)
        if ts > 1e12:  # epoch milliseconds
            ts /= 1000.0
        dt = datetime.fromtimestamp(ts, tz=_local_tz())
    elif isinstance(value, str) and value.strip():
        text = value.strip()
        dt = None
        iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
        try:
            dt = datetime.fromisoformat(iso)
            if "T" not in text and " " not in text:
                # date-only ISO: fromisoformat gives midnight; use 9am
                dt = dt.replace(hour=default_hour, minute=0, second=0)
        except ValueError:
            for fmt in ("%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M",
                        "%d/%m/%Y %H:%M", "%d/%m/%Y",
                        "%d-%m-%Y %H:%M", "%d-%m-%Y",
                        "%Y/%m/%d %H:%M", "%Y/%m/%d"):
                try:
                    dt = datetime.strptime(text, fmt)
                    if "%H" not in fmt:
                        dt = dt.replace(hour=default_hour)
                    break
                except ValueError:
                    continue
        if dt is None:
            raise ValueError(f"Cannot read date/time: {value!r}")
    else:
        raise ValueError(f"Cannot read date/time: {value!r}")
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=_local_tz())
    return dt.astimezone(_local_tz())


def _try_parse_dt(value, default_hour: int = 9):
    try:
        return _parse_dt(value, default_hour)
    except (ValueError, OverflowError, OSError):
        return None


def _iso(dt: datetime) -> str:
    return dt.astimezone(_local_tz()).isoformat(timespec="seconds")


def _add_months(dt: datetime, months: int, anchor_day: int = None):
    total = (dt.year * 12 + dt.month - 1) + months
    year, month = divmod(total, 12)
    month += 1
    day = min(anchor_day or dt.day, calendar.monthrange(year, month)[1])
    return dt.replace(year=year, month=month, day=day)


def next_occurrence(dt: datetime, repeat: str,
                    after: datetime = None) -> datetime:
    """Next occurrence of a repeating reminder.

    One step from ``dt``; when ``after`` is given, keep stepping
    (monthly keeps the original anchor day) until strictly after it.
    """
    if repeat == "daily":
        step = lambda n: dt + timedelta(days=n)  # noqa: E731
    elif repeat == "weekly":
        step = lambda n: dt + timedelta(weeks=n)  # noqa: E731
    elif repeat == "monthly":
        step = lambda n: _add_months(dt, n, anchor_day=dt.day)  # noqa: E731
    else:
        return dt
    n = 1
    candidate = step(n)
    while after is not None and candidate <= after and n < 10000:
        n += 1
        candidate = step(n)
    return candidate


# ------------------------------------------------------- natural language
_MONTHS = {name: i + 1 for i, name in enumerate(
    ("january", "february", "march", "april", "may", "june", "july",
     "august", "september", "october", "november", "december"))}
_MONTHS.update({name[:3]: num for name, num in list(_MONTHS.items())})
_WEEKDAYS = {name: i for i, name in enumerate(
    ("monday", "tuesday", "wednesday", "thursday", "friday",
     "saturday", "sunday"))}
_WEEKDAYS.update({name[:3]: num for name, num in list(_WEEKDAYS.items())})


def parse_natural(text: str, now=None) -> dict:
    """Offline regex parse: {title, remind_at, confidence, repeat}.

    Handles "remind me ... to ...", tomorrow/today/tonight, in X
    minutes/hours/days/weeks, next week, weekday names, explicit
    dates (ISO, DD/MM/YYYY, 25 Dec, Dec 25) and times (10am, 2:30pm,
    14:30, noon, morning/afternoon/evening). Slash dates are read
    day-first unless that is impossible. No date/time at all defaults
    to tomorrow 09:00 with low confidence.
    """
    original = str(text or "").strip()
    if not original:
        raise ValueError("Nothing to parse — the text is empty.")
    now_dt = _parse_dt(now) if now is not None \
        else datetime.now().astimezone()
    work = original
    spans = []  # (start, end) chunks to cut out of the title

    def search(pattern, flags=re.IGNORECASE):
        return re.search(pattern, work, flags)

    def cut(match):
        if match:
            spans.append(match.span())
        return match

    repeat = "none"
    m = cut(search(r"\b(every\s+day|daily|every\s+week|weekly|"
                   r"every\s+month|monthly)\b"))
    if m:
        word = m.group(1).lower()
        repeat = ("daily" if "day" in word or word == "daily" else
                  "weekly" if "week" in word or word == "weekly"
                  else "monthly")

    remind = None
    confidence = 0.3
    date_found = None       # date object
    time_found = None       # (hour, minute)
    explicit_today = False
    weekday_today = False

    # -- relative: in X minutes/hours/days/weeks ---------------------
    m = search(r"\bin\s+half\s+an?\s+hour\b")
    if m:
        cut(m)
        remind = now_dt + timedelta(minutes=30)
        confidence = 0.95
    else:
        m = search(r"\bin\s+(\d+|a|an)\s*"
                   r"(minutes?|mins?|hours?|hrs?|days?|weeks?)\b")
        if m:
            cut(m)
            amount = 1 if m.group(1).lower() in ("a", "an") \
                else int(m.group(1))
            unit = m.group(2).lower()
            delta = (timedelta(minutes=amount) if unit.startswith("min")
                     else timedelta(hours=amount)
                     if unit.startswith(("hour", "hr"))
                     else timedelta(days=amount)
                     if unit.startswith("day")
                     else timedelta(weeks=amount))
            remind = now_dt + delta
            confidence = 0.95

    if remind is None:
        # -- day words ------------------------------------------------
        m = cut(search(r"\bday\s+after\s+tomorrow\b"))
        if m:
            date_found = now_dt.date() + timedelta(days=2)
            confidence = 0.85
        if date_found is None:
            m = cut(search(r"\btomorrow\b"))
            if m:
                date_found = now_dt.date() + timedelta(days=1)
                confidence = 0.85
        if date_found is None:
            m = cut(search(r"\btonight\b"))
            if m:
                date_found = now_dt.date()
                time_found = (20, 0)
                explicit_today = True
                confidence = 0.85
        if date_found is None:
            m = cut(search(r"\btoday\b"))
            if m:
                date_found = now_dt.date()
                explicit_today = True
                confidence = 0.85
        if date_found is None:
            m = cut(search(r"\bnext\s+week\b"))
            if m:
                date_found = now_dt.date() + timedelta(days=7)
                confidence = 0.8
        if date_found is None:
            m = cut(search(r"\bnext\s+month\b"))
            if m:
                date_found = _add_months(now_dt, 1).date()
                confidence = 0.8

        # -- explicit dates ------------------------------------------
        if date_found is None:
            m = search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b")
            if m:
                try:
                    date_found = date(int(m.group(1)), int(m.group(2)),
                                      int(m.group(3)))
                    cut(m)
                    confidence = 0.9
                except ValueError:
                    pass
        if date_found is None:
            m = search(r"\b(\d{1,2})/(\d{1,2})/(\d{4})\b")
            if m:
                first, second, year = (int(m.group(1)), int(m.group(2)),
                                       int(m.group(3)))
                # day-first unless impossible
                day, month = (first, second) if first > 12 \
                    or second <= 12 else (second, first)
                try:
                    date_found = date(year, month, day)
                    cut(m)
                    confidence = 0.9
                except ValueError:
                    pass
        if date_found is None:
            month_alt = "|".join(sorted(_MONTHS, key=len, reverse=True))
            m = search(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?\s+"
                       rf"({month_alt})\b\.?(?:\s+(\d{{4}}))?")
            if not m:
                m = search(rf"\b({month_alt})\.?\s+(\d{{1,2}})"
                           rf"(?:st|nd|rd|th)?(?:,?\s+(\d{{4}}))?")
                if m:
                    m = _SwapGroups(m)
            if m:
                day = int(m.group(1))
                month = _MONTHS[m.group(2).lower()]
                year = int(m.group(3)) if m.group(3) else now_dt.year
                try:
                    found = date(year, month, day)
                    if not m.group(3) and found < now_dt.date():
                        found = date(year + 1, month, day)
                    date_found = found
                    cut(m)
                    confidence = 0.9
                except ValueError:
                    pass
        if date_found is None:
            m = search(r"\bon\s+the\s+(\d{1,2})(?:st|nd|rd|th)\b")
            if m:
                day = int(m.group(1))
                base = now_dt.replace(day=1)
                for add in (0, 1):
                    cand = _add_months(base, add)
                    last = calendar.monthrange(cand.year, cand.month)[1]
                    if day <= last:
                        found = date(cand.year, cand.month, day)
                        if found >= now_dt.date():
                            date_found = found
                            break
                if date_found:
                    cut(m)
                    confidence = 0.8

        # -- weekday names -------------------------------------------
        if date_found is None:
            day_alt = "|".join(sorted(_WEEKDAYS, key=len, reverse=True))
            m = search(rf"\b(next|this|on)?\s*({day_alt})\b")
            if m:
                target = _WEEKDAYS[m.group(2).lower()]
                ahead = (target - now_dt.weekday()) % 7
                if m.group(1) and m.group(1).lower() == "next" \
                        and ahead == 0:
                    ahead = 7
                date_found = now_dt.date() + timedelta(days=ahead)
                weekday_today = ahead == 0
                cut(m)
                confidence = 0.8

        # -- time of day ---------------------------------------------
        if time_found is None:
            m = search(r"\b(?:at\s+)?(\d{1,2}):(\d{2})\s*(am|pm)?\b")
            if not m:
                m = search(r"\b(?:at\s+)?(\d{1,2})\s*(am|pm)\b")
                if m:
                    m = _TimeGroups(m)
            if not m:
                m = search(r"\bat\s+(\d{1,2})\b(?!\s*(?:am|pm|:))")
                if m and int(m.group(1)) <= 23:
                    m = _TimeGroups(m)
                else:
                    m = None
            if m:
                hour = int(m.group(1))
                minute = int(m.group(2) or 0)
                ampm = (m.group(3) or "").lower()
                if ampm == "pm" and hour < 12:
                    hour += 12
                elif ampm == "am" and hour == 12:
                    hour = 0
                if hour <= 23 and minute <= 59:
                    time_found = (hour, minute)
                    cut(m)
                    confidence = max(confidence, 0.75)
                    if date_found is not None:
                        confidence = max(confidence, 0.9)
        if time_found is None:
            m = cut(search(r"\b(noon|midnight)\b"))
            if m:
                time_found = (12, 0) if m.group(1).lower() == "noon" \
                    else (0, 0)
                confidence = max(confidence, 0.75)
        if time_found is None:
            m = search(r"\b(?:in\s+the\s+|this\s+)?"
                       r"(morning|afternoon|evening)\b")
            if m:
                time_found = {"morning": (9, 0), "afternoon": (14, 0),
                              "evening": (18, 0)}[m.group(1).lower()]
                cut(m)
                confidence = max(confidence, 0.7)

        # -- combine ---------------------------------------------------
        if date_found is not None:
            hour, minute = time_found or (9, 0)
            remind = datetime.combine(date_found, time(hour, minute),
                                      tzinfo=_local_tz())
            if weekday_today and not explicit_today \
                    and remind <= now_dt:
                remind += timedelta(days=7)
        elif time_found is not None:
            remind = datetime.combine(now_dt.date(),
                                      time(*time_found),
                                      tzinfo=_local_tz())
            if remind <= now_dt:
                remind += timedelta(days=1)
        else:
            remind = datetime.combine(
                now_dt.date() + timedelta(days=1), time(9, 0),
                tzinfo=_local_tz())
            confidence = 0.3

    # -- title: original minus the temporal chunks --------------------
    title = work
    for start, end in sorted(spans, reverse=True):
        title = title[:start] + " " + title[end:]
    title = re.sub(r"^\s*(please\s+)?(remind\s+me|set\s+(a\s+)?"
                   r"reminder|reminder)\b\s*[:,-]?\s*",
                   "", title, flags=re.IGNORECASE)
    title = re.sub(r"^\s*(to|for)\s+", "", title, flags=re.IGNORECASE)
    title = re.sub(r"\s+", " ", title).strip(" \t.,;:-")
    title = re.sub(r"\s+(at|on|by|for)$", "", title,
                   flags=re.IGNORECASE).strip(" \t.,;:-")
    if not title:
        title = "Reminder"
    title = title[0].upper() + title[1:]
    return {"title": title, "remind_at": _iso(remind),
            "confidence": round(confidence, 2), "repeat": repeat}


class _SwapGroups:
    """Adapt a 'Dec 25' match to the '25 Dec' group order."""

    def __init__(self, match):
        self._m = match

    def group(self, index):
        return {1: self._m.group(2), 2: self._m.group(1),
                3: self._m.group(3)}[index]

    def span(self):
        return self._m.span()


class _TimeGroups:
    """Adapt '10am' / 'at 10' matches to (hour, minute, ampm)."""

    def __init__(self, match):
        self._m = match

    def group(self, index):
        if index == 1:
            return self._m.group(1)
        if index == 2:
            return "0"
        try:
            return self._m.group(2)
        except IndexError:
            return None

    def span(self):
        return self._m.span()


# ------------------------------------------------------------------ store
class ReminderStore:
    """Reminders over one app data directory.

    ``chat_fn(messages) -> str | {text}`` is the hub-cheap injection
    point for quick-add (same contract as agent_memory); without it,
    a given ``sidecar`` is used via hub_client, and without either
    quick-add is purely the offline parser. ``now_fn()`` may return
    a datetime / ISO string / epoch for tests.
    """

    def __init__(self, data_dir, sidecar=None, chat_fn=None,
                 now_fn=None):
        # Tolerate ReminderStore(dir, chat_fn) positional use.
        if callable(sidecar) and chat_fn is None:
            chat_fn, sidecar = sidecar, None
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "office"
        self.path = self.root / "reminders.json"
        self.settings_path = self.root / "reminder_settings.json"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self.now_fn = now_fn
        self._lock = threading.RLock()

    # -- plumbing -------------------------------------------------------
    def _now(self, now=None) -> datetime:
        if now is not None:
            return _parse_dt(now)
        if self.now_fn is not None:
            return _parse_dt(self.now_fn())
        return datetime.now().astimezone()

    @staticmethod
    def _atomic_write(path: Path, payload) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.tmp{os.getpid()}")
        tmp.write_text(json.dumps(payload, indent=1, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)

    def _load(self) -> list:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            return []
        rows = data.get("reminders") if isinstance(data, dict) else data
        if not isinstance(rows, list):
            return []
        return [self._normalise(r) for r in rows if isinstance(r, dict)]

    def _save(self, rows: list) -> None:
        self._atomic_write(self.path, {"reminders": rows})

    @staticmethod
    def _normalise(row: dict) -> dict:
        out = {
            "id": str(row.get("id") or ""),
            "title": str(row.get("title") or ""),
            "note": str(row.get("note") or ""),
            "remind_at": str(row.get("remind_at") or ""),
            "repeat": row.get("repeat") if row.get("repeat") in REPEATS
                      else "none",
            "priority": row.get("priority")
                        if row.get("priority") in PRIORITIES else "normal",
            "linked_type": row.get("linked_type")
                           if row.get("linked_type") in LINKED_TYPES
                           else "",
            "linked_id": str(row.get("linked_id") or ""),
            "client": str(row.get("client") or ""),
            "status": row.get("status") if row.get("status") in STATUSES
                      else "pending",
            "snoozed_until": row.get("snoozed_until") or None,
            "source": row.get("source") if row.get("source") in SOURCES
                      else "manual",
            "auto_key": str(row.get("auto_key") or ""),
            "created": str(row.get("created") or ""),
            "updated": str(row.get("updated") or ""),
            "last_fired": row.get("last_fired") or None,
        }
        return out

    def _validate(self, data: dict, base: dict = None) -> dict:
        base = base or {}
        merged = {**base, **{k: v for k, v in (data or {}).items()
                              if k in _FIELDS}}
        title = str(merged.get("title") or "").strip()
        if not title:
            raise ValueError("A reminder needs a title.")
        if merged.get("remind_at") in (None, ""):
            raise ValueError("A reminder needs a remind_at date/time.")
        remind = _parse_dt(merged["remind_at"])  # ValueError if bad
        repeat = str(merged.get("repeat") or "none").strip().lower()
        if repeat not in REPEATS:
            raise ValueError(
                f"Repeat must be one of: {', '.join(REPEATS)}.")
        priority = str(merged.get("priority") or "normal").strip().lower()
        if priority not in PRIORITIES:
            raise ValueError(
                f"Priority must be one of: {', '.join(PRIORITIES)}.")
        linked_type = str(merged.get("linked_type") or "").strip().lower()
        if linked_type not in LINKED_TYPES:
            raise ValueError(
                "Linked type must be goal, task, meeting, invoice, "
                "quotation, client or empty.")
        status = str(merged.get("status") or "pending").strip().lower()
        if status not in STATUSES:
            raise ValueError("Status must be pending or done.")
        source = str(merged.get("source") or "manual").strip().lower()
        if source not in SOURCES:
            raise ValueError("Source must be manual, auto or agent.")
        snoozed = merged.get("snoozed_until")
        last_fired = merged.get("last_fired")
        return {
            "title": title[:300],
            "note": str(merged.get("note") or "")[:2000],
            "remind_at": _iso(remind),
            "repeat": repeat,
            "priority": priority,
            "linked_type": linked_type,
            "linked_id": str(merged.get("linked_id") or "")[:200],
            "client": str(merged.get("client") or "")[:200],
            "status": status,
            "snoozed_until": _iso(_parse_dt(snoozed)) if snoozed else None,
            "source": source,
            "auto_key": str(merged.get("auto_key") or "")[:300],
            "last_fired": _iso(_parse_dt(last_fired))
                          if last_fired else None,
        }

    @staticmethod
    def _out(row: dict) -> dict:
        """Public copy with frontend-friendly aliases added
        (created_at/updated_at/done); canonical fields unchanged."""
        out = dict(row)
        out["created_at"] = row.get("created") or None
        out["updated_at"] = row.get("updated") or None
        out["done"] = row.get("status") == "done"
        return out

    @staticmethod
    def _sorted(rows: list) -> list:
        return sorted(rows, key=lambda r: (r["status"] == "done",
                                           r["remind_at"], r["created"]))

    def _find(self, rows: list, reminder_id) -> dict:
        for row in rows:
            if row["id"] == str(reminder_id):
                return row
        raise KeyError(f"Reminder not found: {reminder_id}")

    # -- CRUD -------------------------------------------------------------
    def create(self, data: dict = None, **kwargs) -> dict:
        fields = {**(data or {}), **kwargs}
        with self._lock:
            now = self._now()
            row = self._validate(fields)
            row.update({"id": "rem_" + uuid.uuid4().hex[:16],
                        "created": _iso(now), "updated": _iso(now)})
            rows = self._load()
            rows.append(row)
            self._save(rows)
            return self._out(row)

    add = create
    create_reminder = create

    def get(self, reminder_id) -> dict:
        """The reminder, or None when it does not exist."""
        with self._lock:
            for row in self._load():
                if row["id"] == str(reminder_id):
                    return self._out(row)
            return None

    get_reminder = get

    def list_reminders(self, status: str = None,
                       linked_type: str = None, linked_id=None,
                       source: str = None, client: str = None) -> list:
        with self._lock:
            rows = self._load()
        if status:
            rows = [r for r in rows if r["status"] == status]
        if linked_type:
            rows = [r for r in rows if r["linked_type"] == linked_type]
        if linked_id is not None:
            rows = [r for r in rows
                    if r["linked_id"] == str(linked_id)]
        if source:
            rows = [r for r in rows if r["source"] == source]
        if client:
            rows = [r for r in rows if r["client"] == client]
        return [self._out(r) for r in self._sorted(rows)]

    list = list_reminders

    def update(self, reminder_id, data: dict = None, **kwargs) -> dict:
        patch = {**(data or {}), **kwargs}
        with self._lock:
            rows = self._load()
            row = self._find(rows, reminder_id)
            old_remind = row["remind_at"]
            row.update(self._validate(patch, base=row))
            if row["remind_at"] != old_remind \
                    and "snoozed_until" not in patch:
                row["snoozed_until"] = None
            row["updated"] = _iso(self._now())
            self._save(rows)
            return self._out(row)

    update_reminder = update

    def delete(self, reminder_id) -> bool:
        with self._lock:
            rows = self._load()
            kept = [r for r in rows if r["id"] != str(reminder_id)]
            if len(kept) == len(rows):
                return False
            self._save(kept)
            return True

    remove = delete
    delete_reminder = delete

    def done(self, reminder_id, now=None) -> dict:
        """Mark done; repeating reminders roll to the next occurrence
        (from the old remind_at) and stay pending."""
        with self._lock:
            rows = self._load()
            row = self._find(rows, reminder_id)
            now_dt = self._now(now)
            row["last_fired"] = _iso(now_dt)
            row["snoozed_until"] = None
            if row["repeat"] in ("daily", "weekly", "monthly"):
                current = _parse_dt(row["remind_at"])
                row["remind_at"] = _iso(next_occurrence(
                    current, row["repeat"], after=now_dt))
                row["status"] = "pending"
            else:
                row["status"] = "done"
            row["updated"] = _iso(now_dt)
            self._save(rows)
            return self._out(row)

    mark_done = done
    complete = done

    def reopen(self, reminder_id) -> dict:
        return self.update(reminder_id, {"status": "pending",
                                         "snoozed_until": None})

    def snooze(self, reminder_id, minutes=None, preset: str = None,
               now=None) -> dict:
        """Snooze by minutes or preset "10m" / "1h" / "tomorrow"
        (tomorrow = next day 09:00 local). The preset may also be
        passed as the second positional argument."""
        if isinstance(minutes, str) and preset is None:
            preset, minutes = minutes, None
        now_dt = self._now(now)
        if preset is not None:
            key = str(preset).strip().lower().replace(" ", "")
            if key == "tomorrow":
                until = datetime.combine(
                    now_dt.date() + timedelta(days=1), time(9, 0),
                    tzinfo=_local_tz())
            elif key in _SNOOZE_PRESETS:
                until = now_dt + timedelta(minutes=_SNOOZE_PRESETS[key])
            else:
                raise ValueError(
                    'Snooze preset must be "10m", "1h" or "tomorrow".')
        elif minutes is not None:
            try:
                minutes = int(minutes)
            except (TypeError, ValueError):
                raise ValueError("Snooze minutes must be a number.")
            if minutes <= 0:
                raise ValueError("Snooze minutes must be positive.")
            until = now_dt + timedelta(minutes=minutes)
        else:
            raise ValueError(
                'Give snooze minutes or a preset ("10m", "1h", '
                '"tomorrow").')
        with self._lock:
            rows = self._load()
            row = self._find(rows, reminder_id)
            row["snoozed_until"] = _iso(until)
            row["updated"] = _iso(now_dt)
            self._save(rows)
            return self._out(row)

    def mark_fired(self, reminder_id, now=None) -> dict:
        """Record that a due reminder was shown/notified (last_fired),
        so a polling coordinator does not fire it twice."""
        with self._lock:
            rows = self._load()
            row = self._find(rows, reminder_id)
            row["last_fired"] = _iso(self._now(now))
            row["updated"] = row["last_fired"]
            self._save(rows)
            return self._out(row)

    # -- due / today / overdue / badge ------------------------------------
    @staticmethod
    def _snoozed(row: dict, now_dt: datetime) -> bool:
        until = _try_parse_dt(row.get("snoozed_until")) \
            if row.get("snoozed_until") else None
        return until is not None and until > now_dt

    def _pending(self) -> list:
        with self._lock:
            return [r for r in self._load() if r["status"] == "pending"]

    def due(self, now=None) -> list:
        now_dt = self._now(now)
        rows = [r for r in self._pending()
                if _parse_dt(r["remind_at"]) <= now_dt
                and not self._snoozed(r, now_dt)]
        return [self._out(r) for r in self._sorted(rows)]

    def today(self, now=None) -> list:
        now_dt = self._now(now)
        rows = [r for r in self._pending()
                if _parse_dt(r["remind_at"]).date() == now_dt.date()]
        return [self._out(r) for r in self._sorted(rows)]

    def overdue(self, now=None) -> list:
        now_dt = self._now(now)
        rows = [r for r in self._pending()
                if _parse_dt(r["remind_at"]) < now_dt
                and not self._snoozed(r, now_dt)]
        return [self._out(r) for r in self._sorted(rows)]

    def badge_count(self, now=None) -> int:
        return len(self.due(now))

    def dashboard(self, now=None) -> dict:
        """Counts for the dashboard / sidebar badge."""
        now_dt = self._now(now)
        with self._lock:
            rows = self._load()
        pending = [r for r in rows if r["status"] == "pending"]
        due = [r for r in pending
               if _parse_dt(r["remind_at"]) <= now_dt
               and not self._snoozed(r, now_dt)]
        upcoming = [r for r in pending
                    if now_dt < _parse_dt(r["remind_at"])
                    <= now_dt + timedelta(days=7)]
        future = [r for r in pending
                  if _parse_dt(r["remind_at"]) > now_dt]
        return {
            "badge": len(due),
            "due": len(due),
            "today": sum(1 for r in pending
                         if _parse_dt(r["remind_at"]).date()
                         == now_dt.date()),
            "overdue": sum(1 for r in pending
                           if _parse_dt(r["remind_at"]) < now_dt
                           and not self._snoozed(r, now_dt)),
            "pending": len(pending),
            "done": len(rows) - len(pending),
            "upcoming_7d": len(upcoming),
            "next_reminder": self._out(self._sorted(future)[0])
                             if future else None,
        }

    summary = dashboard
    counts = dashboard

    # -- settings -----------------------------------------------------------
    def get_settings(self) -> dict:
        try:
            data = json.loads(
                self.settings_path.read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        settings = {key: bool(data.get(key, default))
                    for key, default in DEFAULT_SETTINGS.items()}
        # Aliases the frontend client reads (lib/reminders.ts).
        settings.update({
            "sound_enabled": settings["sound"],
            "auto_meetings": settings["auto_meeting"],
            "auto_tasks": settings["auto_task"],
            "auto_invoices": settings["auto_invoice"],
            "auto_quotations": settings["auto_quotation"],
            "auto_goals": settings["auto_goal"],
        })
        return settings

    settings = get_settings

    def update_settings(self, patch: dict) -> dict:
        current = {k: v for k, v in self.get_settings().items()
                   if k in DEFAULT_SETTINGS}
        aliases = {"sound_enabled": "sound",
                   "auto_meetings": "auto_meeting",
                   "auto_tasks": "auto_task",
                   "auto_invoices": "auto_invoice",
                   "auto_quotations": "auto_quotation",
                   "auto_goals": "auto_goal"}
        for key, value in (patch or {}).items():
            canonical = key if key in DEFAULT_SETTINGS \
                else aliases.get(key)
            if canonical:
                current[canonical] = bool(value)
        with self._lock:
            self._atomic_write(self.settings_path, current)
            # A toggle switched off removes its auto reminders now,
            # not whenever the next sync happens to run.
            off_types = {linked for toggle, linked in _CATEGORIES.values()
                         if not current[toggle]}
            if off_types:
                rows = self._load()
                kept = [r for r in rows
                        if not (r["source"] == "auto"
                                and r["linked_type"] in off_types)]
                if len(kept) != len(rows):
                    self._save(kept)
        return self.get_settings()

    set_settings = update_settings

    # -- auto generation ------------------------------------------------------
    def sync_auto(self, sources: dict, now=None) -> dict:
        """Create/update/remove auto reminders from office records.

        ``sources`` maps meetings/tasks/invoices/quotations/goals to
        lists of dicts (field aliases tolerated — see module tests).
        Rules: meeting 30 min before start (past meetings skipped);
        task/invoice/goal at 09:00 on the due date (a due datetime
        with a time is used as-is), overdue ones retitled/prioritised;
        quotation at 09:00 on valid_until. Done/paid/cancelled/etc.
        sources and vanished sources lose their auto reminder.
        Deduped by auto_key "<linked_type>:<linked_id>"; a done or
        snoozed auto reminder is left alone while its time is
        unchanged. Returns {created, updated, removed, skipped,
        total_auto} counts (updated counts real changes only, so a
        repeat sync is a no-op).
        """
        now_dt = self._now(now)
        settings = self.get_settings()
        provided = {}
        for key, value in (sources or {}).items():
            category = _CATEGORIES.get(key) and key \
                or _CATEGORY_ALIASES.get(str(key).lower())
            if category:
                if isinstance(value, dict):
                    value = next(
                        (value[k] for k in (category, "items",
                                            "results", "data", "rows")
                         if isinstance(value.get(k), list)), [])
                provided[category] = value or []

        desired = {}   # auto_key -> fields
        skipped = 0
        for category, items in provided.items():
            toggle, linked_type = _CATEGORIES[category]
            if not settings[toggle]:
                continue
            for item in items:
                if not isinstance(item, dict):
                    skipped += 1
                    continue
                fields = _auto_fields(category, item, now_dt)
                if fields is None:
                    skipped += 1
                    continue
                desired[fields["auto_key"]] = fields

        synced_types = {_CATEGORIES[c][1] for c in provided}
        off_types = {linked for toggle, linked in _CATEGORIES.values()
                     if not settings[toggle]}
        created = updated = removed = 0
        with self._lock:
            rows = self._load()
            by_key = {r["auto_key"]: r for r in rows
                      if r["source"] == "auto" and r["auto_key"]}
            kept = []
            for row in rows:
                if row["source"] != "auto":
                    kept.append(row)
                    continue
                if row["linked_type"] in off_types:
                    removed += 1
                    continue
                if row["linked_type"] in synced_types \
                        and row["auto_key"] not in desired:
                    removed += 1
                    continue
                kept.append(row)
            rows = kept
            for auto_key, fields in desired.items():
                existing = by_key.get(auto_key)
                if existing is None \
                        or not any(r is existing for r in rows):
                    row = self._validate(fields)
                    row.update({"id": "rem_" + uuid.uuid4().hex[:16],
                                "created": _iso(now_dt),
                                "updated": _iso(now_dt)})
                    rows.append(row)
                    created += 1
                    continue
                # status excluded: a done auto reminder stays done
                # until its time moves (handled below).
                changed = {k: v for k, v in fields.items()
                           if k != "status"
                           and existing.get(k) != v}
                if not changed:
                    continue
                time_changed = "remind_at" in changed
                existing.update(changed)
                if time_changed:
                    # New occurrence: revive and clear snooze/fired.
                    existing["status"] = "pending"
                    existing["snoozed_until"] = None
                    existing["last_fired"] = None
                existing["updated"] = _iso(now_dt)
                updated += 1
            self._save(rows)
            total_auto = sum(1 for r in rows if r["source"] == "auto")
        return {"created": created, "updated": updated,
                "removed": removed, "skipped": skipped,
                "total_auto": total_auto}

    # -- natural language ------------------------------------------------------
    def parse_natural(self, text: str, now=None) -> dict:
        return parse_natural(text, self._now(now))

    def _chat(self, messages: list) -> str:
        if self.chat_fn is not None:
            result = self.chat_fn(messages)
        elif self.sidecar is not None:
            try:
                import hub_client
            except ImportError:
                from . import hub_client  # type: ignore
            result = hub_client.chat_once(self.sidecar, "hub-cheap",
                                          messages)
        else:
            raise ValueError("No chat function available.")
        if isinstance(result, dict):
            return str(result.get("text") or "")
        return str(result or "")

    def quick_add(self, text: str, now=None) -> dict:
        """Create a reminder from free text (source "agent").

        Hub-cheap strict JSON first when a chat_fn/sidecar is
        available; any failure falls back to the regex parser.
        """
        text = str(text or "").strip()
        if not text:
            raise ValueError("Type what to remind you about.")
        now_dt = self._now(now)
        parsed = None
        parsed_via = "manual"
        if self.chat_fn is not None or self.sidecar is not None:
            try:
                reply = self._chat([
                    {"role": "system",
                     "content": "You turn a reminder request into "
                                "strict JSON only, no markdown: "
                                '{"title": "...", "remind_at": '
                                '"ISO 8601 local datetime", "repeat": '
                                '"none|daily|weekly|monthly", '
                                '"note": "", "priority": '
                                '"low|normal|high", "confidence": '
                                "0.0-1.0}."},
                    {"role": "user",
                     "content": f"Current local time: {_iso(now_dt)}\n"
                                f"Request: {text}"}])
                start, end = reply.find("{"), reply.rfind("}")
                if start < 0 or end <= start:
                    raise ValueError("No JSON object in model reply.")
                candidate = json.loads(reply[start:end + 1])
                if not isinstance(candidate, dict) \
                        or not str(candidate.get("title") or "").strip():
                    raise ValueError("Model reply has no title.")
                _parse_dt(candidate.get("remind_at"))  # validate
                parsed = candidate
                parsed_via = "ai"
            except Exception:
                parsed = None
        if parsed is None:
            parsed = parse_natural(text, now_dt)
            parsed_via = "manual"
        row = self.create({
            "title": parsed.get("title"),
            "note": parsed.get("note") or "",
            "remind_at": parsed.get("remind_at"),
            "repeat": parsed.get("repeat")
                      if parsed.get("repeat") in REPEATS else "none",
            "priority": parsed.get("priority")
                        if parsed.get("priority") in PRIORITIES
                        else "normal",
            "source": "agent",
        })
        try:
            row["confidence"] = float(parsed.get("confidence", 0.5))
        except (TypeError, ValueError):
            row["confidence"] = 0.5
        row["parsed_via"] = parsed_via
        return row

    # -- MCP ---------------------------------------------------------------------
    def mcp_tools(self) -> list:
        list_schema = {
            "type": "object",
            "properties": {
                "status": {"type": "string",
                           "enum": ["pending", "done"]},
                "linked_type": {"type": "string",
                                "enum": [t for t in LINKED_TYPES if t]},
                "limit": {"type": "integer", "minimum": 1,
                          "maximum": 200},
            },
        }
        add_schema = {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "text": {"type": "string",
                         "description": "Natural language, e.g. "
                                        "'call the client tomorrow "
                                        "at 10am' (instead of "
                                        "title+remind_at)."},
                "remind_at": {"type": "string",
                              "description": "ISO 8601 date/time."},
                "note": {"type": "string"},
                "repeat": {"type": "string", "enum": list(REPEATS)},
                "priority": {"type": "string",
                             "enum": list(PRIORITIES)},
                "linked_type": {"type": "string",
                                "enum": [t for t in LINKED_TYPES if t]},
                "linked_id": {"type": "string"},
                "client": {"type": "string"},
            },
        }
        return [
            {"name": "reminders_list",
             "description": "List reminders (pending first, soonest "
                            "first) with the due badge count.",
             "inputSchema": list_schema,
             "input_schema": list_schema},
            {"name": "reminders_add",
             "description": "Add a reminder by title+remind_at, or "
                            "by natural-language text.",
             "inputSchema": add_schema,
             "input_schema": add_schema},
        ]

    def call_tool(self, name: str, args: dict = None) -> dict:
        args = args or {}
        if name in ("reminders_list", "list_reminders"):
            rows = self.list_reminders(
                status=args.get("status") or None,
                linked_type=args.get("linked_type") or None,
                linked_id=args.get("linked_id"),
                source=args.get("source") or None)
            try:
                limit = max(1, min(200, int(args.get("limit", 50))))
            except (TypeError, ValueError):
                limit = 50
            return {"reminders": rows[:limit], "count": len(rows),
                    "badge_count": self.badge_count(),
                    "dashboard": self.dashboard()}
        if name in ("reminders_add", "add_reminder"):
            if args.get("text") and not args.get("title"):
                return {"reminder": self.quick_add(str(args["text"]))}
            row = self.create({
                "title": args.get("title"),
                "note": args.get("note") or "",
                "remind_at": args.get("remind_at"),
                "repeat": args.get("repeat") or "none",
                "priority": args.get("priority") or "normal",
                "linked_type": args.get("linked_type") or "",
                "linked_id": args.get("linked_id") or "",
                "client": args.get("client") or "",
                "source": "agent",
            })
            return {"reminder": row}
        raise ValueError(f"Unknown reminders tool: {name}")


# ------------------------------------------------------- auto source mapping
def _first(item: dict, keys):
    for key in keys:
        value = item.get(key)
        if value not in (None, ""):
            return value
    return None


def _client_name(item: dict) -> str:
    value = _first(item, ("client", "customer", "client_name",
                          "customer_name", "company"))
    if isinstance(value, dict):
        value = _first(value, ("name", "company", "title"))
    return str(value or "")


def _closed(item: dict, closed_statuses) -> bool:
    if item.get("done") or item.get("completed") \
            or item.get("is_done") or item.get("paid"):
        return True
    status = str(item.get("status") or "").strip().lower()
    return status in closed_statuses


def _source_dt(item: dict, datetime_keys, date_keys=(),
               time_keys=()):
    """A source date/time; date-only values land at 09:00, a separate
    time field (HH:MM) overrides that."""
    raw = _first(item, datetime_keys)
    if raw is None:
        raw = _first(item, date_keys)
    if raw is None:
        return None
    dt = _try_parse_dt(raw)
    if dt is None:
        return None
    clock = _first(item, time_keys)
    if clock:
        match = re.match(r"\s*(\d{1,2}):(\d{2})", str(clock))
        if match:
            dt = dt.replace(hour=int(match.group(1)),
                            minute=int(match.group(2)), second=0)
    return dt


def _reminder_minutes(item: dict) -> int:
    """Meeting lead time: the meeting's own reminder_minutes when
    set, else 30."""
    try:
        return max(0, min(10080, int(item["reminder_minutes"])))
    except (KeyError, TypeError, ValueError):
        return 30


def _money_note(item: dict) -> str:
    amount = None
    for key in ("balance", "amount", "total", "value"):
        value = item.get(key)
        if value not in (None, "", 0, 0.0):
            amount = value
            break
    if amount is None:
        return ""
    currency = str(_first(item, ("currency",)) or "").strip()
    return f"Amount: {currency + ' ' if currency else ''}{amount}"


def _auto_fields(category: str, item: dict, now_dt: datetime):
    """Desired auto-reminder fields for one source record, or None
    when it should have no reminder (closed, past meeting, no date,
    no id)."""
    linked_id = _first(item, ("id", "uuid", "_id"))
    if linked_id in (None, ""):
        return None
    linked_id = str(linked_id)
    client = _client_name(item)
    base = {"note": "", "repeat": "none", "priority": "normal",
            "linked_id": linked_id, "client": client,
            "status": "pending", "source": "auto"}

    if category == "meetings":
        if _closed(item, ("cancelled", "canceled", "done",
                          "completed", "declined")):
            return None
        start = _source_dt(
            item,
            ("starts_at", "start_at", "start", "datetime", "when",
             "scheduled_at"),
            ("date", "meeting_date"),
            ("time", "start_time"))
        if start is None or start <= now_dt:
            return None
        title = str(_first(item, ("title", "name", "subject"))
                    or "Meeting")
        return {**base, "linked_type": "meeting",
                "auto_key": f"meeting:{linked_id}",
                "title": f"Meeting: {title}",
                "note": f"Starts {start:%Y-%m-%d %H:%M}"
                        + (f" with {client}" if client else ""),
                "remind_at": _iso(start - timedelta(
                    minutes=_reminder_minutes(item))),
                "priority": "high"}

    if category == "tasks":
        if _closed(item, ("done", "completed", "cancelled",
                          "canceled", "closed")):
            return None
        due = _source_dt(item, ("due_at", "deadline_at"),
                         ("due_date", "due", "deadline", "date"),
                         ("due_time", "time"))
        if due is None:
            return None
        title = str(_first(item, ("title", "name", "task")) or "Task")
        overdue = due.date() < now_dt.date()
        return {**base, "linked_type": "task",
                "auto_key": f"task:{linked_id}",
                "title": f"Task {'overdue' if overdue else 'due'}: "
                         f"{title}",
                "note": f"Due {due:%Y-%m-%d}",
                "remind_at": _iso(due),
                "priority": "high" if overdue else "normal"}

    if category == "invoices":
        if _closed(item, ("paid", "cancelled", "canceled", "void",
                          "voided", "written_off", "closed")):
            return None
        due = _source_dt(item, ("due_at",),
                         ("due_date", "due", "payment_due", "date"))
        if due is None:
            return None
        number = str(_first(item, ("number", "invoice_number",
                                   "invoice_no", "reference", "code"))
                     or linked_id)
        overdue = due.date() < now_dt.date()
        note = _money_note(item)
        return {**base, "linked_type": "invoice",
                "auto_key": f"invoice:{linked_id}",
                "title": f"Invoice {number} "
                         f"{'overdue' if overdue else 'due'}"
                         + (f" — {client}" if client else ""),
                "note": (f"Due {due:%Y-%m-%d}"
                         + (f". {note}" if note else "")),
                "remind_at": _iso(due),
                "priority": "high" if overdue else "normal"}

    if category == "quotations":
        if _closed(item, ("accepted", "rejected", "expired",
                          "converted", "cancelled", "canceled",
                          "closed", "won", "lost")):
            return None
        valid = _source_dt(
            item, ("valid_until_at", "expires_at"),
            ("valid_until", "expiry_date", "expires", "valid_to",
             "date"))
        if valid is None:
            return None
        number = str(_first(item, ("number", "quotation_number",
                                   "quote_number", "reference", "code"))
                     or linked_id)
        expired = valid.date() < now_dt.date()
        note = _money_note(item)
        return {**base, "linked_type": "quotation",
                "auto_key": f"quotation:{linked_id}",
                "title": f"Quotation {number} "
                         f"{'expired' if expired else 'expires'}"
                         + (f" — {client}" if client else ""),
                "note": (f"Valid until {valid:%Y-%m-%d}"
                         + (f". {note}" if note else "")),
                "remind_at": _iso(valid),
                "priority": "high" if expired else "normal"}

    if category == "goals":
        if _closed(item, ("done", "completed", "achieved",
                          "archived", "cancelled", "canceled",
                          "closed")):
            return None
        due = _source_dt(item, ("due_at", "target_at"),
                         ("due_date", "target_date", "deadline",
                          "date"))
        if due is None:
            return None
        title = str(_first(item, ("title", "name", "goal")) or "Goal")
        overdue = due.date() < now_dt.date()
        return {**base, "linked_type": "goal",
                "auto_key": f"goal:{linked_id}",
                "title": f"Goal {'overdue' if overdue else 'due'}: "
                         f"{title}",
                "note": f"Due {due:%Y-%m-%d}",
                "remind_at": _iso(due),
                "priority": "high" if overdue else "normal"}

    return None
