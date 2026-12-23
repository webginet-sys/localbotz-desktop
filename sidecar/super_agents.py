"""Super-Agents — onboarding, expertise, lessons, channels, briefs,
proactive proposals, co-written Pages, a cited Resource Library and
extra team modes (iterative / debate).

Original Webginet Team implementation for LocalBotz. Builds on AI
Employees (employees.py) and Team Chat (multiagent.py: parallel /
review / relay / commander); this module adds what those lack without
editing them. Models are reached only through the hub's official
provider APIs / local models via an injectable ``chat_fn`` — never
consumer chat accounts. Channel bot tokens are user-entered official
bot credentials handed straight to the secret store; they are never
stored in state files and never returned by any method here.

Safety defaults: proactive task proposals wait for approval (auto-
assign is opt-in only), channel replies respect per-channel speak-up
rules and permissions, and every model use has a deterministic
fallback so the feature still works offline / without a hub key.
"""

from __future__ import annotations

import base64
import copy
import difflib
import hashlib
import hmac
import json
import math
import os
import re
import threading
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path

PLATFORMS = ("discord", "slack", "telegram", "whatsapp", "line",
             "feishu")
TEAM_MODES = ("sequential", "parallel", "iterative", "debate")
OUTCOMES = ("accepted", "corrected", "rejected")
_OUTCOME_POINTS = {"accepted": 1.0, "corrected": 0.25, "rejected": -1.0}
DECAY_HALF_LIFE_DAYS = 90.0
MAX_SOURCE_BYTES = 200 * 1024
_SOURCE_EXTS = {".md", ".txt", ".json", ".csv", ".rst"}
_SECRET_FIELDS = ("bot_token", "signing_secret", "webhook_secret")
_HANDLE_RE = re.compile(r"^[a-z][a-z0-9_-]{1,63}$")
_WORD_RE = re.compile(r"[a-z0-9][a-z0-9_-]{2,}")
_STOP = {"the", "and", "for", "with", "that", "this", "from", "are",
         "was", "were", "will", "have", "has", "not", "but", "you",
         "your", "our", "their", "they", "them", "then", "than",
         "into", "over", "under", "about", "what", "when", "where"}

# Official bot API shapes (docs URLs are shown in the UI so users
# create their own bot app and paste its token — nothing is pooled).
PLATFORM_INFO = {
    "discord": {
        "label": "Discord",
        "docs": "https://discord.com/developers/docs/intro",
        "token_hint": "Bot token from your Discord application",
        "signature": "Discord signs interactions with Ed25519 (app "
                     "public key). Python's standard library cannot "
                     "verify Ed25519, so set a shared webhook secret "
                     "and send it as X-LocalBotz-Secret from your "
                     "relay, or verify Ed25519 in your relay.",
    },
    "slack": {
        "label": "Slack",
        "docs": "https://api.slack.com/apps",
        "token_hint": "Bot User OAuth token (xoxb-...) + signing secret",
        "signature": "Verified: v0 HMAC-SHA256 over "
                     "'v0:{timestamp}:{raw body}' with the signing "
                     "secret (X-Slack-Signature).",
    },
    "telegram": {
        "label": "Telegram",
        "docs": "https://core.telegram.org/bots/api",
        "token_hint": "Bot token from @BotFather + your webhook secret",
        "signature": "Verified: X-Telegram-Bot-Api-Secret-Token must "
                     "equal the secret you set with setWebhook.",
    },
    "whatsapp": {
        "label": "WhatsApp Business",
        "docs": "https://developers.facebook.com/docs/whatsapp/cloud-api",
        "token_hint": "Cloud API access token + phone number ID + "
                      "app secret",
        "signature": "Verified: X-Hub-Signature-256 HMAC-SHA256 with "
                     "the Meta app secret.",
    },
    "line": {
        "label": "LINE",
        "docs": "https://developers.line.biz/en/docs/messaging-api/",
        "token_hint": "Channel access token + channel secret",
        "signature": "Verified: X-Line-Signature is base64 "
                     "HMAC-SHA256 of the raw body with the channel "
                     "secret. Note: LINE reply tokens expire quickly "
                     "and are single-use; push messages need the "
                     "user/group ID.",
    },
    "feishu": {
        "label": "Feishu / Lark",
        "docs": "https://open.feishu.cn/document",
        "token_hint": "Tenant access token (or app id/secret to mint "
                      "one) + verification token",
        "signature": "Verified: the event header token must equal "
                     "your verification token. Note: if you enable "
                     "event encryption in Feishu, decrypt in a relay "
                     "first — encrypted payloads are rejected here.",
    },
}


class SuperAgentsError(ValueError):
    """Plain-words failure (routes map 'not found' -> 404)."""


def _now(now_fn=None) -> datetime:
    value = now_fn() if now_fn else datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _iso(now_fn=None) -> str:
    return _now(now_fn).isoformat(timespec="seconds")


def _parse_iso(text):
    try:
        value = datetime.fromisoformat(str(text).replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value


def _clean(value, limit=500) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit].strip()


def _handle(value) -> str:
    handle = _clean(value, 64).lower().lstrip("@")
    if not _HANDLE_RE.match(handle):
        raise SuperAgentsError(
            "Agent handle must start with a letter and use lowercase "
            "letters, numbers, dashes or underscores.")
    return handle


def _keywords(text, limit=12) -> list[str]:
    counts: dict[str, int] = {}
    for word in _WORD_RE.findall(str(text or "").lower()):
        if word not in _STOP:
            counts[word] = counts.get(word, 0) + 1
    return [w for w, _ in sorted(counts.items(),
                                 key=lambda kv: (-kv[1], kv[0]))[:limit]]


def _id(prefix) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _default_http(method, url, headers=None, json_body=None):
    """Real HTTP for official bot APIs; tests inject a mock instead."""
    data = json.dumps(json_body).encode() if json_body is not None \
        else None
    req = urllib.request.Request(url, data=data, method=method,
                                 headers=headers or {})
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        text = resp.read().decode("utf-8", "replace")
    try:
        return {"status": resp.status, "json": json.loads(text)}
    except ValueError:
        return {"status": resp.status, "text": text[:2000]}


