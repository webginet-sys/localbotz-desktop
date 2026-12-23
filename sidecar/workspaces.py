"""Workspaces for LocalBotz: Personal + team workspaces.

A workspace is an isolation boundary for the things a team works
with: agents (AI employees), tasks, library items, memories and
topics (chat sessions). Every entity belongs to exactly one
workspace. Anything never assigned belongs to the built-in
**Personal** workspace, so existing data keeps working untouched;
assigning an entity to another workspace moves it out of Personal
(and out of every other workspace) until it is moved back.

Team workspaces have members with roles:

- ``owner``  — everything, including deleting the workspace
- ``admin``  — manage members and content
- ``member`` — create / move content
- ``viewer`` — read only

Invites are local records with a one-time invite code the owner
shares with the teammate; accepting the code activates the member.
LocalBotz is local-first, so no email is sent by the app itself.

Usage (messages / tokens / trial credits) is recorded per
workspace, so the account menu can show real counts and a trial
credits bar for the active workspace.

Stored under ``<data_dir>/workspaces/workspaces.json``.

Original Webginet Team implementation.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import secrets
import threading
from datetime import datetime, timezone
from pathlib import Path

ROLES = ("owner", "admin", "member", "viewer")
ROLE_RANK = {role: len(ROLES) - i for i, role in enumerate(ROLES)}
KINDS = ("personal", "team")
ENTITY_TYPES = ("agent", "task", "library", "memory", "topic")
PERSONAL_ID = "personal"

WORKSPACE_COLORS = ["#65a30d", "#0f766e", "#0891b2", "#2563eb",
                    "#7c3aed", "#be185d", "#dc2626", "#b45309"]
WORKSPACE_ICONS = ["🏠", "👥", "💼", "🚀", "🎨", "💻", "📣", "🧪"]

_HEX_RE = re.compile(r"^#[0-9a-fA-F]{6}$")
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]{2,}$")
MAX_WORKSPACES = 50
MAX_MEMBERS = 200
MAX_ASSIGNMENTS = 50000
# Trial credits shown in the account menu. One credit is roughly
# 1,000 model tokens; the allowance is per workspace and editable.
DEFAULT_TRIAL_CREDITS = 1000
TOKENS_PER_CREDIT = 1000


class WorkspacesError(Exception):
    """User-facing workspaces error (safe to show as-is)."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _clean(value, limit=200) -> str:
    return str(value or "").strip()[:limit]


def validate_role(role) -> str:
    role = _clean(role, 16).lower() or "member"
    if role not in ROLES:
        raise WorkspacesError(
            "Role must be owner, admin, member or viewer.")
    return role


def validate_entity_type(entity_type) -> str:
    entity_type = _clean(entity_type, 32).lower()
    if entity_type not in ENTITY_TYPES:
        raise WorkspacesError(
            "Workspace content must be an agent, task, library "
            "item, memory or topic.")
    return entity_type


def credits_for_tokens(tokens) -> float:
    try:
        tokens = max(0, int(tokens or 0))
    except (TypeError, ValueError):
        tokens = 0
    return round(tokens / TOKENS_PER_CREDIT, 3)


