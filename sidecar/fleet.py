"""LocalBotz Fleet / Agent IDE (Phase 3) — original Webginet Team code.

One JSON store (``<data_dir>/fleet/fleet.json``) holds schedules,
triggers, automations, run history, split-pane layouts, conversations,
orchestrations, reviews, SSH hosts, pairings and approvals.

Everything that touches the rest of LocalBotz is duck-typed through the
sidecar object (``employees_store()``, ``bots_store()``,
``coding_store()``) and every executor takes a mockable ``runner``
callable ``runner(agent, prompt, context) -> str | dict`` so tests never
need a model, GitHub, SSH or a network.

Security notes
--------------
* Webhook secrets and pairing codes/tokens are only ever stored as
  salted SHA-256 hashes; the plaintext is returned exactly once.
* SSH hosts store a key *path* only — never key material, never a
  password. Remote commands need explicit approval and are built as an
  argv list (no local shell).
* GitHub/Linear tokens are never persisted here; callers pass a token
  per request (from the vault / secret store) or a mock ``fetch_fn``.
"""
from __future__ import annotations

import copy
import hashlib
import hmac
import html as _html
import json
import os
import re
import secrets
import shlex
import shutil
import subprocess
import sys
import threading
import time
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from html.parser import HTMLParser
from pathlib import Path

STATUSES = ("idle", "running", "needs_approval", "error")
PANE_KINDS = ("agent", "terminal", "browser", "diff", "chat")
TRIGGER_KINDS = ("time", "webhook", "github")
GITHUB_EVENTS = ("pull_request.opened", "pull_request.synchronize",
                 "check_run.failed", "check_suite.failed",
                 "workflow_run.failed", "issues.opened", "push")
PAIRING_TTL_SECONDS = 600          # 10 minutes
MAX_PANES = 8
MAX_RUNS_KEPT = 500


class FleetError(ValueError):
    def __init__(self, message, status=400):
        super().__init__(message)
        self.status = status


def _now(now_fn=None) -> datetime:
    if now_fn is not None:
        value = now_fn()
        if isinstance(value, datetime):
            return value if value.tzinfo else value.replace(
                tzinfo=timezone.utc)
        return datetime.fromtimestamp(float(value), timezone.utc)
    return datetime.now(timezone.utc)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat(timespec="seconds")


def _clean(value, limit=500) -> str:
    return str(value or "").strip()[:limit]


def _id(prefix) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:10]}"


def _hash_secret(secret: str, salt: str) -> str:
    return hashlib.sha256(f"{salt}:{secret}".encode()).hexdigest()


def _secret_matches(secret: str, salt: str, digest: str) -> bool:
    return bool(secret) and hmac.compare_digest(
        _hash_secret(secret, salt), digest or "")


# --------------------------------------------------------------------------
# Trigger evaluation (pure functions — the heart of the scheduler)
# --------------------------------------------------------------------------

_TIME_RE = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)$")
_WEEKDAY_NAMES = {"mon": 0, "tue": 1, "wed": 2, "thu": 3, "fri": 4,
                  "sat": 5, "sun": 6, "weekdays": None, "daily": None}


def parse_weekdays(value) -> list[int]:
    """Accept [0..6] (Mon=0), names, 'weekdays', 'daily', 'mon-fri'."""
    if value in (None, "", "daily", "every day"):
        return list(range(7))
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("weekdays", "weekday", "mon-fri", "monday-friday"):
            return [0, 1, 2, 3, 4]
        if text in ("weekends", "weekend"):
            return [5, 6]
        parts = re.split(r"[,\s]+", text)
        value = [p for p in parts if p]
    days = set()
    for item in value or []:
        if isinstance(item, int) and 0 <= item <= 6:
            days.add(item)
        elif str(item).strip().isdigit() and 0 <= int(item) <= 6:
            days.add(int(item))
        elif str(item).strip().lower()[:3] in _WEEKDAY_NAMES:
            day = _WEEKDAY_NAMES[str(item).strip().lower()[:3]]
            if day is not None:
                days.add(day)
        else:
            raise FleetError(f"Unknown weekday: {item!r} "
                             "(use Mon..Sun or 0-6, Monday=0).")
    if not days:
        raise FleetError("Pick at least one weekday for the schedule.")
    return sorted(days)


def validate_trigger(trigger) -> dict:
    trigger = dict(trigger or {})
    kind = _clean(trigger.get("kind") or "time", 20).lower()
    if kind not in TRIGGER_KINDS:
        raise FleetError(f"Trigger kind must be one of {TRIGGER_KINDS}.")
    out = {"kind": kind}
    if kind == "time":
        at = _clean(trigger.get("time") or "09:00", 5)
        if not _TIME_RE.match(at):
            raise FleetError("Schedule time must look like 09:00 (24h).")
        out["time"] = at
        out["weekdays"] = parse_weekdays(trigger.get("weekdays",
                                                     "weekdays"))
    elif kind == "webhook":
        out["event"] = _clean(trigger.get("event"), 80)
        filters = trigger.get("filters") or {}
        if not isinstance(filters, dict):
            raise FleetError("Webhook filters must be an object.")
        out["filters"] = {str(k)[:80]: v for k, v in
                          list(filters.items())[:20]}
    else:  # github
        event = _clean(trigger.get("event")
                       or "pull_request.opened", 60)
        if event not in GITHUB_EVENTS:
            raise FleetError(
                f"GitHub event must be one of {GITHUB_EVENTS}.")
        out["event"] = event
        out["repo"] = _clean(trigger.get("repo"), 120)
        out["branch"] = _clean(trigger.get("branch"), 120)
        # Polling config: how often LocalBotz would ask GitHub for new
        # events when no public webhook endpoint exists.
        try:
            poll = int(trigger.get("poll_minutes") or 15)
        except (TypeError, ValueError):
            poll = 15
        out["poll_minutes"] = max(1, min(poll, 1440))
    return out


def _scheduled_on(trigger: dict, day) -> datetime:
    hour, minute = (int(p) for p in trigger["time"].split(":"))
    return datetime(day.year, day.month, day.day, hour, minute,
                    tzinfo=timezone.utc)


def schedule_due(schedule: dict, now: datetime) -> bool:
    """True when a time-trigger schedule should fire at ``now``.

    Fires once per scheduled day: due from the scheduled minute until
    the end of that UTC day, unless ``last_fired_key`` already covers
    that date. (Times are stored/compared in UTC; the UI labels them.)
    """
    if not schedule.get("enabled", True):
        return False
    trigger = schedule.get("trigger") or {}
    if trigger.get("kind") != "time":
        return False
    if now.weekday() not in trigger.get("weekdays", list(range(7))):
        return False
    moment = _scheduled_on(trigger, now.date())
    if now < moment:
        return False
    return schedule.get("last_fired_key") != now.date().isoformat()


def next_run_at(schedule: dict, now: datetime) -> str | None:
    trigger = schedule.get("trigger") or {}
    if trigger.get("kind") != "time" or not schedule.get("enabled", True):
        return None
    for offset in range(8):
        day = (now + timedelta(days=offset)).date()
        if day.weekday() not in trigger.get("weekdays", []):
            continue
        moment = _scheduled_on(trigger, day)
        if moment > now:
            return _iso(moment)
    return None


def _dotted(payload, dotted: str):
    node = payload
    for part in str(dotted).split("."):
        if not isinstance(node, dict) or part not in node:
            return None
        node = node[part]
    return node


def match_webhook(trigger: dict, payload: dict) -> bool:
    if (trigger or {}).get("kind") != "webhook":
        return False
    payload = payload or {}
    wanted = trigger.get("event") or ""
    if wanted:
        got = str(payload.get("event") or payload.get("type") or "")
        if got != wanted:
            return False
    for key, expected in (trigger.get("filters") or {}).items():
        if _dotted(payload, key) != expected:
            return False
    return True


def match_github_event(trigger: dict, payload: dict) -> bool:
    """Match a GitHub webhook/poll payload against a trigger config."""
    if (trigger or {}).get("kind") != "github":
        return False
    payload = payload or {}
    repo = _dotted(payload, "repository.full_name") or ""
    if trigger.get("repo") and repo.lower() != trigger["repo"].lower():
        return False
    event = trigger.get("event") or ""
    action = str(payload.get("action") or "")
    if event == "pull_request.opened":
        if not (payload.get("pull_request") and action == "opened"):
            return False
    elif event == "pull_request.synchronize":
        if not (payload.get("pull_request")
                and action in ("synchronize", "reopened")):
            return False
    elif event in ("check_run.failed", "check_suite.failed",
                   "workflow_run.failed"):
        key = event.split(".")[0]
        node = payload.get(key) or {}
        conclusion = str(node.get("conclusion") or "").lower()
        if conclusion not in ("failure", "timed_out", "cancelled",
                              "action_required"):
            return False
        if action and action not in ("completed", ""):
            return False
    elif event == "issues.opened":
        if not (payload.get("issue") and action == "opened"
                and not payload.get("pull_request")):
            return False
    elif event == "push":
        if not (payload.get("commits") is not None
                and str(payload.get("ref") or "").startswith(
                    "refs/heads/")):
            return False
    else:
        return False
    branch = trigger.get("branch") or ""
    if branch:
        candidates = [
            _dotted(payload, "pull_request.base.ref"),
            _dotted(payload, "check_run.check_suite.head_branch"),
            _dotted(payload, "check_suite.head_branch"),
            _dotted(payload, "workflow_run.head_branch"),
            str(payload.get("ref") or "").removeprefix("refs/heads/"),
        ]
        if branch not in [c for c in candidates if c]:
            return False
    return True


def github_event_summary(payload: dict) -> str:
    payload = payload or {}
    pr = payload.get("pull_request") or {}
    if pr:
        return (f"PR #{pr.get('number', '?')} "
                f"{pr.get('title', '')} "
                f"({payload.get('action', '')})").strip()
    for key in ("check_run", "check_suite", "workflow_run"):
        node = payload.get(key)
        if node:
            return (f"{key.replace('_', ' ')} "
                    f"{node.get('name', '')} -> "
                    f"{node.get('conclusion', node.get('status', ''))}"
                    ).strip()
    issue = payload.get("issue") or {}
    if issue:
        return f"Issue #{issue.get('number', '?')} {issue.get('title', '')}"
    if payload.get("commits") is not None:
        return f"Push to {payload.get('ref', '')} " \
               f"({len(payload.get('commits') or [])} commits)"
    return "GitHub event"


# --------------------------------------------------------------------------
# Automation templates
# --------------------------------------------------------------------------

AUTOMATION_TEMPLATES = [
    {"id": "nightly-deps", "name": "Nightly dependency update",
     "description": "Every weekday night, check for outdated "
                    "dependencies, update the safe ones and summarise.",
     "trigger": {"kind": "time", "weekdays": "weekdays",
                 "time": "02:00"},
     "prompt": "Check this project's dependencies for updates. Apply "
               "patch/minor updates that are safe, run the tests, and "
               "summarise what changed and anything that needs a "
               "human decision. Do not merge anything yourself."},
    {"id": "weekly-triage", "name": "Weekly issue triage",
     "description": "Monday 9am: sort new issues by impact and draft "
                    "replies.",
     "trigger": {"kind": "time", "weekdays": [0], "time": "09:00"},
     "prompt": "Triage the open issues: group duplicates, rank by user "
               "impact, label what you can, and draft a short reply "
               "for each new issue for my approval."},
    {"id": "pr-review", "name": "Review every new pull request",
     "description": "When a PR is opened, review the diff and flag "
                    "risks before a human looks.",
     "trigger": {"kind": "github", "event": "pull_request.opened",
                 "poll_minutes": 10},
     "prompt": "Review the pull request that just opened. Summarise "
               "the change, call out bugs, security issues and "
               "missing tests with file/line references, and suggest "
               "fixes. Do not approve or merge."},
    {"id": "failing-checks", "name": "Fix failing checks",
     "description": "When CI fails, diagnose the failure and propose "
                    "a fix.",
     "trigger": {"kind": "github", "event": "check_run.failed",
                 "poll_minutes": 10},
     "prompt": "A CI check just failed. Read the failing check output, "
               "find the root cause in the code, propose the smallest "
               "fix, and explain how to verify it."},
    {"id": "morning-brief", "name": "Weekday morning brief",
     "description": "Weekdays 9am: what changed, what is blocked, "
                    "what needs me.",
     "trigger": {"kind": "time", "weekdays": "weekdays",
                 "time": "09:00"},
     "prompt": "Give me a short morning brief: what finished since "
               "yesterday, what is blocked, and the three things that "
               "most need my decision today."},
]


# --------------------------------------------------------------------------
# Split-pane layouts
# --------------------------------------------------------------------------