class SuperAgentsStore:
    """All Super-Agents state under ``<data_dir>/super_agents/``.

    Injection points (all optional): ``chat_fn(model, messages) ->
    {text} | str``, ``secret_getter/setter(name, value)``,
    ``http_fn(method, url, headers, json_body)``,
    ``employees_provider() -> EmployeesStore``,
    ``embedding_fn(texts) -> list[list[float]]``, ``now_fn()``.
    """

    def __init__(self, data_dir, sidecar=None, chat_fn=None,
                 secret_getter=None, secret_setter=None, http_fn=None,
                 employees_provider=None, embedding_fn=None,
                 now_fn=None):
        self.root = Path(data_dir) / "super_agents"
        self.root.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._chat_fn = chat_fn
        self._secret_getter = secret_getter
        self._secret_setter = secret_setter
        self._http_fn = http_fn or _default_http
        self._employees_provider = employees_provider
        self._embedding_fn = embedding_fn
        self._now_fn = now_fn
        self._lock = threading.RLock()

    # -- plumbing ------------------------------------------------------
    def _state(self) -> dict:
        path = self.root / "state.json"
        base = {"onboarding": {}, "events": [], "lessons": [],
                "channels": [], "proposals": [], "briefs": [],
                "pages": [], "library": [],
                "settings": {"auto_assign_opt_in": False,
                             "parallel_limit": 3}}
        if not path.exists():
            return base
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return base
        if isinstance(data, dict):
            base.update({k: v for k, v in data.items() if k in base})
        return base

    def _save(self, state: dict) -> None:
        path = self.root / "state.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _chat(self, model, messages) -> str:
        fn = self._chat_fn
        if fn is None:
            if self.sidecar is None:
                raise SuperAgentsError("No model connection.")
            try:
                import hub_client
            except ImportError:  # package-style import fallback
                from . import hub_client  # type: ignore
            result = hub_client.chat_once(
                self.sidecar, model or "hub-fast", messages)
        else:
            result = fn(model or "hub-fast", messages)
        if isinstance(result, dict):
            return str(result.get("text") or "")
        return str(result or "")

    def _chat_or_none(self, model, messages):
        try:
            text = self._chat(model, messages).strip()
            return text or None
        except Exception:
            return None  # every model use has a deterministic fallback

    def _employees(self):
        if self._employees_provider is None:
            return None
        try:
            return self._employees_provider() \
                if callable(self._employees_provider) \
                else self._employees_provider
        except Exception:
            return None

    def _employee_info(self, handle) -> dict:
        store = self._employees()
        if store is not None:
            try:
                row = store.get_employee(handle, include_files=False)
                return {k: row.get(k, "") for k in
                        ("handle", "name", "role", "department",
                         "model")}
            except Exception:
                pass
        return {"handle": handle, "name": handle.title(),
                "role": "Assistant", "department": "", "model":
                "hub-fast"}

    def _get_secret(self, name):
        getter = self._secret_getter or getattr(
            self.sidecar, "get_secret", None)
        if getter is None:
            return None
        try:
            return getter(name) or None
        except Exception:
            return None

    def _set_secret(self, name, value):
        setter = self._secret_setter or getattr(
            self.sidecar, "store_secret", None)
        if setter is None:
            raise SuperAgentsError(
                "No secret store available, so the token cannot be "
                "saved safely. Nothing was stored.")
        setter(name, value)

    def settings(self) -> dict:
        return copy.deepcopy(self._state()["settings"])

    def update_settings(self, patch) -> dict:
        patch = patch or {}
        with self._lock:
            state = self._state()
            if "auto_assign_opt_in" in patch:
                state["settings"]["auto_assign_opt_in"] = \
                    bool(patch["auto_assign_opt_in"])
            if "parallel_limit" in patch:
                try:
                    limit = int(patch["parallel_limit"])
                except (TypeError, ValueError):
                    raise SuperAgentsError(
                        "Parallel limit must be a number.")
                state["settings"]["parallel_limit"] = \
                    max(1, min(20, limit))
            self._save(state)
            return copy.deepcopy(state["settings"])

    def overview(self) -> dict:
        state = self._state()
        return {
            "platforms": PLATFORM_INFO,
            "team_modes": list(TEAM_MODES),
            "settings": state["settings"],
            "onboarding": [self._onboarding_view(v)
                           for v in state["onboarding"].values()],
            "pending_lessons": sum(
                1 for x in state["lessons"]
                if x["status"] == "pending"),
            "pending_proposals": sum(
                1 for x in state["proposals"]
                if x["status"] == "pending"),
            "channels": [self._channel_view(c)
                         for c in state["channels"]],
            "pages": [{"id": p["id"], "title": p["title"],
                       "updated_at": p["updated_at"],
                       "versions": len(p["versions"])}
                      for p in state["pages"]],
            "library_documents": len(state["library"]),
            "expertise_handles": sorted(
                {e["handle"] for e in state["events"]}),
        }

    # -- onboarding journey ---------------------------------------------
    _ONBOARDING_STEPS = (
        ("day1_read_sources", "Day 1",
         "Read the sources you selected (docs, team notes, history)"),
        ("day1_intro_draft", "Day 1",
         "Draft an introduction to the team"),
        ("week1_first_task", "Week 1",
         "Suggest and agree a first real task"),
        ("week1_first_review", "Week 1",
         "First work reviewed; corrections become lessons"),
        ("week2_channel_rules", "Week 2",
         "Speak-up rules set for each channel"),
        ("day30_expertise_review", "Day 30",
         "Expertise review from accepted / corrected work"),
    )

    def _read_source(self, raw) -> dict:
        raw = raw if isinstance(raw, dict) else {"content": raw}
        kind = _clean(raw.get("kind"), 30) or "document"
        title = _clean(raw.get("title"), 160)
        content = str(raw.get("content") or "")
        path_text = _clean(raw.get("path"), 1000)
        if not content and path_text:
            path = Path(path_text).expanduser()
            if path.suffix.lower() not in _SOURCE_EXTS:
                raise SuperAgentsError(
                    f"Onboarding source '{path.name}' must be a text "
                    "file (.md, .txt, .json, .csv).")
            if not path.is_file():
                raise SuperAgentsError(
                    f"Onboarding source not found: {path}")
            if path.stat().st_size > MAX_SOURCE_BYTES:
                raise SuperAgentsError(
                    f"Onboarding source '{path.name}' is over 200 KB; "
                    "trim it or paste the relevant part.")
            content = path.read_text(encoding="utf-8", errors="replace")
            title = title or path.name
        content = content[:MAX_SOURCE_BYTES]
        if not content.strip():
            raise SuperAgentsError(
                "Each onboarding source needs text content or a file "
                "path you selected.")
        return {"kind": kind, "title": title or "Untitled source",
                "chars": len(content),
                "sha256": hashlib.sha256(
                    content.encode()).hexdigest()[:16],
                "excerpt": content[:2000],
                "keywords": _keywords(content)}

    def start_onboarding(self, handle, sources=None, use_model=True,
                         actor="user") -> dict:
        handle = _handle(handle)
        read = [self._read_source(s) for s in (sources or [])][:20]
        info = self._employee_info(handle)
        keywords = []
        for src in read:
            for word in src["keywords"]:
                if word not in keywords:
                    keywords.append(word)
        topics = ", ".join(keywords[:6]) or "the team's current work"
        intro = None
        if use_model:
            intro = self._chat_or_none(info["model"], [
                {"role": "system", "content":
                 f"You are {info['name']}, {info['role']}. Write a "
                 "short, warm introduction to your new team. Do not "
                 "invent facts."},
                {"role": "user", "content":
                 "Sources I have read:\n" + "\n\n".join(
                     f"## {s['title']}\n{s['excerpt'][:800]}"
                     for s in read) or "No sources yet."}])
        intro_source = "model" if intro else "template"
        if not intro:
            intro = (f"Hi team, I'm {info['name']}, your new "
                     f"{info['role']}"
                     + (f" in {info['department']}"
                        if info["department"] else "")
                     + f". I've read {len(read)} source(s) covering "
                       f"{topics}. Send me a first task and I'll show "
                       "my working; correct me plainly and I'll learn "
                       "from it.")
        first_task = (
            f"Summarise what matters most about {topics} from the "
            "sources read, list open questions, and propose the "
            "smallest useful next step — a safe first task that "
            "shows judgement without touching anything live.")
        steps = [{"id": sid, "when": when, "label": label,
                  "done": sid in ("day1_read_sources",
                                  "day1_intro_draft") and bool(read)
                  or sid == "day1_intro_draft",
                  "done_at": _iso(self._now_fn) if sid in
                  ("day1_read_sources", "day1_intro_draft") else ""}
                 for sid, when, label in self._ONBOARDING_STEPS]
        if not read:
            steps[0]["done"] = False
            steps[0]["done_at"] = ""
        record = {"handle": handle, "employee": info,
                  "started_at": _iso(self._now_fn), "actor": actor,
                  "sources": read, "keywords": keywords[:12],
                  "intro_draft": intro, "intro_source": intro_source,
                  "first_task_suggestion": first_task, "steps": steps}
        with self._lock:
            state = self._state()
            state["onboarding"][handle] = record
            self._save(state)
        return self._onboarding_view(record)

    @staticmethod
    def _onboarding_view(record) -> dict:
        view = copy.deepcopy(record)
        done = sum(1 for s in view["steps"] if s["done"])
        view["progress"] = {"done": done, "total": len(view["steps"]),
                            "percent": round(
                                100 * done / max(1, len(view["steps"])))}
        return view

    def get_onboarding(self, handle) -> dict:
        handle = _handle(handle)
        record = self._state()["onboarding"].get(handle)
        if not record:
            raise SuperAgentsError(
                f"No onboarding journey for @{handle} yet.")
        return self._onboarding_view(record)

    def complete_onboarding_step(self, handle, step_id,
                                 done=True) -> dict:
        handle = _handle(handle)
        with self._lock:
            state = self._state()
            record = state["onboarding"].get(handle)
            if not record:
                raise SuperAgentsError(
                    f"No onboarding journey for @{handle} yet.")
            step = next((s for s in record["steps"]
                         if s["id"] == step_id), None)
            if step is None:
                raise SuperAgentsError(
                    f"Unknown onboarding step: {step_id}")
            step["done"] = bool(done)
            step["done_at"] = _iso(self._now_fn) if done else ""
            self._save(state)
            return self._onboarding_view(record)

    # -- expertise + lessons ----------------------------------------------
    def record_work_event(self, handle, skill_area, outcome,
                          note="", correction="", task_ref="") -> dict:
        handle = _handle(handle)
        outcome = _clean(outcome, 20).lower()
        if outcome not in OUTCOMES:
            raise SuperAgentsError(
                "Outcome must be accepted, corrected or rejected.")
        area = _clean(skill_area, 80).lower() or "general"
        event = {"id": _id("ev"), "handle": handle,
                 "skill_area": area, "outcome": outcome,
                 "note": _clean(note, 1000),
                 "task_ref": _clean(task_ref, 120),
                 "at": _iso(self._now_fn)}
        lesson = None
        correction = _clean(correction, 2000)
        if correction and outcome in ("corrected", "rejected"):
            lesson = {"id": _id("lesson"), "handle": handle,
                      "skill_area": area, "text": correction,
                      "source_event": event["id"], "status": "pending",
                      "created_at": event["at"], "reviewed_at": "",
                      "reviewer_note": ""}
        with self._lock:
            state = self._state()
            state["events"] = (state["events"] + [event])[-5000:]
            if lesson:
                state["lessons"].append(lesson)
            self._save(state)
        return {"event": event, "lesson_candidate": lesson,
                "expertise": self.expertise(handle)}

    def expertise(self, handle) -> dict:
        """Decayed score per skill area: 50 = no evidence, recent
        accepted work pushes toward 100, rejected toward 0."""
        handle = _handle(handle)
        now = _now(self._now_fn)
        areas: dict[str, dict] = {}
        for event in self._state()["events"]:
            if event["handle"] != handle:
                continue
            at = _parse_iso(event["at"]) or now
            age_days = max(0.0, (now - at).total_seconds() / 86400)
            weight = 0.5 ** (age_days / DECAY_HALF_LIFE_DAYS)
            bucket = areas.setdefault(event["skill_area"], {
                "net": 0.0, "weight": 0.0, "accepted": 0,
                "corrected": 0, "rejected": 0, "last_at": ""})
            bucket["net"] += _OUTCOME_POINTS[event["outcome"]] * weight
            bucket["weight"] += weight
            bucket[event["outcome"]] += 1
            bucket["last_at"] = max(bucket["last_at"], event["at"])
        out = {}
        for area, b in sorted(areas.items()):
            score = 50 + 50 * b["net"] / (b["weight"] + 2.0)
            out[area] = {
                "score": round(max(0.0, min(100.0, score)), 1),
                "confidence": round(b["weight"] / (b["weight"] + 2.0),
                                    3),
                "accepted": b["accepted"], "corrected": b["corrected"],
                "rejected": b["rejected"], "last_at": b["last_at"]}
        overall = round(sum(a["score"] for a in out.values())
                        / len(out), 1) if out else 50.0
        return {"handle": handle, "overall": overall, "areas": out,
                "decay_half_life_days": DECAY_HALF_LIFE_DAYS}

    def list_lessons(self, handle="", status="") -> list[dict]:
        rows = self._state()["lessons"]
        if handle:
            rows = [r for r in rows if r["handle"] == _handle(handle)]
        if status:
            rows = [r for r in rows if r["status"] == status]
        return copy.deepcopy(rows)

    def review_lesson(self, lesson_id, decision, edited_text="",
                      reviewer_note="") -> dict:
        decision = _clean(decision, 20).lower()
        if decision not in ("approved", "rejected"):
            raise SuperAgentsError(
                "Decision must be approved or rejected.")
        with self._lock:
            state = self._state()
            lesson = next((x for x in state["lessons"]
                           if x["id"] == lesson_id), None)
            if lesson is None:
                raise SuperAgentsError("Lesson not found.")
            if edited_text:
                lesson["text"] = _clean(edited_text, 2000)
            lesson["status"] = decision
            lesson["reviewed_at"] = _iso(self._now_fn)
            lesson["reviewer_note"] = _clean(reviewer_note, 500)
            self._save(state)
            result = copy.deepcopy(lesson)
        if decision == "approved":
            self._write_lessons_memory(result["handle"])
        return result

    def approved_lessons(self, handle) -> list[dict]:
        return self.list_lessons(handle=handle, status="approved")

    def lessons_prompt_block(self, handle) -> str:
        """Inject approved lessons into the employee's prompt."""
        lessons = self.approved_lessons(handle)
        if not lessons:
            return ""
        lines = ["Lessons learned from reviewed work — follow these:"]
        lines += [f"- ({x['skill_area']}) {x['text']}" for x in lessons]
        return "\n".join(lines)

    def _write_lessons_memory(self, handle) -> None:
        """Mirror approved lessons into the employee folder memory
        when Employees is wired; own store stays authoritative."""
        store = self._employees()
        if store is None:
            return
        try:
            block = self.lessons_prompt_block(handle)
            store.write_file(handle, "memory/lessons.md",
                             "# Lessons learned\n\n" + block + "\n",
                             actor="super-agents")
        except Exception:
            pass

    # -- channels: speak-up rules, secrets, webhooks ---------------------
    @staticmethod
    def _normalise_rules(raw) -> dict:
        raw = raw if isinstance(raw, dict) else {}
        quiet = raw.get("quiet_hours") or {}
        try:
            threshold = float(raw.get("confidence_threshold", 0.5))
        except (TypeError, ValueError):
            threshold = 0.5
        return {
            "mention_only": bool(raw.get("mention_only", True)),
            "keywords": [_clean(k, 60).lower()
                         for k in raw.get("keywords") or []
                         if _clean(k, 60)][:30],
            "quiet_hours": {
                "start": _clean(quiet.get("start"), 5),
                "end": _clean(quiet.get("end"), 5)},
            "confidence_threshold": max(0.0, min(1.0, threshold)),
        }

    def _channel_view(self, channel) -> dict:
        view = {k: copy.deepcopy(v) for k, v in channel.items()
                if k not in _SECRET_FIELDS}
        view["has_secret"] = {
            field: bool(self._get_secret(
                self._secret_name(channel["id"], field)))
            for field in _SECRET_FIELDS}
        view["platform_label"] = PLATFORM_INFO[channel["platform"]][
            "label"]
        view["signature_note"] = PLATFORM_INFO[channel["platform"]][
            "signature"]
        return view

    @staticmethod
    def _secret_name(channel_id, field) -> str:
        return f"superagent-{channel_id}-{field.replace('_', '-')}"

    def list_channels(self) -> list[dict]:
        return [self._channel_view(c)
                for c in self._state()["channels"]]

    def save_channel(self, data) -> dict:
        data = data or {}
        platform = _clean(data.get("platform"), 30).lower()
        if platform not in PLATFORMS:
            raise SuperAgentsError(
                "Platform must be one of: " + ", ".join(PLATFORMS))
        channel_id = _clean(data.get("id"), 40) or _id("chan")
        if not re.match(r"^[a-zA-Z0-9_-]{3,40}$", channel_id):
            raise SuperAgentsError("Channel id looks invalid.")
        secrets_in = {f: str(data.get(f) or "")
                      for f in _SECRET_FIELDS if data.get(f)}
        # Store secrets first: if there is no secret store we refuse
        # rather than ever writing a token into state.json.
        for field, value in secrets_in.items():
            self._set_secret(self._secret_name(channel_id, field),
                             value)
        permissions = data.get("permissions") or {}
        channel = {
            "id": channel_id, "platform": platform,
            "name": _clean(data.get("name"), 120)
                    or PLATFORM_INFO[platform]["label"],
            "agent_handle": _handle(data.get("agent_handle"))
                            if data.get("agent_handle") else "",
            "external_channel_id": _clean(
                data.get("external_channel_id"), 120),
            "phone_number_id": _clean(data.get("phone_number_id"), 60),
            "public_key": _clean(data.get("public_key"), 200),
            "permissions": {
                "can_reply": bool(permissions.get("can_reply", True)),
                "can_create_tasks": bool(
                    permissions.get("can_create_tasks", False)),
                "can_read_history": bool(
                    permissions.get("can_read_history", False)),
            },
            "rules": self._normalise_rules(data.get("rules")),
            "enabled": data.get("enabled") is not False,
            "updated_at": _iso(self._now_fn),
        }
        with self._lock:
            state = self._state()
            existing = next((c for c in state["channels"]
                             if c["id"] == channel_id), None)
            channel["created_at"] = (existing or {}).get(
                "created_at") or channel["updated_at"]
            state["channels"] = [c for c in state["channels"]
                                 if c["id"] != channel_id] + [channel]
            self._save(state)
        return self._channel_view(channel)

    def delete_channel(self, channel_id) -> dict:
        with self._lock:
            state = self._state()
            before = len(state["channels"])
            state["channels"] = [c for c in state["channels"]
                                 if c["id"] != channel_id]
            self._save(state)
        return {"deleted": len(state["channels"]) < before,
                "id": channel_id,
                "note": "Stored bot secrets stay in the secret store; "
                        "revoke the bot token with the platform too."}

    def _find_channel(self, channel_id) -> dict:
        channel = next((c for c in self._state()["channels"]
                        if c["id"] == channel_id), None)
        if channel is None:
            raise SuperAgentsError("Channel not found.")
        return channel

    @staticmethod
    def _in_quiet_hours(rules, moment: datetime) -> bool:
        quiet = rules.get("quiet_hours") or {}
        start, end = quiet.get("start"), quiet.get("end")
        if not start or not end or start == end:
            return False
        current = moment.strftime("%H:%M")
        if start < end:
            return start <= current < end
        return current >= start or current < end  # wraps midnight

    def evaluate_speak_up(self, rules, text, mentioned=False,
                          confidence=1.0, at=None) -> dict:
        rules = self._normalise_rules(rules)
        moment = at or _now(self._now_fn)
        if isinstance(moment, str):
            moment = _parse_iso(moment) or _now(self._now_fn)
        reasons = []
        if self._in_quiet_hours(rules, moment):
            return {"speak": False, "reasons": ["quiet hours"]}
        try:
            confidence = float(confidence)
        except (TypeError, ValueError):
            confidence = 0.0
        if confidence < rules["confidence_threshold"]:
            return {"speak": False, "reasons": [
                f"confidence {confidence:.2f} below threshold "
                f"{rules['confidence_threshold']:.2f}"]}
        lowered = str(text or "").lower()
        hit = next((k for k in rules["keywords"] if k in lowered),
                   None)
        if mentioned:
            reasons.append("mentioned")
        if hit:
            reasons.append(f"keyword '{hit}'")
        if rules["mention_only"] and not mentioned and not hit:
            return {"speak": False, "reasons": [
                "mention-only channel and not mentioned"]}
        return {"speak": True,
                "reasons": reasons or ["channel allows open replies"]}

    # signature verification per platform (raw body matters)
    def _verify_webhook(self, channel, payload, headers, raw_body):
        platform = channel["platform"]
        headers = {str(k).lower(): str(v)
                   for k, v in (headers or {}).items()}
        raw = raw_body if isinstance(raw_body, bytes) else \
            json.dumps(payload or {}).encode()
        secret = lambda f: self._get_secret(  # noqa: E731
            self._secret_name(channel["id"], f))
        if platform == "slack":
            signing = secret("signing_secret")
            if not signing:
                return False, "no Slack signing secret stored"
            ts = headers.get("x-slack-request-timestamp", "")
            given = headers.get("x-slack-signature", "")
            expected = "v0=" + hmac.new(
                signing.encode(), f"v0:{ts}:".encode() + raw,
                hashlib.sha256).hexdigest()
            ok = bool(ts) and hmac.compare_digest(expected, given)
            return ok, "slack v0 signature"
        if platform == "telegram":
            expected = secret("webhook_secret")
            if not expected:
                return False, "no Telegram webhook secret stored"
            given = headers.get("x-telegram-bot-api-secret-token", "")
            return hmac.compare_digest(expected, given), \
                "telegram secret token"
        if platform == "whatsapp":
            app_secret = secret("signing_secret")
            if not app_secret:
                return False, "no WhatsApp app secret stored"
            given = headers.get("x-hub-signature-256", "")
            expected = "sha256=" + hmac.new(
                app_secret.encode(), raw, hashlib.sha256).hexdigest()
            return hmac.compare_digest(expected, given), \
                "whatsapp hub signature"
        if platform == "line":
            channel_secret = secret("signing_secret")
            if not channel_secret:
                return False, "no LINE channel secret stored"
            given = headers.get("x-line-signature", "")
            expected = base64.b64encode(hmac.new(
                channel_secret.encode(), raw,
                hashlib.sha256).digest()).decode()
            return hmac.compare_digest(expected, given), \
                "line signature"
        if platform == "feishu":
            if isinstance(payload, dict) and payload.get("encrypt"):
                return False, ("encrypted Feishu payloads must be "
                               "decrypted in a relay first")
            expected = secret("webhook_secret")
            if not expected:
                return False, "no Feishu verification token stored"
            header = (payload or {}).get("header") or {}
            given = str(header.get("token")
                        or (payload or {}).get("token") or "")
            return hmac.compare_digest(expected, given), \
                "feishu verification token"
        # discord: Ed25519 not in stdlib — shared-secret relay header
        shared = secret("webhook_secret")
        if shared:
            given = headers.get("x-localbotz-secret", "")
            return hmac.compare_digest(shared, given), \
                "discord relay shared secret (Ed25519 not verified)"
        return True, ("discord unverified: no shared webhook secret "
                      "set; Ed25519 signature not checked")

    @staticmethod
    def _parse_inbound(platform, payload) -> dict:
        payload = payload if isinstance(payload, dict) else {}
        out = {"text": "", "thread_id": "", "channel_id": "",
               "sender": "", "reply_token": "", "mentioned": False}
        if platform == "slack":
            event = payload.get("event") or payload
            out.update(text=str(event.get("text") or ""),
                       thread_id=str(event.get("thread_ts")
                                     or event.get("ts") or ""),
                       channel_id=str(event.get("channel") or ""),
                       sender=str(event.get("user") or ""))
        elif platform == "discord":
            out.update(text=str(payload.get("content") or ""),
                       thread_id=str(payload.get("id") or ""),
                       channel_id=str(payload.get("channel_id") or ""),
                       sender=str((payload.get("author") or {})
                                  .get("username") or ""),
                       mentioned=bool(payload.get("mentions")))
        elif platform == "telegram":
            msg = payload.get("message") or payload.get("edited_message") \
                or {}
            out.update(text=str(msg.get("text") or ""),
                       thread_id=str(msg.get("message_id") or ""),
                       channel_id=str((msg.get("chat") or {})
                                      .get("id") or ""),
                       sender=str((msg.get("from") or {})
                                  .get("username") or ""))
            entities = msg.get("entities") or []
            out["mentioned"] = any(
                e.get("type") in ("mention", "bot_command")
                for e in entities if isinstance(e, dict))
        elif platform == "whatsapp":
            try:
                value = payload["entry"][0]["changes"][0]["value"]
                msg = (value.get("messages") or [{}])[0]
            except (KeyError, IndexError, TypeError):
                msg, value = {}, {}
            out.update(text=str((msg.get("text") or {}).get("body")
                                or ""),
                       thread_id=str(msg.get("id") or ""),
                       channel_id=str(msg.get("from") or ""),
                       sender=str(msg.get("from") or ""))
        elif platform == "line":
            event = (payload.get("events") or [{}])[0] \
                if isinstance(payload.get("events"), list) else {}
            source = event.get("source") or {}
            out.update(text=str((event.get("message") or {})
                                .get("text") or ""),
                       reply_token=str(event.get("replyToken") or ""),
                       channel_id=str(source.get("groupId")
                                      or source.get("userId") or ""),
                       sender=str(source.get("userId") or ""))
            mention = (event.get("message") or {}).get("mention") or {}
            out["mentioned"] = bool(mention.get("mentionees"))
        elif platform == "feishu":
            event = payload.get("event") or {}
            message = event.get("message") or {}
            content = message.get("content") or ""
            try:
                text = json.loads(content).get("text", "") \
                    if isinstance(content, str) else ""
            except ValueError:
                text = str(content)
            out.update(text=str(text),
                       thread_id=str(message.get("message_id") or ""),
                       channel_id=str(message.get("chat_id") or ""),
                       sender=str((event.get("sender") or {})
                                  .get("sender_id", {})
                                  .get("open_id", ""))
                       if isinstance(event.get("sender"), dict) else "",
                       mentioned=bool(message.get("mentions")))
        return out

    def handle_webhook(self, channel_id, payload, headers=None,
                       raw_body=None, send=False, confidence=1.0,
                       mentioned=None, use_model=True) -> dict:
        channel = self._find_channel(channel_id)
        if not channel["enabled"]:
            return {"accepted": False, "reason": "channel disabled"}
        verified, how = self._verify_webhook(
            channel, payload, headers, raw_body)
        if not verified:
            raise SuperAgentsError(
                f"Webhook signature check failed ({how}).")
        if channel["platform"] == "slack" and isinstance(
                payload, dict) and payload.get("type") == \
                "url_verification":
            return {"accepted": True, "challenge":
                    payload.get("challenge", ""), "verified": how}
        if channel["platform"] == "feishu" and isinstance(
                payload, dict) and payload.get("challenge"):
            return {"accepted": True, "challenge":
                    payload["challenge"], "verified": how}
        inbound = self._parse_inbound(channel["platform"], payload)
        is_mentioned = inbound["mentioned"] if mentioned is None \
            else bool(mentioned)
        handle = channel["agent_handle"]
        if handle and ("@" + handle) in inbound["text"].lower():
            is_mentioned = True
        decision = self.evaluate_speak_up(
            channel["rules"], inbound["text"], is_mentioned,
            confidence)
        result = {"accepted": True, "verified": how,
                  "inbound": inbound, "decision": decision,
                  "reply": "", "sent": False}
        if not decision["speak"] or not inbound["text"].strip():
            return result
        if not channel["permissions"].get("can_reply"):
            result["decision"] = {"speak": False, "reasons": [
                "channel permission can_reply is off"]}
            return result
        info = self._employee_info(handle) if handle else {
            "name": "LocalBotz agent", "role": "Assistant",
            "model": "hub-fast"}
        reply = None
        if use_model:
            system = (f"You are {info['name']}, {info['role']}, "
                      f"replying in a {channel['platform']} thread. "
                      "Be concise and honest; never invent facts.")
            if handle:
                block = self.lessons_prompt_block(handle)
                if block:
                    system += "\n\n" + block
            reply = self._chat_or_none(info.get("model"), [
                {"role": "system", "content": system},
                {"role": "user", "content": inbound["text"][:4000]}])
        result["reply"] = reply or (
            f"Thanks — {info['name']} here. I noted: "
            f"“{_clean(inbound['text'], 200)}”. "
            "I'll follow up once a model is connected.")
        result["reply_source"] = "model" if reply else "template"
        if send:
            result["send_result"] = self.send_reply(
                channel_id, result["reply"], inbound)
            result["sent"] = True
        return result

    def _reply_request(self, channel, text, inbound):
        """Official API shape per platform. Token only ever goes into
        the request itself — callers get a redacted copy back."""
        platform = channel["platform"]
        token = self._get_secret(
            self._secret_name(channel["id"], "bot_token"))
        if not token:
            raise SuperAgentsError(
                f"No bot token stored for this {platform} channel.")
        target = inbound.get("channel_id") or \
            channel["external_channel_id"]
        thread = inbound.get("thread_id") or ""
        if platform == "slack":
            return ("POST", "https://slack.com/api/chat.postMessage",
                    {"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"},
                    {"channel": target, "text": text,
                     **({"thread_ts": thread} if thread else {})})
        if platform == "discord":
            body = {"content": text[:2000]}
            if thread:
                body["message_reference"] = {"message_id": thread}
            return ("POST",
                    f"https://discord.com/api/v10/channels/"
                    f"{target}/messages",
                    {"Authorization": f"Bot {token}",
                     "Content-Type": "application/json"}, body)
        if platform == "telegram":
            body = {"chat_id": target, "text": text}
            if thread:
                body["reply_to_message_id"] = int(thread) \
                    if str(thread).isdigit() else thread
            return ("POST",
                    f"https://api.telegram.org/bot{token}/sendMessage",
                    {"Content-Type": "application/json"}, body)
        if platform == "whatsapp":
            phone_id = channel["phone_number_id"]
            if not phone_id:
                raise SuperAgentsError(
                    "WhatsApp channel needs its phone number ID.")
            body = {"messaging_product": "whatsapp", "to": target,
                    "type": "text", "text": {"body": text}}
            if thread:
                body["context"] = {"message_id": thread}
            return ("POST",
                    f"https://graph.facebook.com/v21.0/{phone_id}"
                    "/messages",
                    {"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"}, body)
        if platform == "line":
            reply_token = inbound.get("reply_token")
            if reply_token:
                return ("POST",
                        "https://api.line.me/v2/bot/message/reply",
                        {"Authorization": f"Bearer {token}",
                         "Content-Type": "application/json"},
                        {"replyToken": reply_token,
                         "messages": [{"type": "text", "text": text}]})
            return ("POST", "https://api.line.me/v2/bot/message/push",
                    {"Authorization": f"Bearer {token}",
                     "Content-Type": "application/json"},
                    {"to": target,
                     "messages": [{"type": "text", "text": text}]})
        # feishu
        return ("POST",
                "https://open.feishu.cn/open-apis/im/v1/messages"
                "?receive_id_type=chat_id",
                {"Authorization": f"Bearer {token}",
                 "Content-Type": "application/json"},
                {"receive_id": target, "msg_type": "text",
                 "content": json.dumps({"text": text})})

    def send_reply(self, channel_id, text, inbound=None) -> dict:
        channel = self._find_channel(channel_id)
        if not channel["permissions"].get("can_reply"):
            raise SuperAgentsError(
                "This channel's permission can_reply is off.")
        method, url, headers, body = self._reply_request(
            channel, str(text)[:4000], inbound or {})
        response = self._http_fn(method, url, headers, body)
        safe_url = re.sub(r"/bot[^/]+/", "/bot***/", url)
        return {"sent": True, "platform": channel["platform"],
                "request": {"method": method, "url": safe_url,
                            "headers": {k: "***" if k.lower() ==
                                        "authorization" else v
                                        for k, v in headers.items()},
                            "json": body},
                "response_status": (response or {}).get("status")}

    # -- morning brief ----------------------------------------------------
    def morning_brief(self, handle="", tasks=None, meetings=None,
                      reminders=None, feed=None, use_model=True,
                      model="hub-fast") -> dict:
        def rows(items, fields):
            out = []
            for item in (items or [])[:30]:
                if isinstance(item, dict):
                    text = " — ".join(
                        _clean(item.get(f), 160) for f in fields
                        if item.get(f))
                else:
                    text = _clean(item, 200)
                if text:
                    out.append(text)
            return out

        sections = {
            "tasks": rows(tasks, ("title", "status", "due",
                                  "assignee")),
            "meetings": rows(meetings, ("title", "starts_at", "when",
                                        "attendees")),
            "reminders": rows(reminders, ("title", "due", "when")),
            "feed": rows(feed, ("title", "summary", "source")),
        }
        lines = [f"# Morning brief — "
                 f"{_now(self._now_fn).strftime('%Y-%m-%d')}"]
        if handle:
            info = self._employee_info(_handle(handle))
            lines.append(f"Prepared by {info['name']} "
                         f"({info['role']}).")
        for name, items in sections.items():
            lines.append(f"\n## {name.title()}")
            lines += [f"- {x}" for x in items] or ["- Nothing listed."]
        fallback = "\n".join(lines) + "\n"
        text, source = fallback, "template"
        if use_model and any(sections.values()):
            drafted = self._chat_or_none(model, [
                {"role": "system", "content":
                 "Write a short morning brief from exactly the items "
                 "given. Keep every item, invent nothing, end with "
                 "the single most important first action."},
                {"role": "user", "content": fallback}])
            if drafted:
                text, source = drafted, "model"
        brief = {"id": _id("brief"), "handle": handle,
                 "created_at": _iso(self._now_fn), "text": text,
                 "source": source,
                 "counts": {k: len(v) for k, v in sections.items()}}
        with self._lock:
            state = self._state()
            state["briefs"] = (state["briefs"] + [brief])[-60:]
            self._save(state)
        return brief

    # -- proactive agent ----------------------------------------------------
    def scan_unassigned(self, tasks, agents=None) -> dict:
        """Match unassigned tasks to agents by expertise/keywords.

        Proposals wait for approval. Auto-assign happens only when
        the user turned ``auto_assign_opt_in`` on, and even then the
        proposal is recorded so it can be audited/undone upstream.
        """
        settings = self.settings()
        limit = settings["parallel_limit"]
        roster = []
        for raw in agents or []:
            if isinstance(raw, dict):
                handle = _handle(raw.get("handle") or raw.get("name"))
                roster.append({
                    "handle": handle,
                    "skills": [str(s).lower()
                               for s in raw.get("skills") or []],
                    "active": int(raw.get("active_tasks") or 0)})
        if not roster:
            handles = {e["handle"] for e in self._state()["events"]}
            handles |= set(self._state()["onboarding"])
            roster = [{"handle": h, "skills": [], "active": 0}
                      for h in sorted(handles)]
        if not roster:
            raise SuperAgentsError(
                "No agents to match against yet — onboard an "
                "employee or pass agents with their skills.")
        expertise = {a["handle"]: self.expertise(a["handle"])
                     for a in roster}
        proposals = []
        taken = {a["handle"]: a["active"] for a in roster}
        for task in tasks or []:
            if not isinstance(task, dict):
                continue
            if task.get("assignee") or task.get("assigned_to"):
                continue
            title = _clean(task.get("title") or task.get("name"), 300)
            if not title:
                continue
            text = f"{title} {task.get('description') or ''} " \
                   f"{task.get('skill_area') or ''}".lower()
            best = None
            for agent in roster:
                if taken[agent["handle"]] >= limit:
                    continue
                areas = expertise[agent["handle"]]["areas"]
                score, why = 0.0, []
                for area, info in areas.items():
                    if area in text or any(
                            w in text for w in area.split()):
                        score += info["score"]
                        why.append(f"{area} expertise "
                                   f"{info['score']:.0f}")
                for skill in agent["skills"]:
                    if skill and skill in text:
                        score += 40
                        why.append(f"skill '{skill}'")
                if score and (best is None or score > best[0]):
                    best = (score, agent, why)
            if best is None:
                continue
            _, agent, why = best
            taken[agent["handle"]] += 1
            auto = bool(settings["auto_assign_opt_in"])
            proposals.append({
                "id": _id("prop"),
                "task_ref": _clean(task.get("id") or task.get("code"),
                                   120),
                "task_title": title,
                "source": _clean(task.get("source"), 60)
                          or "board",
                "agent_handle": agent["handle"],
                "reason": "; ".join(why),
                "status": "auto_assigned" if auto else "pending",
                "created_at": _iso(self._now_fn),
                "decided_at": _iso(self._now_fn) if auto else ""})
        with self._lock:
            state = self._state()
            state["proposals"] = (state["proposals"]
                                  + proposals)[-500:]
            self._save(state)
        return {"proposals": proposals,
                "auto_assign_opt_in": settings["auto_assign_opt_in"],
                "parallel_limit": limit,
                "note": "Proposals need your approval before anything "
                        "is assigned." if not
                settings["auto_assign_opt_in"] else
                "Auto-assign is ON (your opt-in); proposals were "
                "recorded as auto_assigned."}

    def list_proposals(self, status="") -> list[dict]:
        rows = self._state()["proposals"]
        if status:
            rows = [r for r in rows if r["status"] == status]
        return copy.deepcopy(rows)

    def decide_proposal(self, proposal_id, decision) -> dict:
        decision = _clean(decision, 20).lower()
        if decision not in ("approved", "rejected"):
            raise SuperAgentsError(
                "Decision must be approved or rejected.")
        with self._lock:
            state = self._state()
            proposal = next((p for p in state["proposals"]
                             if p["id"] == proposal_id), None)
            if proposal is None:
                raise SuperAgentsError("Proposal not found.")
            if proposal["status"] != "pending":
                raise SuperAgentsError(
                    f"Proposal already {proposal['status']}.")
            proposal["status"] = decision
            proposal["decided_at"] = _iso(self._now_fn)
            self._save(state)
            result = copy.deepcopy(proposal)
        result["assignment"] = (
            {"assignee": result["agent_handle"],
             "task_ref": result["task_ref"],
             "task_title": result["task_title"]}
            if decision == "approved" else None)
        return result

    # -- Pages: long Markdown co-written with agents -----------------------
    @staticmethod
    def _page_markdown(page) -> str:
        parts = [f"# {page['title']}"]
        for section in page["sections"]:
            parts.append(f"\n## {section['heading']}\n\n"
                         f"{section['body']}")
        return "\n".join(parts) + "\n"

    def _page_view(self, page, include_versions=False) -> dict:
        view = {k: copy.deepcopy(page[k]) for k in
                ("id", "title", "sections", "proposals", "created_at",
                 "updated_at", "created_by")}
        view["markdown"] = self._page_markdown(page)
        view["version_count"] = len(page["versions"])
        if include_versions:
            view["versions"] = copy.deepcopy(page["versions"])
        return view

    def _snapshot(self, page, note):
        page["versions"].append({
            "version": len(page["versions"]) + 1,
            "at": _iso(self._now_fn), "note": _clean(note, 200),
            "title": page["title"],
            "sections": copy.deepcopy(page["sections"]),
            "markdown": self._page_markdown(page)})
        page["versions"] = page["versions"][-100:]
        page["updated_at"] = _iso(self._now_fn)

    def _find_page(self, state, page_id) -> dict:
        page = next((p for p in state["pages"] if p["id"] == page_id),
                    None)
        if page is None:
            raise SuperAgentsError("Page not found.")
        return page

    def create_page(self, title, sections=None, markdown="",
                    created_by="user") -> dict:
        title = _clean(title, 200)
        if not title:
            raise SuperAgentsError("Give the page a title.")
        parsed = []
        if markdown:
            current = {"heading": "Introduction", "body": ""}
            for line in str(markdown).splitlines():
                if line.startswith("## "):
                    if current["body"].strip() or parsed:
                        parsed.append(current)
                    current = {"heading": line[3:].strip()
                               or "Section", "body": ""}
                elif line.startswith("# ") and not parsed \
                        and not current["body"].strip():
                    continue
                else:
                    current["body"] += line + "\n"
            parsed.append(current)
        for raw in sections or []:
            if isinstance(raw, dict):
                parsed.append({
                    "heading": _clean(raw.get("heading"), 200)
                               or "Section",
                    "body": str(raw.get("body") or "")[:50000]})
        if not parsed:
            parsed = [{"heading": "Introduction", "body": ""}]
        page = {"id": _id("page"), "title": title,
                "sections": [{"id": _id("sec"), **s} for s in parsed],
                "proposals": [], "versions": [],
                "created_at": _iso(self._now_fn),
                "updated_at": _iso(self._now_fn),
                "created_by": _clean(created_by, 80) or "user"}
        self._snapshot(page, "created")
        with self._lock:
            state = self._state()
            state["pages"].append(page)
            self._save(state)
        return self._page_view(page)

    def list_pages(self) -> list[dict]:
        return [self._page_view(p) for p in self._state()["pages"]]

    def get_page(self, page_id, include_versions=False) -> dict:
        return self._page_view(
            self._find_page(self._state(), page_id), include_versions)

    def update_page_section(self, page_id, section_id, body=None,
                            heading=None, actor="user") -> dict:
        with self._lock:
            state = self._state()
            page = self._find_page(state, page_id)
            section = next((s for s in page["sections"]
                            if s["id"] == section_id), None)
            if section is None:
                raise SuperAgentsError("Section not found.")
            if body is not None:
                section["body"] = str(body)[:50000]
            if heading is not None:
                section["heading"] = _clean(heading, 200) or "Section"
            self._snapshot(page, f"edited by {actor}")
            self._save(state)
            return self._page_view(page)

    def add_page_section(self, page_id, heading, body="",
                         actor="user") -> dict:
        with self._lock:
            state = self._state()
            page = self._find_page(state, page_id)
            page["sections"].append({
                "id": _id("sec"),
                "heading": _clean(heading, 200) or "Section",
                "body": str(body or "")[:50000]})
            self._snapshot(page, f"section added by {actor}")
            self._save(state)
            return self._page_view(page)

    def propose_page_edit(self, page_id, section_id, new_body,
                          agent_handle="", rationale="") -> dict:
        with self._lock:
            state = self._state()
            page = self._find_page(state, page_id)
            section = next((s for s in page["sections"]
                            if s["id"] == section_id), None)
            if section is None:
                raise SuperAgentsError("Section not found.")
            proposal = {
                "id": _id("edit"), "section_id": section_id,
                "heading": section["heading"],
                "old_body": section["body"],
                "new_body": str(new_body or "")[:50000],
                "agent_handle": _clean(agent_handle, 64),
                "rationale": _clean(rationale, 1000),
                "status": "pending", "created_at": _iso(self._now_fn)}
            proposal["diff"] = "\n".join(difflib.unified_diff(
                section["body"].splitlines(),
                proposal["new_body"].splitlines(),
                fromfile="current", tofile="proposed", lineterm=""))
            page["proposals"].append(proposal)
            self._save(state)
            return copy.deepcopy(proposal)

    def decide_page_edit(self, page_id, proposal_id, decision) -> dict:
        decision = _clean(decision, 20).lower()
        if decision not in ("accepted", "rejected"):
            raise SuperAgentsError(
                "Decision must be accepted or rejected.")
        with self._lock:
            state = self._state()
            page = self._find_page(state, page_id)
            proposal = next((p for p in page["proposals"]
                             if p["id"] == proposal_id), None)
            if proposal is None:
                raise SuperAgentsError("Edit proposal not found.")
            if proposal["status"] != "pending":
                raise SuperAgentsError(
                    f"Proposal already {proposal['status']}.")
            proposal["status"] = decision
            if decision == "accepted":
                section = next((s for s in page["sections"]
                                if s["id"] == proposal["section_id"]),
                               None)
                if section is None:
                    raise SuperAgentsError("Section not found.")
                section["body"] = proposal["new_body"]
                self._snapshot(
                    page, "agent edit accepted"
                    + (f" from @{proposal['agent_handle']}"
                       if proposal["agent_handle"] else ""))
            self._save(state)
            return {"proposal": copy.deepcopy(proposal),
                    "page": self._page_view(page)}

    def page_versions(self, page_id) -> list[dict]:
        page = self._find_page(self._state(), page_id)
        return [{"version": v["version"], "at": v["at"],
                 "note": v["note"]} for v in page["versions"]]

    def page_diff(self, page_id, from_version, to_version=None) -> dict:
        page = self._find_page(self._state(), page_id)
        versions = {v["version"]: v for v in page["versions"]}
        old = versions.get(int(from_version))
        if old is None:
            raise SuperAgentsError("Version not found.")
        if to_version is None:
            new_text, new_label = self._page_markdown(page), "current"
        else:
            new = versions.get(int(to_version))
            if new is None:
                raise SuperAgentsError("Version not found.")
            new_text, new_label = new["markdown"], \
                f"version {to_version}"
        return {"from_version": int(from_version), "to": new_label,
                "diff": "\n".join(difflib.unified_diff(
                    old["markdown"].splitlines(),
                    new_text.splitlines(),
                    fromfile=f"version {from_version}",
                    tofile=new_label, lineterm=""))}

    def restore_page_version(self, page_id, version) -> dict:
        with self._lock:
            state = self._state()
            page = self._find_page(state, page_id)
            snapshot = next((v for v in page["versions"]
                             if v["version"] == int(version)), None)
            if snapshot is None:
                raise SuperAgentsError("Version not found.")
            page["title"] = snapshot["title"]
            page["sections"] = copy.deepcopy(snapshot["sections"])
            self._snapshot(page, f"restored version {version}")
            self._save(state)
            return self._page_view(page)

    # -- Resource Library RAG ----------------------------------------------
    @staticmethod
    def _chunks(text, size=800, overlap=120) -> list[str]:
        text = str(text or "").strip()
        if not text:
            return []
        chunks, start = [], 0
        while start < len(text):
            end = min(len(text), start + size)
            if end < len(text):
                cut = text.rfind("\n", start + size // 2, end)
                if cut > start:
                    end = cut
            chunks.append(text[start:end].strip())
            if end >= len(text):
                break
            start = max(start + 1, end - overlap)
        return [c for c in chunks if c]

    def add_library_document(self, title, content, kind="document",
                             source="") -> dict:
        kind = _clean(kind, 20).lower()
        if kind not in ("document", "image", "draft"):
            raise SuperAgentsError(
                "Kind must be document, image or draft. For images, "
                "pass the caption / OCR text as content.")
        content = str(content or "")[:500000]
        if not content.strip():
            raise SuperAgentsError("The document has no text.")
        doc = {"id": _id("doc"), "title": _clean(title, 200)
               or "Untitled", "kind": kind,
               "source": _clean(source, 500),
               "added_at": _iso(self._now_fn),
               "chunks": [{"id": f"c{i + 1}", "text": chunk}
                          for i, chunk in
                          enumerate(self._chunks(content))]}
        with self._lock:
            state = self._state()
            state["library"].append(doc)
            self._save(state)
        return {k: doc[k] for k in ("id", "title", "kind", "source",
                                    "added_at")} | \
            {"chunks": len(doc["chunks"])}

    def list_library(self) -> list[dict]:
        return [{"id": d["id"], "title": d["title"], "kind": d["kind"],
                 "source": d["source"], "added_at": d["added_at"],
                 "chunks": len(d["chunks"])}
                for d in self._state()["library"]]

    def delete_library_document(self, doc_id) -> dict:
        with self._lock:
            state = self._state()
            before = len(state["library"])
            state["library"] = [d for d in state["library"]
                                if d["id"] != doc_id]
            self._save(state)
        return {"deleted": len(state["library"]) < before, "id": doc_id}

    def _library_search(self, question, limit=5) -> list[dict]:
        terms = set(_keywords(question, limit=30))
        scored = []
        docs = self._state()["library"]
        # Optional embeddings: hybrid score when an embedding
        # function is wired and works; keyword fallback otherwise.
        vectors = {}
        if self._embedding_fn is not None:
            try:
                texts = [question] + [c["text"] for d in docs
                                      for c in d["chunks"]]
                embedded = self._embedding_fn(texts)
                if embedded and len(embedded) == len(texts):
                    vectors = {i: v for i, v in enumerate(embedded)}
            except Exception:
                vectors = {}

        def cosine(a, b):
            dot = sum(x * y for x, y in zip(a, b))
            norm = math.sqrt(sum(x * x for x in a)) * \
                math.sqrt(sum(y * y for y in b))
            return dot / norm if norm else 0.0

        index = 0
        for doc in docs:
            for chunk in doc["chunks"]:
                index += 1
                words = _WORD_RE.findall(chunk["text"].lower())
                hits = sum(1 for w in words if w in terms)
                keyword_score = hits / max(1, len(terms)) if terms \
                    else 0.0
                score = keyword_score
                if vectors:
                    score = 0.5 * keyword_score + 0.5 * max(
                        0.0, cosine(vectors[0], vectors[index]))
                if score > 0:
                    scored.append({
                        "doc_id": doc["id"], "title": doc["title"],
                        "kind": doc["kind"], "source": doc["source"],
                        "chunk_id": chunk["id"],
                        "excerpt": chunk["text"][:600],
                        "score": round(score, 4),
                        "method": "hybrid" if vectors else "keyword"})
        scored.sort(key=lambda r: -r["score"])
        return scored[:max(1, min(20, int(limit)))]

    def library_ask(self, question, limit=5, use_model=True,
                    model="hub-fast") -> dict:
        question = _clean(question, 2000)
        if not question:
            raise SuperAgentsError("Ask a question first.")
        citations = self._library_search(question, limit)
        if not citations:
            return {"question": question, "answer":
                    "Nothing in the Resource Library matches that "
                    "yet. Add documents, image captions or drafts "
                    "first.", "citations": [], "source": "none"}
        numbered = "\n\n".join(
            f"[{i + 1}] {c['title']} ({c['chunk_id']}): "
            f"{c['excerpt']}" for i, c in enumerate(citations))
        answer, source = None, "extractive"
        if use_model:
            answer = self._chat_or_none(model, [
                {"role": "system", "content":
                 "Answer only from the numbered sources. Cite every "
                 "claim like [1]. If the sources do not answer, say "
                 "so plainly."},
                {"role": "user", "content":
                 f"Question: {question}\n\nSources:\n{numbered}"}])
            if answer:
                source = "model"
        if not answer:
            best = citations[0]
            answer = (f"From “{best['title']}” [1]: "
                      f"{best['excerpt'][:400]}")
            if len(citations) > 1:
                answer += (f"\n\nRelated: "
                           + ", ".join(
                               f"[{i + 2}] {c['title']}"
                               for i, c in enumerate(citations[1:])))
        return {"question": question, "answer": answer,
                "citations": citations, "source": source}

    # -- team modes: sequential / parallel / iterative / debate ----------
    def run_team_mode(self, mode, prompt, agents, rounds=2) -> dict:
        """multiagent.py already has parallel/review/relay/commander;
        sequential here is the plain relay order, iterative and
        debate are the new modes. Chat is mockable via chat_fn."""
        mode = _clean(mode, 30).lower()
        if mode not in TEAM_MODES:
            raise SuperAgentsError(
                "Mode must be sequential, parallel, iterative or "
                "debate (Team Chat also has review / relay / "
                "commander).")
        prompt = str(prompt or "").strip()[:20000]
        if not prompt:
            raise SuperAgentsError("Write a prompt for the team first.")
        team = []
        seen = set()
        for raw in agents or []:
            if not isinstance(raw, dict):
                continue
            name = _clean(raw.get("name") or raw.get("handle"), 60)
            if not name or name.lower() in seen:
                continue
            seen.add(name.lower())
            team.append({"name": name,
                         "role": _clean(raw.get("role"), 200)
                                 or "Assistant",
                         "model": _clean(raw.get("model"), 200)
                                  or "hub-fast"})
        if len(team) < 2:
            raise SuperAgentsError(
                "This mode needs at least two agents.")
        rounds = max(1, min(5, int(rounds or 2)))
        messages = []

        def turn(agent, kind, text):
            system = (f"You are {agent['name']}, {agent['role']}, "
                      "one member of a LocalBotz agent team. Answer "
                      "helpfully and concisely; never invent facts.")
            handle = agent["name"].lower().replace(" ", "-")
            block = ""
            try:
                block = self.lessons_prompt_block(handle)
            except SuperAgentsError:
                block = ""
            if block:
                system += "\n\n" + block
            entry = {"agent": agent["name"], "role": agent["role"],
                     "model": agent["model"], "kind": kind,
                     "text": "", "error": None,
                     "ts": _iso(self._now_fn)}
            try:
                entry["text"] = self._chat(agent["model"], [
                    {"role": "system", "content": system},
                    {"role": "user", "content": text}]).strip()
            except Exception as exc:  # one agent failing is not fatal
                entry["error"] = str(exc) or exc.__class__.__name__
            messages.append(entry)
            return entry

        def transcript(entries):
            return "\n\n".join(
                f"{e['agent']} ({e['kind']}): "
                + (f"ERROR: {e['error']}" if e["error"]
                   else e["text"]) for e in entries)

        if mode == "parallel":
            with ThreadPoolExecutor(max_workers=len(team)) as pool:
                done = list(pool.map(
                    lambda a: self._parallel_turn(a, prompt), team))
            messages.extend(done)
        elif mode == "sequential":
            prior = []
            for agent in team:
                text = prompt if not prior else (
                    f"Original request:\n{prompt}\n\nWork so far:\n"
                    f"{transcript(prior)}\n\nContinue from your "
                    "role: build on it, fix gaps, do not repeat.")
                entry = turn(agent, "sequential", text)
                if not entry["error"] and entry["text"]:
                    prior.append(entry)
        elif mode == "iterative":
            lead, critics = team[0], team[1:]
            draft = turn(lead, "draft", prompt)
            for round_no in range(1, rounds + 1):
                if draft["error"]:
                    break
                critiques = []
                for critic in critics:
                    critiques.append(turn(
                        critic, f"critique-{round_no}",
                        f"Original request:\n{prompt}\n\nCurrent "
                        f"draft (round {round_no}):\n{draft['text']}"
                        "\n\nCritique from your role: name what is "
                        "wrong, missing or unclear, with concrete "
                        "fixes. Do not rewrite it."))
                draft = turn(
                    lead, f"revise-{round_no}",
                    f"Original request:\n{prompt}\n\nYour draft:\n"
                    f"{draft['text']}\n\nCritiques:\n"
                    f"{transcript(critiques)}\n\nRevise the draft, "
                    "incorporating the valid points. Output the "
                    "full revised answer only.")
        else:  # debate
            debaters, judge = team[:-1], team[-1] \
                if len(team) > 2 else (team, team[0])
            positions = [turn(
                a, "position",
                f"Question:\n{prompt}\n\nState your position from "
                "your role, with your strongest reasons. Be "
                "specific; note what would change your mind.")
                for a in debaters]
            for round_no in range(1, rounds + 1):
                positions = [turn(
                    a, f"rebuttal-{round_no}",
                    f"Question:\n{prompt}\n\nPositions so far:\n"
                    f"{transcript(positions)}\n\nRespond to the "
                    "strongest opposing point, concede what is "
                    "right, and sharpen your position.")
                    for a in debaters]
            turn(judge, "judgement",
                 f"Question:\n{prompt}\n\nDebate transcript:\n"
                 f"{transcript(messages)}\n\nAs judge, weigh the "
                 "arguments, say where the team agrees, where it "
                 "does not, and give the best final answer.")
        return {"mode": mode, "prompt": prompt, "agents": team,
                "rounds": rounds, "messages": messages,
                "final": next((m["text"] for m in reversed(messages)
                               if m["text"] and not m["error"]), "")}

    def _parallel_turn(self, agent, prompt):
        # Thread-safe single turn without touching shared messages.
        entry = {"agent": agent["name"], "role": agent["role"],
                 "model": agent["model"], "kind": "parallel",
                 "text": "", "error": None, "ts": _iso(self._now_fn)}
        try:
            entry["text"] = self._chat(agent["model"], [
                {"role": "system", "content":
                 f"You are {agent['name']}, {agent['role']}, one "
                 "member of a LocalBotz agent team."},
                {"role": "user", "content": prompt}]).strip()
        except Exception as exc:
            entry["error"] = str(exc) or exc.__class__.__name__
        return entry


def make_super_agents(sidecar):
    """Factory for the parent wiring in localbotz_sidecar.py."""
    return SuperAgentsStore(
        sidecar.data_dir, sidecar=sidecar,
        secret_getter=lambda name: sidecar.get_secret(name),
        secret_setter=lambda name, value:
            sidecar.store_secret(name, value),
        employees_provider=lambda: sidecar.employees_store())


def superagents_routes(store, method, path, query, body):
    """Route table for the parent to wire under /superagents/.

    Returns (status, payload) or None for unknown paths. Query is a
    dict of str->str (first value), body a dict. Webhook callers
    must pass body['_raw'] (str) and body['_headers'] (dict) so
    signatures can be verified over the exact bytes received.
    """
    body = body if isinstance(body, dict) else {}
    query = query or {}
    try:
        if path == "/superagents/overview" and method == "GET":
            return 200, store.overview()
        if path == "/superagents/settings" and method == "POST":
            return 200, {"settings": store.update_settings(body)}
        if path == "/superagents/onboarding/start" and method == "POST":
            return 200, store.start_onboarding(
                body.get("handle"), body.get("sources"),
                use_model=body.get("use_model") is not False)
        if path == "/superagents/onboarding" and method == "GET":
            return 200, store.get_onboarding(query.get("handle", ""))
        if path == "/superagents/onboarding/step" and method == "POST":
            return 200, store.complete_onboarding_step(
                body.get("handle"), body.get("step_id"),
                body.get("done") is not False)
        if path == "/superagents/work-event" and method == "POST":
            return 200, store.record_work_event(
                body.get("handle"), body.get("skill_area"),
                body.get("outcome"), body.get("note", ""),
                body.get("correction", ""), body.get("task_ref", ""))
        if path == "/superagents/expertise" and method == "GET":
            return 200, store.expertise(query.get("handle", ""))
        if path == "/superagents/lessons" and method == "GET":
            return 200, {"lessons": store.list_lessons(
                query.get("handle", ""), query.get("status", ""))}
        if path == "/superagents/lessons/review" and method == "POST":
            return 200, {"lesson": store.review_lesson(
                body.get("id"), body.get("decision"),
                body.get("edited_text", ""),
                body.get("reviewer_note", ""))}
        if path == "/superagents/lessons/prompt" and method == "GET":
            return 200, {"prompt_block": store.lessons_prompt_block(
                query.get("handle", ""))}
        if path == "/superagents/channels" and method == "GET":
            return 200, {"channels": store.list_channels(),
                         "platforms": PLATFORM_INFO}
        if path == "/superagents/channels/save" and method == "POST":
            return 200, {"channel": store.save_channel(body)}
        if path == "/superagents/channels/delete" \
                and method == "POST":
            return 200, store.delete_channel(body.get("id"))
        if path == "/superagents/channels/speak-up" \
                and method == "POST":
            channel = store._find_channel(body.get("channel_id"))
            return 200, store.evaluate_speak_up(
                channel["rules"], body.get("text", ""),
                bool(body.get("mentioned")),
                body.get("confidence", 1.0))
        if path == "/superagents/channels/webhook" \
                and method == "POST":
            raw = body.get("_raw")
            payload = body.get("payload") or {
                k: v for k, v in body.items()
                if not k.startswith("_")}
            return 200, store.handle_webhook(
                body.get("channel_id") or query.get("channel_id"),
                payload, headers=body.get("_headers"),
                raw_body=raw.encode() if isinstance(raw, str)
                else raw,
                send=bool(body.get("send")),
                confidence=body.get("confidence", 1.0),
                mentioned=body.get("mentioned"))
        if path == "/superagents/brief" and method == "POST":
            return 200, {"brief": store.morning_brief(
                body.get("handle", ""), body.get("tasks"),
                body.get("meetings"), body.get("reminders"),
                body.get("feed"),
                use_model=body.get("use_model") is not False,
                model=body.get("model") or "hub-fast")}
        if path == "/superagents/proactive/scan" and method == "POST":
            return 200, store.scan_unassigned(
                body.get("tasks"), body.get("agents"))
        if path == "/superagents/proactive/proposals" \
                and method == "GET":
            return 200, {"proposals": store.list_proposals(
                query.get("status", ""))}
        if path == "/superagents/proactive/decide" \
                and method == "POST":
            return 200, {"proposal": store.decide_proposal(
                body.get("id"), body.get("decision"))}
        if path == "/superagents/pages" and method == "GET":
            return 200, {"pages": store.list_pages()}
        if path == "/superagents/pages/create" and method == "POST":
            return 200, {"page": store.create_page(
                body.get("title"), body.get("sections"),
                body.get("markdown", ""),
                body.get("created_by", "user"))}
        if path == "/superagents/pages/get" and method == "GET":
            return 200, {"page": store.get_page(
                query.get("id", ""),
                query.get("versions") == "1")}
        if path == "/superagents/pages/section" and method == "POST":
            return 200, {"page": store.update_page_section(
                body.get("page_id"), body.get("section_id"),
                body.get("body"), body.get("heading"))}
        if path == "/superagents/pages/section/add" \
                and method == "POST":
            return 200, {"page": store.add_page_section(
                body.get("page_id"), body.get("heading"),
                body.get("body", ""))}
        if path == "/superagents/pages/propose" and method == "POST":
            return 200, {"proposal": store.propose_page_edit(
                body.get("page_id"), body.get("section_id"),
                body.get("new_body", ""), body.get("agent_handle", ""),
                body.get("rationale", ""))}
        if path == "/superagents/pages/decide" and method == "POST":
            return 200, store.decide_page_edit(
                body.get("page_id"), body.get("proposal_id"),
                body.get("decision"))
        if path == "/superagents/pages/versions" and method == "GET":
            return 200, {"versions": store.page_versions(
                query.get("id", ""))}
        if path == "/superagents/pages/diff" and method == "GET":
            return 200, store.page_diff(
                query.get("id", ""), query.get("from", 1),
                query.get("to") or None)
        if path == "/superagents/pages/restore" and method == "POST":
            return 200, {"page": store.restore_page_version(
                body.get("page_id"), body.get("version"))}
        if path == "/superagents/library" and method == "GET":
            return 200, {"documents": store.list_library()}
        if path == "/superagents/library/add" and method == "POST":
            return 200, {"document": store.add_library_document(
                body.get("title"), body.get("content"),
                body.get("kind", "document"), body.get("source", ""))}
        if path == "/superagents/library/delete" and method == "POST":
            return 200, store.delete_library_document(body.get("id"))
        if path == "/superagents/library/ask" and method == "POST":
            return 200, store.library_ask(
                body.get("question"), body.get("limit", 5),
                use_model=body.get("use_model") is not False,
                model=body.get("model") or "hub-fast")
        if path == "/superagents/team/run" and method == "POST":
            return 200, store.run_team_mode(
                body.get("mode"), body.get("prompt"),
                body.get("agents"), body.get("rounds", 2))
    except SuperAgentsError as exc:
        status = 404 if "not found" in str(exc).lower() else 400
        return status, {"error": str(exc)}
    return None
