"""Feed & Ideas — backend core (no HTTP here).

The coordinator wires ``/feed/*`` and ``/ideas/*`` routes on top of
:class:`FeedIdeasStore`; this module owns storage, RSS/Atom parsing,
feed-card generation from office context, idea generation and the
idea -> goal+tasks hand-off.

Storage (atomic JSON writes, tmp file + ``os.replace``):
    <data_dir>/feed/preferences.json  {topics_include, topics_avoid,
        quiet_start, quiet_end, schedule{morning,afternoon,evening},
        ai_summary}
    <data_dir>/feed/rss.json          {"feeds": [...], "items": [...]}
    <data_dir>/feed/feed_items.json   [card, ...]
    <data_dir>/feed/ideas.json        [idea, ...]

Injectables (all optional):
    chat_fn(messages) -> str | {"text": ...}   hub-cheap style chat;
        without it (and without a sidecar) summaries/ideas fall back
        to deterministic heuristics, labelled ``ai: False``.
    http(url) -> str | bytes | {"body"/"text"/"content": ..., "status": n}
        or an object with ``.get(url)``; default is urllib (https/http
        only, 10s timeout, 2MB cap).
    sidecar — used for hub-cheap chat (via hub_client, like office.py)
        and, best-effort, to gather context when none is passed
        (``sidecar.office``/``office_store`` with list_goals etc.).

Feed card:
    {id, headline, summary, source, time, category, actions[],
     status (new|saved|dismissed), saved, dismissed, ai,
     summary_source (ai|fallback), url, score, quiet_hours,
     created_at, updated_at}
    Ids are deterministic hashes of source+headline, so regenerating
    the feed preserves save/dismiss state. Dismissed cards are kept
    in storage but excluded from list/generate results by default.

Idea:
    {id, title, why, category (Sales|Video|Product|Office|Marketing|
     Something else), effort (low|medium|high), impact (low|medium|
     high), steps[], status (new|saved|dismissed|running),
     source (ai|heuristic|manual), ai, based_on, run_result,
     created_at, updated_at}

Missing ids and bad fields raise :class:`FeedIdeasError`
(map to 404 / 400 in the routes by message, or catch as ValueError).
"""

from __future__ import annotations

import copy
import hashlib
import html
import json
import os
import re
import threading
import urllib.request
import uuid
import xml.etree.ElementTree as ET
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from pathlib import Path

IDEA_CATEGORIES = ("Sales", "Video", "Product", "Office", "Marketing",
                   "Something else")
EFFORTS = ("low", "medium", "high")
# Idea category -> office goal category (office.GOAL_CATEGORIES).
_GOAL_CATEGORY = {"Sales": "Sales", "Office": "Productivity",
                  "Product": "Projects", "Video": "Something else",
                  "Marketing": "Something else",
                  "Something else": "Something else"}
_MAX_FEED_BYTES = 2_000_000
_TIME_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")


class FeedIdeasError(ValueError):
    """Bad input or missing record (routes: 400, or 404 if 'not found')."""


# ---------------------------------------------------------------- helpers

def _now_iso(now=None) -> str:
    return _as_datetime(now).isoformat(timespec="seconds")


def _as_datetime(value=None) -> datetime:
    if isinstance(value, datetime):
        return value
    if isinstance(value, str) and value.strip():
        try:
            parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
            return parsed
        except ValueError:
            pass
    return datetime.now().astimezone()


def _clean(value, limit=500) -> str:
    text = _WS_RE.sub(" ", str(value or "")).strip()
    return text[:limit].strip()


def _strip_html(value, limit=600) -> str:
    text = html.unescape(_TAG_RE.sub(" ", str(value or "")))
    return _clean(text, limit)


def _str_list(value, limit=30) -> list:
    if isinstance(value, str):
        value = [p for p in re.split(r"[,\n]", value)]
    out, seen = [], set()
    for entry in value or []:
        text = _clean(entry, 80)
        if text and text.lower() not in seen:
            seen.add(text.lower())
            out.append(text)
    return out[:limit]


def _hash_id(prefix: str, *parts) -> str:
    digest = hashlib.sha1(
        "|".join(_clean(p, 300).lower() for p in parts).encode()).hexdigest()
    return f"{prefix}_{digest[:16]}"


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _first(item: dict, *fields, default=""):
    for field in fields:
        value = item.get(field)
        if value not in (None, ""):
            return value
    return default


def _as_items(value) -> list:
    """Context section -> list of dicts (strings become {title: ...})."""
    if value is None:
        return []
    if isinstance(value, dict):
        # e.g. {"items": [...]} or a single record.
        inner = value.get("items") or value.get("results")
        if isinstance(inner, list):
            value = inner
        else:
            value = [value]
    if isinstance(value, str):
        value = [value]
    out = []
    for entry in value or []:
        if isinstance(entry, dict):
            out.append(entry)
        elif str(entry).strip():
            out.append({"title": str(entry).strip()})
    return out


def _parse_date(value) -> str:
    """RSS pubDate / Atom updated -> ISO string ('' if unparsable)."""
    text = _clean(value, 80)
    if not text:
        return ""
    try:
        return datetime.fromisoformat(
            text.replace("Z", "+00:00")).isoformat(timespec="seconds")
    except ValueError:
        pass
    try:
        parsed = parsedate_to_datetime(text)
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed.isoformat(timespec="seconds")
    except (TypeError, ValueError):
        return text


def _extract_json(text):
    """First JSON array/object in a model reply (fences tolerated)."""
    if not text:
        return None
    cleaned = re.sub(r"```(?:json)?", "", str(text)).strip()
    for opener, closer in (("[", "]"), ("{", "}")):
        start, end = cleaned.find(opener), cleaned.rfind(closer)
        if 0 <= start < end:
            try:
                return json.loads(cleaned[start:end + 1])
            except ValueError:
                continue
    return None


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1].lower()


def _child_text(elem, *names) -> str:
    for child in elem:
        if _local(child.tag) in names:
            return _strip_html("".join(child.itertext()))
    return ""


