"""Permissions — action / web / protocol permission core (backend only).

The coordinator wires ``/permissions/*`` routes and the enforcement
hooks (agent tools, connectors, browser/web fetch, scheduled runs,
network layer) on top of :class:`PermissionStore`; this module owns
storage and the decision matrix.  No HTTP here.

Storage (atomic JSON writes, tmp file + ``os.replace``)::

    <data_dir>/permissions.json
    {
      "action_default": "ask_some" | "always_ask",
      "web_default":    "ask_some" | "always_ask",
      "items": {
        "connectors": {item: record, ...},
        "websites":   {host: record, ...},
        "spaces":     {item: record, ...},
        "scheduled":  {item: record, ...},
        "protocols":  {"http": "allow|ask|deny", "https": ...,
                       "websocket": ..., "smtp": ..., "imap": ...,
                       "ssh": ..., "ftp": ..., "dns": ...}
      },
      "audit": [entry, ...]          # capped at AUDIT_CAP, no secrets
    }

A non-protocol ``record`` is::

    {decision: "allow"|"ask"|"deny"|None,   # None = tracked, no override
     use_count: int, last_used: ISO|None,
     created: ISO, updated: ISO}

Protocol values stay plain decision strings (fixed set of eight);
there is no per-protocol use metadata.

Decision matrix — ``check(category, item, risk, familiar)`` returns
``{decision: allow|ask|deny, reason, category, item, risk, familiar,
source}`` and is pure (it never mutates state) unless ``touch=True``
is passed and the decision is ``allow``:

  1. Per-item override wins over the defaults, with two exceptions
     below.  ``deny`` always denies; ``ask`` always asks; ``allow``
     allows — except high-risk, which still asks.
  2. High-risk (``risk="high"``) ALWAYS asks, even with an explicit
     ``allow`` item or an ``allow`` protocol.  The only thing that
     beats it is a ``deny`` override, which denies outright (no
     prompt for something the user already blocked).
  3. Otherwise the category default applies: ``websites`` uses
     ``web_default``; ``connectors`` / ``spaces`` / ``scheduled``
     use ``action_default``.
       * ``always_ask`` — asks for everything (only an explicit
         ``allow`` item, handled in step 1, skips the prompt).
       * ``ask_some`` — allows low-risk actions on familiar items;
         asks for share / important risk, and for low-risk actions
         on unfamiliar items.
  4. Protocols (``check_protocol(name)`` or ``check("protocols",
     name, ...)``) use their stored decision directly, subject to
     the high-risk rule.  An unknown protocol name fails closed:
     ``deny`` (network-layer strings are data, not programmer
     input, so this does not raise).  ``set_item`` for an unknown
     protocol does raise ``ValueError`` — that is a config error.

``familiar`` may be passed explicitly; when omitted (``None``) it is
derived from the tracked record (``use_count > 0``).

Approvals — after prompting the user, call
``record_decision(category, item, approval, risk=...)`` with
``approval`` in ``allow_once | always | deny``:

  * every approval is appended to the audit log (capped, secret-
    redacted, whitelisted fields only);
  * ``always`` sets the item override to ``allow``;
  * ``allow_once`` and ``always`` count as a use (``use_count`` + 1,
    ``last_used`` = now) — creating a tracked record with
    ``decision=None`` if none exists, so familiarity accrues without
    silently granting a standing override;
  * ``deny`` is deny-this-time only; it does NOT set a standing
    ``deny`` override (use ``set_item(..., "deny")`` for that).

``touch(category, item)`` records a use after an ``allow`` decision
was acted on (default-allow and item-allow paths do not go through
``record_decision``).  ``revoke(category, item)`` deletes the item
record entirely (counts included) so checks fall back to the
defaults; for a protocol it resets the decision to the built-in
default.  Both return whether anything changed / existed.

Website items are normalised to the bare hostname (scheme, port,
path and query are dropped, lower-cased), so a grant for
``https://Example.com:8443/x?token=...`` is stored — and audited —
as ``example.com`` only.  Item names and audit details are also
secret-redacted before they are persisted.

Bad categories / risks / decisions / defaults raise ``ValueError``
(map to 400 in the routes).  Category, risk, decision and approval
inputs accept a few obvious aliases (``connector``, ``site``,
``ws``/``wss``, ``block``, ``once`` ...); stored values are always
canonical.
"""

