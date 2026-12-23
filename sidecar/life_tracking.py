"""LocalBotz Life Tracking & Analytics — local-first personal tracking.

Trackers (nutrition, water, habits, health, finance, sleep, workout,
custom), quick log by chat text, vision log from a photo, analytics
with charts data, correlations, AI insights and natural-language
questions over your own data.

Privacy: everything lives in a local SQLite file on this computer.
Health figures from photos or chat are estimates only — this is not
medical advice. Nothing is saved from chat/vision parsing until the
user confirms the proposal.
"""

import csv
import io
import json
import math
import re
import sqlite3
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

DISCLAIMER = ("Estimates only — not medical advice. Talk to a "
              "health professional for medical decisions.")

CATEGORIES = ("nutrition", "water", "habits", "health", "finance",
              "sleep", "workout", "custom")

SEED_TRACKERS = [
    {"id": "water", "name": "Water", "category": "water", "icon": "💧",
     "color": "#1D70A2", "unit": "ml", "goal_daily": 2500,
     "goal_direction": "at_least", "fields": []},
    {"id": "nutrition", "name": "Nutrition", "category": "nutrition",
     "icon": "🥗", "color": "#38A35A", "unit": "kcal",
     "goal_daily": 2000, "goal_direction": "at_most",
     "fields": [
         {"key": "protein_g", "label": "Protein", "type": "number",
          "unit": "g"},
         {"key": "carbs_g", "label": "Carbs", "type": "number",
          "unit": "g"},
         {"key": "fat_g", "label": "Fat", "type": "number", "unit": "g"},
         {"key": "food", "label": "Food", "type": "text", "unit": ""}]},
    {"id": "sleep", "name": "Sleep", "category": "sleep", "icon": "😴",
     "color": "#5B5BD6", "unit": "hours", "goal_daily": 8,
     "goal_direction": "at_least",
     "fields": [{"key": "quality", "label": "Quality (1-5)",
                 "type": "number", "unit": ""}]},
    {"id": "workout", "name": "Workout", "category": "workout",
     "icon": "🏋️", "color": "#E4572E", "unit": "minutes",
     "goal_daily": 30, "goal_direction": "at_least",
     "fields": [{"key": "activity", "label": "Activity",
                 "type": "text", "unit": ""},
                {"key": "calories_burned", "label": "Calories burned",
                 "type": "number", "unit": "kcal"}]},
    {"id": "finance", "name": "Spending", "category": "finance",
     "icon": "💸", "color": "#B8860B", "unit": "money",
     "goal_daily": None, "goal_direction": "at_most",
     "fields": [{"key": "category", "label": "Category",
                 "type": "choice", "unit": "",
                 "options": ["food", "fuel", "transport", "shopping",
                             "bills", "health", "fun", "other"]},
                {"key": "item", "label": "Item", "type": "text",
                 "unit": ""}]},
    {"id": "habits", "name": "Habits", "category": "habits",
     "icon": "✅", "color": "#2A9D8F", "unit": "times",
     "goal_daily": 1, "goal_direction": "at_least",
     "fields": [{"key": "habit", "label": "Habit", "type": "text",
                 "unit": ""}]},
    {"id": "weight", "name": "Weight", "category": "health",
     "icon": "⚖️", "color": "#7B5EA7", "unit": "kg",
     "goal_daily": None, "goal_direction": "at_most", "fields": []},
    {"id": "mood", "name": "Mood", "category": "health", "icon": "🙂",
     "color": "#F4A261", "unit": "score", "goal_daily": None,
     "goal_direction": "at_least",
     "fields": [{"key": "note_tag", "label": "Tag", "type": "text",
                 "unit": ""}]},
]

# Keyword rules for the offline quick-log parser. The hub model is
# tried first when available; these rules are the honest fallback and
# also validate/normalise model output.
_PARSE_RULES = [
    ("water", r"(\d+(?:\.\d+)?)\s*(ml|l|litres?|liters?|glasses?|cups?)?"
              r"\s*(?:of\s+)?water|water\s*(\d+(?:\.\d+)?)\s*(ml|l)?"),
    ("sleep", r"slept\s*(?:for\s*)?(\d+(?:\.\d+)?)\s*(h|hours?|hrs?)?|"
              r"sleep\s*(\d+(?:\.\d+)?)\s*(h|hours?)?"),
    ("workout", r"(?:ran|run|walked|walk|cycled|gym|workout|exercise|"
                r"swam|yoga)[^0-9]*(\d+(?:\.\d+)?)\s*(min|minutes?|h|hours?)?"),
    ("finance", r"spent\s*(?:rs\.?|pkr|aed|qar|\$|€|£)?\s*"
                r"(\d+(?:\.\d+)?)\s*(?:on|for)?\s*([a-z ]*)"),
    ("weight", r"weight\s*(?:is\s*)?(\d+(?:\.\d+)?)\s*(kg|lbs?)?"),
    ("nutrition", r"(\d+(?:\.\d+)?)\s*(kcal|calories?|cal)\b"),
]