class WorkspacesStore:
    def __init__(self, data_dir, sidecar=None):
        self.root = Path(data_dir) / "workspaces"
        self.root.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._lock = threading.RLock()

    # -- persistence ---------------------------------------------------
    def _owner_identity(self) -> dict:
        """The local user's identity from the profile, if set."""
        name, email = "", ""
        if self.sidecar is not None:
            try:
                profile = self.sidecar.profile_store().public()
                name = _clean(profile.get("fullname"), 80)
                email = _clean(profile.get("email"), 120).lower()
            except Exception:
                pass
        return {"name": name or "You", "email": email}

    def _personal(self) -> dict:
        owner = self._owner_identity()
        return {
            "id": PERSONAL_ID, "name": "Personal",
            "kind": "personal", "color": WORKSPACE_COLORS[0],
            "icon": "🏠", "description": "Your own workspace.",
            "created_at": _now_iso(), "updated_at": _now_iso(),
            "trial_credits_total": DEFAULT_TRIAL_CREDITS,
            "members": [{
                "id": "mem_owner", "name": owner["name"],
                "email": owner["email"], "role": "owner",
                "status": "active", "invited_at": "",
                "joined_at": _now_iso(),
            }],
        }

    def _state(self) -> dict:
        base = {"workspaces": [], "active_id": PERSONAL_ID,
                "assignments": [], "usage": []}
        path = self.root / "workspaces.json"
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    for key in base:
                        if isinstance(data.get(key), list) \
                                or key == "active_id":
                            base[key] = data.get(key, base[key])
            except (ValueError, OSError):
                pass
        if not any(w.get("id") == PERSONAL_ID
                   for w in base["workspaces"]):
            base["workspaces"].insert(0, self._personal())
        ids = {w["id"] for w in base["workspaces"]}
        if base.get("active_id") not in ids:
            base["active_id"] = PERSONAL_ID
        return base

    def _save(self, state) -> None:
        path = self.root / "workspaces.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        try:
            os.chmod(tmp, 0o600)
        except OSError:
            pass
        os.replace(tmp, path)

    # -- helpers ---------------------------------------------------------
    def _find(self, state, workspace_id) -> dict:
        workspace_id = _clean(workspace_id, 64) or PERSONAL_ID
        for workspace in state["workspaces"]:
            if workspace["id"] == workspace_id:
                return workspace
        raise WorkspacesError("That workspace no longer exists.")

    def _public(self, state, workspace) -> dict:
        members = []
        for member in workspace.get("members", []):
            row = {k: v for k, v in member.items()
                   if k != "invite_code_hash"}
            row["invite_pending"] = member.get("status") == "invited"
            members.append(row)
        return {
            **{k: v for k, v in workspace.items() if k != "members"},
            "members": members,
            "member_count": sum(1 for m in members
                                if m.get("status") == "active"),
            "active": workspace["id"] == state["active_id"],
            "stats": self._stats(state, workspace["id"]),
        }

    def _actor_member(self, workspace, actor) -> dict | None:
        """Member row for ``actor`` (email or member id). The local
        user with no actor given is the owner of this machine."""
        actor = _clean(actor, 160).lower()
        if not actor:
            for member in workspace.get("members", []):
                if member.get("role") == "owner" \
                        and member.get("status") == "active":
                    return member
            return None
        for member in workspace.get("members", []):
            if actor in (_clean(member.get("email")).lower(),
                         _clean(member.get("id")).lower(),
                         _clean(member.get("name")).lower()):
                return member
        return None

    def require_role(self, workspace, actor, minimum) -> dict:
        member = self._actor_member(workspace, actor)
        if member is None or member.get("status") != "active":
            raise WorkspacesError(
                "You are not an active member of this workspace.")
        if ROLE_RANK[member["role"]] < ROLE_RANK[minimum]:
            raise WorkspacesError(
                f"That needs the {minimum} role or above; "
                f"you are {member['role']}.")
        return member

    # -- real-data totals (for Personal remainder + stats) --------------
    def _real_totals(self) -> dict:
        """Counts from the actual stores, best-effort. Zeros when a
        store is unavailable (tests, sidecar not wired)."""
        totals = {"agent": 0, "task": 0, "library": 0,
                  "memory": 0, "topic": 0, "messages": 0,
                  "tokens": 0}
        sidecar = self.sidecar
        if sidecar is None:
            return totals
        try:
            totals["agent"] = len(
                sidecar.employees_store().list_employees())
        except Exception:
            pass
        try:
            totals["task"] = len(sidecar.office_store().list_tasks())
        except Exception:
            pass
        try:
            items = sidecar.file_library().list_items()
            rows = items.get("items", items) \
                if isinstance(items, dict) else items
            totals["library"] = len(rows or [])
        except Exception:
            pass
        try:
            totals["memory"] = int(
                sidecar.agent_memory().stats().get("total", 0))
        except Exception:
            pass
        try:
            with sidecar._db_lock, sidecar._connect() as conn:
                totals["topic"] = conn.execute(
                    "SELECT COUNT(*) FROM sessions").fetchone()[0]
                totals["messages"] = conn.execute(
                    "SELECT COUNT(*) FROM messages").fetchone()[0]
                totals["tokens"] = conn.execute(
                    "SELECT COALESCE(SUM(tokens),0) FROM messages"
                ).fetchone()[0]
        except Exception:
            pass
        return totals

    def _assigned_ids(self, state, workspace_id, entity_type) -> list:
        return sorted({
            row["entity_id"] for row in state["assignments"]
            if row["workspace_id"] == workspace_id
            and row["entity_type"] == entity_type})

    def _stats(self, state, workspace_id) -> dict:
        workspace = self._find(state, workspace_id)
        totals = self._real_totals()
        counts = {}
        for entity_type in ENTITY_TYPES:
            assigned_here = len(self._assigned_ids(
                state, workspace_id, entity_type))
            if workspace_id == PERSONAL_ID:
                assigned_elsewhere = len({
                    row["entity_id"] for row in state["assignments"]
                    if row["workspace_id"] != PERSONAL_ID
                    and row["entity_type"] == entity_type})
                # Unassigned existing data lives in Personal.
                counts[entity_type] = max(
                    assigned_here,
                    totals[entity_type] - assigned_elsewhere, 0)
            else:
                counts[entity_type] = assigned_here
        usage = [u for u in state["usage"]
                 if u["workspace_id"] == workspace_id]
        used_credits = round(sum(u.get("credits", 0) for u in usage), 3)
        # Personal also carries the machine's real message/token
        # history until usage is recorded per workspace.
        messages = sum(u.get("messages", 0) for u in usage)
        tokens = sum(u.get("tokens", 0) for u in usage)
        if workspace_id == PERSONAL_ID and not usage:
            messages = totals["messages"]
            tokens = totals["tokens"]
            used_credits = credits_for_tokens(tokens)
        credits_total = float(
            workspace.get("trial_credits_total")
            or DEFAULT_TRIAL_CREDITS)
        percent = 0.0
        if credits_total > 0:
            percent = min(100.0, round(
                used_credits / credits_total * 100, 1))
        return {
            "agents": counts["agent"], "topics": counts["topic"],
            "messages": messages, "tasks": counts["task"],
            "library": counts["library"],
            "memories": counts["memory"], "tokens": tokens,
            "trial_credits_used": used_credits,
            "trial_credits_total": credits_total,
            "trial_credits_percent": percent,
            "usage_events": len(usage),
        }

    # -- workspace CRUD ---------------------------------------------------
    def list_workspaces(self) -> dict:
        state = self._state()
        return {
            "workspaces": [self._public(state, w)
                           for w in state["workspaces"]],
            "active_id": state["active_id"],
            "colors": WORKSPACE_COLORS, "icons": WORKSPACE_ICONS,
            "roles": list(ROLES),
        }

    def active_workspace(self) -> dict:
        state = self._state()
        return self._public(state, self._find(state,
                                               state["active_id"]))

    def create_workspace(self, data, actor="") -> dict:
        data = data or {}
        name = _clean(data.get("name"), 60)
        if not name:
            raise WorkspacesError("Give the workspace a name.")
        kind = _clean(data.get("kind"), 16).lower() or "team"
        if kind not in KINDS:
            raise WorkspacesError(
                "Workspace kind must be personal or team.")
        color = _clean(data.get("color"), 16) or WORKSPACE_COLORS[1]
        if not _HEX_RE.match(color):
            raise WorkspacesError("Pick a colour like #0f766e.")
        icon = _clean(data.get("icon"), 8) or (
            "🏠" if kind == "personal" else "👥")
        owner = self._owner_identity()
        with self._lock:
            state = self._state()
            if len(state["workspaces"]) >= MAX_WORKSPACES:
                raise WorkspacesError("Workspace limit reached.")
            if any(w["name"].lower() == name.lower()
                   for w in state["workspaces"]):
                raise WorkspacesError(
                    f"A workspace called “{name}” already exists.")
            workspace = {
                "id": "ws_" + secrets.token_hex(6),
                "name": name, "kind": kind,
                "color": color.lower(), "icon": icon,
                "description": _clean(data.get("description"), 300),
                "created_at": _now_iso(), "updated_at": _now_iso(),
                "trial_credits_total": DEFAULT_TRIAL_CREDITS,
                "members": [{
                    "id": "mem_" + secrets.token_hex(6),
                    "name": owner["name"], "email": owner["email"],
                    "role": "owner", "status": "active",
                    "invited_at": "", "joined_at": _now_iso(),
                }],
            }
            state["workspaces"].append(workspace)
            if data.get("switch", True):
                state["active_id"] = workspace["id"]
            self._save(state)
            return self._public(state, workspace)

    def update_workspace(self, workspace_id, patch, actor="") -> dict:
        patch = patch or {}
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            self.require_role(workspace, actor, "admin")
            if "name" in patch:
                name = _clean(patch.get("name"), 60)
                if not name:
                    raise WorkspacesError(
                        "Give the workspace a name.")
                if any(w["id"] != workspace["id"]
                       and w["name"].lower() == name.lower()
                       for w in state["workspaces"]):
                    raise WorkspacesError(
                        f"A workspace called “{name}” already exists.")
                workspace["name"] = name
            if "color" in patch:
                color = _clean(patch.get("color"), 16)
                if not _HEX_RE.match(color):
                    raise WorkspacesError(
                        "Pick a colour like #0f766e.")
                workspace["color"] = color.lower()
            if "icon" in patch:
                workspace["icon"] = _clean(patch.get("icon"), 8) \
                    or workspace["icon"]
            if "description" in patch:
                workspace["description"] = _clean(
                    patch.get("description"), 300)
            if "trial_credits_total" in patch:
                try:
                    total = float(patch["trial_credits_total"])
                except (TypeError, ValueError):
                    raise WorkspacesError(
                        "Trial credits must be a number.")
                if total < 0:
                    raise WorkspacesError(
                        "Trial credits cannot be negative.")
                workspace["trial_credits_total"] = total
            workspace["updated_at"] = _now_iso()
            self._save(state)
            return self._public(state, workspace)

    def delete_workspace(self, workspace_id, actor="") -> dict:
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            if workspace["id"] == PERSONAL_ID:
                raise WorkspacesError(
                    "Your Personal workspace cannot be deleted.")
            self.require_role(workspace, actor, "owner")
            released = sum(
                1 for row in state["assignments"]
                if row["workspace_id"] == workspace["id"])
            # Content is released back to Personal, never deleted.
            state["assignments"] = [
                row for row in state["assignments"]
                if row["workspace_id"] != workspace["id"]]
            state["usage"] = [
                row for row in state["usage"]
                if row["workspace_id"] != workspace["id"]]
            state["workspaces"] = [
                w for w in state["workspaces"]
                if w["id"] != workspace["id"]]
            if state["active_id"] == workspace["id"]:
                state["active_id"] = PERSONAL_ID
            self._save(state)
            return {"deleted": workspace["id"],
                    "name": workspace["name"],
                    "released_to_personal": released,
                    "active_id": state["active_id"]}

    def switch_workspace(self, workspace_id, actor="") -> dict:
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            self.require_role(workspace, actor, "viewer")
            state["active_id"] = workspace["id"]
            self._save(state)
            return self._public(state, workspace)

    # -- members / invites -------------------------------------------------
    def invite_member(self, workspace_id, data, actor="") -> dict:
        data = data or {}
        email = _clean(data.get("email"), 160).lower()
        name = _clean(data.get("name"), 80)
        role = validate_role(data.get("role"))
        if role == "owner":
            raise WorkspacesError(
                "Invite as admin, member or viewer; ownership "
                "transfers separately.")
        if email and not _EMAIL_RE.match(email):
            raise WorkspacesError(
                "That email address does not look valid.")
        if not email and not name:
            raise WorkspacesError(
                "Add the teammate's name or email to invite them.")
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            if workspace["kind"] == "personal":
                raise WorkspacesError(
                    "Personal is just for you. Create a team "
                    "workspace to invite members.")
            self.require_role(workspace, actor, "admin")
            members = workspace.setdefault("members", [])
            if len(members) >= MAX_MEMBERS:
                raise WorkspacesError("Member limit reached.")
            if email and any(
                    _clean(m.get("email")).lower() == email
                    for m in members):
                raise WorkspacesError(
                    "That person is already in this workspace.")
            code = secrets.token_urlsafe(9)
            member = {
                "id": "mem_" + secrets.token_hex(6),
                "name": name or email.split("@")[0],
                "email": email, "role": role, "status": "invited",
                "invited_at": _now_iso(), "joined_at": "",
                "invite_code_hash": hashlib.sha256(
                    code.encode()).hexdigest(),
            }
            members.append(member)
            workspace["updated_at"] = _now_iso()
            self._save(state)
            return {
                "workspace": self._public(state, workspace),
                "invite_code": code,
                "invite_text": (
                    f"Join my LocalBotz workspace "
                    f"“{workspace['name']}” as {role}. "
                    f"Invite code: {code}"),
            }

    def accept_invite(self, workspace_id, code, name="", email=""):
        code = _clean(code, 100)
        if not code:
            raise WorkspacesError("Enter the invite code.")
        digest = hashlib.sha256(code.encode()).hexdigest()
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            for member in workspace.get("members", []):
                if member.get("status") == "invited" and \
                        secrets.compare_digest(
                            member.get("invite_code_hash", ""), digest):
                    member["status"] = "active"
                    member["joined_at"] = _now_iso()
                    member.pop("invite_code_hash", None)
                    if _clean(name, 80):
                        member["name"] = _clean(name, 80)
                    if _clean(email, 160):
                        member["email"] = _clean(email, 160).lower()
                    self._save(state)
                    return self._public(state, workspace)
            raise WorkspacesError(
                "That invite code is not valid for this workspace.")

    def update_member(self, workspace_id, member_id, patch,
                      actor="") -> dict:
        patch = patch or {}
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            self.require_role(workspace, actor, "admin")
            member = self._find_member(workspace, member_id)
            if "role" in patch:
                role = validate_role(patch.get("role"))
                if member["role"] == "owner" and role != "owner" \
                        and self._owner_count(workspace) <= 1:
                    raise WorkspacesError(
                        "A workspace needs at least one owner.")
                member["role"] = role
            if "name" in patch and _clean(patch.get("name"), 80):
                member["name"] = _clean(patch.get("name"), 80)
            workspace["updated_at"] = _now_iso()
            self._save(state)
            return self._public(state, workspace)

    def remove_member(self, workspace_id, member_id, actor="") -> dict:
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            self.require_role(workspace, actor, "admin")
            member = self._find_member(workspace, member_id)
            if member["role"] == "owner" \
                    and self._owner_count(workspace) <= 1:
                raise WorkspacesError(
                    "A workspace needs at least one owner.")
            workspace["members"] = [
                m for m in workspace["members"]
                if m["id"] != member["id"]]
            workspace["updated_at"] = _now_iso()
            self._save(state)
            return self._public(state, workspace)

    def _find_member(self, workspace, member_id) -> dict:
        member_id = _clean(member_id, 64)
        for member in workspace.get("members", []):
            if member["id"] == member_id:
                return member
        raise WorkspacesError("That member no longer exists.")

    def _owner_count(self, workspace) -> int:
        return sum(1 for m in workspace.get("members", [])
                   if m.get("role") == "owner"
                   and m.get("status") == "active")

    # -- content isolation ---------------------------------------------------
    def assign(self, workspace_id, entity_type, entity_ids,
               actor="") -> dict:
        entity_type = validate_entity_type(entity_type)
        ids = []
        for value in entity_ids or []:
            cleaned = _clean(value, 200)
            if cleaned and cleaned not in ids:
                ids.append(cleaned)
        if not ids:
            raise WorkspacesError("Select at least one item to move.")
        with self._lock:
            state = self._state()
            workspace = self._find(state, workspace_id)
            self.require_role(workspace, actor, "member")
            # One home per entity: moving removes the old assignment.
            state["assignments"] = [
                row for row in state["assignments"]
                if not (row["entity_type"] == entity_type
                        and row["entity_id"] in ids)]
            if len(state["assignments"]) + len(ids) > MAX_ASSIGNMENTS:
                raise WorkspacesError("Workspace content limit reached.")
            if workspace["id"] != PERSONAL_ID:
                for entity_id in ids:
                    state["assignments"].append({
                        "workspace_id": workspace["id"],
                        "entity_type": entity_type,
                        "entity_id": entity_id,
                        "assigned_at": _now_iso(),
                    })
            self._save(state)
            return {"workspace": self._public(state, workspace),
                    "entity_type": entity_type, "moved": ids}

    def contents(self, workspace_id, actor="") -> dict:
        state = self._state()
        workspace = self._find(state, workspace_id)
        self.require_role(workspace, actor, "viewer")
        return {
            "workspace_id": workspace["id"],
            "contents": {
                entity_type: self._assigned_ids(
                    state, workspace["id"], entity_type)
                for entity_type in ENTITY_TYPES},
            "note": ("Unassigned content belongs to Personal."
                     if workspace["id"] == PERSONAL_ID else
                     "Only content moved here is visible in this "
                     "workspace."),
        }

    def workspace_of(self, entity_type, entity_id) -> str:
        entity_type = validate_entity_type(entity_type)
        entity_id = _clean(entity_id, 200)
        state = self._state()
        for row in state["assignments"]:
            if row["entity_type"] == entity_type \
                    and row["entity_id"] == entity_id:
                return row["workspace_id"]
        return PERSONAL_ID

    def filter_ids(self, workspace_id, entity_type, entity_ids) -> list:
        """Keep only ids that belong to ``workspace_id`` — the
        isolation filter other pages can apply."""
        return [entity_id for entity_id in (entity_ids or [])
                if self.workspace_of(entity_type, entity_id)
                == _clean(workspace_id, 64)]

    # -- usage ----------------------------------------------------------------
    def record_usage(self, workspace_id="", messages=0, tokens=0,
                     credits=None, kind="run") -> dict:
        with self._lock:
            state = self._state()
            workspace = self._find(
                state, workspace_id or state["active_id"])
            try:
                messages = max(0, int(messages or 0))
                tokens = max(0, int(tokens or 0))
            except (TypeError, ValueError):
                raise WorkspacesError(
                    "Usage counts must be numbers.")
            if credits is None:
                credits = credits_for_tokens(tokens)
            state["usage"].append({
                "workspace_id": workspace["id"],
                "messages": messages, "tokens": tokens,
                "credits": round(float(credits), 3),
                "kind": _clean(kind, 40) or "run",
                "at": _now_iso(),
            })
            self._save(state)
            return self._public(state, workspace)

    def overview(self) -> dict:
        state = self._state()
        active = self._find(state, state["active_id"])
        return {
            "active": self._public(state, active),
            "active_id": state["active_id"],
            "workspaces": [self._public(state, w)
                           for w in state["workspaces"]],
            "colors": WORKSPACE_COLORS, "icons": WORKSPACE_ICONS,
            "roles": list(ROLES),
            "entity_types": list(ENTITY_TYPES),
        }