def parse_rss_xml(xml_text, feed=None) -> dict:
    """Parse RSS 2.0 / RDF / Atom -> {title, items:[...]}. Stdlib only."""
    feed = feed or {}
    if isinstance(xml_text, bytes):
        raw = xml_text[:_MAX_FEED_BYTES]
    else:
        raw = str(xml_text or "")[:_MAX_FEED_BYTES].encode("utf-8", "replace")
    if b"<!ENTITY" in raw.upper():
        raise FeedIdeasError("Feed XML with ENTITY declarations is refused.")
    try:
        root = ET.fromstring(raw)
    except ET.ParseError as exc:
        raise FeedIdeasError(f"Could not parse feed XML: {exc}")
    channel = root
    for elem in root.iter():
        if _local(elem.tag) in ("channel", "feed"):
            channel = elem
            break
    feed_title = _child_text(channel, "title") or _clean(feed.get("title"))
    items = []
    for elem in root.iter():
        if _local(elem.tag) not in ("item", "entry"):
            continue
        title = _child_text(elem, "title")
        if not title:
            continue
        link = _child_text(elem, "link", "guid")
        if not link.startswith("http"):  # Atom <link href=...>
            for child in elem:
                if _local(child.tag) == "link" and child.get("href"):
                    if child.get("rel") in (None, "alternate"):
                        link = child.get("href")
                        break
                    link = link or child.get("href")
        guid = _child_text(elem, "guid", "id") or link or title
        categories = []
        for child in elem:
            if _local(child.tag) == "category":
                term = child.get("term") or "".join(child.itertext())
                if _clean(term, 60):
                    categories.append(_clean(term, 60))
        published = _parse_date(_child_text(
            elem, "pubdate", "published", "updated", "date"))
        summary = _strip_html(_child_text(
            elem, "description", "summary", "content", "encoded"))
        category = _clean(feed.get("category"), 60) or (
            categories[0] if categories else "News")
        items.append({
            "id": _hash_id("rssitem", feed.get("id") or feed.get("url"),
                           guid),
            "feed_id": feed.get("id", ""),
            "guid": guid,
            "title": title,
            "headline": title,
            "link": link,
            "url": link,
            "summary": summary,
            "published": published,
            "time": published,
            "categories": categories,
            "category": category,
            "source": feed_title or _clean(feed.get("url"), 120),
        })
    return {"title": feed_title, "items": items}


def _default_preferences() -> dict:
    return {"topics_include": [], "topics_avoid": [],
            "quiet_start": "22:00", "quiet_end": "07:00",
            "schedule": {"morning": True, "afternoon": False,
                         "evening": True},
            "ai_summary": True}


# ------------------------------------------------------------------- store