def validate_layout(layout) -> dict:
    layout = dict(layout or {})
    panes = layout.get("panes") or []
    if not isinstance(panes, list) or not 1 <= len(panes) <= MAX_PANES:
        raise FleetError(f"A layout needs 1-{MAX_PANES} panes.")
    seen, clean_panes = set(), []
    for pane in panes:
        pane = dict(pane or {})
        kind = _clean(pane.get("kind") or "agent", 20).lower()
        if kind not in PANE_KINDS:
            raise FleetError(f"Pane kind must be one of {PANE_KINDS}.")
        pane_id = _clean(pane.get("id"), 60) or _id("pane")
        if pane_id in seen:
            raise FleetError(f"Duplicate pane id: {pane_id}")
        seen.add(pane_id)
        clean_panes.append({
            "id": pane_id, "kind": kind,
            "title": _clean(pane.get("title") or kind.title(), 80),
            "ref": _clean(pane.get("ref"), 300),
        })
    ratios = layout.get("ratios")
    if ratios is None:
        ratios = [round(1 / len(clean_panes), 4)] * len(clean_panes)
    if (not isinstance(ratios, list)
            or len(ratios) != len(clean_panes)):
        raise FleetError("Layout ratios must match the pane count.")
    try:
        ratios = [float(r) for r in ratios]
    except (TypeError, ValueError):
        raise FleetError("Layout ratios must be numbers.")
    max_ratio = 1.0 if len(ratios) == 1 else 0.92
    if any(r < 0.08 or r > max_ratio for r in ratios):
        raise FleetError("Each pane needs 8%-92% of the space.")
    total = sum(ratios)
    if not 0.9 <= total <= 1.1:
        raise FleetError("Layout ratios must add up to about 1.")
    ratios = [round(r / total, 4) for r in ratios]
    direction = _clean(layout.get("direction") or "row", 10).lower()
    if direction not in ("row", "column"):
        raise FleetError("Layout direction must be row or column.")
    return {"name": _clean(layout.get("name") or "Layout", 80),
            "panes": clean_panes, "ratios": ratios,
            "direction": direction}


# --------------------------------------------------------------------------
# Conversations: chat <-> terminal transcript transfer
# --------------------------------------------------------------------------

def transcript_to_text(messages) -> str:
    lines = []
    for msg in messages or []:
        role = _clean(msg.get("role") or "user", 20)
        lines.append(f"[{role}] {msg.get('content', '')}")
    return "\n\n".join(lines)


def text_to_messages(text: str) -> list[dict]:
    """Parse '[role] ...' transcript text back into messages."""
    messages, current = [], None
    for line in str(text or "").splitlines():
        match = re.match(r"^\[(user|assistant|system|agent|terminal)\]\s?(.*)$",
                         line)
        if match:
            if current:
                messages.append(current)
            current = {"role": match.group(1),
                       "content": match.group(2)}
        elif current is not None:
            current["content"] += "\n" + line
        elif line.strip():
            current = {"role": "user", "content": line}
    if current:
        messages.append(current)
    for msg in messages:
        msg["content"] = msg["content"].strip()
    return [m for m in messages if m["content"]]


# --------------------------------------------------------------------------
# Orchestration: rule-based split (hub-model split is injectable)
# --------------------------------------------------------------------------

def split_task(task: str, workers: list[str],
               coordinator_fn=None) -> list[dict]:
    """Split a big task into one subtask per worker (max len(workers)).

    ``coordinator_fn(task, workers)`` may return a list of strings or
    dicts (e.g. from a hub model); anything unusable falls back to the
    deterministic rule split so orchestration never hard-fails.
    """
    task = _clean(task, 20000)
    if not task:
        raise FleetError("Describe the big task first.")
    workers = [w for w in (workers or []) if _clean(w, 80)] or ["agent"]
    pieces: list[str] = []
    if coordinator_fn is not None:
        try:
            result = coordinator_fn(task, workers)
            if isinstance(result, str):
                result = json.loads(result)
            for item in result or []:
                text = item.get("prompt") or item.get("title") \
                    if isinstance(item, dict) else item
                if _clean(text, 4000):
                    pieces.append(_clean(text, 4000))
        except Exception:
            pieces = []
    if not pieces:
        lines = [re.sub(r"^\s*(?:[-*•]|\d+[.)])\s*", "", line).strip()
                 for line in task.splitlines()]
        pieces = [line for line in lines if len(line) > 3]
    if len(pieces) <= 1:
        sentences = [s.strip() for s in
                     re.split(r"(?<=[.!?])\s+", task) if len(s.strip()) > 3]
        pieces = sentences if len(sentences) > 1 else []
    if not pieces:
        phases = [
            f"Plan and investigate: {task}",
            f"Implement the core change: {task}",
            f"Write/adjust tests and verify: {task}",
            f"Review, document and polish: {task}",
        ]
        pieces = phases[:len(workers)]
    # Merge overflow into the last worker instead of dropping work.
    if len(pieces) > len(workers):
        pieces = pieces[:len(workers) - 1] + [
            "\n".join(pieces[len(workers) - 1:])]
    subtasks = []
    for index, piece in enumerate(pieces):
        subtasks.append({
            "id": _id("sub"), "worker": workers[index % len(workers)],
            "title": _clean(piece.splitlines()[0], 100),
            "prompt": piece, "status": "queued", "result": "",
            "diff": "", "worktree": "", "branch": "",
            "decision": "", "error": "",
        })
    return subtasks


# --------------------------------------------------------------------------
# Diff review helpers
# --------------------------------------------------------------------------

def parse_diff(diff: str) -> dict:
    files, current = [], None
    additions = deletions = 0
    for raw in str(diff or "").splitlines():
        if raw.startswith("diff --git "):
            path = raw.split(" b/", 1)[-1].strip()
            current = {"path": path, "hunks": [], "additions": 0,
                       "deletions": 0}
            files.append(current)
        elif raw.startswith("+++ b/"):
            if current is None:
                current = {"path": raw[6:].strip(), "hunks": [],
                           "additions": 0, "deletions": 0}
                files.append(current)
            else:
                current["path"] = raw[6:].strip()
        elif raw.startswith("@@"):
            match = re.search(r"\+(\d+)", raw)
            if current is None:
                current = {"path": "(diff)", "hunks": [],
                           "additions": 0, "deletions": 0}
                files.append(current)
            current["hunks"].append({
                "header": raw, "lines": [],
                "_next_new": int(match.group(1)) if match else 1})
        elif current is not None and current["hunks"]:
            hunk = current["hunks"][-1]
            kind = ("add" if raw.startswith("+")
                    else "del" if raw.startswith("-") else "ctx")
            line_no = None
            if kind in ("add", "ctx"):
                line_no = hunk["_next_new"]
                hunk["_next_new"] += 1
            if kind == "add":
                additions += 1
                current["additions"] += 1
            elif kind == "del":
                deletions += 1
                current["deletions"] += 1
            hunk["lines"].append({"kind": kind, "text": raw,
                                  "new_line": line_no})
    for file in files:
        for hunk in file["hunks"]:
            hunk.pop("_next_new", None)
    return {"files": files, "additions": additions,
            "deletions": deletions,
            "changed_files": len(files)}


def draft_commit_message(diff: str, title: str = "") -> str:
    parsed = parse_diff(diff)
    paths = [f["path"] for f in parsed["files"]]
    if title:
        subject = _clean(title, 72)
    elif len(paths) == 1:
        subject = f"Update {Path(paths[0]).name}"
    elif paths:
        areas = sorted({Path(p).parts[0] if Path(p).parts else p
                        for p in paths})
        subject = f"Update {', '.join(areas[:3])}"[:72]
    else:
        subject = "Update project"
    body = [f"- {f['path']} (+{f['additions']} -{f['deletions']})"
            for f in parsed["files"][:20]]
    return subject + ("\n\n" + "\n".join(body) if body else "")


def draft_pr_body(diff: str, title: str = "", summary: str = "") -> str:
    parsed = parse_diff(diff)
    lines = [f"## {title or 'Summary'}", "",
             summary or "Agent-prepared change, reviewed in LocalBotz "
                        "Fleet before opening this PR.", "",
             "## Changes"]
    lines += [f"- `{f['path']}` (+{f['additions']} "
              f"-{f['deletions']})" for f in parsed["files"][:30]] \
        or ["- (no file changes detected)"]
    lines += ["", "## Test plan",
              "- [ ] Existing test suite passes",
              "- [ ] Manual check of the changed behaviour", "",
              f"Totals: {parsed['changed_files']} files, "
              f"+{parsed['additions']} -{parsed['deletions']}."]
    return "\n".join(lines)


def failing_check_prompt(payload: dict) -> str:
    payload = payload or {}
    node = (payload.get("check_run") or payload.get("workflow_run")
            or payload.get("check_suite") or {})
    name = node.get("name") or "CI check"
    url = node.get("html_url") or node.get("details_url") or ""
    output = node.get("output") or {}
    detail = _clean(output.get("summary") or output.get("text")
                    or node.get("conclusion") or "failed", 4000)
    repo = _dotted(payload, "repository.full_name") or "the repo"
    return (f"The check '{name}' failed in {repo}.\n"
            f"Details: {detail}\n"
            + (f"Check URL: {url}\n" if url else "")
            + "Find the root cause, propose the smallest fix, and say "
              "how to verify it. Do not merge anything yourself.")


# --------------------------------------------------------------------------
# Design Mode: extract element HTML / styles / selector from pasted HTML
# (the live iframe picker uses DESIGN_PICKER_SCRIPT below for
# same-origin / srcdoc previews; paste-HTML is the honest fallback for
# cross-origin pages the browser will not let us inspect.)
# --------------------------------------------------------------------------

DESIGN_PICKER_SCRIPT = r"""
(function () {
  if (window.__localbotzDesignPicker) return;
  window.__localbotzDesignPicker = true;
  var last = null;
  function selector(el) {
    var parts = [];
    while (el && el.nodeType === 1 && parts.length < 6) {
      var part = el.tagName.toLowerCase();
      if (el.id) { parts.unshift(part + '#' + el.id); break; }
      if (el.className && typeof el.className === 'string') {
        var cls = el.className.trim().split(/\s+/).slice(0, 3);
        if (cls[0]) part += '.' + cls.join('.');
      }
      var parent = el.parentElement;
      if (parent) {
        var same = Array.prototype.filter.call(parent.children,
          function (c) { return c.tagName === el.tagName; });
        if (same.length > 1) {
          part += ':nth-of-type(' + (same.indexOf(el) + 1) + ')';
        }
      }
      parts.unshift(part);
      el = parent;
    }
    return parts.join(' > ');
  }
  document.addEventListener('mouseover', function (ev) {
    if (last) last.style.outline = '';
    last = ev.target;
    if (last && last.style) last.style.outline = '2px solid #0f766e';
  }, true);
  document.addEventListener('click', function (ev) {
    ev.preventDefault(); ev.stopPropagation();
    var el = ev.target;
    var cs = window.getComputedStyle(el);
    var styles = {};
    ['display','position','width','height','margin','padding','color',
     'background-color','font-size','font-weight','border-radius',
     'flex-direction','gap'].forEach(function (k) {
       styles[k] = cs.getPropertyValue(k);
     });
    window.parent.postMessage({ type: 'localbotz-design-pick',
      selector: selector(el), html: el.outerHTML.slice(0, 4000),
      text: (el.innerText || '').slice(0, 500), styles: styles,
      tag: el.tagName.toLowerCase() }, '*');
  }, true);
})();
"""

_VOID_TAGS = {"area", "base", "br", "col", "embed", "hr", "img",
              "input", "link", "meta", "param", "source", "track",
              "wbr"}


class _Node:
    __slots__ = ("tag", "attrs", "children", "parent", "start", "end",
                 "text_parts")

    def __init__(self, tag, attrs, parent, start):
        self.tag, self.attrs, self.parent = tag, attrs, parent
        self.children, self.text_parts = [], []
        self.start, self.end = start, None

    @property
    def classes(self):
        return (self.attrs.get("class") or "").split()

    def text(self):
        parts = list(self.text_parts)
        for child in self.children:
            parts.append(child.text())
        return " ".join(p for p in parts if p).strip()


class _TreeParser(HTMLParser):
    def __init__(self, source):
        super().__init__(convert_charrefs=True)
        self.source = source
        self.line_offsets = [0]
        for match in re.finditer("\n", source):
            self.line_offsets.append(match.end())
        self.root = _Node("#root", {}, None, 0)
        self.stack = [self.root]
        self.style_texts = []

    def _offset(self):
        line, col = self.getpos()
        base = self.line_offsets[line - 1] \
            if line - 1 < len(self.line_offsets) else len(self.source)
        return base + col

    def handle_starttag(self, tag, attrs):
        node = _Node(tag, dict(attrs), self.stack[-1], self._offset())
        self.stack[-1].children.append(node)
        if tag in _VOID_TAGS:
            node.end = node.start + len(self.get_starttag_text() or "")
        else:
            self.stack.append(node)

    def handle_startendtag(self, tag, attrs):
        node = _Node(tag, dict(attrs), self.stack[-1], self._offset())
        node.end = node.start + len(self.get_starttag_text() or "")
        self.stack[-1].children.append(node)

    def handle_endtag(self, tag):
        for index in range(len(self.stack) - 1, 0, -1):
            if self.stack[index].tag == tag:
                end = self.source.find(">", self._offset())
                for node in self.stack[index:]:
                    node.end = (end + 1) if end >= 0 else len(self.source)
                del self.stack[index:]
                return

    def handle_data(self, data):
        if self.stack[-1].tag == "style":
            self.style_texts.append(data)
        elif data.strip():
            self.stack[-1].text_parts.append(data.strip())