# ---------------------------------------------------------------- routes

def workspaces_routes(store, method, path, query, body):
    body = body or {}
    query = query or {}
    actor = body.get("actor") or query.get("actor", "")
    if path == "/workspaces/overview" and method == "GET":
        return 200, store.overview()
    if path == "/workspaces/list" and method == "GET":
        return 200, store.list_workspaces()
    if path == "/workspaces/active" and method == "GET":
        return 200, {"workspace": store.active_workspace()}
    if path == "/workspaces/create" and method == "POST":
        return 200, {"workspace": store.create_workspace(body, actor)}
    if path == "/workspaces/update" and method == "POST":
        return 200, {"workspace": store.update_workspace(
            body.get("id") or "", body, actor)}
    if path == "/workspaces/delete" and method == "POST":
        return 200, store.delete_workspace(body.get("id") or "", actor)
    if path == "/workspaces/switch" and method == "POST":
        return 200, {"workspace": store.switch_workspace(
            body.get("id") or "", actor)}
    if path == "/workspaces/invite" and method == "POST":
        return 200, store.invite_member(
            body.get("workspace_id") or body.get("id") or "",
            body, actor)
    if path == "/workspaces/accept-invite" and method == "POST":
        return 200, {"workspace": store.accept_invite(
            body.get("workspace_id") or body.get("id") or "",
            body.get("code") or "", body.get("name") or "",
            body.get("email") or "")}
    if path == "/workspaces/members/update" and method == "POST":
        return 200, {"workspace": store.update_member(
            body.get("workspace_id") or "", body.get("member_id") or "",
            body, actor)}
    if path == "/workspaces/members/remove" and method == "POST":
        return 200, {"workspace": store.remove_member(
            body.get("workspace_id") or "",
            body.get("member_id") or "", actor)}
    if path == "/workspaces/assign" and method == "POST":
        ids = body.get("entity_ids")
        if not ids and body.get("entity_id"):
            ids = [body["entity_id"]]
        return 200, store.assign(
            body.get("workspace_id") or body.get("id") or "",
            body.get("entity_type") or "", ids or [], actor)
    if path == "/workspaces/contents" and method == "GET":
        return 200, store.contents(
            query.get("workspace_id") or query.get("id", ""), actor)
    if path == "/workspaces/usage" and method == "POST":
        return 200, {"workspace": store.record_usage(
            body.get("workspace_id") or "",
            body.get("messages", 0), body.get("tokens", 0),
            body.get("credits"), body.get("kind") or "run")}
    return None