class FeedIdeasStore:
    """Feed & Ideas store. See module docstring for the contract."""

    def __init__(self, data_dir, sidecar=None, chat_fn=None, http=None):
        if callable(sidecar) and chat_fn is None:  # tolerate positional
            chat_fn, sidecar = sidecar, None
        self.data_dir = Path(data_dir)
        self.dir = self.data_dir / "feed"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self.http = http
        self._lock = threading.RLock()

    # ---------------------------------------------------------- storage
    def _path(self, name: str) -> Path:
        return self.dir / f"{name}.json"

    def _load(self, name: str, default):
        path = self._path(name)
        if not path.exists():
            return copy.deepcopy(default)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise FeedIdeasError(
                f"Feed data file {path.name} could not be read. "
                "It has not been changed.")
        return data if isinstance(data, type(default)) else copy.deepcopy(default)

    def _save(self, name: str, data) -> None:
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self._path(name)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, path)

    # ------------------------------------------------------------- chat
    def _chat(self, messages) -> str:
        """One chat turn; raises FeedIdeasError if unavailable/empty."""
        if self.chat_fn is not None:
            result = self.chat_fn(messages)
        elif self.sidecar is not None:
            try:
                import hub_client
            except ImportError:
                from . import hub_client  # type: ignore
            result = hub_client.chat_once(self.sidecar, "hub-cheap", messages)
        else:
            raise FeedIdeasError("No model connection for AI summaries.")
        text = (str(result.get("text") or "") if isinstance(result, dict)
                else str(result or "")).strip()
        if not text:
            raise FeedIdeasError("The model returned an empty reply.")
        return text

    def _chat_json(self, system: str, user: str):
        """Chat -> parsed JSON, or None on any failure (caller falls back)."""
        try:
            return _extract_json(self._chat([
                {"role": "system", "content": system},
                {"role": "user", "content": user}]))
        except Exception:
            return None

    # ------------------------------------------------------- preferences
    def get_preferences(self) -> dict:
        prefs = _default_preferences()
        stored = self._load("preferences", {})
        if isinstance(stored, dict):
            prefs.update({k: v for k, v in stored.items() if k in prefs})
            schedule = dict(_default_preferences()["schedule"])
            if isinstance(stored.get("schedule"), dict):
                schedule.update({k: bool(v) for k, v in
                                 stored["schedule"].items() if k in schedule})
            prefs["schedule"] = schedule
        prefs["topics_include"] = _str_list(prefs.get("topics_include"))
        prefs["topics_avoid"] = _str_list(prefs.get("topics_avoid"))
        prefs["ai_summary"] = bool(prefs.get("ai_summary"))
        return prefs

    def update_preferences(self, data=None, **kwargs) -> dict:
        incoming = dict(data or {})
        incoming.update(kwargs)
        with self._lock:
            prefs = self.get_preferences()
            for field in ("topics_include", "topics_avoid"):
                if field in incoming:
                    prefs[field] = _str_list(incoming[field])
            for field in ("quiet_start", "quiet_end"):
                if field in incoming:
                    value = _clean(incoming[field], 5)
                    if value and not _TIME_RE.match(value):
                        raise FeedIdeasError(
                            f"{field} must be HH:MM (24h) or empty.")
                    prefs[field] = value
            if "schedule" in incoming:
                if not isinstance(incoming["schedule"], dict):
                    raise FeedIdeasError("schedule must be an object.")
                for slot in prefs["schedule"]:
                    if slot in incoming["schedule"]:
                        prefs["schedule"][slot] = bool(
                            incoming["schedule"][slot])
            if "ai_summary" in incoming:
                prefs["ai_summary"] = bool(incoming["ai_summary"])
            self._save("preferences", prefs)
            return copy.deepcopy(prefs)

    set_preferences = update_preferences

    def is_quiet_hours(self, now=None) -> bool:
        prefs = self.get_preferences()
        start, end = prefs["quiet_start"], prefs["quiet_end"]
        if not start or not end or start == end:
            return False
        current = _as_datetime(now).strftime("%H:%M")
        if start < end:
            return start <= current < end
        return current >= start or current < end  # overnight window

    def schedule_due(self, now=None):
        """'morning'|'afternoon'|'evening'|None — enabled slot for now,
        suppressed during quiet hours."""
        moment = _as_datetime(now)
        slot = ("morning" if 5 <= moment.hour < 12 else
                "afternoon" if 12 <= moment.hour < 17 else
                "evening" if 17 <= moment.hour < 23 else None)
        if not slot or self.is_quiet_hours(moment):
            return None
        return slot if self.get_preferences()["schedule"].get(slot) else None

    # --------------------------------------------------------------- RSS
    def _rss_data(self) -> dict:
        data = self._load("rss", {"feeds": [], "items": []})
        data.setdefault("feeds", [])
        data.setdefault("items", [])
        return data

    def list_rss(self) -> list:
        return copy.deepcopy(self._rss_data()["feeds"])

    list_feeds = list_rss

    def add_rss(self, url, title="", category="", data=None, **kwargs) -> dict:
        incoming = dict(data or {})
        incoming.update(kwargs)
        url = _clean(incoming.get("url") or url, 500)
        if not re.match(r"^https?://[^\s]+$", url):
            raise FeedIdeasError("RSS URL must start with http:// or https://.")
        with self._lock:
            store = self._rss_data()
            for feed in store["feeds"]:
                if feed.get("url") == url:
                    return copy.deepcopy(feed)  # idempotent re-add
            feed = {"id": _hash_id("rss", url), "url": url,
                    "title": _clean(incoming.get("title") or title, 120),
                    "category": _clean(incoming.get("category") or category, 60),
                    "last_fetched": "", "last_error": "", "item_count": 0,
                    "created_at": _now_iso()}
            store["feeds"].append(feed)
            self._save("rss", store)
            return copy.deepcopy(feed)

    add_feed = add_rss

    def delete_rss(self, feed_id) -> dict:
        with self._lock:
            store = self._rss_data()
            feed = next((f for f in store["feeds"]
                         if f.get("id") == feed_id), None)
            if feed is None:
                raise FeedIdeasError("RSS feed not found.")
            store["feeds"].remove(feed)
            store["items"] = [i for i in store["items"]
                              if i.get("feed_id") != feed_id]
            self._save("rss", store)
            return {"deleted": True, "id": feed_id}

    remove_rss = delete_rss
    delete_feed = delete_rss

    def _fetch(self, url: str):
        http = self.http
        if http is None:
            request = urllib.request.Request(
                url, headers={"User-Agent": "LocalBotz/1.0 (+feed reader)"})
            with urllib.request.urlopen(request, timeout=10) as response:
                return response.read(_MAX_FEED_BYTES)
        result = http(url) if callable(http) else http.get(url)
        status = None
        if isinstance(result, dict):
            status = result.get("status") or result.get("status_code")
            body = _first(result, "body", "text", "content", default="")
        else:
            status = getattr(result, "status_code", None) or getattr(
                result, "status", None)
            body = getattr(result, "text", None)
            if body is None:
                body = getattr(result, "content", None)
            if body is None and hasattr(result, "read"):
                body = result.read(_MAX_FEED_BYTES)
            if body is None:
                body = result
        if status and int(status) >= 400:
            raise FeedIdeasError(f"Feed fetch failed with HTTP {status}.")
        return body

    def refresh_rss(self, feed_id=None) -> dict:
        """Fetch one feed (or all), parse, dedupe items by guid/link id.

        Per-feed failures land in ``errors``/``last_error`` and never
        abort the other feeds.
        """
        with self._lock:
            store = self._rss_data()
            targets = [f for f in store["feeds"]
                       if feed_id is None or f.get("id") == feed_id]
            if feed_id is not None and not targets:
                raise FeedIdeasError("RSS feed not found.")
            known = {i.get("id") for i in store["items"]}
            added, errors = 0, []
            for feed in targets:
                try:
                    parsed = parse_rss_xml(self._fetch(feed["url"]), feed)
                except Exception as exc:  # network, HTTP, XML
                    feed["last_error"] = _clean(exc, 200)
                    errors.append({"feed_id": feed["id"],
                                   "url": feed["url"],
                                   "error": feed["last_error"]})
                    continue
                if parsed["title"] and not feed.get("title"):
                    feed["title"] = parsed["title"]
                for item in parsed["items"]:
                    item["source"] = feed.get("title") or item["source"]
                    if item["id"] not in known:
                        known.add(item["id"])
                        store["items"].append(item)
                        added += 1
                feed["last_fetched"] = _now_iso()
                feed["last_error"] = ""
                feed["item_count"] = sum(
                    1 for i in store["items"] if i.get("feed_id") == feed["id"])
            store["items"].sort(key=lambda i: i.get("published") or "",
                                reverse=True)
            store["items"] = store["items"][:500]
            self._save("rss", store)
            return {"refreshed": len(targets) - len(errors),
                    "added": added, "total_items": len(store["items"]),
                    "errors": errors,
                    "feeds": copy.deepcopy(store["feeds"])}

    refresh_feeds = refresh_rss

    def list_rss_items(self, category=None, feed_id=None, limit=50) -> list:
        items = self._rss_data()["items"]
        if category:
            items = [i for i in items if str(i.get("category", "")).lower()
                     == str(category).lower()
                     or category.lower() in
                     [c.lower() for c in i.get("categories") or []]]
        if feed_id:
            items = [i for i in items if i.get("feed_id") == feed_id]
        return copy.deepcopy(items[:max(1, int(limit or 50))])

    def rss_categories(self) -> list:
        seen = {}
        for item in self._rss_data()["items"]:
            for cat in [item.get("category")] + list(item.get("categories") or []):
                if cat:
                    seen[cat.lower()] = cat
        for feed in self.list_rss():
            if feed.get("category"):
                seen[feed["category"].lower()] = feed["category"]
        return sorted(seen.values())

    # ------------------------------------------------------------ context
    def _gather_context(self, context=None) -> dict:
        ctx = dict(context or {})
        office = getattr(self.sidecar, "office", None) or getattr(
            self.sidecar, "office_store", None)
        if office is not None:
            for key, method in (("goals", "list_goals"),
                                ("tasks", "list_tasks"),
                                ("meetings", "list_meetings"),
                                ("sales", "list_sales")):
                if key not in ctx and hasattr(office, method):
                    try:
                        ctx[key] = getattr(office, method)()
                    except Exception:
                        pass
        for key, attr in (("reminders", "reminders"), ("skills", "skills"),
                          ("memory", "memory")):
            if key not in ctx:
                source = getattr(self.sidecar, attr, None)
                for method in (f"list_{key}", "list", "recent"):
                    if source is not None and hasattr(source, method):
                        try:
                            ctx[key] = getattr(source, method)()
                        except Exception:
                            pass
                        break
        return ctx

    # --------------------------------------------------------------- feed
    @staticmethod
    def _card(headline, summary, source, category, time="", url="",
              score=0, ref=""):
        return {"id": _hash_id("card", source, ref or headline),
                "headline": _clean(headline, 180),
                "summary": _clean(summary, 400) or _clean(headline, 180),
                "source": _clean(source, 80), "time": _clean(time, 40),
                "category": _clean(category, 60) or "Update",
                "actions": ["save", "dismiss"] + (["open"] if url else []),
                "url": _clean(url, 500), "score": score,
                "status": "new", "saved": False, "dismissed": False,
                "ai": False, "summary_source": "fallback"}

    def _context_cards(self, ctx: dict, today: str) -> list:
        cards = []
        for goal in _as_items(ctx.get("goals")):
            if str(goal.get("status", "")).lower() in ("completed", "archived", "done"):
                continue
            title = _first(goal, "title", "headline", "name")
            if not title:
                continue
            bits = [b for b in (
                f"{goal['progress']}% complete" if goal.get("progress") else "",
                f"due {goal['due_date']}" if goal.get("due_date") else "",
                _clean(goal.get("status_note") or goal.get("description"), 160),
            ) if b]
            overdue = bool(goal.get("due_date") and goal["due_date"] < today)
            cards.append(self._card(
                f"Goal: {title}", " · ".join(bits) or "Goal in progress.",
                "Goals", goal.get("category") or "Goals",
                goal.get("due_date") or goal.get("updated_at") or "",
                score=70 if overdue else 45, ref=goal.get("id") or title))
        for task in _as_items(ctx.get("tasks")):
            if str(task.get("status", "")).lower() in ("done", "completed"):
                continue
            title = _first(task, "title", "headline", "name")
            if not title:
                continue
            due = _clean(task.get("due_date") or task.get("due"), 20)
            overdue = bool(due and due < today)
            due_today = due == today
            label = "Overdue task" if overdue else "Task due today" if due_today else "Task"
            bits = [b for b in (
                f"due {due}" if due else "",
                f"{task['priority']} priority" if task.get("priority") else "",
                _clean(task.get("description"), 160)) if b]
            cards.append(self._card(
                f"{label}: {title}", " · ".join(bits) or "Open task.",
                "Tasks", "Tasks", due,
                score=90 if overdue else 80 if due_today else 40,
                ref=task.get("id") or title))
        for meeting in _as_items(ctx.get("meetings")):
            title = _first(meeting, "title", "headline", "name")
            if not title:
                continue
            when = _clean(_first(meeting, "date", "start", "time",
                                 "starts_at"), 40)
            if when[:10] and when[:10] < today:
                continue
            bits = [b for b in (
                when, _clean(meeting.get("client"), 60),
                _clean(meeting.get("location"), 60),
                _clean(meeting.get("notes") or meeting.get("description"), 140),
            ) if b]
            cards.append(self._card(
                f"Meeting: {title}", " · ".join(bits) or "Upcoming meeting.",
                "Meetings", "Meetings", when,
                score=85 if when[:10] == today else 55,
                ref=meeting.get("id") or title))
        for sale in _as_items(ctx.get("sales")):
            status = str(sale.get("status", "")).lower()
            if status == "lost":
                continue
            client = _first(sale, "client", "title", "name", default="Sale")
            amount = sale.get("amount") or sale.get("total") or ""
            currency = _clean(sale.get("currency"), 8)
            headline = f"Sale: {client}" + (
                f" — {currency} {amount}".rstrip() if amount else "")
            bits = [b for b in (status.title() if status else "",
                                _clean(sale.get("description") or
                                       sale.get("notes"), 160)) if b]
            cards.append(self._card(
                headline, " · ".join(bits) or "Sales update.",
                "Sales", "Sales",
                _clean(_first(sale, "date", "updated_at", "created_at"), 40),
                score=65 if status in ("quote", "sent") else 35,
                ref=sale.get("id") or headline))
        for reminder in _as_items(ctx.get("reminders")):
            if str(reminder.get("status", "")).lower() in ("done", "completed"):
                continue
            title = _first(reminder, "title", "headline", "text", "name")
            if not title:
                continue
            when = _clean(_first(reminder, "remind_at", "due_date", "time"), 40)
            cards.append(self._card(
                f"Reminder: {title}",
                _clean(reminder.get("note") or reminder.get("description"), 200)
                or (f"Due {when}" if when else "Reminder."),
                "Reminders", "Reminders", when,
                score=88 if when[:10] <= today else 50,
                ref=reminder.get("id") or title))
        for entry in _as_items(ctx.get("memory")):
            text = _clean(_first(entry, "text", "content", "title", "summary"), 300)
            if text:
                cards.append(self._card(
                    "From memory", text, "Memory", "Memory",
                    _clean(_first(entry, "created_at", "time", "date"), 40),
                    score=25, ref=text))
        for skill in _as_items(ctx.get("skills")):
            name = _first(skill, "name", "title", "headline")
            if name:
                cards.append(self._card(
                    f"Skill: {name}",
                    _clean(skill.get("description") or skill.get("summary"), 240)
                    or "A skill you can run.",
                    "Skills", "Skills", "", score=20,
                    ref=skill.get("id") or name))
        rss_items = _as_items(ctx.get("rss_items") or ctx.get("rss"))
        if not rss_items:
            rss_items = self._rss_data()["items"]
        for item in rss_items:
            title = _first(item, "title", "headline", "name")
            if not title:
                continue
            cards.append(self._card(
                title,
                _strip_html(_first(item, "summary", "description", "content"))
                or title,
                item.get("source") or "RSS",
                item.get("category") or "News",
                _clean(_first(item, "published", "time", "date"), 40),
                url=item.get("url") or item.get("link") or "",
                score=30, ref=item.get("guid") or item.get("id") or title))
        return cards

    def _ai_summaries(self, cards: list) -> bool:
        """Rewrite card summaries via chat; True if any AI summary applied."""
        payload = [{"id": c["id"], "headline": c["headline"],
                    "summary": c["summary"]} for c in cards]
        result = self._chat_json(
            "You write a personal daily feed. Reply with ONLY a JSON array "
            'of {"id": ..., "summary": ...} — one short, plain sentence '
            "per card, no invented facts.",
            json.dumps(payload, ensure_ascii=False))
        if isinstance(result, dict):
            result = result.get("items") or result.get("cards") or []
        if not isinstance(result, list):
            return False
        by_id = {c["id"]: c for c in cards}
        applied = False
        for entry in result:
            if not isinstance(entry, dict):
                continue
            card = by_id.get(entry.get("id"))
            summary = _clean(entry.get("summary"), 400)
            if card and summary:
                card["summary"] = summary
                card["ai"] = True
                card["summary_source"] = "ai"
                applied = True
        return applied

    def generate_feed(self, context=None, now=None, limit=30) -> dict:
        """Build + persist feed cards from context (see module docstring).

        Avoid-topic cards are dropped, include-topic cards are boosted,
        saved/dismissed state survives regeneration, and the result
        carries the current ``quiet_hours`` flag.
        """
        moment = _as_datetime(now)
        prefs = self.get_preferences()
        ctx = self._gather_context(context)
        cards = self._context_cards(ctx, moment.date().isoformat())
        avoid = [t.lower() for t in prefs["topics_avoid"]]
        include = [t.lower() for t in prefs["topics_include"]]
        kept, seen = [], set()
        for card in cards:
            haystack = " ".join((card["headline"], card["summary"],
                                 card["category"], card["source"])).lower()
            if any(topic in haystack for topic in avoid):
                continue
            if card["id"] in seen:
                continue
            seen.add(card["id"])
            card["score"] += 15 * sum(1 for t in include if t in haystack)
            kept.append(card)
        kept.sort(key=lambda c: c["time"] or "", reverse=True)
        kept.sort(key=lambda c: -c["score"])  # stable: newest first in ties
        kept = kept[:max(1, int(limit or 30))]
        ai_used = bool(prefs["ai_summary"] and kept
                       and (self.chat_fn is not None or self.sidecar is not None)
                       and self._ai_summaries(kept))
        with self._lock:
            previous = {c.get("id"): c
                        for c in self._load("feed_items", [])}
            stamp = _now_iso(moment)
            for card in kept:
                old = previous.get(card["id"]) or {}
                card["status"] = old.get("status", "new")
                card["saved"] = bool(old.get("saved"))
                card["dismissed"] = bool(old.get("dismissed"))
                card["created_at"] = old.get("created_at") or stamp
                card["updated_at"] = stamp
                card["quiet_hours"] = self.is_quiet_hours(moment)
            # Keep dismissed cards that fell out of this generation so
            # they stay dismissed if they reappear later.
            merged = {c["id"]: c for c in kept}
            for old_id, old in previous.items():
                if old_id not in merged and old.get("dismissed"):
                    merged[old_id] = old
            self._save("feed_items", list(merged.values()))
        visible = [c for c in kept if not c["dismissed"]]
        return {"items": copy.deepcopy(visible),
                "cards": copy.deepcopy(visible),
                "count": len(visible),
                "generated_at": _now_iso(moment),
                "quiet_hours": self.is_quiet_hours(moment),
                "schedule_slot": self.schedule_due(moment),
                "ai": ai_used,
                "summary_source": "ai" if ai_used else "fallback"}

    def list_feed(self, status=None, category=None,
                  include_dismissed=False, limit=50) -> list:
        items = self._load("feed_items", [])
        if not include_dismissed:
            items = [c for c in items if not c.get("dismissed")]
        if status:
            items = [c for c in items if c.get("status") == status]
        if category:
            items = [c for c in items if str(c.get("category", "")).lower()
                     == str(category).lower()]
        items.sort(key=lambda c: -int(c.get("score") or 0))
        return copy.deepcopy(items[:max(1, int(limit or 50))])

    list_feed_items = list_feed

    def _feed_action(self, card_id, action: str) -> dict:
        with self._lock:
            items = self._load("feed_items", [])
            card = next((c for c in items if c.get("id") == card_id), None)
            if card is None:
                raise FeedIdeasError("Feed item not found.")
            if action == "dismiss":
                card.update(status="dismissed", dismissed=True, saved=False)
            elif action == "save":
                card.update(status="saved", saved=True, dismissed=False)
            elif action == "unsave":
                card.update(status="new", saved=False)
            else:
                raise FeedIdeasError(f"Unknown feed action: {action}.")
            card["updated_at"] = _now_iso()
            self._save("feed_items", items)
            return copy.deepcopy(card)

    def dismiss_feed_item(self, card_id) -> dict:
        return self._feed_action(card_id, "dismiss")

    def save_feed_item(self, card_id) -> dict:
        return self._feed_action(card_id, "save")

    dismiss_card = dismiss_feed_item
    save_card = save_feed_item

    def feed_action(self, card_id, action) -> dict:
        return self._feed_action(card_id, _clean(action, 20).lower())

    def feed_preview(self, limit=5, now=None) -> dict:
        items = self.list_feed(limit=limit)
        all_items = self._load("feed_items", [])
        return {"items": items, "cards": copy.deepcopy(items),
                "count": len([c for c in all_items if not c.get("dismissed")]),
                "saved_count": len([c for c in all_items if c.get("saved")]),
                "quiet_hours": self.is_quiet_hours(now),
                "schedule_slot": self.schedule_due(now),
                "preferences": self.get_preferences()}

    # -------------------------------------------------------------- ideas
    @staticmethod
    def _canonical_category(value) -> str:
        match = next((c for c in IDEA_CATEGORIES
                      if c.lower() == _clean(value, 40).lower()), None)
        return match or "Something else"

    @classmethod
    def _normalise_idea(cls, data: dict, source="manual") -> dict:
        title = _clean(_first(data, "title", "headline", "name"), 160)
        if not title:
            raise FeedIdeasError("An idea needs a title.")
        steps = [_clean(s, 200) for s in _as_items(data.get("steps"))
                 for s in [_first(s, "title", "text", "step")]]
        steps = [s for s in steps if s][:8]
        if not steps:
            steps = [f"Plan the first small step for: {title}",
                     "Do it, then review the result and decide the next step."]
        effort = _clean(data.get("effort"), 10).lower()
        impact = _clean(data.get("impact"), 10).lower()
        return {"title": title,
                "why": _clean(_first(data, "why", "reason", "summary"), 400)
                       or "Worth trying based on your current work.",
                "category": cls._canonical_category(data.get("category")),
                "effort": effort if effort in EFFORTS else "medium",
                "impact": impact if impact in EFFORTS else "medium",
                "steps": steps,
                "status": data.get("status") if data.get("status") in
                          ("new", "saved", "dismissed", "running") else "new",
                "source": source, "ai": source == "ai",
                "based_on": _clean(data.get("based_on"), 160)}

    def _store_ideas(self, candidates: list) -> list:
        """Persist new ideas (dedupe by title); returns stored records,
        reusing the existing record for a duplicate title."""
        with self._lock:
            ideas = self._load("ideas", [])
            by_title = {i.get("title", "").lower(): i for i in ideas}
            out = []
            for candidate in candidates:
                existing = by_title.get(candidate["title"].lower())
                if existing is not None:
                    if existing not in out:
                        out.append(existing)
                    continue
                record = dict(candidate)
                record["id"] = _new_id("idea")
                record["run_result"] = None
                record["created_at"] = record["updated_at"] = _now_iso()
                ideas.append(record)
                by_title[record["title"].lower()] = record
                out.append(record)
            self._save("ideas", ideas)
            return copy.deepcopy(out)

    def _heuristic_ideas(self, ctx: dict) -> list:
        ideas = []

        def add(title, why, category, effort, impact, steps, based_on=""):
            ideas.append(self._normalise_idea(
                {"title": title, "why": why, "category": category,
                 "effort": effort, "impact": impact, "steps": steps,
                 "based_on": based_on}, source="heuristic"))

        goals = [g for g in _as_items(ctx.get("goals"))
                 if str(g.get("status", "")).lower()
                 not in ("completed", "archived", "done")]
        tasks = [t for t in _as_items(ctx.get("tasks"))
                 if str(t.get("status", "")).lower() not in ("done", "completed")]
        sales = _as_items(ctx.get("sales"))
        meetings = _as_items(ctx.get("meetings"))
        skills = _as_items(ctx.get("skills"))
        rss = _as_items(ctx.get("rss_items") or ctx.get("rss")) \
            or self._rss_data()["items"]
        today = _as_datetime().date().isoformat()
        overdue = [t for t in tasks
                   if _clean(t.get("due_date"), 20)
                   and _clean(t.get("due_date"), 20) < today]
        open_sales = [s for s in sales if str(s.get("status", "")).lower()
                      in ("quote", "sent")]
        if open_sales:
            client = _first(open_sales[0], "client", "title", default="a client")
            add(f"Follow up the open quote for {client}",
                f"{len(open_sales)} quote(s) are still open — a short "
                "follow-up is the cheapest sales win available.",
                "Sales", "low", "high",
                [f"Re-read the quote sent to {client}",
                 "Send a short follow-up asking what would help them decide",
                 "Log the reply and set the next follow-up date"],
                based_on="sales")
        if overdue:
            add("Clear the overdue task backlog in one focused hour",
                f"{len(overdue)} task(s) are overdue; clearing or "
                "rescheduling them unblocks everything behind them.",
                "Office", "medium", "high",
                ["List the overdue tasks and drop anything no longer needed",
                 "Do the smallest one first to build momentum",
                 "Reschedule the rest with realistic dates"],
                based_on="tasks")
        if goals:
            goal_title = _first(goals[0], "title", "name", default="your goal")
            add(f"Publish a progress update on “{goal_title}”",
                "Sharing progress keeps the goal visible and can bring "
                "useful feedback or leads.",
                "Marketing", "low", "medium",
                ["Write three lines: done, next, blocked",
                 "Post it where your audience already is",
                 "Reply to any comments the same day"],
                based_on="goals")
            add(f"Turn “{goal_title}” into a short video",
                "A 60-second before/after or how-it-works clip reuses "
                "work you have already done.",
                "Video", "medium", "medium",
                ["Script the hook, the middle and the payoff in 5 lines",
                 "Record or generate the clips",
                 "Add captions and post with a clear title"],
                based_on="goals")
        if meetings:
            add("Send a one-page summary after your next meeting",
                "A written summary prevents misunderstandings and makes "
                "action items stick.",
                "Office", "low", "medium",
                ["Note decisions and owners during the meeting",
                 "Send the summary within an hour",
                 "Turn each action item into a task"],
                based_on="meetings")
        if skills:
            name = _first(skills[0], "name", "title", default="a skill")
            add(f"Package the “{name}” skill as a repeatable offer",
                "A skill you already run can become a small paid service "
                "or a lead magnet.",
                "Product", "medium", "high",
                ["Write what it does, for whom, and the outcome",
                 "Price a starter version",
                 "Offer it to three existing contacts"],
                based_on="skills")
        if rss:
            headline = _first(rss[0], "title", "headline", default="today's news")
            add(f"React to: {_clean(headline, 90)}",
                "A timely take on a story in your feed is ready-made "
                "content for your audience.",
                "Marketing", "low", "medium",
                ["Read the story and note your honest angle",
                 "Draft a short post or script in your own words",
                 "Publish while it is still current"],
                based_on="rss")
        # Evergreen fillers so a fresh install still gets a spread.
        add("Ask three past clients for a testimonial",
            "Social proof lifts every future quote, and happy clients "
            "rarely mind being asked.",
            "Sales", "low", "medium",
            ["Pick three clients with a good result",
             "Send a two-line request with an example sentence",
             "Add replies to your quotes and profiles"])
        add("Make one 60-second how-to video from a task you do weekly",
            "Repeatable know-how is the easiest original video content.",
            "Video", "medium", "medium",
            ["Pick the weekly task and its most useful tip",
             "Film it in one take with captions",
             "Post it and pin the best comment"])
        add("Automate one repeated office chore",
            "A template or routine for a weekly chore pays back every week.",
            "Office", "medium", "medium",
            ["List chores you repeated this week",
             "Template the most frequent one",
             "Use the template next time and refine it"])
        add("Draft a small productised version of your best service",
            "A fixed-scope, fixed-price starter offer is easier to buy "
            "than open-ended work.",
            "Product", "medium", "high",
            ["Define the scope in five bullet points",
             "Set one price and a delivery time",
             "Add it to your next three quotes"])
        return ideas

    def _ai_ideas(self, ctx: dict, count: int, category=None,
                  similar_to=None):
        """Validated AI ideas or [] (any failure -> heuristic fallback)."""
        if self.chat_fn is None and self.sidecar is None:
            return []
        summary = {}
        for key in ("goals", "tasks", "meetings", "sales", "reminders",
                    "memory", "skills"):
            titles = [_clean(_first(i, "title", "name", "text", "client"), 100)
                      for i in _as_items(ctx.get(key))][:8]
            if titles:
                summary[key] = [t for t in titles if t]
        prefs = self.get_preferences()
        ask = (f"Generate {count} fresh, practical ideas"
               + (f" in the {category} category" if category else "")
               + (f" similar in spirit to: {similar_to}" if similar_to else "")
               + ".")
        result = self._chat_json(
            "You generate business/content ideas. Reply with ONLY a JSON "
            "array of objects: {title, why, category (one of "
            + ", ".join(IDEA_CATEGORIES) + "), effort (low|medium|high), "
            "impact (low|medium|high), steps (2-5 short strings)}. "
            "No invented facts about the user.",
            ask + "\nContext: " + json.dumps(summary, ensure_ascii=False)
            + "\nTopics they like: " + ", ".join(prefs["topics_include"])
            + "\nTopics to avoid: " + ", ".join(prefs["topics_avoid"]))
        if isinstance(result, dict):
            result = result.get("ideas") or result.get("items") or []
        if not isinstance(result, list):
            return []
        ideas = []
        avoid = [t.lower() for t in prefs["topics_avoid"]]
        for entry in result:
            if not isinstance(entry, dict):
                continue
            try:
                idea = self._normalise_idea(entry, source="ai")
            except FeedIdeasError:
                continue
            if category and idea["category"] != self._canonical_category(category):
                continue
            haystack = (idea["title"] + " " + idea["why"]).lower()
            if any(topic in haystack for topic in avoid):
                continue
            ideas.append(idea)
        return ideas[:count]

    def generate_ideas(self, context=None, count=6, category=None) -> dict:
        """AI ideas when a model is reachable, heuristic top-up otherwise.

        Returns {ideas, count, ai} — ``ai`` is True only if at least
        one returned idea came from the model (each idea also carries
        its own ``ai``/``source`` label).
        """
        count = max(1, min(int(count or 6), 20))
        ctx = self._gather_context(context)
        candidates = self._ai_ideas(ctx, count, category)
        if len(candidates) < count:
            heuristic = self._heuristic_ideas(ctx)
            if category:
                wanted = self._canonical_category(category)
                heuristic = [i for i in heuristic
                             if i["category"] == wanted] or heuristic
            titles = {c["title"].lower() for c in candidates}
            candidates += [i for i in heuristic
                           if i["title"].lower() not in titles]
        stored = self._store_ideas(candidates[:count])
        visible = [i for i in stored if i.get("status") != "dismissed"]
        return {"ideas": visible, "count": len(visible),
                "ai": any(i.get("ai") for i in visible)}

    def list_ideas(self, status=None, category=None,
                   include_dismissed=False, limit=50) -> list:
        ideas = self._load("ideas", [])
        if not include_dismissed:
            ideas = [i for i in ideas if i.get("status") != "dismissed"]
        if status:
            ideas = [i for i in ideas if i.get("status") == status]
        if category:
            ideas = [i for i in ideas if i.get("category")
                     == self._canonical_category(category)]
        order = {"saved": 0, "running": 1, "new": 2, "dismissed": 3}
        ideas.sort(key=lambda i: (order.get(i.get("status"), 4),
                                  i.get("created_at", "")))
        return copy.deepcopy(ideas[:max(1, int(limit or 50))])

    def get_idea(self, idea_id) -> dict:
        idea = next((i for i in self._load("ideas", [])
                     if i.get("id") == idea_id), None)
        if idea is None:
            raise FeedIdeasError("Idea not found.")
        return copy.deepcopy(idea)

    def create_idea(self, data=None, **kwargs) -> dict:
        incoming = dict(data or {}) if isinstance(data, dict) else {}
        if isinstance(data, str):
            incoming["title"] = data
        incoming.update(kwargs)
        record = self._normalise_idea(incoming, source="manual")
        return self._store_ideas([record])[0]

    def quick_add_idea(self, text, category=None) -> dict:
        """'Sales: call the client' / plain text -> saved manual idea."""
        raw = _clean(text, 300)
        if not raw:
            raise FeedIdeasError("An idea needs a title.")
        title, why = raw, ""
        if " — " in raw:
            title, why = (p.strip() for p in raw.split(" — ", 1))
        prefix, sep, rest = title.partition(":")
        if sep and rest.strip() and self._canonical_category(prefix) != "Something else" \
                or (sep and prefix.strip().lower() == "something else"):
            category = category or prefix.strip()
            title = rest.strip()
        return self.create_idea(title=title, why=why,
                                category=category or "Something else")

    quick_add = quick_add_idea

    def update_idea(self, idea_id, data=None, **kwargs) -> dict:
        incoming = dict(data or {})
        incoming.update(kwargs)
        with self._lock:
            ideas = self._load("ideas", [])
            idea = next((i for i in ideas if i.get("id") == idea_id), None)
            if idea is None:
                raise FeedIdeasError("Idea not found.")
            merged = {**idea, **incoming}
            updated = self._normalise_idea(merged, source=idea.get("source", "manual"))
            idea.update(updated)
            idea["updated_at"] = _now_iso()
            self._save("ideas", ideas)
            return copy.deepcopy(idea)

    def delete_idea(self, idea_id) -> dict:
        with self._lock:
            ideas = self._load("ideas", [])
            idea = next((i for i in ideas if i.get("id") == idea_id), None)
            if idea is None:
                raise FeedIdeasError("Idea not found.")
            ideas.remove(idea)
            self._save("ideas", ideas)
            return {"deleted": True, "id": idea_id}

    def _idea_action(self, idea_id, action: str) -> dict:
        status = {"save": "saved", "dismiss": "dismissed",
                  "unsave": "new"}.get(action)
        if status is None:
            raise FeedIdeasError(f"Unknown idea action: {action}.")
        return self.update_idea(idea_id, status=status)

    def save_idea(self, idea_id) -> dict:
        return self._idea_action(idea_id, "save")

    def dismiss_idea(self, idea_id) -> dict:
        return self._idea_action(idea_id, "dismiss")

    def idea_action(self, idea_id, action) -> dict:
        return self._idea_action(idea_id, _clean(action, 20).lower())

    def more_like_this(self, idea_id, count=3, context=None) -> dict:
        """Generate fresh ideas in the same category/spirit as one idea."""
        base = self.get_idea(idea_id)
        count = max(1, min(int(count or 3), 10))
        ctx = self._gather_context(context)
        candidates = self._ai_ideas(ctx, count, base["category"],
                                    similar_to=base["title"])
        angles = [
            ("Smaller first version: {t}", "low",
             ["Cut it to the smallest version that still helps",
              "Do that version this week", "Decide whether to expand it"]),
            ("Do it with a partner: {t}", "medium",
             ["Pick one partner or client who benefits too",
              "Agree who does what", "Run it together and share the result"]),
            ("Turn it into content: {t}", "low",
             ["Write or film the story behind it",
              "Post it where your audience is",
              "Invite replies and follow up"]),
            ("Automate part of it: {t}", "medium",
             ["Find the most repetitive step",
              "Template or automate that step",
              "Run it once and measure the time saved"]),
        ]
        index = 0
        while len(candidates) < count and index < len(angles):
            template, effort, steps = angles[index]
            index += 1
            candidates.append(self._normalise_idea(
                {"title": template.format(t=base["title"]),
                 "why": f"Same direction as “{base['title']}”, "
                        "from a different angle.",
                 "category": base["category"], "effort": effort,
                 "impact": base["impact"], "steps": steps,
                 "based_on": base["id"]}, source="heuristic"))
        stored = self._store_ideas(candidates[:count])
        visible = [i for i in stored
                   if i.get("status") != "dismissed" and i["id"] != idea_id]
        return {"ideas": visible, "count": len(visible),
                "based_on": idea_id,
                "ai": any(i.get("ai") for i in visible)}

    def run_idea(self, idea_id, office_store=None) -> dict:
        """Turn an idea into a goal + one task per step.

        With an office store (``create_goal``/``create_task``) the
        records are created for real and the idea is marked running;
        without one, the same plan payload is returned unexecuted.
        """
        idea = self.get_idea(idea_id)
        plan = {
            "idea_id": idea["id"],
            "title": idea["title"],
            "goal": {"title": idea["title"],
                     "category": _GOAL_CATEGORY.get(idea["category"],
                                                    "Something else"),
                     "status_note": idea["why"],
                     "plan": "\n".join(f"{n}. {s}" for n, s in
                                       enumerate(idea["steps"], 1))},
            "tasks": [{"title": step,
                       "description": f"From idea: {idea['title']}",
                       "priority": "high" if idea["impact"] == "high"
                       else "normal"}
                      for step in idea["steps"]],
            "steps": list(idea["steps"]),
        }
        if office_store is None:
            return {"ok": True, "executed": False, "idea": idea,
                    "plan": plan, "goal": plan["goal"],
                    "tasks": plan["tasks"]}
        goal = office_store.create_goal(dict(plan["goal"]))
        tasks = []
        for task in plan["tasks"]:
            tasks.append(office_store.create_task(
                {**task, "goal_id": goal.get("id", "")}))
        run_result = {"goal_id": goal.get("id", ""),
                      "task_ids": [t.get("id", "") for t in tasks],
                      "ran_at": _now_iso()}
        updated = self.update_idea(idea_id, status="running")
        with self._lock:
            ideas = self._load("ideas", [])
            for record in ideas:
                if record.get("id") == idea_id:
                    record["run_result"] = run_result
            self._save("ideas", ideas)
        updated["run_result"] = run_result
        return {"ok": True, "executed": True, "idea": updated,
                "plan": plan, "goal": goal, "tasks": tasks,
                "run_result": run_result}

    def ideas_preview(self, limit=5) -> dict:
        ideas = self.list_ideas(limit=limit)
        all_ideas = self._load("ideas", [])
        categories = {}
        for idea in all_ideas:
            if idea.get("status") != "dismissed":
                categories[idea.get("category", "Something else")] = \
                    categories.get(idea.get("category", "Something else"), 0) + 1
        return {"ideas": ideas,
                "count": len([i for i in all_ideas
                              if i.get("status") != "dismissed"]),
                "saved_count": len([i for i in all_ideas
                                    if i.get("status") == "saved"]),
                "categories": categories}