def _css_selector(node: _Node) -> str:
    parts = []
    current = node
    while current is not None and current.tag not in (
            "#root", "html", "body") and len(parts) < 6:
        part = current.tag
        if current.attrs.get("id"):
            parts.append(f"{part}#{current.attrs['id']}")
            break
        if current.classes:
            part += "." + ".".join(current.classes[:3])
        parent = current.parent
        if parent is not None:
            same = [c for c in parent.children
                    if c.tag == current.tag]
            if len(same) > 1:
                part += f":nth-of-type({same.index(current) + 1})"
        parts.append(part)
        current = parent
    return " > ".join(reversed(parts))


def _parse_style_rules(css: str) -> list[tuple[str, dict]]:
    rules = []
    for match in re.finditer(r"([^{}]+)\{([^{}]*)\}", css or ""):
        decls = {}
        for decl in match.group(2).split(";"):
            if ":" in decl:
                key, value = decl.split(":", 1)
                decls[key.strip()] = value.strip()
        for selector in match.group(1).split(","):
            rules.append((selector.strip(), decls))
    return rules


def _simple_selector_matches(selector: str, node: _Node) -> bool:
    """Match the last compound of a selector (tag/#id/.class)."""
    compound = re.split(r"[\s>+~]+", selector.strip())[-1]
    compound = re.sub(r"::?[a-z-]+(\([^)]*\))?", "", compound)
    if not compound or compound == "*":
        return bool(compound)
    tag = re.match(r"^[a-zA-Z][\w-]*", compound)
    if tag and tag.group(0).lower() != node.tag:
        return False
    for wanted_id in re.findall(r"#([\w-]+)", compound):
        if node.attrs.get("id") != wanted_id:
            return False
    return all(cls in node.classes
               for cls in re.findall(r"\.([\w-]+)", compound))


def extract_design(html_text: str, selector_hint: str = "",
                   text_hint: str = "") -> dict:
    """Find an element in pasted HTML and describe it for an agent.

    Selection order: exact ``#id`` / ``.class`` / tag from
    ``selector_hint``, then an element containing ``text_hint``, then
    the first meaningful body element.
    """
    source = str(html_text or "")
    if not source.strip():
        raise FleetError("Paste some HTML first (or pick an element "
                         "in the preview).")
    parser = _TreeParser(source)
    parser.feed(source)
    nodes = []

    def walk(node):
        for child in node.children:
            if child.tag not in ("style", "script", "head", "meta",
                                 "link", "title"):
                nodes.append(child)
            walk(child)
    walk(parser.root)
    if not nodes:
        raise FleetError("No elements found in that HTML.")
    hint = _clean(selector_hint, 200)
    chosen = None
    if hint:
        for node in nodes:
            if _css_selector(node) == hint \
                    or _simple_selector_matches(hint, node):
                chosen = node
                break
    if chosen is None and text_hint:
        needle = _clean(text_hint, 200).lower()
        chosen = next((n for n in nodes
                       if needle in n.text().lower()
                       and not n.children), None) or next(
            (n for n in nodes if needle in n.text().lower()), None)
    if chosen is None:
        chosen = next((n for n in nodes
                       if n.tag not in ("html", "body")), nodes[0])
    end = chosen.end if chosen.end is not None else len(source)
    outer = source[chosen.start:end].strip()[:4000]
    styles = {}
    for selector, decls in _parse_style_rules(
            "\n".join(parser.style_texts)):
        if _simple_selector_matches(selector, chosen):
            styles.update(decls)
    inline = chosen.attrs.get("style") or ""
    for decl in inline.split(";"):
        if ":" in decl:
            key, value = decl.split(":", 1)
            styles[key.strip()] = value.strip()
    return {
        "tag": chosen.tag,
        "selector": _css_selector(chosen),
        "html": outer,
        "text": _clean(chosen.text(), 500),
        "attributes": {k: v for k, v in chosen.attrs.items()
                       if v is not None},
        "styles": styles,
        "source": "paste-html",
    }


def design_capture_prompt(capture: dict) -> str:
    capture = capture or {}
    styles = "\n".join(f"  {k}: {v};"
                        for k, v in (capture.get("styles")
                                     or {}).items())
    return ("I picked this element in Design Mode. Match / adjust it "
            "as I describe next.\n\n"
            f"Selector: `{capture.get('selector', '')}`\n"
            f"Tag: <{capture.get('tag', '')}>\n"
            + (f"Text: {capture['text']}\n" if capture.get("text")
               else "")
            + f"\nHTML:\n```html\n{capture.get('html', '')}\n```\n"
            + (f"\nStyles:\n```css\n{styles}\n```\n" if styles else ""))


# --------------------------------------------------------------------------
# QR code (byte mode, EC level M, versions 1-10, fixed mask 0) —
# stdlib-only so the mobile pairing page works in the bundled sidecar.
# --------------------------------------------------------------------------

_QR_M = {  # version: (total codewords, ec/block, [(blocks, data/block)])
    1: (26, 10, [(1, 16)]), 2: (44, 16, [(1, 28)]),
    3: (70, 26, [(1, 44)]), 4: (100, 18, [(2, 32)]),
    5: (134, 24, [(2, 43)]), 6: (172, 16, [(4, 27)]),
    7: (196, 18, [(4, 31)]), 8: (242, 22, [(2, 38), (2, 39)]),
    9: (292, 22, [(3, 36), (2, 37)]),
    10: (346, 26, [(4, 43), (1, 44)]),
}
_QR_ALIGN = {1: [], 2: [6, 18], 3: [6, 22], 4: [6, 26], 5: [6, 30],
             6: [6, 34], 7: [6, 22, 38], 8: [6, 24, 42],
             9: [6, 26, 46], 10: [6, 28, 50]}
_QR_REMAINDER = {1: 0, 2: 7, 3: 7, 4: 7, 5: 7, 6: 7, 7: 0, 8: 0,
                 9: 0, 10: 0}
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256
_x = 1
for _i in range(255):
    _GF_EXP[_i] = _x
    _GF_LOG[_x] = _i
    _x <<= 1
    if _x & 0x100:
        _x ^= 0x11D
for _i in range(255, 512):
    _GF_EXP[_i] = _GF_EXP[_i - 255]


def _gf_mul(a, b):
    return 0 if a == 0 or b == 0 else _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_ec(data: bytes, ec_len: int) -> bytes:
    generator = [1]
    for i in range(ec_len):               # prod (x - alpha^i)
        nxt = [0] * (len(generator) + 1)
        for j, coef in enumerate(generator):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, _GF_EXP[i])
        generator = nxt
    remainder = [0] * ec_len
    for byte in data:
        factor = byte ^ remainder.pop(0)
        remainder.append(0)
        for j in range(ec_len):
            remainder[j] ^= _gf_mul(generator[j + 1], factor)
    return bytes(remainder)


def _qr_data_codewords(payload: bytes, version: int) -> bytes:
    total, _ec, groups = _QR_M[version]
    data_capacity = sum(count * size for count, size in groups)
    bits = []

    def push(value, length):
        for i in range(length - 1, -1, -1):
            bits.append((value >> i) & 1)
    push(0b0100, 4)                       # byte mode
    push(len(payload), 8 if version <= 9 else 16)
    for byte in payload:
        push(byte, 8)
    capacity_bits = data_capacity * 8
    if len(bits) > capacity_bits:
        raise FleetError("Text is too long for a pairing QR code.")
    push(0, min(4, capacity_bits - len(bits)))
    while len(bits) % 8:
        bits.append(0)
    pad = [0xEC, 0x11]
    index = 0
    while len(bits) < capacity_bits:
        push(pad[index % 2], 8)
        index += 1
    out = bytearray()
    for i in range(0, len(bits), 8):
        byte = 0
        for bit in bits[i:i + 8]:
            byte = (byte << 1) | bit
        out.append(byte)
    return bytes(out)


def _bch(data: int, ec_bits: int, generator: int) -> int:
    """BCH codeword: data shifted left with its remainder appended."""
    value = data << ec_bits
    while value.bit_length() >= generator.bit_length():
        value ^= generator << (value.bit_length()
                                - generator.bit_length())
    return (data << ec_bits) | value