from __future__ import annotations

import copy
import json
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

CATEGORIES = ("connectors", "websites", "spaces", "scheduled",
              "protocols")
RISKS = ("low", "share", "important", "high")
DECISIONS = ("allow", "ask", "deny")
DEFAULT_MODES = ("ask_some", "always_ask")
APPROVALS = ("allow_once", "always", "deny")
PROTOCOLS = ("http", "https", "websocket", "smtp", "imap", "ssh",
             "ftp", "dns")

# Built-in protocol posture: encrypted web + DNS resolution flow
# freely; everything that can exfiltrate, send mail or open a shell
# asks first; cleartext file transfer is blocked until opted in.
DEFAULT_PROTOCOLS = {
    "http": "ask",
    "https": "allow",
    "websocket": "ask",
    "smtp": "ask",
    "imap": "ask",
    "ssh": "ask",
    "ftp": "deny",
    "dns": "allow",
}

AUDIT_CAP = 500
_ITEM_MAX = 200
_DETAIL_MAX = 200

_CATEGORY_ALIASES = {
    "connector": "connectors", "connectors": "connectors",
    "website": "websites", "websites": "websites", "web": "websites",
    "site": "websites", "sites": "websites", "domain": "websites",
    "domains": "websites",
    "space": "spaces", "spaces": "spaces",
    "scheduled": "scheduled", "schedule": "scheduled",
    "scheduled_task": "scheduled", "scheduled_tasks": "scheduled",
    "routine": "scheduled", "routines": "scheduled",
    "protocol": "protocols", "protocols": "protocols",
    "network": "protocols",
}
_RISK_ALIASES = {
    "low": "low", "normal": "low", "routine": "low",
    "share": "share", "sharing": "share",
    "important": "important", "medium": "important",
    "high": "high", "critical": "high",
}
_DECISION_ALIASES = {
    "allow": "allow", "allowed": "allow", "always": "allow",
    "always_allow": "allow",
    "ask": "ask", "prompt": "ask",
    "deny": "deny", "denied": "deny", "block": "deny",
    "blocked": "deny",
}
_MODE_ALIASES = {
    "ask_some": "ask_some", "ask-some": "ask_some", "some": "ask_some",
    "always_ask": "always_ask", "always-ask": "always_ask",
    "always": "always_ask",
}
_APPROVAL_ALIASES = {
    "allow_once": "allow_once", "once": "allow_once",
    "allow": "allow_once",
    "always": "always", "always_allow": "always",
    "deny": "deny", "denied": "deny",
}
_PROTOCOL_ALIASES = {
    "ws": "websocket", "wss": "websocket", "websocket": "websocket",
    "websockets": "websocket",
}

