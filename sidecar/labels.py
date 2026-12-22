"""Labels for LocalBotz agents and tasks.

Two label kinds, mirroring the Settings > Labels screen:

- ``agent`` labels organise agents/employees/bots.
- ``task`` labels organise tasks and goals.

Each label has a name, colour, icon and description, and a scope:
``personal`` (just for you) or ``team`` (shared with your office
team). Assignments are stored separately from the labelled records,
so labelling never edits an employee, task or goal itself, and
deleting a label only removes its assignments.

Stored under ``<data_dir>/labels/labels.json``.

Original Webginet Team implementation.
"""
from __future__ import annotations

import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("agent", "task")
SCOPES = ("personal", "team")

# Which entity types each label kind may be attached to.
ENTITY_TYPES = {
    "agent": ("agent", "employee", "bot"),
    "task": ("task", "goal"),
}

LABEL_COLORS = ["#65a30d", "#0f766e", "#0891b2", "#2563eb",
                "#7c3aed", "#be185d", "#dc2626", "#b45309",
                "#475569", "#111827"]
LABEL_ICONS = ["🏷️", "⭐", "🔥", "🎯", "💼", "🎨", "💻", "📣",
               "💰", "🧪", "🚀", "❤️", "📌", "⚡", "🌱", "🔒"]

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
MAX_LABELS = 500
MAX_ASSIGNMENTS = 20000