def qr_matrix(text: str) -> list[list[bool]]:
    payload = str(text).encode("utf-8")
    version = None
    for candidate in range(1, 11):
        _total, _ec, groups = _QR_M[candidate]
        capacity = sum(c * s for c, s in groups)
        header = 2 if candidate <= 9 else 3
        if len(payload) + header <= capacity:
            version = candidate
            break
    if version is None:
        raise FleetError("Text is too long for a pairing QR code.")
    _total, ec_len, groups = _QR_M[version]
    data = _qr_data_codewords(payload, version)
    blocks, offset = [], 0
    for count, size in groups:
        for _ in range(count):
            block = data[offset:offset + size]
            offset += size
            blocks.append((block, _rs_ec(block, ec_len)))
    interleaved = bytearray()
    for i in range(max(len(b[0]) for b in blocks)):
        for block, _ecb in blocks:
            if i < len(block):
                interleaved.append(block[i])
    for i in range(ec_len):
        for _block, ecb in blocks:
            interleaved.append(ecb[i])
    bits = []
    for byte in interleaved:
        bits.extend((byte >> i) & 1 for i in range(7, -1, -1))
    bits.extend([0] * _QR_REMAINDER[version])

    size = version * 4 + 17
    modules = [[None] * size for _ in range(size)]

    def set_module(row, col, value):
        if 0 <= row < size and 0 <= col < size:
            modules[row][col] = value

    def finder(top, left):
        for dr in range(-1, 8):
            for dc in range(-1, 8):
                row, col = top + dr, left + dc
                if not (0 <= row < size and 0 <= col < size):
                    continue
                dark = (dr in (0, 6) and 0 <= dc <= 6) \
                    or (dc in (0, 6) and 0 <= dr <= 6) \
                    or (2 <= dr <= 4 and 2 <= dc <= 4)
                modules[row][col] = dark
    finder(0, 0)
    finder(0, size - 7)
    finder(size - 7, 0)
    for i in range(8, size - 8):          # timing
        modules[6][i] = modules[i][6] = (i % 2 == 0)
    centers = _QR_ALIGN[version]
    for row in centers:
        for col in centers:
            if (row < 9 and col < 9) or (row < 9 and col > size - 10) \
                    or (row > size - 10 and col < 9):
                continue  # finder corners, not alignment patterns
            for dr in range(-2, 3):
                for dc in range(-2, 3):
                    modules[row + dr][col + dc] = \
                        max(abs(dr), abs(dc)) != 1
    # Reserve format-information areas (filled after data placement).
    for i in range(9):
        if modules[8][i] is None:
            modules[8][i] = False
        if modules[i][8] is None:
            modules[i][8] = False
    for i in range(8):
        if modules[8][size - 1 - i] is None:
            modules[8][size - 1 - i] = False
        if modules[size - 1 - i][8] is None:
            modules[size - 1 - i][8] = False
    modules[size - 8][8] = True           # dark module
    if version >= 7:                      # version information
        version_bits = _bch(version, 12, 0x1F25)
        for i in range(18):
            bit = bool((version_bits >> i) & 1)
            modules[i // 3][size - 11 + i % 3] = bit
            modules[size - 11 + i % 3][i // 3] = bit
    # Data placement, zig-zag from bottom-right, mask 0: (r+c) even.
    bit_index, col = 0, size - 1
    upward = True
    while col > 0:
        if col == 6:
            col -= 1
        rows = range(size - 1, -1, -1) if upward else range(size)
        for row in rows:
            for dc in (0, -1):
                c = col + dc
                if modules[row][c] is None:
                    bit = bits[bit_index] if bit_index < len(bits) else 0
                    bit_index += 1
                    if (row + c) % 2 == 0:
                        bit ^= 1
                    modules[row][c] = bool(bit)
        col -= 2
        upward = not upward
    # Format information: EC level M = 00, mask 000, BCH + xor mask.
    format_bits = _bch(0b00000, 10, 0x537) ^ 0x5412

    def format_bit(i):
        return bool((format_bits >> i) & 1)
    for i in range(15):                   # vertical copy
        if i < 6:
            modules[i][8] = format_bit(i)
        elif i < 8:
            modules[i + 1][8] = format_bit(i)
        else:
            modules[size - 15 + i][8] = format_bit(i)
    for i in range(15):                   # horizontal copy
        if i < 8:
            modules[8][size - i - 1] = format_bit(i)
        elif i < 9:
            modules[8][15 - i] = format_bit(i)
        else:
            modules[8][14 - i] = format_bit(i)
    modules[size - 8][8] = True
    return [[bool(cell) for cell in row] for row in modules]


def qr_svg_data_url(text: str, scale: int = 6) -> str:
    import base64
    matrix = qr_matrix(text)
    size = len(matrix)
    quiet = 4
    dim = (size + quiet * 2) * scale
    rects = "".join(
        f'<rect x="{(col + quiet) * scale}" y="{(row + quiet) * scale}"'
        f' width="{scale}" height="{scale}"/>'
        for row, cells in enumerate(matrix)
        for col, dark in enumerate(cells) if dark)
    svg = (f'<svg xmlns="http://www.w3.org/2000/svg" width="{dim}" '
           f'height="{dim}" viewBox="0 0 {dim} {dim}">'
           f'<rect width="{dim}" height="{dim}" fill="#ffffff"/>'
           f'<g fill="#111111">{rects}</g></svg>')
    return "data:image/svg+xml;base64," + base64.b64encode(
        svg.encode()).decode()


# --------------------------------------------------------------------------
# Terminal sessions (POSIX PTY when available, pipe fallback elsewhere)
# --------------------------------------------------------------------------

class TerminalSession:
    """One CLI-agent / shell session the Fleet page can poll and type
    into. POSIX uses a real PTY (stdlib ``pty``); Windows and other
    platforms get an honest pipe-based command runner — output still
    streams, but full-screen TUIs may not render."""

    def __init__(self, argv, cwd="", label=""):
        if isinstance(argv, str):
            argv = shlex.split(argv)
        argv = [str(a) for a in (argv or []) if str(a)]
        if not argv:
            raise FleetError("Choose a command for the terminal.")
        if cwd and not Path(cwd).expanduser().is_dir():
            raise FleetError(f"That folder does not exist: {cwd}")
        self.id = _id("term")
        self.argv = argv
        self.label = _clean(label, 80) or " ".join(argv)
        self.cwd = str(Path(cwd).expanduser()) if cwd else ""
        self.created_at = _iso(_now())
        self._buffer = ""
        self._lock = threading.Lock()
        self._master_fd = None
        self.mode = "pipe"
        self.note = ""
        env = dict(os.environ, TERM="xterm-256color")
        if os.name == "posix":
            try:
                import pty as _pty
                master, slave = _pty.openpty()
                self._proc = subprocess.Popen(
                    argv, cwd=self.cwd or None, env=env,
                    stdin=slave, stdout=slave, stderr=slave,
                    close_fds=True)
                os.close(slave)
                self._master_fd = master
                self.mode = "pty"
            except Exception:
                self._master_fd = None
        if self._master_fd is None:
            self._proc = subprocess.Popen(
                argv, cwd=self.cwd or None, env=env,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT, text=True, bufsize=1)
            if os.name != "posix":
                self.note = ("Windows pipe mode: output streams, but "
                             "full-screen terminal UIs may not render. "
                             "Chat mode is the reliable option here.")
        self._reader = threading.Thread(target=self._read_loop,
                                        daemon=True)
        self._reader.start()

    def _append(self, text):
        with self._lock:
            self._buffer = (self._buffer + text)[-200_000:]

    def _read_loop(self):
        try:
            if self._master_fd is not None:
                while True:
                    try:
                        chunk = os.read(self._master_fd, 4096)
                    except OSError:
                        break
                    if not chunk:
                        break
                    self._append(chunk.decode("utf-8", "replace"))
            elif self._proc.stdout is not None:
                for line in self._proc.stdout:
                    self._append(line)
        except Exception:
            pass

    def send(self, text: str) -> dict:
        data = str(text or "")
        if self._proc.poll() is not None:
            raise FleetError("That terminal session has ended.")
        if self._master_fd is not None:
            os.write(self._master_fd, data.encode())
        elif self._proc.stdin is not None:
            self._proc.stdin.write(data)
            self._proc.stdin.flush()
        return self.snapshot()

    def snapshot(self, since: int = 0) -> dict:
        with self._lock:
            buffer = self._buffer
        since = max(0, min(int(since or 0), len(buffer)))
        return {"id": self.id, "label": self.label, "argv": self.argv,
                "cwd": self.cwd, "mode": self.mode, "note": self.note,
                "created_at": self.created_at,
                "running": self._proc.poll() is None,
                "exit_code": self._proc.poll(),
                "output": buffer[since:], "offset": len(buffer),
                "full_output": buffer}

    def close(self) -> dict:
        if self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        if self._master_fd is not None:
            try:
                os.close(self._master_fd)
            except OSError:
                pass
            self._master_fd = None
        return self.snapshot()


# --------------------------------------------------------------------------
# The store
# --------------------------------------------------------------------------

_COLLECTIONS = ("schedules", "runs", "layouts", "conversations",
                "orchestrations", "reviews", "hosts", "pairings",
                "devices", "approvals", "issue_workspaces")


class FleetStore:
    def __init__(self, data_dir, sidecar=None, runner=None,
                 now_fn=None, which=shutil.which):
        self.root = Path(data_dir) / "fleet"
        self.root.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self.runner = runner          # mockable executor
        self.now_fn = now_fn
        self.which = which
        self._lock = threading.RLock()
        self.terminals: dict[str, TerminalSession] = {}

    # -- storage ---------------------------------------------------------
    def _load(self) -> dict:
        try:
            data = json.loads((self.root / "fleet.json").read_text(
                encoding="utf-8"))
        except Exception:
            data = {}
        for name in _COLLECTIONS:
            if not isinstance(data.get(name), list):
                data[name] = []
        return data

    def _save(self, data: dict) -> None:
        path = self.root / "fleet.json"
        tmp = path.with_suffix(f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, path)

    def _mutate(self, fn):
        with self._lock:
            data = self._load()
            result = fn(data)
            self._save(data)
            return result

    def _find(self, data, collection, item_id, label):
        for row in data[collection]:
            if row.get("id") == item_id:
                return row
        raise FleetError(f"{label} not found: {item_id}", status=404)

    def now(self) -> datetime:
        return _now(self.now_fn)

    # -- agents / overview ------------------------------------------------
    def cli_agents(self) -> list[dict]:
        """Installed CLI agents, reusing connections.detect_tools."""
        try:
            try:
                from connections import detect_tools
            except ImportError:
                from .connections import detect_tools  # type: ignore
            tools = detect_tools(which=self.which)
        except Exception:
            tools = []
        return [{"id": t["id"], "name": t["name"],
                 "installed": bool(t.get("installed")),
                 "command": t.get("command"),
                 "status": t.get("status"),
                 "install_url": t.get("install_url", ""),
                 "note": t.get("note", "")} for t in tools]

    def _employee_agents(self) -> list[dict]:
        if self.sidecar is None:
            return []
        try:
            store = self.sidecar.employees_store()
            employees = store.list_employees()
            tasks = store.list_tasks(limit=200)
        except Exception:
            return []
        approvals = self._load()["approvals"]
        out = []
        for emp in employees:
            mine = [t for t in tasks
                    if t.get("employee") == emp.get("handle")]
            latest = max(mine, key=lambda t: t.get("updated_at", ""),
                         default=None)
            status = "idle"
            if any(t.get("status") in ("running", "queued")
                   for t in mine):
                status = "running"
            elif latest and latest.get("status") in ("error",
                                                     "failed"):
                status = "error"
            elif any(a.get("agent") == emp.get("handle")
                     and a.get("status") == "pending"
                     for a in approvals) or (
                    latest and latest.get("status") == "waiting"):
                status = "needs_approval"
            out.append({
                "id": emp.get("handle"), "kind": "employee",
                "name": emp.get("name") or emp.get("handle"),
                "role": emp.get("role", ""),
                "department": emp.get("department", ""),
                "model": emp.get("model", ""), "status": status,
                "last_run_at": (latest or {}).get("updated_at", ""),
                "last_task": (latest or {}).get("code", ""),
                "tasks_open": emp.get("tasks_open", 0),
            })
        return out

    def _bot_agents(self) -> list[dict]:
        if self.sidecar is None:
            return []
        try:
            bots = self.sidecar.bots_store().list_bots()
        except Exception:
            return []
        runs = self._load()["runs"]
        out = []
        for bot in bots:
            mine = [r for r in runs if r.get("agent") == bot.get("id")]
            latest = mine[-1] if mine else None
            status = "idle"
            if latest and latest.get("status") == "running":
                status = "running"
            elif latest and latest.get("status") == "error":
                status = "error"
            elif latest and latest.get("status") == "needs_approval":
                status = "needs_approval"
            out.append({
                "id": bot.get("id"), "kind": "bot",
                "name": bot.get("name", ""), "role": "Bot",
                "department": "", "model": bot.get("model", ""),
                "status": status,
                "last_run_at": (latest or {}).get("finished_at")
                or (latest or {}).get("started_at", ""),
                "last_task": (latest or {}).get("id", ""),
                "tasks_open": 0,
            })
        return out

    def overview(self) -> dict:
        data = self._load()
        agents = self._employee_agents() + self._bot_agents()
        counts = {status: sum(1 for a in agents
                              if a["status"] == status)
                  for status in STATUSES}
        return {
            "agents": agents, "counts": counts,
            "cli_agents": self.cli_agents(),
            "schedules": [self._public_schedule(s, data)
                          for s in data["schedules"]],
            "templates": AUTOMATION_TEMPLATES,
            "runs": list(reversed(data["runs"]))[:50],
            "layouts": data["layouts"],
            "orchestrations": list(reversed(
                data["orchestrations"]))[:20],
            "reviews": list(reversed(data["reviews"]))[:20],
            "hosts": data["hosts"],
            "approvals": [a for a in reversed(data["approvals"])
                          if a.get("status") == "pending"],
            "devices": data["devices"],
            "terminals": [t.snapshot() for t in
                          self.terminals.values()],
            "dictation": {
                "browser": "SpeechRecognition (Web Speech API) when "
                           "the browser/webview provides it",
                "fallback": "Configure a speech-to-text provider in "
                            "the Hub; Fleet will note it here. No "
                            "audio leaves the machine unless you pick "
                            "a cloud provider."},
            "note": "" if agents else
            "No employees or bots yet — create one in AI Employees "
            "or Bots and it will appear in the fleet.",
        }

    # -- schedules / automations ------------------------------------------
    def _public_schedule(self, schedule, data=None):
        row = {k: copy.deepcopy(v) for k, v in schedule.items()
               if not k.startswith("_")}
        row["next_run_at"] = next_run_at(schedule, self.now())
        if schedule.get("trigger", {}).get("kind") == "webhook":
            row["webhook_path"] = f"/fleet/webhook/{schedule['id']}"
        return row

    def create_schedule(self, data_in: dict) -> dict:
        data_in = data_in or {}
        trigger = validate_trigger(data_in.get("trigger"))
        schedule = {
            "id": _id("sched"),
            "name": _clean(data_in.get("name") or "Automation", 100),
            "agent": _clean(data_in.get("agent"), 80),
            "prompt": _clean(data_in.get("prompt"), 20000),
            "trigger": trigger,
            "enabled": data_in.get("enabled", True) is not False,
            "require_approval": bool(data_in.get("require_approval")),
            "template_id": _clean(data_in.get("template_id"), 60),
            "created_at": _iso(self.now()),
            "last_run_at": "", "last_fired_key": "",
            "last_status": "",
        }
        if not schedule["agent"]:
            raise FleetError("Pick which agent runs this automation.")
        if not schedule["prompt"]:
            raise FleetError("Write what the agent should do.")
        secret = ""
        if trigger["kind"] == "webhook":
            secret = secrets.token_urlsafe(24)
            schedule["_webhook_salt"] = secrets.token_hex(8)
            schedule["_webhook_hash"] = _hash_secret(
                secret, schedule["_webhook_salt"])
        self._mutate(lambda d: d["schedules"].append(schedule))
        out = self._public_schedule(schedule)
        if secret:
            out["webhook_secret"] = secret
            out["webhook_note"] = ("Shown once — send it as the "
                                   "X-Fleet-Token header (or ?token=) "
                                   "when calling the webhook path.")
        return out

    def create_from_template(self, template_id, agent, overrides=None):
        template = next((t for t in AUTOMATION_TEMPLATES
                         if t["id"] == template_id), None)
        if template is None:
            raise FleetError(f"Unknown template: {template_id}",
                             status=404)
        payload = {"name": template["name"], "agent": agent,
                   "prompt": template["prompt"],
                   "trigger": copy.deepcopy(template["trigger"]),
                   "template_id": template_id}
        payload.update(overrides or {})
        return self.create_schedule(payload)

    def update_schedule(self, schedule_id, changes: dict) -> dict:
        def apply(data):
            row = self._find(data, "schedules", schedule_id,
                             "Schedule")
            for key in ("name", "agent", "prompt"):
                if key in changes:
                    row[key] = _clean(changes[key], 20000
                                      if key == "prompt" else 100)
            if "enabled" in changes:
                row["enabled"] = bool(changes["enabled"])
            if "require_approval" in changes:
                row["require_approval"] = bool(
                    changes["require_approval"])
            if "trigger" in changes:
                row["trigger"] = validate_trigger(changes["trigger"])
            return copy.deepcopy(row)
        return self._public_schedule(self._mutate(apply))

    def delete_schedule(self, schedule_id) -> dict:
        def apply(data):
            row = self._find(data, "schedules", schedule_id,
                             "Schedule")
            data["schedules"].remove(row)
            return {"ok": True, "deleted": schedule_id}
        return self._mutate(apply)

    def list_schedules(self) -> list[dict]:
        data = self._load()
        return [self._public_schedule(s, data)
                for s in data["schedules"]]

    # -- running ------------------------------------------------------------
    def _default_runner(self, agent, prompt, context):
        if self.sidecar is None:
            raise FleetError(
                "No model connection in this run. Open LocalBotz so "
                "an employee/bot can answer, or approve the run "
                "later from the Fleet page.")
        store = self.sidecar.employees_store()
        task = store.create_task(
            agent, prompt, task_type="general",
            title=_clean(context.get("title") or prompt, 120),
            actor="fleet", run=True)
        return {"text": task.get("answer") or
                f"Task {task.get('code')} is {task.get('status')}.",
                "task_code": task.get("code"),
                "status": task.get("status")}

    def _run_agent(self, agent, prompt, context, runner=None):
        fn = runner or self.runner or self._default_runner
        result = fn(agent, prompt, context)
        if isinstance(result, dict):
            return {"text": str(result.get("text") or ""),
                    "diff": str(result.get("diff") or ""),
                    "task_code": result.get("task_code", ""),
                    "status": result.get("status", "done")}
        return {"text": str(result or ""), "diff": "",
                "task_code": "", "status": "done"}

    def record_run(self, **fields) -> dict:
        run = {"id": _id("run"), "schedule_id": "", "agent": "",
               "title": "", "source": "manual", "status": "running",
               "prompt": "", "result": "", "error": "",
               "started_at": _iso(self.now()), "finished_at": ""}
        run.update(fields)
        run["prompt"] = _clean(run["prompt"], 20000)
        run["result"] = _clean(run["result"], 20000)

        def apply(data):
            data["runs"].append(run)
            data["runs"] = data["runs"][-MAX_RUNS_KEPT:]
            return copy.deepcopy(run)
        return self._mutate(apply)

    def _finish_run(self, run_id, status, result="", error=""):
        def apply(data):
            row = self._find(data, "runs", run_id, "Run")
            row.update({"status": status,
                        "result": _clean(result, 20000),
                        "error": _clean(error, 2000),
                        "finished_at": _iso(self.now())})
            return copy.deepcopy(row)
        return self._mutate(apply)

    def list_runs(self, limit=100) -> list[dict]:
        return list(reversed(self._load()["runs"]))[:max(1, limit)]

    def run_schedule(self, schedule_id, source="manual", payload=None,
                     runner=None, approved=False) -> dict:
        data = self._load()
        schedule = copy.deepcopy(self._find(
            data, "schedules", schedule_id, "Schedule"))
        prompt = schedule["prompt"]
        if payload:
            summary = github_event_summary(payload) \
                if schedule["trigger"].get("kind") == "github" \
                else _clean(json.dumps(payload)[:2000], 2000)
            prompt += f"\n\nTrigger: {summary}"
        if schedule.get("require_approval") and not approved:
            approval = self.create_approval({
                "kind": "schedule_run", "agent": schedule["agent"],
                "title": f"Run '{schedule['name']}'?",
                "detail": _clean(prompt, 1000),
                "payload": {"schedule_id": schedule_id,
                            "source": source}})
            run = self.record_run(
                schedule_id=schedule_id, agent=schedule["agent"],
                title=schedule["name"], source=source,
                status="needs_approval", prompt=prompt,
                result=f"Waiting for approval ({approval['id']}).")
            return self._finish_run(run["id"], "needs_approval",
                                    run["result"])
        run = self.record_run(schedule_id=schedule_id,
                              agent=schedule["agent"],
                              title=schedule["name"], source=source,
                              prompt=prompt)
        try:
            outcome = self._run_agent(
                schedule["agent"], prompt,
                {"title": schedule["name"], "source": source,
                 "payload": payload or {}}, runner=runner)
            status = "error" if outcome["status"] in (
                "error", "failed") else "done"
            finished = self._finish_run(run["id"], status,
                                        outcome["text"])
        except Exception as exc:
            finished = self._finish_run(run["id"], "error",
                                        error=str(exc))
        def stamp(d):
            row = self._find(d, "schedules", schedule_id, "Schedule")
            row["last_run_at"] = finished["finished_at"]
            row["last_status"] = finished["status"]
            if source == "schedule":
                row["last_fired_key"] = self.now().date().isoformat()
        self._mutate(stamp)
        return finished

    def run_due(self, now=None, runner=None) -> list[dict]:
        moment = now or self.now()
        due = [s["id"] for s in self._load()["schedules"]
               if schedule_due(s, moment)]
        return [self.run_schedule(sid, source="schedule",
                                  runner=runner) for sid in due]

    def handle_webhook(self, schedule_id, token, payload,
                       runner=None) -> dict:
        data = self._load()
        schedule = self._find(data, "schedules", schedule_id,
                              "Schedule")
        if schedule["trigger"].get("kind") != "webhook":
            raise FleetError("That automation is not webhook-triggered.")
        if not _secret_matches(token or "",
                               schedule.get("_webhook_salt", ""),
                               schedule.get("_webhook_hash", "")):
            raise FleetError("Bad webhook token.", status=401)
        if not schedule.get("enabled", True):
            raise FleetError("That automation is switched off.")
        if not match_webhook(schedule["trigger"], payload or {}):
            return {"ok": True, "matched": False,
                    "note": "Event did not match the trigger filters; "
                            "nothing ran."}
        run = self.run_schedule(schedule_id, source="webhook",
                                payload=payload, runner=runner)
        return {"ok": True, "matched": True, "run": run}

    def handle_github_event(self, payload, runner=None) -> dict:
        matched = []
        for schedule in self._load()["schedules"]:
            if schedule.get("enabled", True) and match_github_event(
                    schedule["trigger"], payload or {}):
                matched.append(self.run_schedule(
                    schedule["id"], source="github", payload=payload,
                    runner=runner))
        return {"ok": True, "matched": len(matched), "runs": matched,
                "summary": github_event_summary(payload or {})}

    def poll_github(self, schedule_id, fetch_fn=None,
                    runner=None) -> dict:
        """Polling trigger path: fetch recent events (mockable) and
        run the schedule for each matching, not-yet-seen event."""
        data = self._load()
        schedule = self._find(data, "schedules", schedule_id,
                              "Schedule")
        trigger = schedule["trigger"]
        if trigger.get("kind") != "github":
            raise FleetError("That automation is not GitHub-triggered.")
        if fetch_fn is None:
            raise FleetError(
                "GitHub polling needs a token from the vault — pass "
                "one with the poll request, or use the webhook "
                "endpoint instead.")
        events = fetch_fn(trigger) or []
        seen = set(schedule.get("_seen_events") or [])
        runs = []
        for event in events:
            event_id = str(event.get("id") or
                           hashlib.sha256(json.dumps(
                               event, sort_keys=True,
                               default=str).encode()).hexdigest()[:16])
            if event_id in seen:
                continue
            seen.add(event_id)
            payload = event.get("payload") or event
            if match_github_event(trigger, payload):
                runs.append(self.run_schedule(
                    schedule_id, source="github-poll",
                    payload=payload, runner=runner))

        def stamp(d):
            row = self._find(d, "schedules", schedule_id, "Schedule")
            row["_seen_events"] = sorted(seen)[-200:]
            row["last_polled_at"] = _iso(self.now())
        self._mutate(stamp)
        return {"ok": True, "polled": len(events),
                "matched": len(runs), "runs": runs,
                "poll_minutes": trigger.get("poll_minutes", 15)}

    # -- layouts -------------------------------------------------------------
    def save_layout(self, layout_in: dict) -> dict:
        clean = validate_layout(layout_in)
        layout_id = _clean((layout_in or {}).get("id"), 60)

        def apply(data):
            if layout_id:
                row = self._find(data, "layouts", layout_id, "Layout")
                row.update(clean)
                row["updated_at"] = _iso(self.now())
                return copy.deepcopy(row)
            row = {"id": _id("layout"), **clean,
                   "created_at": _iso(self.now()),
                   "updated_at": _iso(self.now())}
            data["layouts"].append(row)
            return copy.deepcopy(row)
        return self._mutate(apply)

    def list_layouts(self) -> list[dict]:
        return self._load()["layouts"]

    def get_layout(self, layout_id) -> dict:
        row = self._find(self._load(), "layouts", layout_id, "Layout")
        validate_layout(row)      # restored layouts are re-validated
        return copy.deepcopy(row)

    def delete_layout(self, layout_id) -> dict:
        def apply(data):
            data["layouts"].remove(self._find(
                data, "layouts", layout_id, "Layout"))
            return {"ok": True}
        return self._mutate(apply)

    # -- terminals & conversations -------------------------------------------
    def start_terminal(self, command, cwd="", label="",
                       agent_id="") -> dict:
        if agent_id and not command:
            agent = next((a for a in self.cli_agents()
                          if a["id"] == agent_id), None)
            if agent is None or not agent.get("command"):
                raise FleetError(
                    f"CLI agent '{agent_id}' is not installed here "
                    "(no command found on PATH).")
            command = [agent["command"]]
            label = label or agent["name"]
        session = TerminalSession(command, cwd=cwd, label=label)
        self.terminals[session.id] = session
        return session.snapshot()

    def terminal(self, terminal_id) -> TerminalSession:
        session = self.terminals.get(terminal_id)
        if session is None:
            raise FleetError(f"Terminal not found: {terminal_id}",
                             status=404)
        return session

    def create_conversation(self, data_in: dict) -> dict:
        data_in = data_in or {}
        mode = _clean(data_in.get("mode") or "chat", 20).lower()
        if mode not in ("chat", "terminal"):
            raise FleetError("Conversation mode must be chat or "
                             "terminal.")
        conversation = {
            "id": _id("conv"),
            "title": _clean(data_in.get("title") or "Conversation",
                            100),
            "agent": _clean(data_in.get("agent"), 80),
            "mode": mode, "terminal_id": "",
            "messages": text_to_messages(
                transcript_to_text(data_in.get("messages") or [])),
            "created_at": _iso(self.now()),
            "updated_at": _iso(self.now()),
        }
        self._mutate(lambda d: d["conversations"].append(conversation))
        return copy.deepcopy(conversation)

    def list_conversations(self) -> list[dict]:
        return list(reversed(self._load()["conversations"]))

    def append_message(self, conversation_id, role, content) -> dict:
        def apply(data):
            row = self._find(data, "conversations", conversation_id,
                             "Conversation")
            row["messages"].append({
                "role": _clean(role or "user", 20),
                "content": _clean(content, 20000),
                "at": _iso(self.now())})
            row["updated_at"] = _iso(self.now())
            return copy.deepcopy(row)
        return self._mutate(apply)

    def convert_conversation(self, conversation_id, to_mode,
                             command="", cwd="") -> dict:
        """Move a conversation chat <-> terminal, transcript intact."""
        to_mode = _clean(to_mode, 20).lower()
        if to_mode not in ("chat", "terminal"):
            raise FleetError("Move to chat or terminal.")
        data = self._load()
        conversation = copy.deepcopy(self._find(
            data, "conversations", conversation_id, "Conversation"))
        transcript = transcript_to_text(conversation["messages"])
        terminal_snapshot = None
        if to_mode == "terminal" and conversation["mode"] != "terminal":
            if command:
                terminal_snapshot = self.start_terminal(
                    command, cwd=cwd, label=conversation["title"])
                session = self.terminal(terminal_snapshot["id"])
                if transcript:
                    session.send(
                        "Context from our chat so far:\n"
                        + transcript + "\n")
                conversation["terminal_id"] = session.id
            conversation["mode"] = "terminal"
        elif to_mode == "chat" and conversation["mode"] != "chat":
            terminal_id = conversation.get("terminal_id")
            if terminal_id in self.terminals:
                output = self.terminals[terminal_id].snapshot(
                    )["full_output"].strip()
                if output:
                    conversation["messages"].append({
                        "role": "terminal",
                        "content": _clean(output, 20000),
                        "at": _iso(self.now())})
            conversation["mode"] = "chat"
        conversation["updated_at"] = _iso(self.now())

        def apply(d):
            row = self._find(d, "conversations", conversation_id,
                             "Conversation")
            row.update(conversation)
            return copy.deepcopy(row)
        saved = self._mutate(apply)
        saved["transcript"] = transcript_to_text(saved["messages"])
        if terminal_snapshot:
            saved["terminal"] = terminal_snapshot
        return saved

    # -- orchestration ---------------------------------------------------------
    def _coding(self):
        if self.sidecar is None:
            return None
        try:
            return self.sidecar.coding_store()
        except Exception:
            return None

    def create_orchestration(self, data_in: dict, runner=None,
                             coordinator_fn=None) -> dict:
        data_in = data_in or {}
        task = _clean(data_in.get("task"), 20000)
        workers = data_in.get("workers") or []
        if isinstance(workers, str):
            workers = [w.strip() for w in workers.split(",")
                       if w.strip()]
        project = _clean(data_in.get("project"), 500)
        use_worktrees = bool(data_in.get("use_worktrees")) and project
        subtasks = split_task(task, workers,
                              coordinator_fn=coordinator_fn)
        coding = self._coding()
        orchestration = {
            "id": _id("orch"),
            "title": _clean(data_in.get("title")
                            or task.splitlines()[0], 120),
            "task": task, "project": project,
            "status": "running", "subtasks": subtasks,
            "created_at": _iso(self.now()), "updated_at": "",
        }
        for index, subtask in enumerate(subtasks):
            prompt = subtask["prompt"]
            if use_worktrees and coding is not None:
                name = f"fleet-{orchestration['id'][-6:]}-{index + 1}"
                try:
                    worktree = coding.create_worktree(project, name)
                    subtask["worktree"] = worktree["path"]
                    subtask["branch"] = worktree["branch"]
                    prompt += (f"\n\nWork in the git worktree at "
                               f"{worktree['path']} (branch "
                               f"{worktree['branch']}). Commit your "
                               "changes there; do not touch the main "
                               "checkout.")
                except Exception as exc:
                    subtask["error"] = f"Worktree: {exc}"
            subtask["status"] = "running"
            try:
                outcome = self._run_agent(
                    subtask["worker"], prompt,
                    {"title": orchestration["title"],
                     "orchestration_id": orchestration["id"],
                     "subtask_id": subtask["id"],
                     "worktree": subtask["worktree"]},
                    runner=runner)
                subtask["result"] = outcome["text"]
                subtask["diff"] = outcome["diff"]
                subtask["status"] = "needs_review"
            except Exception as exc:
                subtask["status"] = "error"
                subtask["error"] = str(exc)
            if not subtask["diff"] and subtask["worktree"] \
                    and coding is not None:
                try:
                    for entry in coding.compare_worktrees(project):
                        if entry.get("branch") == subtask["branch"]:
                            subtask["diff"] = entry.get("stat", "")
                            subtask["files"] = entry.get("files", [])
                except Exception:
                    pass
        orchestration["status"] = "needs_review" if any(
            s["status"] == "needs_review" for s in subtasks) else "error"
        orchestration["updated_at"] = _iso(self.now())
        self._mutate(lambda d: d["orchestrations"].append(
            orchestration))
        self.record_run(agent=", ".join(workers), source="orchestrate",
                        title=orchestration["title"], prompt=task,
                        status=orchestration["status"],
                        result=f"{len(subtasks)} subtasks; review "
                               "each worker diff before merging.")
        return copy.deepcopy(orchestration)

    def list_orchestrations(self) -> list[dict]:
        return list(reversed(self._load()["orchestrations"]))

    def review_orchestration(self, orchestration_id, decisions: dict,
                             approved=False) -> dict:
        """Accept/reject per worker; accepted worktrees merge only
        with explicit approval (coding.merge_worktree enforces it)."""
        coding = self._coding()

        def apply(data):
            row = self._find(data, "orchestrations",
                             orchestration_id, "Orchestration")
            for subtask in row["subtasks"]:
                decision = _clean((decisions or {}).get(
                    subtask["id"]), 20).lower()
                if decision not in ("accept", "reject"):
                    continue
                subtask["decision"] = decision
                if decision == "reject":
                    subtask["status"] = "rejected"
                    continue
                if subtask.get("worktree") and row.get("project") \
                        and coding is not None:
                    if not approved:
                        subtask["status"] = "needs_approval"
                        continue
                    name = subtask["branch"].removeprefix("localbotz/")
                    merged = coding.merge_worktree(
                        row["project"], name, approved=True)
                    subtask["merge"] = merged
                    subtask["status"] = "merged"
                else:
                    subtask["status"] = "accepted"
            statuses = [s["status"] for s in row["subtasks"]]
            row["status"] = ("done" if all(
                s in ("merged", "accepted", "rejected")
                for s in statuses) else "needs_review")
            row["updated_at"] = _iso(self.now())
            return copy.deepcopy(row)
        return self._mutate(apply)

    # -- diff review -------------------------------------------------------------
    def create_review(self, data_in: dict) -> dict:
        data_in = data_in or {}
        diff = str(data_in.get("diff") or "")
        review = {
            "id": _id("review"),
            "title": _clean(data_in.get("title") or "Review AI output",
                            120),
            "agent": _clean(data_in.get("agent"), 80),
            "project": _clean(data_in.get("project"), 500),
            "worktree": _clean(data_in.get("worktree"), 500),
            "diff": diff[:200000],
            "parsed": parse_diff(diff),
            "comments": [], "status": "open",
            "commit_message": draft_commit_message(
                diff, data_in.get("title") or ""),
            "pr_body": draft_pr_body(diff, data_in.get("title") or "",
                                     data_in.get("summary") or ""),
            "created_at": _iso(self.now()),
        }
        self._mutate(lambda d: d["reviews"].append(review))
        return copy.deepcopy(review)

    def list_reviews(self) -> list[dict]:
        return list(reversed(self._load()["reviews"]))

    def add_review_comment(self, review_id, file, line, body,
                           author="user") -> dict:
        if not _clean(body, 4000):
            raise FleetError("Write the comment first.")
        try:
            line_no = int(line)
        except (TypeError, ValueError):
            raise FleetError("Comment line must be a number.")

        def apply(data):
            row = self._find(data, "reviews", review_id, "Review")
            comment = {"id": _id("comment"),
                       "file": _clean(file, 300), "line": line_no,
                       "body": _clean(body, 4000),
                       "author": _clean(author, 80),
                       "at": _iso(self.now()), "sent": False}
            row["comments"].append(comment)
            return copy.deepcopy(row)
        return self._mutate(apply)

    def send_review_feedback(self, review_id, runner=None) -> dict:
        data = self._load()
        review = copy.deepcopy(self._find(data, "reviews", review_id,
                                          "Review"))
        pending = [c for c in review["comments"] if not c.get("sent")]
        if not pending:
            raise FleetError("Add a line comment before sending "
                             "feedback to the agent.")
        lines = [f"Review feedback on '{review['title']}':"]
        for comment in pending:
            lines.append(f"- {comment['file']}:{comment['line']} — "
                         f"{comment['body']}")
        lines.append("Please address each comment and show the "
                     "updated diff.")
        prompt = "\n".join(lines)
        outcome = self._run_agent(review["agent"] or "agent", prompt,
                                  {"title": review["title"],
                                   "review_id": review_id},
                                  runner=runner)

        def apply(d):
            row = self._find(d, "reviews", review_id, "Review")
            for comment in row["comments"]:
                comment["sent"] = True
            row["status"] = "feedback_sent"
            row["last_feedback_result"] = outcome["text"]
            return copy.deepcopy(row)
        saved = self._mutate(apply)
        saved["feedback_prompt"] = prompt
        return saved

    def failing_checks_to_agent(self, payload, agent,
                                runner=None) -> dict:
        prompt = failing_check_prompt(payload or {})
        run = self.record_run(agent=agent, source="github-check",
                              title="Fix failing checks",
                              prompt=prompt)
        try:
            outcome = self._run_agent(agent, prompt,
                                      {"title": "Fix failing checks",
                                       "payload": payload or {}},
                                      runner=runner)
            return self._finish_run(run["id"], "done",
                                    outcome["text"])
        except Exception as exc:
            return self._finish_run(run["id"], "error", error=str(exc))

    # -- GitHub / Linear issues ---------------------------------------------------
    def list_issues(self, provider="github", repo="", team="",
                    token="", fetch_fn=None) -> dict:
        provider = _clean(provider or "github", 20).lower()
        if provider not in ("github", "linear"):
            raise FleetError("Provider must be github or linear.")
        if fetch_fn is not None:
            issues = fetch_fn(provider, repo, team, token) or []
        elif not token:
            return {"provider": provider, "issues": [],
                    "note": "Add your GitHub/Linear token (kept in "
                            "the secret store, passed per request — "
                            "Fleet never saves it) to list tasks."}
        elif provider == "github":
            if not re.fullmatch(r"[\w.-]+/[\w.-]+", repo or ""):
                raise FleetError("Repo must look like owner/name.")
            request = urllib.request.Request(
                f"https://api.github.com/repos/{repo}/issues"
                "?state=open&per_page=50",
                headers={"Authorization": f"Bearer {token}",
                         "Accept": "application/vnd.github+json",
                         "User-Agent": "LocalBotz-Fleet"})
            with urllib.request.urlopen(request, timeout=20) as resp:
                raw = json.loads(resp.read().decode())
            issues = [{"id": str(i["number"]), "number": i["number"],
                       "title": i["title"], "body": i.get("body") or "",
                       "url": i.get("html_url", ""),
                       "labels": [label["name"] for label
                                  in i.get("labels", [])]}
                      for i in raw if "pull_request" not in i]
        else:
            query = {"query": "query($team:String){issues(filter:"
                              "{team:{name:{eq:$team}},state:{type:"
                              "{nin:[completed,canceled]}}},first:50)"
                              "{nodes{id identifier title description "
                              "url}}}",
                     "variables": {"team": team}}
            request = urllib.request.Request(
                "https://api.linear.app/graphql",
                data=json.dumps(query).encode(),
                headers={"Authorization": token,
                         "Content-Type": "application/json"})
            with urllib.request.urlopen(request, timeout=20) as resp:
                raw = json.loads(resp.read().decode())
            nodes = ((raw.get("data") or {}).get("issues") or {}
                     ).get("nodes") or []
            issues = [{"id": n["id"], "number": n.get("identifier"),
                       "title": n["title"],
                       "body": n.get("description") or "",
                       "url": n.get("url", ""), "labels": []}
                      for n in nodes]
        return {"provider": provider, "issues": issues, "note": ""}

    def start_issue_workspace(self, issue: dict, project, agent="",
                              runner=None, run_agent=False) -> dict:
        issue = issue or {}
        title = _clean(issue.get("title") or "Issue", 160)
        number = _clean(issue.get("number") or issue.get("id"), 40)
        slug = re.sub(r"[^a-z0-9]+", "-",
                      title.lower()).strip("-")[:40] or "issue"
        name = f"issue-{number}-{slug}"[:64].strip("-")
        coding = self._coding()
        worktree = {"name": name, "path": "", "branch":
                    f"localbotz/{name}"}
        if project and coding is not None:
            worktree = coding.create_worktree(project, name)
        prompt = (f"Work on issue {number}: {title}\n\n"
                  f"{_clean(issue.get('body'), 8000)}\n\n"
                  + (f"Worktree: {worktree['path']} "
                     f"(branch {worktree['branch']}). "
                     if worktree["path"] else "")
                  + "Implement the fix, add tests, and summarise. "
                    "Draft a PR description; do not merge.")
        workspace = {"id": _id("issuews"), "issue": {
            "number": number, "title": title,
            "url": _clean(issue.get("url"), 500)},
            "project": _clean(project, 500), "agent": agent,
            "worktree": worktree, "prompt": prompt,
            "status": "ready", "result": "",
            "created_at": _iso(self.now())}
        if run_agent and agent:
            outcome = self._run_agent(agent, prompt,
                                      {"title": title}, runner=runner)
            workspace["result"] = outcome["text"]
            workspace["status"] = "needs_review"
        self._mutate(lambda d: d["issue_workspaces"].append(workspace))
        return copy.deepcopy(workspace)

    # -- SSH hosts ------------------------------------------------------------------
    def add_host(self, data_in: dict) -> dict:
        data_in = data_in or {}
        host = _clean(data_in.get("host"), 200)
        user = _clean(data_in.get("user"), 80)
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", host):
            raise FleetError("Host must be a hostname or IP "
                             "(no spaces or shell characters).")
        if user and not re.fullmatch(r"[A-Za-z0-9._-]+", user):
            raise FleetError("SSH user has invalid characters.")
        try:
            port = int(data_in.get("port") or 22)
        except (TypeError, ValueError):
            raise FleetError("SSH port must be a number.")
        if not 1 <= port <= 65535:
            raise FleetError("SSH port must be 1-65535.")
        key_path = _clean(data_in.get("key_path"), 500)
        row = {"id": _id("host"),
               "name": _clean(data_in.get("name") or host, 80),
               "host": host, "user": user, "port": port,
               "key_path": key_path,
               "key_exists": bool(key_path and Path(
                   key_path).expanduser().exists()),
               "remote_dir": _clean(data_in.get("remote_dir"), 300),
               "created_at": _iso(self.now()), "last_test": ""}
        self._mutate(lambda d: d["hosts"].append(row))
        return copy.deepcopy(row)

    def list_hosts(self) -> list[dict]:
        return self._load()["hosts"]

    def delete_host(self, host_id) -> dict:
        def apply(data):
            data["hosts"].remove(self._find(data, "hosts", host_id,
                                            "Host"))
            return {"ok": True}
        return self._mutate(apply)

    @staticmethod
    def ssh_argv(host: dict, remote_command: str) -> list[str]:
        argv = ["ssh", "-o", "BatchMode=yes",
                "-o", "ConnectTimeout=8",
                "-o", "StrictHostKeyChecking=accept-new",
                "-p", str(host.get("port") or 22)]
        if host.get("key_path"):
            argv += ["-i", str(Path(host["key_path"]).expanduser())]
        target = host["host"]
        if host.get("user"):
            target = f"{host['user']}@{target}"
        argv.append(target)
        if host.get("remote_dir"):
            remote_command = (f"cd {shlex.quote(host['remote_dir'])}"
                              f" && {remote_command}")
        argv.append(remote_command)
        return argv

    def _ssh_run(self, host, remote_command, runner=None,
                 timeout=60):
        argv = self.ssh_argv(host, remote_command)
        if runner is not None:
            result = runner(argv)
            if isinstance(result, dict):
                return {"argv": argv, **result}
            return {"argv": argv, "output": str(result or ""),
                    "exit_code": 0}
        completed = subprocess.run(argv, capture_output=True,
                                   text=True, timeout=timeout)
        return {"argv": argv,
                "output": (completed.stdout + completed.stderr
                           )[-8000:],
                "exit_code": completed.returncode}

    def test_host(self, host_id, runner=None) -> dict:
        host = self._find(self._load(), "hosts", host_id, "Host")
        result = self._ssh_run(host, "echo localbotz-ok && hostname",
                               runner=runner, timeout=20)
        ok = result.get("exit_code") == 0

        def stamp(data):
            row = self._find(data, "hosts", host_id, "Host")
            row["last_test"] = _iso(self.now())
            row["last_test_ok"] = ok
        self._mutate(stamp)
        return {"ok": ok, **result}

    def run_remote(self, host_id, command, approved=False,
                   runner=None) -> dict:
        host = self._find(self._load(), "hosts", host_id, "Host")
        command = _clean(command, 2000)
        if not command:
            raise FleetError("Write the remote agent command first "
                             "(e.g. claude -p 'fix the tests').")
        if not approved:
            approval = self.create_approval({
                "kind": "ssh_run", "agent": host["name"],
                "title": f"Run on {host['name']} over SSH?",
                "detail": command,
                "payload": {"host_id": host_id, "command": command}})
            return {"ok": False, "status": "needs_approval",
                    "approval": approval,
                    "note": "Remote commands run only after you "
                            "approve them (here or on your phone)."}
        run = self.record_run(agent=host["name"], source="ssh",
                              title=f"SSH {host['name']}",
                              prompt=command)
        try:
            result = self._ssh_run(host, command, runner=runner,
                                   timeout=600)
            status = "done" if result.get("exit_code") == 0 \
                else "error"
            finished = self._finish_run(run["id"], status,
                                        result.get("output", ""))
            return {"ok": status == "done", "run": finished,
                    **result}
        except Exception as exc:
            finished = self._finish_run(run["id"], "error",
                                        error=str(exc))
            return {"ok": False, "run": finished, "error": str(exc)}

    # -- pairing (mobile companion + remote LocalBotz server) ---------------------
    def create_pairing(self, kind="mobile", label="",
                       base_url="") -> dict:
        kind = _clean(kind or "mobile", 20).lower()
        if kind not in ("mobile", "server"):
            raise FleetError("Pairing kind must be mobile or server.")
        code = f"{secrets.randbelow(1_000_000):06d}"
        salt = secrets.token_hex(8)
        pairing = {"id": _id("pair"), "kind": kind,
                   "label": _clean(label, 80), "salt": salt,
                   "code_hash": _hash_secret(code, salt),
                   "created_at": _iso(self.now()),
                   "expires_at": _iso(self.now() + timedelta(
                       seconds=PAIRING_TTL_SECONDS)),
                   "used": False, "attempts": 0}
        self._mutate(lambda d: d["pairings"].append(pairing))
        url = ""
        qr = ""
        if base_url:
            url = (base_url.rstrip("/") + "/fleet/mobile?code=" + code
                   if kind == "mobile" else
                   base_url.rstrip("/") + "/fleet/pair?code=" + code)
            qr = qr_svg_data_url(url)
        return {"id": pairing["id"], "kind": kind, "code": code,
                "expires_at": pairing["expires_at"],
                "expires_in_seconds": PAIRING_TTL_SECONDS,
                "url": url, "qr_data_url": qr,
                "note": "Code expires in 10 minutes and works once. "
                        "Only its hash is stored."}

    def redeem_pairing(self, code, device_name="", kind="") -> dict:
        code = _clean(code, 12)
        now = self.now()
        token = secrets.token_urlsafe(32)
        token_salt = secrets.token_hex(8)

        def apply(data):
            for pairing in data["pairings"]:
                if pairing.get("used"):
                    continue
                if kind and pairing.get("kind") != kind:
                    continue
                if not _secret_matches(code, pairing["salt"],
                                       pairing["code_hash"]):
                    continue
                expires = datetime.fromisoformat(
                    pairing["expires_at"])
                if now > expires:
                    return {"_error": ("That pairing code has "
                                       "expired — create a new one.",
                                       410)}
                pairing["used"] = True
                pairing["used_at"] = _iso(now)
                device = {"id": _id("device"),
                          "name": _clean(device_name or "Phone", 80),
                          "kind": pairing["kind"],
                          "token_salt": token_salt,
                          "token_hash": _hash_secret(token,
                                                     token_salt),
                          "paired_at": _iso(now), "last_seen_at": ""}
                data["devices"].append(device)
                return {"ok": True, "device_id": device["id"],
                        "kind": pairing["kind"], "token": token,
                        "note": "Keep this token on the device; only "
                                "its hash is stored here."}
            for pairing in data["pairings"]:
                if not pairing.get("used"):
                    pairing["attempts"] = int(
                        pairing.get("attempts") or 0) + 1
                    if pairing["attempts"] >= 5:
                        pairing["used"] = True   # burn after guessing
            return {"_error": ("That pairing code is not valid.",
                               401)}
        result = self._mutate(apply)
        if "_error" in result:
            message, status = result["_error"]
            raise FleetError(message, status=status)
        return result

    def verify_device_token(self, token) -> dict | None:
        if not token:
            return None
        for device in self._load()["devices"]:
            if _secret_matches(token, device.get("token_salt", ""),
                               device.get("token_hash", "")):
                return {k: v for k, v in device.items()
                        if "token" not in k}
        return None

    def revoke_device(self, device_id) -> dict:
        def apply(data):
            data["devices"].remove(self._find(
                data, "devices", device_id, "Device"))
            return {"ok": True}
        return self._mutate(apply)

    # -- approvals (desktop + mobile companion) --------------------------------------
    def create_approval(self, data_in: dict) -> dict:
        data_in = data_in or {}
        approval = {"id": _id("appr"),
                    "kind": _clean(data_in.get("kind") or "generic",
                                   40),
                    "agent": _clean(data_in.get("agent"), 80),
                    "title": _clean(data_in.get("title")
                                    or "Approval needed", 160),
                    "detail": _clean(data_in.get("detail"), 4000),
                    "payload": data_in.get("payload") or {},
                    "status": "pending", "reply": "",
                    "created_at": _iso(self.now()),
                    "decided_at": "", "decided_by": ""}
        self._mutate(lambda d: d["approvals"].append(approval))
        return copy.deepcopy(approval)

    def list_approvals(self, pending_only=True) -> list[dict]:
        rows = list(reversed(self._load()["approvals"]))
        if pending_only:
            rows = [r for r in rows if r.get("status") == "pending"]
        return rows

    def decide_approval(self, approval_id, decision, reply="",
                        decided_by="user", runner=None) -> dict:
        decision = _clean(decision, 20).lower()
        if decision not in ("approve", "reject", "reply"):
            raise FleetError("Decision must be approve, reject or "
                             "reply.")

        def apply(data):
            row = self._find(data, "approvals", approval_id,
                             "Approval")
            if row.get("status") != "pending":
                raise FleetError("That approval was already decided.")
            row["status"] = {"approve": "approved",
                             "reject": "rejected",
                             "reply": "replied"}[decision]
            row["reply"] = _clean(reply, 4000)
            row["decided_at"] = _iso(self.now())
            row["decided_by"] = _clean(decided_by, 80)
            return copy.deepcopy(row)
        approval = self._mutate(apply)
        result = None
        payload = approval.get("payload") or {}
        if decision == "approve" and payload.get("schedule_id"):
            result = self.run_schedule(payload["schedule_id"],
                                       source=payload.get(
                                           "source", "approval"),
                                       runner=runner, approved=True)
        elif decision == "approve" and payload.get("host_id"):
            result = self.run_remote(payload["host_id"],
                                     payload.get("command", ""),
                                     approved=True)
        elif decision == "reply" and approval.get("agent") and reply:
            outcome = self._run_agent(approval["agent"], reply,
                                      {"title": approval["title"]},
                                      runner=runner)
            result = {"reply_result": outcome["text"]}
        approval["result"] = result
        return approval

    # -- Ctrl+K search ------------------------------------------------------------------
    def search(self, query="") -> dict:
        needle = _clean(query, 100).lower()
        data = self._load()
        items = []

        def add(kind, item_id, title, subtitle=""):
            haystack = f"{title} {subtitle}".lower()
            if not needle or needle in haystack:
                items.append({"kind": kind, "id": item_id,
                              "title": title, "subtitle": subtitle})
        for agent in self._employee_agents() + self._bot_agents():
            add("agent", agent["id"], agent["name"],
                f"{agent['kind']} · {agent['status']} · "
                f"{agent['model']}")
        for agent in self.cli_agents():
            if agent["installed"]:
                add("cli-agent", agent["id"], agent["name"],
                    f"CLI · {agent['command'] or ''}")
        for schedule in data["schedules"]:
            add("automation", schedule["id"], schedule["name"],
                f"{schedule['trigger'].get('kind')} · "
                f"{schedule['agent']}")
        for layout in data["layouts"]:
            add("layout", layout["id"], layout["name"],
                f"{len(layout['panes'])} panes")
        for orch in data["orchestrations"]:
            add("workspace", orch["id"], orch["title"],
                orch.get("project") or orch.get("status", ""))
        for workspace in data["issue_workspaces"]:
            add("workspace", workspace["id"],
                workspace["issue"]["title"],
                workspace.get("project", ""))
        for host in data["hosts"]:
            add("host", host["id"], host["name"],
                f"ssh {host['host']}")
        for conversation in data["conversations"]:
            add("conversation", conversation["id"],
                conversation["title"], conversation["mode"])
        repos = {o["project"] for o in data["orchestrations"]
                 if o.get("project")} | {
            w["project"] for w in data["issue_workspaces"]
            if w.get("project")}
        for repo in sorted(repos):
            add("repo", repo, Path(repo).name, repo)
        return {"query": query, "items": items[:50]}


# --------------------------------------------------------------------------
# Mobile companion page (served at /fleet/mobile on the LAN; the page
# itself is public HTML, every API call needs the pairing token)
# --------------------------------------------------------------------------

def mobile_html() -> str:
    return """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>LocalBotz Fleet — phone companion</title>
<style>
body{font-family:-apple-system,'Segoe UI',Roboto,sans-serif;margin:0;
 background:#0f172a;color:#e2e8f0;padding:16px}
h1{font-size:20px} .card{background:#1e293b;border:1px solid #334155;
 border-radius:12px;padding:14px;margin:12px 0}
button{background:#0f766e;color:#fff;border:0;border-radius:8px;
 padding:10px 14px;font-weight:600;margin-right:8px}
button.reject{background:#7f1d1d} button.reply{background:#334155}
input,textarea{width:100%;box-sizing:border-box;padding:10px;
 border-radius:8px;border:1px solid #334155;background:#0f172a;
 color:#e2e8f0;margin:6px 0}
small{color:#94a3b8} pre{white-space:pre-wrap;font-size:13px}
</style></head><body>
<h1>LocalBotz Fleet</h1>
<p><small>Approve agent work and reply from your phone. Pair once
with the 6-digit code from the desktop Fleet page; the token stays
on this phone.</small></p>
<div id="pair" class="card">
 <label>Pairing code <input id="code" inputmode="numeric"
  maxlength="6" placeholder="123456"></label>
 <label>Phone name <input id="name" placeholder="My phone"></label>
 <button onclick="pair()">Pair this phone</button>
 <p id="pairmsg"><small></small></p>
</div>
<div id="main" style="display:none">
 <button onclick="load()">Refresh approvals</button>
 <div id="list"></div>
</div>
<script>
var token = localStorage.getItem('localbotzFleetToken') || '';
var params = new URLSearchParams(location.search);
if (params.get('code')) document.getElementById('code').value =
  params.get('code');
function show(){ document.getElementById('pair').style.display =
  token ? 'none' : 'block';
  document.getElementById('main').style.display =
  token ? 'block' : 'none'; if (token) load(); }
async function api(path, body){
  var res = await fetch(path, {method:'POST',
    headers:{'Content-Type':'application/json',
             'X-Fleet-Token':token},
    body: JSON.stringify(body || {})});
  var data = await res.json();
  if (!res.ok) throw new Error(data.error || res.status);
  return data;
}
async function pair(){
  try {
    var data = await api('/fleet/mobile/pair',
      {code: document.getElementById('code').value,
       device_name: document.getElementById('name').value});
    token = data.token;
    localStorage.setItem('localbotzFleetToken', token);
    show();
  } catch (e) {
    document.getElementById('pairmsg').textContent = e.message;
  }
}
async function load(){
  var list = document.getElementById('list');
  try {
    var data = await api('/fleet/mobile/approvals', {});
    if (!data.approvals.length) {
      list.innerHTML = '<div class="card">Nothing waiting. ' +
        'New approval pings will appear here.</div>';
      return;
    }
    list.innerHTML = data.approvals.map(function(a){
      return '<div class="card"><strong>' + esc(a.title) +
        '</strong><br><small>' + esc(a.agent || '') + ' · ' +
        esc(a.created_at || '') + '</small><pre>' +
        esc(a.detail || '') + '</pre>' +
        '<textarea id="reply-' + a.id +
        '" placeholder="Reply to the agent (optional)"></textarea>' +
        '<button onclick="decide(\\'' + a.id +
        '\\',\\'approve\\')">Approve</button>' +
        '<button class="reply" onclick="decide(\\'' + a.id +
        '\\',\\'reply\\')">Send reply</button>' +
        '<button class="reject" onclick="decide(\\'' + a.id +
        '\\',\\'reject\\')">Reject</button></div>';
    }).join('');
  } catch (e) {
    list.innerHTML = '<div class="card">' + esc(e.message) +
      '</div>';
  }
}
async function decide(id, decision){
  var reply = document.getElementById('reply-' + id).value;
  await api('/fleet/mobile/decide',
    {id:id, decision:decision, reply:reply});
  load();
}
function esc(s){ return String(s || '').replace(/[&<>"]/g,
  function(c){ return {'&':'&amp;','<':'&lt;','>':'&gt;',
    '"':'&quot;'}[c]; }); }
show();
setInterval(function(){ if (token) load(); }, 15000);
</script></body></html>"""


# --------------------------------------------------------------------------
# HTTP routes — wired minimally from localbotz_sidecar._wired_dispatch.
# Returns (status, payload) or None when the path is not ours.
# Pre-auth paths (webhook / mobile) are dispatched by the handler with
# body["_fleet_token"] set from the X-Fleet-Token header; everything
# else sits behind the normal sidecar bearer token.
# --------------------------------------------------------------------------

def _fleet_store(sidecar):
    store = getattr(sidecar, "_fleet_store", None)
    if store is None:
        store = FleetStore(sidecar.data_dir, sidecar=sidecar)
        sidecar._fleet_store = store
    return store


def _fleet_routes(sidecar, method, path, query, body):
    if not (path == "/fleet" or path.startswith("/fleet/")):
        return None
    body = body or {}
    query = query or {}
    store = _fleet_store(sidecar)
    try:
        # -- pre-auth: inbound webhook + mobile companion ---------------
        if path.startswith("/fleet/webhook/") and method == "POST":
            schedule_id = path[len("/fleet/webhook/"):]
            token = body.pop("_fleet_token", "") \
                or query.get("token", "")
            return 202, store.handle_webhook(schedule_id, token, body)
        if path == "/fleet/mobile/pair" and method == "POST":
            return 200, store.redeem_pairing(
                body.get("code"), body.get("device_name"),
                kind="mobile")
        if path.startswith("/fleet/mobile/") and method == "POST":
            device = store.verify_device_token(
                body.pop("_fleet_token", ""))
            if device is None:
                return 401, {"error": "Pair this phone first "
                                      "(Fleet page > Run anywhere)."}
            if path == "/fleet/mobile/approvals":
                return 200, {"approvals": store.list_approvals(),
                             "device": device}
            if path == "/fleet/mobile/decide":
                return 200, {"approval": store.decide_approval(
                    body.get("id"), body.get("decision"),
                    reply=body.get("reply") or "",
                    decided_by=device.get("name") or "phone")}
            return 404, {"error": f"Unknown sidecar route: {path}"}
        if path == "/fleet/pair/redeem" and method == "POST":
            return 200, store.redeem_pairing(
                body.get("code"), body.get("device_name"),
                kind=body.get("kind") or "")

        # -- authenticated Fleet API --------------------------------------
        if path in ("/fleet", "/fleet/overview") and method == "GET":
            return 200, store.overview()
        if path == "/fleet/cli-agents" and method == "GET":
            return 200, {"cli_agents": store.cli_agents()}
        if path == "/fleet/search" and method == "GET":
            return 200, store.search(query.get("q", ""))
        if path == "/fleet/schedules" and method == "GET":
            return 200, {"schedules": store.list_schedules(),
                         "templates": AUTOMATION_TEMPLATES}
        if path == "/fleet/schedules/create" and method == "POST":
            if body.get("template_id") and not body.get("prompt"):
                return 200, {"schedule": store.create_from_template(
                    body["template_id"], body.get("agent"),
                    body.get("overrides"))}
            return 200, {"schedule": store.create_schedule(body)}
        if path == "/fleet/schedules/update" and method == "POST":
            return 200, {"schedule": store.update_schedule(
                body.get("id"), body)}
        if path == "/fleet/schedules/delete" and method == "POST":
            return 200, store.delete_schedule(body.get("id"))
        if path == "/fleet/schedules/run" and method == "POST":
            return 200, {"run": store.run_schedule(
                body.get("id"), source="manual",
                approved=bool(body.get("approved")))}
        if path == "/fleet/run-due" and method == "POST":
            return 200, {"runs": store.run_due()}
        if path == "/fleet/github/event" and method == "POST":
            return 200, store.handle_github_event(
                body.get("payload") or body)
        if path == "/fleet/runs" and method == "GET":
            return 200, {"runs": store.list_runs(
                int(query.get("limit") or 100))}
        if path == "/fleet/layouts" and method == "GET":
            return 200, {"layouts": store.list_layouts()}
        if path == "/fleet/layouts/save" and method == "POST":
            return 200, {"layout": store.save_layout(body)}
        if path == "/fleet/layouts/delete" and method == "POST":
            return 200, store.delete_layout(body.get("id"))
        if path == "/fleet/terminal/start" and method == "POST":
            return 200, {"terminal": store.start_terminal(
                body.get("command"), cwd=body.get("cwd") or "",
                label=body.get("label") or "",
                agent_id=body.get("agent_id") or "")}
        if path == "/fleet/terminal/poll" and method == "POST":
            return 200, {"terminal": store.terminal(
                body.get("id")).snapshot(body.get("since") or 0)}
        if path == "/fleet/terminal/send" and method == "POST":
            return 200, {"terminal": store.terminal(
                body.get("id")).send(body.get("text") or "")}
        if path == "/fleet/terminal/close" and method == "POST":
            session = store.terminal(body.get("id"))
            snapshot = session.close()
            store.terminals.pop(session.id, None)
            return 200, {"terminal": snapshot}
        if path == "/fleet/conversations" and method == "GET":
            return 200, {"conversations":
                         store.list_conversations()}
        if path == "/fleet/conversations/create" and method == "POST":
            return 200, {"conversation":
                         store.create_conversation(body)}
        if path == "/fleet/conversations/message" \
                and method == "POST":
            return 200, {"conversation": store.append_message(
                body.get("id"), body.get("role"),
                body.get("content"))}
        if path == "/fleet/conversations/convert" \
                and method == "POST":
            return 200, {"conversation": store.convert_conversation(
                body.get("id"), body.get("to_mode"),
                command=body.get("command") or "",
                cwd=body.get("cwd") or "")}
        if path == "/fleet/orchestrations" and method == "GET":
            return 200, {"orchestrations":
                         store.list_orchestrations()}
        if path == "/fleet/orchestrate" and method == "POST":
            return 200, {"orchestration":
                         store.create_orchestration(body)}
        if path == "/fleet/orchestrate/review" and method == "POST":
            return 200, {"orchestration":
                         store.review_orchestration(
                             body.get("id"), body.get("decisions")
                             or {}, approved=bool(
                                 body.get("approved")))}
        if path == "/fleet/reviews" and method == "GET":
            return 200, {"reviews": store.list_reviews()}
        if path == "/fleet/reviews/create" and method == "POST":
            return 200, {"review": store.create_review(body)}
        if path == "/fleet/reviews/comment" and method == "POST":
            return 200, {"review": store.add_review_comment(
                body.get("id"), body.get("file"), body.get("line"),
                body.get("body"))}
        if path == "/fleet/reviews/feedback" and method == "POST":
            return 200, {"review": store.send_review_feedback(
                body.get("id"))}
        if path == "/fleet/reviews/draft" and method == "POST":
            diff = body.get("diff") or ""
            return 200, {"commit_message": draft_commit_message(
                diff, body.get("title") or ""),
                "pr_body": draft_pr_body(diff,
                                         body.get("title") or "",
                                         body.get("summary") or ""),
                "parsed": parse_diff(diff)}
        if path == "/fleet/checks/failing" and method == "POST":
            return 200, {"run": store.failing_checks_to_agent(
                body.get("payload") or {}, body.get("agent") or "")}
        if path == "/fleet/issues" and method == "POST":
            return 200, store.list_issues(
                provider=body.get("provider") or "github",
                repo=body.get("repo") or "",
                team=body.get("team") or "",
                token=body.get("token") or "")
        if path == "/fleet/issues/workspace" and method == "POST":
            return 200, {"workspace": store.start_issue_workspace(
                body.get("issue") or {}, body.get("project") or "",
                agent=body.get("agent") or "",
                run_agent=bool(body.get("run_agent")))}
        if path == "/fleet/design/extract" and method == "POST":
            capture = extract_design(body.get("html") or "",
                                     body.get("selector") or "",
                                     body.get("text") or "")
            capture["prompt"] = design_capture_prompt(capture)
            return 200, {"capture": capture,
                         "picker_script": DESIGN_PICKER_SCRIPT}
        if path == "/fleet/design/picker" and method == "GET":
            return 200, {"picker_script": DESIGN_PICKER_SCRIPT}
        if path == "/fleet/hosts" and method == "GET":
            return 200, {"hosts": store.list_hosts()}
        if path == "/fleet/hosts/create" and method == "POST":
            return 200, {"host": store.add_host(body)}
        if path == "/fleet/hosts/delete" and method == "POST":
            return 200, store.delete_host(body.get("id"))
        if path == "/fleet/hosts/test" and method == "POST":
            return 200, store.test_host(body.get("id"))
        if path == "/fleet/hosts/run" and method == "POST":
            return 200, store.run_remote(
                body.get("id"), body.get("command"),
                approved=bool(body.get("approved")))
        if path == "/fleet/pairing/create" and method == "POST":
            return 200, store.create_pairing(
                kind=body.get("kind") or "mobile",
                label=body.get("label") or "",
                base_url=body.get("base_url") or "")
        if path == "/fleet/devices/revoke" and method == "POST":
            return 200, store.revoke_device(body.get("id"))
        if path == "/fleet/approvals" and method == "GET":
            return 200, {"approvals": store.list_approvals(
                pending_only=query.get("all") != "1")}
        if path == "/fleet/approvals/create" and method == "POST":
            return 200, {"approval": store.create_approval(body)}
        if path == "/fleet/approvals/decide" and method == "POST":
            return 200, {"approval": store.decide_approval(
                body.get("id"), body.get("decision"),
                reply=body.get("reply") or "")}
        return 404, {"error": f"Unknown sidecar route: {path}"}
    except FleetError as exc:
        return exc.status, {"error": str(exc)}
    except Exception as exc:  # coding/employees errors carry messages
        return 400, {"error": str(exc) or exc.__class__.__name__}