_FINANCE_CATEGORIES = {
    "fuel": "fuel", "petrol": "fuel", "diesel": "fuel",
    "food": "food", "lunch": "food", "dinner": "food",
    "groceries": "food", "coffee": "food", "restaurant": "food",
    "taxi": "transport", "bus": "transport", "metro": "transport",
    "transport": "transport", "bill": "bills", "electricity": "bills",
    "rent": "bills", "medicine": "health", "doctor": "health",
    "movie": "fun", "game": "fun", "clothes": "shopping",
    "shopping": "shopping",
}


class TrackError(Exception):
    pass


def _today():
    return date.today().isoformat()


def _valid_date(value):
    try:
        return date.fromisoformat(str(value)[:10]).isoformat()
    except Exception:
        raise TrackError(f"Bad date: {value!r}. Use YYYY-MM-DD.")


def pearson(xs, ys):
    """Pearson correlation; None when undefined (<3 points / flat)."""
    n = min(len(xs), len(ys))
    if n < 3:
        return None
    xs, ys = xs[:n], ys[:n]
    mx, my = sum(xs) / n, sum(ys) / n
    num = sum((x - mx) * (y - my) for x, y in zip(xs, ys))
    den = math.sqrt(sum((x - mx) ** 2 for x in xs) *
                    sum((y - my) ** 2 for y in ys))
    if den == 0:
        return None
    return round(num / den, 3)


def parse_quick_text(text):
    """Offline rule parser -> proposal dict or None."""
    t = (text or "").strip().lower()
    if not t:
        return None
    for tracker_id, pattern in _PARSE_RULES:
        m = re.search(pattern, t)
        if not m:
            continue
        groups = [g for g in m.groups() if g]
        if not groups:
            continue
        try:
            value = float(groups[0])
        except ValueError:
            continue
        fields, note = {}, text.strip()
        if tracker_id == "water":
            unit = groups[1] if len(groups) > 1 else "ml"
            if unit in ("l", "litre", "litres", "liter", "liters"):
                value *= 1000
            elif unit in ("glass", "glasses", "cup", "cups"):
                value *= 250
        elif tracker_id == "workout":
            unit = groups[1] if len(groups) > 1 else "min"
            if unit.startswith("h"):
                value *= 60
            act = re.search(r"(ran|run|walked|walk|cycled|gym|workout|"
                            r"exercise|swam|yoga)", t)
            if act:
                fields["activity"] = act.group(1)
        elif tracker_id == "finance":
            item = (groups[1].strip() if len(groups) > 1 else "")
            fields["item"] = item
            fields["category"] = "other"
            for word, cat in _FINANCE_CATEGORIES.items():
                if word in item or word in t:
                    fields["category"] = cat
                    break
        elif tracker_id == "weight":
            if len(groups) > 1 and groups[1].startswith("lb"):
                value = round(value * 0.453592, 1)
        return {"tracker_id": tracker_id, "value": value,
                "fields": fields, "note": note, "date": _today(),
                "confidence": 0.75, "source": "rules",
                "needs_confirm": True, "raw_text": text.strip()}
    # Habit check-in: "did meditation", "read 20 pages" style.
    m = re.search(r"^(?:did|done|finished|completed)\s+(.+)$", t)
    if m:
        return {"tracker_id": "habits", "value": 1,
                "fields": {"habit": m.group(1).strip()},
                "note": text.strip(), "date": _today(),
                "confidence": 0.6, "source": "rules",
                "needs_confirm": True, "raw_text": text.strip()}
    return None