class LabelsError(Exception):
    """User-facing labels error (message is safe to show as-is)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean(value, limit=200) -> str:
    return str(value or "").strip()[:limit]


def validate_kind(kind) -> str:
    kind = _clean(kind, 16).lower()
    if kind not in KINDS:
        raise LabelsError("Label kind must be 'agent' or 'task'.")
    return kind


def validate_scope(scope) -> str:
    scope = _clean(scope, 16).lower() or "personal"
    if scope not in SCOPES:
        raise LabelsError("Label scope must be 'personal' or 'team'.")
    return scope


def validate_entity(kind, entity_type, entity_id):
    entity_type = _clean(entity_type, 32).lower()
    entity_id = _clean(entity_id, 200)
    if entity_type not in ENTITY_TYPES[kind]:
        allowed = " or ".join(ENTITY_TYPES[kind])
        raise LabelsError(
            f"That {kind} label can only be attached to: {allowed}.")
    if not entity_id:
        raise LabelsError("Pick what to label first.")
    return entity_type, entity_id


class LabelsStore:
    def __init__(self, data_dir):
        self.root = Path(data_dir) / "labels"
        self.root.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()

    # -- persistence ---------------------------------------------------
    def _state(self) -> dict:
        base = {"labels": [], "assignments": []}
        path = self.root / "labels.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in base:
                        if isinstance(data.get(key), list):
                            base[key] = data[key]
            except (ValueError, OSError):
                pass
        return base

    def _save(self, state) -> None:
        path = self.root / "labels.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    # -- views ----------------------------------------------------------
    def _usage(self, state) -> dict:
        counts = {}
        for row in state["assignments"]:
            counts[row["label_id"]] = counts.get(row["label_id"], 0) + 1
        return counts

    def _public(self, state, label) -> dict:
        return {**label,
                "usage_count": self._usage(state).get(label["id"], 0)}

    def _find(self, state, label_id) -> dict:
        for label in state["labels"]:
            if label["id"] == label_id:
                return label
        raise LabelsError("That label no longer exists.")

    # -- CRUD -------------------------------------------------------------
    def list_labels(self, kind="", scope="", query="") -> list:
        state = self._state()
        kind = _clean(kind, 16).lower()
        scope = _clean(scope, 16).lower()
        if kind and kind not in KINDS:
            raise LabelsError("Label kind must be 'agent' or 'task'.")
        if scope and scope not in SCOPES:
            raise LabelsError(
                "Label scope must be 'personal' or 'team'.")
        needle = _clean(query, 100).lower()
        rows = []
        for label in state["labels"]:
            if kind and label["kind"] != kind:
                continue
            if scope and label["scope"] != scope:
                continue
            if needle and needle not in label["name"].lower() \
                    and needle not in label["description"].lower():
                continue
            rows.append(self._public(state, label))
        rows.sort(key=lambda r: (r["kind"], r["scope"],
                                 r["name"].lower()))
        return rows

    def _validate_fields(self, state, kind, scope, name, color,
                         icon, description, exclude_id=""):
        name = _clean(name, 60)
        if not name:
            raise LabelsError("Give the label a name.")
        for other in state["labels"]:
            if other["id"] == exclude_id:
                continue
            if other["kind"] == kind and other["scope"] == scope \
                    and other["name"].lower() == name.lower():
                raise LabelsError(
                    f"A {scope} {kind} label called “{name}” "
                    "already exists.")
        color = _clean(color, 16) or LABEL_COLORS[0]
        if not _HEX_RE.match(color):
            raise LabelsError("Pick a colour like #65a30d.")
        icon = _clean(icon, 8) or LABEL_ICONS[0]
        return name, color.lower(), icon, _clean(description, 300)

    def create_label(self, data) -> dict:
        data = data or {}
        kind = validate_kind(data.get("kind"))
        scope = validate_scope(data.get("scope"))
        with self._lock:
            state = self._state()
            if len(state["labels"]) >= MAX_LABELS:
                raise LabelsError("Label limit reached.")
            name, color, icon, description = self._validate_fields(
                state, kind, scope, data.get("name"),
                data.get("color"), data.get("icon"),
                data.get("description"))
            label = {
                "id": "lbl_" + secrets.token_hex(6),
                "kind": kind, "scope": scope, "name": name,
                "color": color, "icon": icon,
                "description": description,
                "created_at": _now_iso(), "updated_at": _now_iso(),
            }
            state["labels"].append(label)
            self._save(state)
            return self._public(state, label)

    def update_label(self, label_id, patch) -> dict:
        """Rename / recolour / rescope a label. Assignments follow
        the label id, so renaming never loses them."""
        patch = patch or {}
        with self._lock:
            state = self._state()
            label = self._find(state, _clean(label_id, 64))
            kind = label["kind"]  # kind is fixed once created
            scope = validate_scope(patch.get("scope", label["scope"]))
            name, color, icon, description = self._validate_fields(
                state, kind, scope,
                patch.get("name", label["name"]),
                patch.get("color", label["color"]),
                patch.get("icon", label["icon"]),
                patch.get("description", label["description"]),
                exclude_id=label["id"])
            label.update({"scope": scope, "name": name,
                          "color": color, "icon": icon,
                          "description": description,
                          "updated_at": _now_iso()})
            self._save(state)
            return self._public(state, label)

    def delete_label(self, label_id) -> dict:
        with self._lock:
            state = self._state()
            label = self._find(state, _clean(label_id, 64))
            removed = sum(1 for row in state["assignments"]
                          if row["label_id"] == label["id"])
            state["labels"] = [row for row in state["labels"]
                               if row["id"] != label["id"]]
            state["assignments"] = [
                row for row in state["assignments"]
                if row["label_id"] != label["id"]]
            self._save(state)
            return {"deleted": label["id"], "name": label["name"],
                    "assignments_removed": removed}

    # -- assignments ------------------------------------------------------
    def assign(self, label_id, entity_type, entity_id) -> dict:
        return self.bulk_assign(label_id, entity_type, [entity_id])

    def bulk_assign(self, label_id, entity_type, entity_ids) -> dict:
        ids = []
        for value in entity_ids or []:
            cleaned = _clean(value, 200)
            if cleaned and cleaned not in ids:
                ids.append(cleaned)
        if not ids:
            raise LabelsError("Select at least one item to label.")
        with self._lock:
            state = self._state()
            label = self._find(state, _clean(label_id, 64))
            entity_type, _ = validate_entity(
                label["kind"], entity_type, ids[0])
            existing = {(row["label_id"], row["entity_type"],
                         row["entity_id"])
                        for row in state["assignments"]}
            added = 0
            for entity_id in ids:
                key = (label["id"], entity_type, entity_id)
                if key in existing:
                    continue
                if len(state["assignments"]) >= MAX_ASSIGNMENTS:
                    raise LabelsError("Label assignment limit reached.")
                state["assignments"].append({
                    "label_id": label["id"],
                    "entity_type": entity_type,
                    "entity_id": entity_id,
                    "assigned_at": _now_iso(),
                })
                added += 1
            self._save(state)
            return {"label": self._public(state, label),
                    "entity_type": entity_type,
                    "requested": len(ids), "added": added,
                    "already_labelled": len(ids) - added}

    def unassign(self, label_id, entity_type, entity_id) -> dict:
        with self._lock:
            state = self._state()
            label = self._find(state, _clean(label_id, 64))
            entity_type, entity_id = validate_entity(
                label["kind"], entity_type, entity_id)
            before = len(state["assignments"])
            state["assignments"] = [
                row for row in state["assignments"]
                if not (row["label_id"] == label["id"]
                        and row["entity_type"] == entity_type
                        and row["entity_id"] == entity_id)]
            self._save(state)
            return {"label": self._public(state, label),
                    "removed": before - len(state["assignments"])}

    def bulk_unassign(self, label_id, entity_type, entity_ids) -> dict:
        removed = 0
        for entity_id in entity_ids or []:
            removed += self.unassign(
                label_id, entity_type, entity_id)["removed"]
        return {"removed": removed}

    def assignments_for(self, entity_type, entity_ids=None) -> dict:
        """{entity_id: [label, ...]} for one entity type."""
        entity_type = _clean(entity_type, 32).lower()
        wanted = None
        if entity_ids is not None:
            wanted = {_clean(v, 200) for v in entity_ids}
        state = self._state()
        by_id = {label["id"]: label for label in state["labels"]}
        out = {}
        for row in state["assignments"]:
            if row["entity_type"] != entity_type:
                continue
            if wanted is not None and row["entity_id"] not in wanted:
                continue
            label = by_id.get(row["label_id"])
            if label:
                out.setdefault(row["entity_id"], []).append(
                    self._public(state, label))
        for rows in out.values():
            rows.sort(key=lambda r: r["name"].lower())
        return out

    def entities_with_label(self, label_id, entity_type="") -> list:
        state = self._state()
        label = self._find(state, _clean(label_id, 64))
        entity_type = _clean(entity_type, 32).lower()
        return sorted({
            row["entity_id"] for row in state["assignments"]
            if row["label_id"] == label["id"]
            and (not entity_type
                 or row["entity_type"] == entity_type)})

    def filter_entity_ids(self, entity_type, label_ids) -> list:
        """Entity ids carrying ALL of the given labels (for page
        filters). Empty label list means no filtering -> None."""
        label_ids = [_clean(v, 64) for v in (label_ids or [])
                     if _clean(v, 64)]
        if not label_ids:
            return None
        sets = [set(self.entities_with_label(label_id, entity_type))
                for label_id in label_ids]
        return sorted(set.intersection(*sets)) if sets else []

    def overview(self) -> dict:
        state = self._state()
        counts = {}
        for kind in KINDS:
            for scope in SCOPES:
                counts[f"{kind}_{scope}"] = sum(
                    1 for label in state["labels"]
                    if label["kind"] == kind
                    and label["scope"] == scope)
        return {"counts": counts,
                "total_labels": len(state["labels"]),
                "total_assignments": len(state["assignments"]),
                "colors": LABEL_COLORS, "icons": LABEL_ICONS}


# ---------------------------------------------------------------- routes

def labels_routes(store, method, path, query, body):
    body = body or {}
    query = query or {}
    if path == "/labels/list" and method == "GET":
        return 200, {"labels": store.list_labels(
            kind=query.get("kind", ""), scope=query.get("scope", ""),
            query=query.get("q", "")),
            "overview": store.overview()}
    if path == "/labels/create" and method == "POST":
        return 200, {"label": store.create_label(body)}
    if path == "/labels/update" and method == "POST":
        return 200, {"label": store.update_label(
            body.get("id") or "", body)}
    if path == "/labels/delete" and method == "POST":
        return 200, store.delete_label(body.get("id") or "")
    if path == "/labels/assign" and method == "POST":
        return 200, store.assign(
            body.get("label_id") or "", body.get("entity_type") or "",
            body.get("entity_id") or "")
    if path == "/labels/bulk-assign" and method == "POST":
        return 200, store.bulk_assign(
            body.get("label_id") or "", body.get("entity_type") or "",
            body.get("entity_ids") or [])
    if path == "/labels/unassign" and method == "POST":
        return 200, store.unassign(
            body.get("label_id") or "", body.get("entity_type") or "",
            body.get("entity_id") or "")
    if path == "/labels/bulk-unassign" and method == "POST":
        return 200, store.bulk_unassign(
            body.get("label_id") or "", body.get("entity_type") or "",
            body.get("entity_ids") or [])
    if path == "/labels/assignments" and method == "GET":
        ids = query.get("entity_ids", "")
        return 200, {"assignments": store.assignments_for(
            query.get("entity_type", ""),
            ids.split(",") if ids else None)}
    if path == "/labels/filter" and method == "POST":
        return 200, {"entity_ids": store.filter_entity_ids(
            body.get("entity_type") or "",
            body.get("label_ids") or [])}
    if path == "/labels/overview" and method == "GET":
        return 200, store.overview()
    return None