_SECRET_PATTERNS = (
    (re.compile(r"(?i)\bbearer\s+\S+"), "Bearer [redacted]"),
    (re.compile(r"(?i)\b(api[_-]?key|access[_-]?token|token|secret|"
                r"password|passwd|authorization|cookie|session)"
                r"(\s*[:=]\s*)\S+"), r"\1\2[redacted]"),
    (re.compile(r"(://)[^/@\s]+@"), r"\1[redacted]@"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{8,}"), "[redacted]"),
)


def _redact(text) -> str:
    out = str(text or "")
    for pattern, repl in _SECRET_PATTERNS:
        out = pattern.sub(repl, out)
    return out


def _canonical(value, aliases, field):
    key = str(value or "").strip().lower()
    if key in aliases:
        return aliases[key]
    raise ValueError(
        f"{field} must be one of {sorted(set(aliases.values()))}, "
        f"got {value!r}")


def _normalise_protocol(name) -> str:
    text = str(name or "").strip().lower()
    if "://" in text:
        text = text.split("://", 1)[0]
    text = text.rstrip(":")
    return _PROTOCOL_ALIASES.get(text, text)


def _normalise_item(category: str, item) -> str:
    text = str(item or "").strip()
    if not text:
        raise ValueError("item must be a non-empty string")
    if category == "protocols":
        return _normalise_protocol(text)
    if category == "websites":
        host = ""
        if "://" in text:
            host = urlparse(text).hostname or ""
        if not host:
            host = re.split(r"[/?#]", text, maxsplit=1)[0]
            host = host.rsplit("@", 1)[-1]        # drop userinfo
            if not host.startswith("["):           # drop :port
                host = host.split(":", 1)[0]
        host = host.strip().lower().rstrip(".")
        if not host:
            raise ValueError(f"could not read a hostname from {item!r}")
        return host[:_ITEM_MAX]
    # Other categories keep their ids case-sensitively, minus any
    # secret-looking material and control characters.
    text = "".join(ch for ch in text if ch >= " ")
    return _redact(text)[:_ITEM_MAX].strip()


def _default_state() -> dict:
    return {
        "action_default": "ask_some",
        "web_default": "ask_some",
        "items": {
            "connectors": {}, "websites": {}, "spaces": {},
            "scheduled": {}, "protocols": dict(DEFAULT_PROTOCOLS),
        },
        "audit": [],
    }


class PermissionStore:
    """Permission defaults, per-item overrides and approval audit."""

    def __init__(self, data_dir, now_fn=None):
        self.data_dir = Path(data_dir)
        self.path = self.data_dir / "permissions.json"
        self._now_fn = now_fn
        self._lock = threading.RLock()
        self._state = self._load()

    # ---------------------------------------------------------- plumbing
    def _now_iso(self) -> str:
        now = self._now_fn() if self._now_fn else datetime.now(
            timezone.utc)
        if now.tzinfo is None:
            now = now.replace(tzinfo=timezone.utc)
        return now.astimezone(timezone.utc).isoformat().replace(
            "+00:00", "Z")

    def _load(self) -> dict:
        state = _default_state()
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return state          # missing / corrupt -> defaults
        if not isinstance(raw, dict):
            return state
        for key in ("action_default", "web_default"):
            try:
                state[key] = _canonical(raw.get(key), _MODE_ALIASES, key)
            except ValueError:
                pass
        items = raw.get("items")
        if isinstance(items, dict):
            for category in CATEGORIES:
                bucket = items.get(category)
                if not isinstance(bucket, dict):
                    continue
                if category == "protocols":
                    for name, decision in bucket.items():
                        proto = _normalise_protocol(name)
                        if proto in PROTOCOLS:
                            try:
                                state["items"]["protocols"][proto] = \
                                    _canonical(decision,
                                               _DECISION_ALIASES,
                                               "decision")
                            except ValueError:
                                pass
                    continue
                for item, record in bucket.items():
                    if not isinstance(record, dict):
                        continue
                    try:
                        key = _normalise_item(category, item)
                    except ValueError:
                        continue
                    decision = record.get("decision")
                    if decision is not None:
                        try:
                            decision = _canonical(
                                decision, _DECISION_ALIASES, "decision")
                        except ValueError:
                            decision = None
                    try:
                        use_count = max(0, int(record.get("use_count")
                                               or 0))
                    except (TypeError, ValueError):
                        use_count = 0
                    state["items"][category][key] = {
                        "decision": decision,
                        "use_count": use_count,
                        "last_used": record.get("last_used") or None,
                        "created": record.get("created") or None,
                        "updated": record.get("updated") or None,
                    }
        audit = raw.get("audit")
        if isinstance(audit, list):
            state["audit"] = [e for e in audit
                              if isinstance(e, dict)][-AUDIT_CAP:]
        return state

    def _save_locked(self):
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._state, indent=2) + "\n",
                       encoding="utf-8")
        os.replace(tmp, self.path)

    # ------------------------------------------------------------- views
    def state(self) -> dict:
        """Deep copy of the persisted state (for ``GET /permissions``)."""
        with self._lock:
            return copy.deepcopy(self._state)

    snapshot = state

    def get_settings(self) -> dict:
        with self._lock:
            return {"action_default": self._state["action_default"],
                    "web_default": self._state["web_default"]}

    def _record_view(self, category, item, record) -> dict:
        return {"category": category, "item": item,
                "decision": record.get("decision"),
                "use_count": int(record.get("use_count") or 0),
                "last_used": record.get("last_used"),
                "created": record.get("created"),
                "updated": record.get("updated")}

    def get_item(self, category, item):
        """One item record (normalised view) or ``None``."""
        category = _canonical(category, _CATEGORY_ALIASES, "category")
        item = _normalise_item(category, item)
        with self._lock:
            if category == "protocols":
                if item not in PROTOCOLS:
                    return None
                return {"category": category, "item": item,
                        "decision": self._state["items"]["protocols"]
                        [item],
                        "use_count": 0, "last_used": None,
                        "created": None, "updated": None}
            record = self._state["items"][category].get(item)
            if record is None:
                return None
            return self._record_view(category, item, record)

    def list_items(self, category=None) -> list:
        """Item records, sorted by (category, item).

        With ``category`` given, only that bucket (protocols always
        lists all eight).  Without, every bucket flattened; each
        record carries its ``category``.
        """
        with self._lock:
            if category is not None:
                category = _canonical(category, _CATEGORY_ALIASES,
                                      "category")
                return self._list_bucket_locked(category)
            out = []
            for cat in CATEGORIES:
                out.extend(self._list_bucket_locked(cat))
            return out

    # ``list`` per the spec's set_item/revoke/list trio.
    list = list_items

    def _list_bucket_locked(self, category) -> list:
        if category == "protocols":
            return [self.get_item("protocols", name)
                    for name in PROTOCOLS]
        bucket = self._state["items"][category]
        return [self._record_view(category, item, bucket[item])
                for item in sorted(bucket)]

    def counts(self) -> dict:
        """Per-category item counts for UI badges.

        ``protocols`` counts protocols set away from their built-in
        default (the other buckets count tracked items).  ``total``
        sums the categories; ``overrides`` counts explicit standing
        decisions (non-protocol records with a decision, plus
        non-default protocols); ``audit`` is the audit log length.
        """
        with self._lock:
            out = {}
            overrides = 0
            for category in CATEGORIES:
                if category == "protocols":
                    changed = sum(
                        1 for name in PROTOCOLS
                        if self._state["items"]["protocols"][name]
                        != DEFAULT_PROTOCOLS[name])
                    out[category] = changed
                    overrides += changed
                else:
                    bucket = self._state["items"][category]
                    out[category] = len(bucket)
                    overrides += sum(1 for r in bucket.values()
                                     if r.get("decision"))
            out["total"] = sum(out[c] for c in CATEGORIES)
            out["overrides"] = overrides
            out["audit"] = len(self._state["audit"])
            return out

    def summary(self) -> dict:
        """Everything a permissions settings page needs in one call."""
        with self._lock:
            return {
                **self.get_settings(),
                "counts": self.counts(),
                "items": {cat: self._list_bucket_locked(cat)
                          for cat in CATEGORIES},
                "protocols": dict(self._state["items"]["protocols"]),
                "audit_recent": self.audit(limit=20),
            }

    # ---------------------------------------------------------- defaults
    def set_defaults(self, action_default=None, web_default=None) -> dict:
        with self._lock:
            if action_default is not None:
                self._state["action_default"] = _canonical(
                    action_default, _MODE_ALIASES, "action_default")
            if web_default is not None:
                self._state["web_default"] = _canonical(
                    web_default, _MODE_ALIASES, "web_default")
            self._save_locked()
            return self.get_settings()

    def update_settings(self, settings=None, **kwargs) -> dict:
        """``set_defaults`` from a dict and/or kwargs (route-friendly)."""
        merged = {}
        if isinstance(settings, dict):
            merged.update(settings)
        merged.update(kwargs)
        return self.set_defaults(
            action_default=merged.get("action_default",
                                      merged.get("action")),
            web_default=merged.get("web_default", merged.get("web")))

    # -------------------------------------------------------------- items
    def set_item(self, category, item, decision) -> dict:
        """Set a standing per-item override; returns the record view.

        Existing use counts / ``last_used`` are preserved.
        """
        category = _canonical(category, _CATEGORY_ALIASES, "category")
        item = _normalise_item(category, item)
        decision = _canonical(decision, _DECISION_ALIASES, "decision")
        with self._lock:
            if category == "protocols":
                if item not in PROTOCOLS:
                    raise ValueError(
                        f"unknown protocol {item!r}; expected one of "
                        f"{list(PROTOCOLS)}")
                self._state["items"]["protocols"][item] = decision
                self._save_locked()
                return self.get_item(category, item)
            now = self._now_iso()
            record = self._state["items"][category].get(item)
            if record is None:
                record = {"decision": decision, "use_count": 0,
                          "last_used": None, "created": now,
                          "updated": now}
                self._state["items"][category][item] = record
            else:
                record["decision"] = decision
                record["updated"] = now
                record.setdefault("created", now)
            self._save_locked()
            return self._record_view(category, item, record)

    def revoke(self, category, item) -> bool:
        """Remove an item's override (and its tracking record).

        Protocols reset to their built-in default instead.  Returns
        True when something actually changed / existed.
        """
        category = _canonical(category, _CATEGORY_ALIASES, "category")
        item = _normalise_item(category, item)
        with self._lock:
            if category == "protocols":
                if item not in PROTOCOLS:
                    return False
                if (self._state["items"]["protocols"][item]
                        == DEFAULT_PROTOCOLS[item]):
                    return False
                self._state["items"]["protocols"][item] = \
                    DEFAULT_PROTOCOLS[item]
                self._save_locked()
                return True
            if self._state["items"][category].pop(item, None) is None:
                return False
            self._save_locked()
            return True

    def touch(self, category, item):
        """Record a use: ``use_count`` + 1, ``last_used`` = now.

        Creates a tracked record with ``decision=None`` (no override)
        when the item is new, so familiarity accrues without granting
        anything.  Protocols have no use metadata: returns their
        record view unchanged.  Returns the record view.
        """
        category = _canonical(category, _CATEGORY_ALIASES, "category")
        item = _normalise_item(category, item)
        with self._lock:
            if category == "protocols":
                return self.get_item(category, item)
            return self._touch_locked(category, item)

    def _touch_locked(self, category, item) -> dict:
        now = self._now_iso()
        record = self._state["items"][category].get(item)
        if record is None:
            record = {"decision": None, "use_count": 0,
                      "last_used": None, "created": now, "updated": now}
            self._state["items"][category][item] = record
        record["use_count"] = int(record.get("use_count") or 0) + 1
        record["last_used"] = now
        record["updated"] = now
        self._save_locked()
        return self._record_view(category, item, record)

    # ------------------------------------------------------------- checks
    def check(self, category, item, risk="low", familiar=None,
              touch=False) -> dict:
        """Decide allow / ask / deny.  See module docstring matrix.

        Pure unless ``touch=True`` and the decision is ``allow``
        (then the use is recorded before returning).
        """
        category = _canonical(category, _CATEGORY_ALIASES, "category")
        item = _normalise_item(category, item)
        risk = _canonical(risk, _RISK_ALIASES, "risk")
        with self._lock:
            if category == "protocols":
                result = self._check_protocol_locked(item, risk)
            else:
                result = self._check_item_locked(category, item, risk,
                                                 familiar)
            if touch and result["decision"] == "allow" \
                    and category != "protocols":
                self._touch_locked(category, item)
            return result

    def _result(self, decision, reason, category, item, risk,
                familiar, source) -> dict:
        return {"decision": decision, "reason": reason,
                "category": category, "item": item, "risk": risk,
                "familiar": bool(familiar), "source": source}

    def _check_item_locked(self, category, item, risk, familiar):
        record = self._state["items"][category].get(item)
        if familiar is None:
            familiar = bool(record and record.get("use_count"))
        override = record.get("decision") if record else None

        if override == "deny":
            return self._result(
                "deny", f"{item} is blocked by a standing deny "
                f"permission.", category, item, risk, familiar,
                "item_override")
        if risk == "high":
            return self._result(
                "ask", "High-risk actions always need approval, even "
                "for allowed items.", category, item, risk, familiar,
                "high_risk")
        if override == "allow":
            return self._result(
                "allow", f"{item} has a standing allow permission.",
                category, item, risk, familiar, "item_override")
        if override == "ask":
            return self._result(
                "ask", f"{item} is set to always ask.",
                category, item, risk, familiar, "item_override")

        mode = (self._state["web_default"] if category == "websites"
                else self._state["action_default"])
        if mode == "always_ask":
            return self._result(
                "ask", "Default is to always ask before acting.",
                category, item, risk, familiar, "default")
        # ask_some
        if risk == "low" and familiar:
            return self._result(
                "allow", "Low-risk action on a familiar item.",
                category, item, risk, familiar, "default")
        if risk == "low":
            return self._result(
                "ask", "First / unfamiliar item — approval needed "
                "before it becomes familiar.",
                category, item, risk, familiar, "default")
        return self._result(
            "ask", f"{risk.capitalize()}-risk actions need approval.",
            category, item, risk, familiar, "default")

    def check_protocol(self, name, risk="low") -> dict:
        """Decision for a network protocol (fail-closed if unknown)."""
        risk = _canonical(risk, _RISK_ALIASES, "risk")
        with self._lock:
            return self._check_protocol_locked(
                _normalise_protocol(name), risk)

    def _check_protocol_locked(self, name, risk):
        if name not in PROTOCOLS:
            return self._result(
                "deny", f"Unknown protocol {name!r} is blocked.",
                "protocols", name, risk, False, "protocol")
        decision = self._state["items"]["protocols"][name]
        if decision == "deny":
            return self._result(
                "deny", f"The {name} protocol is blocked.",
                "protocols", name, risk, True, "protocol")
        if risk == "high":
            return self._result(
                "ask", "High-risk actions always need approval, even "
                f"over the allowed {name} protocol.",
                "protocols", name, risk, True, "high_risk")
        if decision == "allow":
            return self._result(
                "allow", f"The {name} protocol is allowed.",
                "protocols", name, risk, True, "protocol")
        return self._result(
            "ask", f"Using the {name} protocol needs approval.",
            "protocols", name, risk, True, "protocol")

    # ----------------------------------------------------------- approvals
    def record_decision(self, category, item, approval, risk=None,
                        familiar=None, detail="") -> dict:
        """Log a prompt outcome; ``always`` grants a standing allow.

        Returns the audit entry.  ``detail`` is optional free text
        for the log — it is secret-redacted and truncated, and no
        other caller data is stored.
        """
        category = _canonical(category, _CATEGORY_ALIASES, "category")
        item = _normalise_item(category, item)
        approval = _canonical(approval, _APPROVAL_ALIASES, "approval")
        if risk is not None:
            risk = _canonical(risk, _RISK_ALIASES, "risk")
        if category == "protocols" and item not in PROTOCOLS:
            raise ValueError(
                f"unknown protocol {item!r}; expected one of "
                f"{list(PROTOCOLS)}")
        with self._lock:
            entry = {
                "id": "perm_" + uuid.uuid4().hex[:12],
                "ts": self._now_iso(),
                "category": category,
                "item": item,
                "approval": approval,
                "risk": risk,
                "familiar": (None if familiar is None
                             else bool(familiar)),
            }
            detail = _redact(detail).strip()[:_DETAIL_MAX]
            if detail:
                entry["detail"] = detail
            self._state["audit"].append(entry)
            del self._state["audit"][:-AUDIT_CAP]

            if approval == "always":
                if category == "protocols":
                    self._state["items"]["protocols"][item] = "allow"
                else:
                    now = entry["ts"]
                    record = self._state["items"][category].get(item)
                    if record is None:
                        record = {"decision": "allow", "use_count": 0,
                                  "last_used": None, "created": now,
                                  "updated": now}
                        self._state["items"][category][item] = record
                    else:
                        record["decision"] = "allow"
                        record["updated"] = now
            if approval in ("allow_once", "always") \
                    and category != "protocols":
                # Count the approved use (saves state incl. audit).
                self._touch_locked(category, item)
            else:
                self._save_locked()
            return copy.deepcopy(entry)

    def audit(self, limit=100) -> list:
        """Audit entries, newest first (``limit=None`` for all)."""
        with self._lock:
            entries = list(reversed(self._state["audit"]))
            if limit is None:
                return copy.deepcopy(entries)
            limit = int(limit)
            if limit <= 0:
                return []
            return copy.deepcopy(entries[:limit])

    audit_log = audit

    def clear_audit(self) -> int:
        """Empty the audit log; returns how many entries were removed."""
        with self._lock:
            removed = len(self._state["audit"])
            self._state["audit"] = []
            self._save_locked()
            return removed