class LifeTrackingStore:
    def __init__(self, data_dir, sidecar=None, chat_fn=None,
                 vision_fn=None):
        self.data_dir = Path(data_dir)
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self.vision_fn = vision_fn
        self.db_path = self.data_dir / "life-tracking" / "track.db"
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_db()
        self._seed()

    # -- db ---------------------------------------------------------
    def _conn(self):
        conn = sqlite3.connect(self.db_path, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        return conn

    def _init_db(self):
        with self._conn() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS trackers(
              id TEXT PRIMARY KEY, name TEXT, category TEXT, icon TEXT,
              color TEXT, unit TEXT, goal_daily REAL,
              goal_direction TEXT, fields TEXT, active INTEGER DEFAULT 1,
              builtin INTEGER DEFAULT 0, created_at TEXT);
            CREATE TABLE IF NOT EXISTS entries(
              id TEXT PRIMARY KEY, tracker_id TEXT, date TEXT,
              time TEXT, value REAL, fields TEXT, note TEXT,
              source TEXT, created_at TEXT);
            CREATE INDEX IF NOT EXISTS idx_entries_date
              ON entries(date);
            CREATE INDEX IF NOT EXISTS idx_entries_tracker
              ON entries(tracker_id, date);
            """)

    def _seed(self):
        with self._conn() as c:
            for t in SEED_TRACKERS:
                c.execute(
                    "INSERT OR IGNORE INTO trackers VALUES "
                    "(?,?,?,?,?,?,?,?,?,1,1,?)",
                    (t["id"], t["name"], t["category"], t["icon"],
                     t["color"], t["unit"], t["goal_daily"],
                     t["goal_direction"], json.dumps(t["fields"]),
                     datetime.now().isoformat(timespec="seconds")))

    @staticmethod
    def _tracker_row(row, streak=0, today_total=0):
        d = dict(row)
        d["fields"] = json.loads(d.get("fields") or "[]")
        d["active"] = bool(d["active"])
        d["builtin"] = bool(d["builtin"])
        d["streak"] = streak
        d["today_total"] = today_total
        return d

    @staticmethod
    def _entry_row(row):
        d = dict(row)
        d["fields"] = json.loads(d.get("fields") or "{}")
        return d

    # -- trackers ---------------------------------------------------
    def list_trackers(self, on_date=None):
        on_date = on_date or _today()
        with self._conn() as c:
            rows = c.execute(
                "SELECT * FROM trackers WHERE active=1 "
                "ORDER BY builtin DESC, name").fetchall()
        out = []
        for r in rows:
            out.append(self._tracker_row(
                r, streak=self.streak(r["id"], on_date),
                today_total=self.day_total(r["id"], on_date)))
        return out

    def get_tracker(self, tracker_id):
        with self._conn() as c:
            row = c.execute("SELECT * FROM trackers WHERE id=?",
                            (tracker_id,)).fetchone()
        if not row:
            raise TrackError(f"No tracker called {tracker_id!r}.")
        return self._tracker_row(row)

    @staticmethod
    def _clean_fields(fields):
        clean = []
        for f in fields or []:
            if isinstance(f, str):
                f = {"key": re.sub(r"[^a-z0-9_]", "_", f.lower()),
                     "label": f, "type": "text", "unit": ""}
            key = re.sub(r"[^a-z0-9_]", "_",
                         str(f.get("key") or f.get("label") or "")
                         .lower()).strip("_")
            if not key:
                continue
            clean.append({
                "key": key, "label": str(f.get("label") or key),
                "type": f.get("type") if f.get("type") in
                ("number", "text", "choice") else "text",
                "unit": str(f.get("unit") or ""),
                **({"options": [str(o) for o in f["options"]]}
                   if f.get("options") else {})})
        return clean[:12]

    def create_tracker(self, data):
        name = str(data.get("name") or "").strip()
        if not name:
            raise TrackError("Tracker needs a name.")
        category = data.get("category") or "custom"
        if category not in CATEGORIES:
            category = "custom"
        tid = re.sub(r"[^a-z0-9_]", "_", name.lower()).strip("_") \
            or uuid.uuid4().hex[:8]
        with self._conn() as c:
            if c.execute("SELECT 1 FROM trackers WHERE id=?",
                         (tid,)).fetchone():
                tid = f"{tid}_{uuid.uuid4().hex[:4]}"
            goal = data.get("goal_daily")
            c.execute(
                "INSERT INTO trackers VALUES (?,?,?,?,?,?,?,?,?,1,0,?)",
                (tid, name, category, data.get("icon") or "📌",
                 data.get("color") or "#1D70A2",
                 str(data.get("unit") or "times"),
                 float(goal) if goal not in (None, "") else None,
                 data.get("goal_direction")
                 if data.get("goal_direction") in
                 ("at_least", "at_most") else "at_least",
                 json.dumps(self._clean_fields(data.get("fields"))),
                 datetime.now().isoformat(timespec="seconds")))
        return self.get_tracker(tid)

    def update_tracker(self, data):
        tid = data.get("id")
        cur = self.get_tracker(tid)
        merged = {**cur, **{k: v for k, v in data.items()
                             if v is not None and k != "id"}}
        with self._conn() as c:
            c.execute(
                "UPDATE trackers SET name=?, category=?, icon=?, "
                "color=?, unit=?, goal_daily=?, goal_direction=?, "
                "fields=?, active=? WHERE id=?",
                (merged["name"], merged["category"], merged["icon"],
                 merged["color"], merged["unit"], merged["goal_daily"],
                 merged["goal_direction"],
                 json.dumps(self._clean_fields(merged["fields"])),
                 1 if merged.get("active", True) else 0, tid))
        return self.get_tracker(tid)

    def delete_tracker(self, tracker_id, delete_entries=False):
        tracker = self.get_tracker(tracker_id)
        if tracker["builtin"] and not delete_entries:
            # Built-ins deactivate so history is never lost silently.
            with self._conn() as c:
                c.execute("UPDATE trackers SET active=0 WHERE id=?",
                          (tracker_id,))
            return {"ok": True, "deactivated": True}
        with self._conn() as c:
            c.execute("DELETE FROM entries WHERE tracker_id=?",
                      (tracker_id,))
            c.execute("DELETE FROM trackers WHERE id=?", (tracker_id,))
        return {"ok": True, "deleted": True}

    # -- entries ----------------------------------------------------
    def log(self, tracker_id, value, fields=None, note="",
            on_date=None, source="manual", time=None):
        self.get_tracker(tracker_id)
        try:
            value = float(value)
        except (TypeError, ValueError):
            raise TrackError("Value must be a number.")
        entry = {
            "id": uuid.uuid4().hex[:12], "tracker_id": tracker_id,
            "date": _valid_date(on_date or _today()),
            "time": time or datetime.now().strftime("%H:%M"),
            "value": value, "fields": fields or {},
            "note": str(note or ""), "source": source,
            "created_at": datetime.now().isoformat(timespec="seconds")}
        with self._conn() as c:
            c.execute("INSERT INTO entries VALUES (?,?,?,?,?,?,?,?,?)",
                      (entry["id"], tracker_id, entry["date"],
                       entry["time"], value,
                       json.dumps(entry["fields"]), entry["note"],
                       source, entry["created_at"]))
        return entry

    def entries(self, tracker_id=None, date_from=None, date_to=None,
                limit=200):
        sql = "SELECT * FROM entries WHERE 1=1"
        args = []
        if tracker_id:
            sql += " AND tracker_id=?"; args.append(tracker_id)
        if date_from:
            sql += " AND date>=?"; args.append(_valid_date(date_from))
        if date_to:
            sql += " AND date<=?"; args.append(_valid_date(date_to))
        sql += " ORDER BY date DESC, time DESC LIMIT ?"
        args.append(max(1, min(int(limit or 200), 1000)))
        with self._conn() as c:
            return [self._entry_row(r)
                    for r in c.execute(sql, args).fetchall()]

    def update_entry(self, data):
        eid = data.get("id")
        with self._conn() as c:
            row = c.execute("SELECT * FROM entries WHERE id=?",
                            (eid,)).fetchone()
            if not row:
                raise TrackError("Entry not found.")
            cur = self._entry_row(row)
            cur.update({k: v for k, v in data.items()
                        if k in ("value", "fields", "note", "date",
                                 "time") and v is not None})
            cur["date"] = _valid_date(cur["date"])
            cur["value"] = float(cur["value"])
            c.execute("UPDATE entries SET date=?, time=?, value=?, "
                      "fields=?, note=? WHERE id=?",
                      (cur["date"], cur["time"], cur["value"],
                       json.dumps(cur["fields"]), cur["note"], eid))
        return cur

    def delete_entry(self, entry_id):
        with self._conn() as c:
            cur = c.execute("DELETE FROM entries WHERE id=?",
                            (entry_id,))
        if cur.rowcount == 0:
            raise TrackError("Entry not found.")
        return {"ok": True}

    def day_total(self, tracker_id, on_date):
        with self._conn() as c:
            row = c.execute(
                "SELECT COALESCE(SUM(value),0) s FROM entries "
                "WHERE tracker_id=? AND date=?",
                (tracker_id, on_date)).fetchone()
        return row["s"]

    def streak(self, tracker_id, on_date=None):
        """Consecutive days with at least one entry, ending today
        (or yesterday, so an unlogged morning keeps the streak)."""
        end = date.fromisoformat(on_date or _today())
        with self._conn() as c:
            days = {r["date"] for r in c.execute(
                "SELECT DISTINCT date FROM entries WHERE tracker_id=?",
                (tracker_id,)).fetchall()}
        if end.isoformat() not in days:
            end -= timedelta(days=1)
        count = 0
        while end.isoformat() in days:
            count += 1
            end -= timedelta(days=1)
        return count

    # -- dashboard / feed -------------------------------------------
    def dashboard(self, on_date=None):
        on_date = _valid_date(on_date or _today())
        trackers = self.list_trackers(on_date)
        today = {}
        for t in trackers:
            total = t["today_total"]
            goal = t["goal_daily"]
            pct = round(100 * total / goal, 1) if goal else None
            met = bool(goal and (
                total >= goal if t["goal_direction"] == "at_least"
                else total <= goal))
            today[t["id"]] = {"total": total, "goal": goal,
                              "goal_pct": pct, "met": met,
                              "streak": t["streak"],
                              "count": len(self.entries(
                                  t["id"], on_date, on_date))}
        return {"date": on_date, "disclaimer": DISCLAIMER,
                "trackers": trackers, "today": today,
                "entries": self.entries(date_from=on_date,
                                        date_to=on_date),
                "feed_card": self.feed_card(on_date)}

    def feed_card(self, on_date=None):
        on_date = on_date or _today()
        lines = []
        for t in self.list_trackers(on_date):
            if t["today_total"]:
                goal = (f" / {t['goal_daily']:g} {t['unit']}"
                        if t["goal_daily"] else f" {t['unit']}")
                lines.append(f"{t['icon']} {t['name']}: "
                             f"{t['today_total']:g}{goal}"
                             + (f" · {t['streak']}-day streak"
                                if t["streak"] > 1 else ""))
        return {"title": "Life tracking today",
                "lines": lines or ["Nothing logged yet today — "
                                   "try “drank 500ml water”."]}

    # -- quick log / vision -----------------------------------------
    def _ai_chat(self, messages):
        if self.chat_fn:
            return self.chat_fn(messages)
        if self.sidecar is None:
            raise TrackError("No model configured.")
        # Service model > Flash (classification task override);
        # off -> raise so the offline rule parser fallback runs.
        import service_models
        result = service_models.chat_for_task(
            self.sidecar, "classification", messages)
        if result is None:
            raise TrackError("Classification model is off.")
        return result["text"]

    def quick_parse(self, text):
        text = str(text or "").strip()
        if not text:
            raise TrackError("Type what you did, e.g. "
                             "“drank 500ml water”.")
        # Hub model first (strict JSON), rules as fallback.
        try:
            names = ", ".join(t["id"] for t in self.list_trackers())
            raw = self._ai_chat([
                {"role": "system", "content":
                 "Extract one life-tracking entry as JSON only: "
                 '{"tracker_id": one of [' + names + '], "value": '
                 'number, "fields": {}, "note": string}. '
                 "No other text."},
                {"role": "user", "content": text}])
            data = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
            tracker = self.get_tracker(data["tracker_id"])
            return {"tracker_id": tracker["id"],
                    "tracker_name": tracker["name"],
                    "value": float(data["value"]),
                    "fields": data.get("fields") or {},
                    "note": data.get("note") or text,
                    "date": _today(), "confidence": 0.85,
                    "source": "ai", "needs_confirm": True,
                    "raw_text": text}
        except Exception:
            proposal = parse_quick_text(text)
            if not proposal:
                raise TrackError(
                    "I could not understand that yet. Try “drank "
                    "500ml water”, “slept 7 hours” or “spent 200 "
                    "on fuel”, or log it manually.")
            proposal["tracker_name"] = self.get_tracker(
                proposal["tracker_id"])["name"]
            return proposal

    def quick_confirm(self, proposal, confirmed=False):
        if not confirmed:
            raise TrackError("Please confirm the entry before saving.")
        if not proposal or not proposal.get("tracker_id"):
            raise TrackError("Nothing to save — parse a log first.")
        return self.log(
            proposal["tracker_id"], proposal["value"],
            fields=proposal.get("fields") or {},
            note=proposal.get("note") or "",
            on_date=proposal.get("date") or _today(),
            source=proposal.get("source") or "chat")

    def vision_parse(self, image_base64, mime="image/jpeg", hint=""):
        if not image_base64:
            raise TrackError("Upload a food or activity photo first.")
        if len(image_base64) > 8_000_000:
            raise TrackError("Image is too large (max about 6 MB).")
        prompt = ("Estimate what is in this photo for life tracking. "
                  "Reply JSON only: {\"tracker_id\": \"nutrition\" or "
                  "\"workout\", \"value\": calories or minutes, "
                  "\"fields\": {\"food\": name, \"protein_g\": n, "
                  "\"carbs_g\": n, \"fat_g\": n} or {\"activity\": "
                  "name}, \"note\": short description, \"confidence\": "
                  "0-1}. Estimates only." +
                  (f" Hint: {hint}" if hint else ""))
        try:
            if self.vision_fn:
                raw = self.vision_fn(image_base64, mime, prompt)
            else:
                raw = self._ai_chat([{"role": "user", "content": [
                    {"type": "text", "text": prompt},
                    {"type": "image_url", "image_url": {
                        "url": f"data:{mime};base64,{image_base64}"}}]}])
            data = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
        except TrackError:
            raise
        except Exception as exc:
            raise TrackError(
                "Vision model is not available. Add a vision-capable "
                f"provider key in Hub, or log manually. ({exc})")
        tracker = self.get_tracker(data.get("tracker_id")
                                   or "nutrition")
        fields = data.get("fields") or {}
        estimates = {k: fields.get(k) for k in
                     ("protein_g", "carbs_g", "fat_g")
                     if fields.get(k) is not None}
        if tracker["id"] == "nutrition":
            estimates["calories"] = data.get("value")
        return {"tracker_id": tracker["id"],
                "tracker_name": tracker["name"],
                "value": float(data.get("value") or 0),
                "fields": fields, "note": data.get("note") or "",
                "date": _today(),
                "confidence": float(data.get("confidence") or 0.5),
                "source": "vision", "needs_confirm": True,
                "labelled_estimate": True, "estimates": estimates,
                "disclaimer": DISCLAIMER}

    # -- analytics ----------------------------------------------------
    def daily_series(self, tracker_id, days=30, end=None):
        end_d = date.fromisoformat(end or _today())
        start = end_d - timedelta(days=days - 1)
        with self._conn() as c:
            rows = c.execute(
                "SELECT date, SUM(value) total, COUNT(*) n FROM "
                "entries WHERE tracker_id=? AND date>=? AND date<=? "
                "GROUP BY date", (tracker_id, start.isoformat(),
                                  end_d.isoformat())).fetchall()
        by_day = {r["date"]: (r["total"], r["n"]) for r in rows}
        series = []
        for i in range(days):
            d = (start + timedelta(days=i)).isoformat()
            total, n = by_day.get(d, (0, 0))
            series.append({"date": d, "total": total, "count": n})
        return series

    def breakdown(self, tracker_id, days=30):
        """Pie-chart data: totals by first choice/text field value."""
        tracker = self.get_tracker(tracker_id)
        key = next((f["key"] for f in tracker["fields"]
                    if f["type"] in ("choice", "text")), None)
        since = (date.today() - timedelta(days=days - 1)).isoformat()
        totals = {}
        for e in self.entries(tracker_id, since, _today(), limit=1000):
            label = str(e["fields"].get(key) or "other") if key \
                else tracker["name"]
            bucket = totals.setdefault(label, {"label": label,
                                               "total": 0, "count": 0})
            bucket["total"] += e["value"]
            bucket["count"] += 1
        return sorted(totals.values(), key=lambda b: -b["total"])

    def analytics(self, days=30):
        days = max(1, min(int(days or 30), 365))
        series, totals, breakdowns = {}, {}, {}
        for t in self.list_trackers():
            s = self.daily_series(t["id"], days)
            series[t["id"]] = s
            logged = [p for p in s if p["count"]]
            vals = [p["total"] for p in logged]
            totals[t["id"]] = {
                "sum": round(sum(vals), 2),
                "avg": round(sum(vals) / len(vals), 2) if vals else 0,
                "min": min(vals) if vals else 0,
                "max": max(vals) if vals else 0,
                "count": sum(p["count"] for p in s),
                "days_logged": len(logged), "streak": t["streak"],
                "best_day": max(logged, key=lambda p: p["total"])
                ["date"] if logged else None,
                "unit": t["unit"], "name": t["name"]}
            breakdowns[t["id"]] = self.breakdown(t["id"], days)
        correlations = []
        ids = [t["id"] for t in self.list_trackers()]
        names = {t["id"]: t["name"] for t in self.list_trackers()}
        for i, a in enumerate(ids):
            for b in ids[i + 1:]:
                pairs = [(x["total"], y["total"]) for x, y in
                         zip(series[a], series[b])
                         if x["count"] and y["count"]]
                r = pearson([p[0] for p in pairs],
                            [p[1] for p in pairs])
                if r is not None and abs(r) >= 0.3:
                    correlations.append({
                        "a": a, "b": b, "a_name": names[a],
                        "b_name": names[b], "r": r, "n": len(pairs),
                        "note": ("move together" if r > 0 else
                                 "move opposite") +
                        f" over {len(pairs)} shared days "
                        "(correlation, not causation)"})
        correlations.sort(key=lambda c: -abs(c["r"]))
        return {"days": days, "series": series, "totals": totals,
                "breakdowns": breakdowns,
                "correlations": correlations[:8],
                "insights": self.insights(days, totals, correlations)}

    def insights(self, days=30, totals=None, correlations=None):
        if totals is None:
            data = self.analytics(days)
            return data["insights"]
        out = []
        for tid, t in totals.items():
            if t["days_logged"] >= 3:
                out.append(f"{t['name']}: average {t['avg']:g} "
                           f"{t['unit']} on {t['days_logged']} logged "
                           f"days, best {t['max']:g} {t['unit']}.")
            if t["streak"] >= 3:
                out.append(f"🔥 {t['name']} streak: {t['streak']} "
                           "days — keep it going.")
        for c in (correlations or [])[:3]:
            out.append(f"{c['a_name']} and {c['b_name']} {c['note']} "
                       f"(r={c['r']}).")
        if not out:
            out.append("Log a few days and insights will appear here.")
        return out

    def ai_insights(self, days=30):
        data = self.analytics(days)
        try:
            raw = self._ai_chat([
                {"role": "system", "content":
                 "Give 3-5 short, kind improvement suggestions from "
                 "this life-tracking summary. No medical diagnosis. "
                 "One suggestion per line."},
                {"role": "user", "content": json.dumps(
                    {"totals": data["totals"],
                     "correlations": data["correlations"]})}])
            lines = [ln.strip(" -•") for ln in raw.splitlines()
                     if ln.strip()]
            if lines:
                return {"insights": lines[:6], "ai_used": True}
        except Exception:
            pass
        return {"insights": data["insights"], "ai_used": False}

    # -- natural-language questions (safe, validated) ----------------
    _METRICS = ("sum", "avg", "count", "max", "min")
    _GROUP_BY = ("day", "week", "month", "category", "none")

    def validate_query(self, spec):
        if not isinstance(spec, dict):
            raise TrackError("Question could not be understood.")
        if any(k in spec for k in ("sql", "query_sql", "raw")):
            raise TrackError("Raw SQL is not allowed.")
        tracker = self.get_tracker(spec.get("tracker_id") or "")
        metric = spec.get("metric") or "sum"
        group_by = spec.get("group_by") or "day"
        if metric not in self._METRICS:
            raise TrackError(f"Unknown metric {metric!r}.")
        if group_by not in self._GROUP_BY:
            raise TrackError(f"Unknown grouping {group_by!r}.")
        date_to = _valid_date(spec.get("to") or _today())
        date_from = _valid_date(spec.get("from") or
                                (date.today() -
                                 timedelta(days=29)).isoformat())
        if date_from > date_to:
            raise TrackError("Start date is after end date.")
        return {"tracker_id": tracker["id"], "metric": metric,
                "group_by": group_by, "from": date_from,
                "to": date_to,
                "category": str(spec["category"])[:60]
                if spec.get("category") else None}

    def run_query(self, spec):
        """Parameterized SQL built only from validated enums."""
        q = self.validate_query(spec)
        agg = {"sum": "SUM(value)", "avg": "AVG(value)",
               "count": "COUNT(*)", "max": "MAX(value)",
               "min": "MIN(value)"}[q["metric"]]
        if q["group_by"] == "category":
            # Category lives in fields JSON; aggregate in Python
            # over parameterized rows (no model SQL ever runs).
            rows = self.entries(q["tracker_id"], q["from"], q["to"],
                                limit=1000)
            tracker = self.get_tracker(q["tracker_id"])
            key = next((f["key"] for f in tracker["fields"]
                        if f["type"] in ("choice", "text")), None)
            buckets = {}
            for e in rows:
                label = str(e["fields"].get(key) or "other") \
                    if key else tracker["name"]
                if q["category"] and label != q["category"]:
                    continue
                buckets.setdefault(label, []).append(e["value"])
            out = []
            for label, vals in sorted(buckets.items()):
                value = {"sum": sum(vals), "count": len(vals),
                         "avg": sum(vals) / len(vals),
                         "max": max(vals), "min": min(vals)}[q["metric"]]
                out.append({"label": label, "value": round(value, 2),
                            "count": len(vals)})
            return {"query": q, "rows": out}
        label_expr = {"day": "date",
                      "week": "strftime('%Y-W%W', date)",
                      "month": "strftime('%Y-%m', date)",
                      "none": "'total'"}[q["group_by"]]
        sql = (f"SELECT {label_expr} label, {agg} value, COUNT(*) n "
               "FROM entries WHERE tracker_id=? AND date>=? "
               "AND date<=? GROUP BY label ORDER BY label")
        with self._conn() as c:
            rows = c.execute(sql, (q["tracker_id"], q["from"],
                                   q["to"])).fetchall()
        return {"query": q, "rows": [
            {"label": r["label"], "value": round(r["value"] or 0, 2),
             "count": r["n"]} for r in rows]}

    def ask(self, question):
        question = str(question or "").strip()
        if not question:
            raise TrackError("Ask a question about your data.")
        spec, ai_used = None, False
        try:
            names = ", ".join(t["id"] for t in self.list_trackers())
            raw = self._ai_chat([
                {"role": "system", "content":
                 "Turn the question into JSON only: {\"tracker_id\": "
                 "one of [" + names + "], \"metric\": sum|avg|count|"
                 "max|min, \"group_by\": day|week|month|category|"
                 "none, \"from\": \"YYYY-MM-DD\", \"to\": "
                 "\"YYYY-MM-DD\"}. Today is " + _today() + "."},
                {"role": "user", "content": question}])
            spec = json.loads(re.search(r"\{.*\}", raw, re.S).group(0))
            ai_used = True
        except Exception:
            spec = self._local_question_spec(question)
        result = self.run_query(spec)
        tracker = self.get_tracker(result["query"]["tracker_id"])
        total = sum(r["value"] for r in result["rows"]) \
            if result["query"]["metric"] in ("sum", "count") else None
        answer = (f"{tracker['name']} {result['query']['metric']} "
                  f"from {result['query']['from']} to "
                  f"{result['query']['to']}: " +
                  (f"{total:g} {tracker['unit']} total across "
                   f"{len(result['rows'])} group(s)."
                   if total is not None else
                   f"{len(result['rows'])} group(s) below."))
        return {"answer": answer, "ai_used": ai_used, **result}

    def _local_question_spec(self, question):
        q = question.lower()
        tracker_id = next(
            (t["id"] for t in self.list_trackers()
             if t["id"] in q or t["name"].lower() in q), None)
        aliases = {"spend": "finance", "spent": "finance",
                   "money": "finance", "drink": "water",
                   "ate": "nutrition", "eat": "nutrition",
                   "calorie": "nutrition", "slept": "sleep",
                   "exercise": "workout", "ran": "workout"}
        if not tracker_id:
            tracker_id = next((v for k, v in aliases.items()
                               if k in q), "water")
        metric = ("avg" if "average" in q or "avg" in q else
                  "count" if "how many times" in q else
                  "max" if "most" in q or "best" in q else "sum")
        group_by = ("category" if "categor" in q or
                    "breakdown" in q else
                    "week" if "week" in q else
                    "month" if "month" in q else "day")
        days = 7 if "week" in q else 30
        return {"tracker_id": tracker_id, "metric": metric,
                "group_by": group_by,
                "from": (date.today() -
                         timedelta(days=days - 1)).isoformat(),
                "to": _today()}

    # -- CSV / privacy -------------------------------------------------
    def export_csv(self):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(["date", "time", "tracker_id", "value",
                         "fields", "note", "source"])
        for e in reversed(self.entries(limit=1000)):
            writer.writerow([e["date"], e["time"], e["tracker_id"],
                             e["value"], json.dumps(e["fields"]),
                             e["note"], e["source"]])
        return {"filename": "localbotz-life-tracking.csv",
                "csv": buf.getvalue()}

    def import_csv(self, text):
        imported, skipped, errors = 0, 0, []
        reader = csv.DictReader(io.StringIO(text or ""))
        if not reader.fieldnames or "tracker_id" not in \
                reader.fieldnames:
            raise TrackError("CSV needs columns: date, tracker_id, "
                             "value (fields/note optional).")
        for i, row in enumerate(reader, start=2):
            try:
                fields = json.loads(row.get("fields") or "{}")
                self.log(row["tracker_id"].strip(),
                         float(row["value"]), fields=fields,
                         note=row.get("note") or "",
                         on_date=row.get("date") or _today(),
                         source="import")
                imported += 1
            except Exception as exc:
                skipped += 1
                errors.append(f"Line {i}: {exc}")
        return {"imported": imported, "skipped": skipped,
                "errors": errors[:10]}

    def delete_all(self, confirm=""):
        if confirm != "DELETE":
            raise TrackError("Type DELETE to confirm removing all "
                             "life-tracking data.")
        with self._conn() as c:
            c.execute("DELETE FROM entries")
            c.execute("DELETE FROM trackers WHERE builtin=0")
            c.execute("UPDATE trackers SET active=1 WHERE builtin=1")
        return {"ok": True}

    # -- goals / reminders integration --------------------------------
    def create_reminder(self, tracker_id, time="09:00", title=None):
        tracker = self.get_tracker(tracker_id)
        title = title or f"Log your {tracker['name'].lower()}"
        note = "Reminder saved in Life Tracking."
        reminder = {"title": title, "time": time,
                    "tracker_id": tracker_id}
        if self.sidecar is not None:
            try:
                store = self.sidecar.reminders_store()
                when = f"{_today()}T{time}:00"
                reminder = store.create({
                    "title": title, "remind_at": when,
                    "repeat": "daily",
                    "note": f"Life tracking: {tracker['name']}"})
                note = "Daily reminder created in Office Reminders."
            except Exception as exc:
                note = f"Could not create Office reminder: {exc}"
        return {"reminder": reminder, "note": note}

    def link_goal(self, tracker_id, title=None, target=None,
                  on_date=None):
        tracker = self.get_tracker(tracker_id)
        title = title or (f"{tracker['name']} goal"
                          + (f": {target:g} {tracker['unit']}"
                             if target else ""))
        note = "Goal noted in Life Tracking."
        goal = {"title": title, "tracker_id": tracker_id,
                "target": target, "date": on_date}
        if self.sidecar is not None:
            try:
                store = self.sidecar.office_store()
                goal = store.create_goal({
                    "title": title, "category": "Productivity",
                    "due_date": on_date,
                    "status_note":
                        f"Linked life tracker: {tracker['name']}"})
                note = "Goal created in Office Goals."
            except Exception as exc:
                note = f"Could not create Office goal: {exc}"
        return {"goal": goal, "note": note}

    # -- MCP ------------------------------------------------------------
    def mcp(self, tool, args):
        args = args or {}
        if tool == "track_log":
            # MCP logs still need explicit confirm=true from the user.
            if not args.get("confirmed"):
                proposal = self.quick_parse(args.get("text") or "")
                return {"needs_confirm": True, "proposal": proposal,
                        "note": "Ask the user to confirm, then call "
                                "track_log with confirmed=true and "
                                "the proposal."}
            proposal = args.get("proposal") or self.quick_parse(
                args.get("text") or "")
            return {"entry": self.quick_confirm(proposal, True)}
        if tool == "track_query":
            if args.get("question"):
                return self.ask(args["question"])
            return self.run_query(args)
        raise TrackError(f"Unknown track tool {tool!r}.")
