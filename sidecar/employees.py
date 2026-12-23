"""AI Employees — backend core (no HTTP here).

Original Webginet Team implementation for LocalBotz. Employees run
on the hub's official provider APIs / local models — never on
consumer chat accounts.

Each employee is a folder the user owns:

    <data_dir>/employees/<handle>/
        IDENTITY.md   who they are (name, role, department, model)
        SOUL.md       voice, values, how they work
        MEMORY.md     durable memory summary
        memory/       dated memory notes
        skills/       skill notes injected into prompts
        tasks/        task answer files
        backups/      up to 30 snapshots (zip)

Tasks get codes like ``V-0012`` (prefix by type). Assigning a task
runs the employee with identity + soul + memory + skills in the
system prompt; the answer and any files are saved with the task.
Follow-ups continue the thread. Queues/batches run many prompts.
Changing the model/provider keeps the employee — identity, memory,
skills and history stay, with a summary carry-over note.

Agent access: per-agent keys with scopes read / generate / staff,
an audit log and a kill switch. REST ``/v1/employees`` +
``/v1/tasks`` (+ OpenAPI), MCP tools and CLI commands sit on top
of this module.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
import re
import secrets
import shlex
import shutil
import threading
import urllib.request
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

DEPARTMENTS = ("Marketing", "Sales", "Engineering", "Creative",
               "Research", "Ops")
TASK_PREFIXES = {
    "video": "V", "image": "I", "writing": "W", "code": "C",
    "research": "R", "marketing": "M", "sales": "S",
    "general": "G", "design": "D", "ops": "O",
}
SCOPES = ("read", "generate", "staff")
TEAM_TEMPLATES = {
    "marketing": [
        ("maya", "Marketing Lead", "hub-quality"),
        ("leo", "Content Writer", "hub-fast"),
        ("zara", "Social Media Specialist", "hub-fast"),
    ],
    "sales": [
        ("omar", "Sales Lead", "hub-quality"),
        ("nina", "Outreach Specialist", "hub-fast"),
        ("sam", "Account Researcher", "hub-cheap"),
    ],
    "engineering": [
        ("ada", "Senior Engineer", "hub-quality"),
        ("ben", "Code Reviewer", "hub-quality"),
        ("kim", "QA Engineer", "hub-fast"),
    ],
    "creative": [
        ("ivy", "Creative Director", "hub-quality"),
        ("max", "Visual Designer", "hub-fast"),
        ("rue", "Video Editor", "hub-fast"),
    ],
    "research": [
        ("eli", "Research Lead", "hub-quality"),
        ("ana", "Market Analyst", "hub-fast"),
        ("tom", "Fact Checker", "hub-cheap"),
    ],
}
_HANDLE_RE = re.compile(r"^[a-z][a-z0-9_-]{1,31}$")
_WS_RE = re.compile(r"\s+")

# Create Agent dialog: where an employee's tasks run.
DEVICE_KINDS = ("auto", "local", "cloud-sandbox", "cloud-host",
                "cli")
# Plans that may keep a persistent cloud host (Pro and up).
CLOUD_HOST_PLANS = ("pro", "team", "business", "enterprise")
_COLOR_RE = re.compile(r"^#[0-9a-fA-F]{6}$")


def normalize_avatar(value) -> dict:
    value = value if isinstance(value, dict) else {}
    emoji = _clean(value.get("emoji"), 8) or "🧑‍💼"
    color = _clean(value.get("color"), 9)
    if not _COLOR_RE.match(color):
        color = "#0e7490"
    return {"emoji": emoji, "color": color}


def normalize_device(value, plan="") -> dict:
    """Validate a device selection. Cloud host is plan-gated here
    too (the dialog gates first; this is the honest backstop)."""
    value = value if isinstance(value, dict) else {}
    kind = _clean(value.get("kind") or "auto", 30).lower()
    if kind not in DEVICE_KINDS:
        raise EmployeesError(
            "Device must be auto, cloud-sandbox, cloud-host "
            "or cli.")
    device = {
        "kind": kind,
        "host_id": _clean(value.get("host_id"), 80),
        "cli_agent": _clean(value.get("cli_agent"), 80),
        "workspace": _clean(value.get("workspace"), 300),
        "status": _clean(value.get("status"), 30) or (
            "sleeping" if kind == "cloud-host" else "online"),
        "last_wake_at": _clean(value.get("last_wake_at"), 40),
    }
    if kind == "cloud-host":
        plan_key = _clean(plan, 30).lower()
        if plan_key and plan_key not in CLOUD_HOST_PLANS:
            raise EmployeesError(
                "Cloud host needs the Pro or Team plan — this "
                "plan can use Auto or the cloud sandbox.")
        if not device["host_id"]:
            raise EmployeesError(
                "Cloud host needs one of your Fleet SSH hosts "
                "(your VPS). Add it in Fleet → Run anywhere.")
    if kind == "cli" and not device["cli_agent"]:
        raise EmployeesError(
            "Pick an installed CLI agent (Claude Code, Codex, "
            "OpenCode…) for this device.")
    return device


def device_route(device) -> str:
    """Effective route for a task: auto/local run here; the rest
    run on their chosen device."""
    kind = (device or {}).get("kind") or "auto"
    return "local" if kind in ("auto", "local") else kind


class EmployeesError(ValueError):
    """Bad input / missing record / permission (routes map by
    message: 'not found' 404, 'permission' 403, else 400)."""


def _clean(value, limit=500) -> str:
    return _WS_RE.sub(" ", str(value or "")).strip()[:limit].strip()


def _now_iso(now_fn=None) -> str:
    value = now_fn() if now_fn else datetime.now(timezone.utc)
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat(
        timespec="seconds")


class EmployeesStore:
    def __init__(self, data_dir, sidecar=None, chat_fn=None,
                 now_fn=None, device_runner=None):
        self.root = Path(data_dir) / "employees"
        self.root.mkdir(parents=True, exist_ok=True)
        self.sidecar = sidecar
        self._chat_fn = chat_fn
        self._device_runner = device_runner
        self._now_fn = now_fn
        self._lock = threading.RLock()
        self._threads = {}

    # -- plumbing ------------------------------------------------------
    def _load(self, name, default):
        path = self.root / f"{name}.json"
        if not path.exists():
            return copy.deepcopy(default)
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return copy.deepcopy(default)

    def _save(self, name, value):
        path = self.root / f"{name}.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(value, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    def _chat(self, model, messages):
        if self._chat_fn is not None:
            result = self._chat_fn(model, messages)
            if isinstance(result, dict):
                return str(result.get("text") or "").strip(), result
            return str(result or "").strip(), {}
        if self.sidecar is not None:
            try:
                import hub_client
            except ImportError:  # pragma: no cover
                from . import hub_client  # type: ignore
            result = hub_client.chat_once(self.sidecar, model,
                                          messages)
            return str(result.get("text") or "").strip(), result
        raise EmployeesError(
            "No model is connected. Add a provider or local model "
            "in the Hub first.")

    def audit(self, actor, action, detail=""):
        with self._lock:
            rows = self._load("audit", [])
            rows.append({
                "id": "aud_" + uuid.uuid4().hex[:10],
                "actor": _clean(actor, 80) or "user",
                "action": _clean(action, 80),
                "detail": _clean(detail, 300),
                "at": _now_iso(self._now_fn)})
            self._save("audit", rows[-1000:])

    def list_audit(self, limit=100):
        return list(reversed(self._load("audit", [])))[:limit]

    def settings(self):
        stored = self._load("settings", {})
        return {"paused": bool(stored.get("paused")),
                "coding_guidelines": stored.get(
                    "coding_guidelines", True)}

    def set_paused(self, paused=True, actor="user"):
        with self._lock:
            stored = self._load("settings", {})
            stored["paused"] = bool(paused)
            self._save("settings", stored)
        self.audit(actor, "kill_switch",
                   "paused" if paused else "resumed")
        return self.settings()

    def set_coding_guidelines(self, enabled=True):
        with self._lock:
            stored = self._load("settings", {})
            stored["coding_guidelines"] = bool(enabled)
            self._save("settings", stored)
        return self.settings()

    # -- employees -------------------------------------------------------
    def _dir(self, handle) -> Path:
        handle = _clean(handle, 40).lower().lstrip("@")
        if not _HANDLE_RE.match(handle):
            raise EmployeesError(
                "Handle must start with a letter and use lowercase "
                "letters, numbers, - or _ (2-32 characters).")
        return self.root / handle

    def _registry(self):
        return self._load("registry", [])

    def _find(self, handle):
        handle = _clean(handle, 40).lower().lstrip("@")
        for row in self._registry():
            if row.get("handle") == handle:
                return row
        raise EmployeesError(f"Employee not found: @{handle}")

    def list_employees(self, department=""):
        rows = self._registry()
        if department:
            rows = [r for r in rows
                    if r.get("department", "").lower()
                    == department.lower()]
        tasks = self._load("tasks", [])
        out = []
        for row in rows:
            item = copy.deepcopy(row)
            mine = [t for t in tasks
                    if t.get("employee") == row["handle"]]
            item["tasks_total"] = len(mine)
            item["tasks_open"] = sum(
                1 for t in mine
                if t.get("status") in ("queued", "running",
                                       "waiting"))
            out.append(item)
        return out

    def create_employee(self, data, actor="user") -> dict:
        data = data or {}
        name = _clean(data.get("name"), 80)
        handle = _clean(data.get("handle"), 40).lower().lstrip("@")
        if not handle:
            base = re.sub(r"[^a-z0-9]+", "-", name.lower())
            base = base.strip("-")[:32].strip("-")
            if not base or not base[0].isalpha():
                base = ("agent-" + base)[:32].strip("-")
            if len(base) < 2:
                base += "-1"
            handle = base
            existing = {r["handle"] for r in self._registry()}
            suffix = 2
            while handle in existing:
                tail = f"-{suffix}"
                handle = base[:32 - len(tail)] + tail
                suffix += 1
        folder = self._dir(handle)
        name = name or handle.title()
        avatar = normalize_avatar(data.get("avatar"))
        device = normalize_device(data.get("device"),
                                  plan=data.get("plan"))
        if device["kind"] == "cloud-host" \
                and not device["workspace"]:
            device["workspace"] = (
                f"~/localbotz-agents/{handle}")
        role = _clean(data.get("role"), 120) or "Assistant"
        department = _clean(data.get("department"), 60) or "Ops"
        model = _clean(data.get("model"), 120) or "hub-fast"
        with self._lock:
            if any(r["handle"] == handle
                   for r in self._registry()):
                raise EmployeesError(
                    f"Employee @{handle} already exists.")
            for sub in ("memory", "skills", "tasks", "backups"):
                (folder / sub).mkdir(parents=True, exist_ok=True)
            (folder / "IDENTITY.md").write_text(
                f"# {name} (@{handle})\n\n"
                f"- Role: {role}\n- Department: {department}\n"
                f"- Model: {model}\n\n"
                f"{_clean(data.get('identity'), 2000) or 'You are ' + name + ', ' + role + ' in the ' + department + ' department. You do careful, honest work and say plainly when something is uncertain.'}\n",
                encoding="utf-8")
            (folder / "SOUL.md").write_text(
                "# Soul\n\n"
                + (_clean(data.get("soul"), 4000) or
                   "Warm, direct and practical. Short answers "
                   "unless depth is asked for. Never invent facts, "
                   "numbers or sources. Flag risks early. Finish "
                   "what you start and show your working.")
                + "\n", encoding="utf-8")
            (folder / "MEMORY.md").write_text(
                "# Memory\n\n"
                + (_clean(data.get("memory"), 4000)
                   or "Nothing remembered yet.")
                + "\n", encoding="utf-8")
            row = {
                "handle": handle, "name": name, "role": role,
                "department": department, "model": model,
                "avatar": avatar, "device": device,
                "status": "active",
                "created_at": _now_iso(self._now_fn),
                "updated_at": _now_iso(self._now_fn),
                "model_history": [{"model": model,
                                   "at": _now_iso(self._now_fn)}],
            }
            rows = self._registry()
            rows.append(row)
            self._save("registry", rows)
        self.audit(actor, "employee_create", f"@{handle} {role}")
        return copy.deepcopy(row)

    def get_employee(self, handle, include_files=True) -> dict:
        row = copy.deepcopy(self._find(handle))
        if include_files:
            row["files"] = self.list_files(handle)
        return row

    def update_employee(self, handle, data, actor="user") -> dict:
        data = data or {}
        with self._lock:
            rows = self._registry()
            row = next((r for r in rows
                        if r["handle"] == _clean(
                            handle, 40).lower().lstrip("@")), None)
            if not row:
                raise EmployeesError(
                    f"Employee not found: @{handle}")
            for key in ("name", "role", "department", "status"):
                if key in data:
                    row[key] = _clean(data[key], 120)
            if "avatar" in data:
                row["avatar"] = normalize_avatar(data["avatar"])
            if "device" in data:
                row["device"] = normalize_device(
                    data["device"], plan=data.get("plan"))
            row["updated_at"] = _now_iso(self._now_fn)
            self._save("registry", rows)
        self.audit(actor, "employee_update", f"@{handle}")
        return copy.deepcopy(row)

    def delete_employee(self, handle, actor="user",
                        keep_files=True) -> dict:
        row = self._find(handle)
        with self._lock:
            self._save("registry", [r for r in self._registry()
                                    if r["handle"] != row["handle"]])
            if not keep_files:
                shutil.rmtree(self._dir(handle), ignore_errors=True)
        self.audit(actor, "employee_delete", f"@{handle}")
        return {"ok": True, "files_kept": keep_files}

    def set_model(self, handle, model, actor="user") -> dict:
        """Change model/provider, keep the employee: identity,
        memory, skills and history move with a summary carry-over."""
        model = _clean(model, 160)
        if not model:
            raise EmployeesError("Give the new model or alias.")
        with self._lock:
            rows = self._registry()
            row = next((r for r in rows
                        if r["handle"] == _clean(
                            handle, 40).lower().lstrip("@")), None)
            if not row:
                raise EmployeesError(
                    f"Employee not found: @{handle}")
            old = row.get("model")
            tasks = [t for t in self._load("tasks", [])
                     if t.get("employee") == row["handle"]]
            done = [t for t in tasks if t.get("status") == "done"]
            summary = (
                f"\n\n## Model change {_now_iso(self._now_fn)}\n"
                f"Moved from {old} to {model}. Identity, memory, "
                f"skills and {len(tasks)} tasks "
                f"({len(done)} completed) carry over. Recent work: "
                + ("; ".join(t["code"] + " " + t["title"]
                             for t in done[-5:]) or "none yet")
                + ".\n")
            memory_path = self._dir(handle) / "MEMORY.md"
            memory_path.write_text(
                memory_path.read_text(encoding="utf-8")
                + summary, encoding="utf-8")
            identity = self._dir(handle) / "IDENTITY.md"
            text = identity.read_text(encoding="utf-8")
            identity.write_text(re.sub(
                r"(?m)^- Model: .*$", f"- Model: {model}", text),
                encoding="utf-8")
            row["model"] = model
            row.setdefault("model_history", []).append(
                {"model": model, "at": _now_iso(self._now_fn),
                 "from": old})
            row["updated_at"] = _now_iso(self._now_fn)
            self._save("registry", rows)
        self.audit(actor, "employee_set_model",
                   f"@{handle} {old} -> {model}")
        return copy.deepcopy(row)

    # -- employee files ----------------------------------------------------
    _FILE_ROOTS = ("IDENTITY.md", "SOUL.md", "MEMORY.md",
                   "memory", "skills")

    def _safe_path(self, handle, rel) -> Path:
        folder = self._dir(handle)
        rel = str(rel or "").replace("\\", "/").strip("/")
        if not rel or ".." in rel.split("/"):
            raise EmployeesError("Bad file path.")
        if rel.split("/")[0] not in self._FILE_ROOTS:
            raise EmployeesError(
                "Editable files live in IDENTITY.md, SOUL.md, "
                "MEMORY.md, memory/ and skills/.")
        path = (folder / rel).resolve()
        if folder.resolve() not in path.parents \
                and path != folder.resolve():
            raise EmployeesError("Bad file path.")
        return path

    def list_files(self, handle) -> list:
        self._find(handle)
        folder = self._dir(handle)
        out = []
        for root in self._FILE_ROOTS:
            path = folder / root
            if path.is_file():
                out.append({"path": root,
                            "size": path.stat().st_size})
            elif path.is_dir():
                for child in sorted(path.rglob("*")):
                    if child.is_file():
                        out.append({
                            "path": str(child.relative_to(folder)),
                            "size": child.stat().st_size})
        return out

    def read_file(self, handle, rel) -> dict:
        self._find(handle)
        path = self._safe_path(handle, rel)
        if not path.is_file():
            raise EmployeesError(f"File not found: {rel}")
        return {"path": rel,
                "content": path.read_text(encoding="utf-8",
                                          errors="replace")}

    def write_file(self, handle, rel, content, actor="user") -> dict:
        self._find(handle)
        path = self._safe_path(handle, rel)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(str(content or "")[:200_000],
                        encoding="utf-8")
        self.audit(actor, "employee_file_write",
                   f"@{handle} {rel}")
        return {"path": rel, "size": path.stat().st_size}

    def _context(self, handle) -> str:
        folder = self._dir(handle)
        parts = []
        for name in ("IDENTITY.md", "SOUL.md", "MEMORY.md"):
            path = folder / name
            if path.is_file():
                parts.append(f"## {name}\n"
                             + path.read_text(
                                 encoding="utf-8",
                                 errors="replace")[:8000])
        for sub in ("memory", "skills"):
            for child in sorted((folder / sub).rglob("*.md"))[:20]:
                parts.append(
                    f"## {sub}/{child.name}\n"
                    + child.read_text(encoding="utf-8",
                                      errors="replace")[:4000])
        return "\n\n".join(parts)

    # -- backups -------------------------------------------------------------
    def backup_employee(self, handle, actor="user") -> dict:
        self._find(handle)
        folder = self._dir(handle)
        stamp = datetime.now(timezone.utc).strftime(
            "%Y%m%d-%H%M%S-%f")
        target = folder / "backups" / f"snapshot-{stamp}.zip"
        with zipfile.ZipFile(target, "w",
                             zipfile.ZIP_DEFLATED) as archive:
            for child in sorted(folder.rglob("*")):
                if child.is_file() and "backups" not in \
                        child.relative_to(folder).parts:
                    archive.write(child, child.relative_to(folder))
        snapshots = sorted((folder / "backups").glob("*.zip"))
        for old in snapshots[:-30]:
            old.unlink(missing_ok=True)
        self.audit(actor, "employee_backup", f"@{handle}")
        return {"snapshot": target.name,
                "snapshots": [p.name for p in
                              sorted((folder / "backups")
                                     .glob("*.zip"))]}

    def list_backups(self, handle) -> list:
        self._find(handle)
        folder = self._dir(handle) / "backups"
        return [{"name": p.name, "size": p.stat().st_size}
                for p in sorted(folder.glob("*.zip"))]

    def restore_backup(self, handle, snapshot,
                       actor="user") -> dict:
        self._find(handle)
        folder = self._dir(handle)
        name = Path(str(snapshot or "")).name
        archive_path = folder / "backups" / name
        if not archive_path.is_file():
            raise EmployeesError(f"Snapshot not found: {name}")
        self.backup_employee(handle, actor=actor)
        with zipfile.ZipFile(archive_path) as archive:
            for member in archive.namelist():
                if ".." in Path(member).parts:
                    raise EmployeesError(
                        "Snapshot contains an unsafe path.")
            archive.extractall(folder)
        self.audit(actor, "employee_restore", f"@{handle} {name}")
        return {"ok": True, "restored": name}

    def export_employee(self, handle) -> dict:
        result = self.backup_employee(handle)
        path = self._dir(handle) / "backups" / result["snapshot"]
        return {"filename": f"{handle}-employee.zip",
                "zip_base64": base64.b64encode(
                    path.read_bytes()).decode()}

    # -- team templates ---------------------------------------------------------
    def create_team(self, department, actor="user") -> dict:
        key = _clean(department, 40).lower()
        template = TEAM_TEMPLATES.get(key)
        if not template:
            raise EmployeesError(
                "Team template must be one of: "
                + ", ".join(sorted(TEAM_TEMPLATES)))
        created, skipped = [], []
        for handle, role, model in template:
            try:
                created.append(self.create_employee({
                    "handle": handle, "name": handle.title(),
                    "role": role,
                    "department": key.title(), "model": model},
                    actor=actor))
            except EmployeesError:
                skipped.append(handle)
        return {"department": key.title(), "created": created,
                "skipped_existing": skipped}

    # -- tasks ------------------------------------------------------------
    def _next_code(self, task_type) -> str:
        prefix = TASK_PREFIXES.get(
            _clean(task_type, 30).lower(), "G")
        counters = self._load("counters", {})
        counters[prefix] = int(counters.get(prefix, 0)) + 1
        self._save("counters", counters)
        return f"{prefix}-{counters[prefix]:04d}"

    def _save_task(self, task):
        with self._lock:
            tasks = self._load("tasks", [])
            for index, row in enumerate(tasks):
                if row["code"] == task["code"]:
                    tasks[index] = task
                    break
            else:
                tasks.append(task)
            self._save("tasks", tasks)

    def get_task(self, code) -> dict:
        code = _clean(code, 20).upper()
        for task in self._load("tasks", []):
            if task["code"] == code:
                return copy.deepcopy(task)
        raise EmployeesError(f"Task not found: {code}")

    def list_tasks(self, employee="", status="", limit=200) -> list:
        rows = self._load("tasks", [])
        if employee:
            rows = [t for t in rows if t["employee"]
                    == employee.lower().lstrip("@")]
        if status:
            rows = [t for t in rows if t["status"] == status]
        return copy.deepcopy(list(reversed(rows))[:limit])

    def create_task(self, handle, prompt, task_type="general",
                    title="", actor="user", run=True,
                    background=False) -> dict:
        if self.settings()["paused"]:
            raise EmployeesError(
                "AI Employees are paused (kill switch). Resume "
                "them in Set up before assigning work.")
        employee = self._find(handle)
        prompt = str(prompt or "").strip()[:20_000]
        if not prompt:
            raise EmployeesError("Write the task in plain words.")
        task = {
            "code": self._next_code(task_type),
            "employee": employee["handle"],
            "type": _clean(task_type, 30).lower() or "general",
            "title": _clean(title, 160) or _clean(prompt, 80),
            "prompt": prompt, "status": "queued",
            "model": employee["model"],
            "device": copy.deepcopy(
                employee.get("device") or {"kind": "auto"}),
            "device_route": device_route(employee.get("device")),
            "device_note": "",
            "messages": [{"role": "user", "content": prompt,
                          "at": _now_iso(self._now_fn)}],
            "answer": "", "files": [], "error": "",
            "created_at": _now_iso(self._now_fn),
            "updated_at": _now_iso(self._now_fn),
            "actor": _clean(actor, 80) or "user",
        }
        self._save_task(task)
        self.audit(actor, "task_create",
                   f"{task['code']} @{employee['handle']}")
        if run:
            if background:
                thread = threading.Thread(
                    target=self._run_task, args=(task["code"],),
                    daemon=True)
                self._threads[task["code"]] = thread
                thread.start()
            else:
                self._run_task(task["code"])
            return self.get_task(task["code"])
        return copy.deepcopy(task)

    def _system_prompt(self, employee) -> str:
        prompt = (
            f"You are {employee['name']} (@{employee['handle']}), "
            f"{employee['role']} in {employee['department']}. "
            "Work from your identity, soul, memory and skills "
            "below. Answer with the finished work, not a plan to "
            "do it. If you produce a file, wrap it as "
            "```file:filename.ext ... ``` so it is saved with "
            "the task.\n\n" + self._context(employee["handle"]))
        if employee.get("department", "").lower() == "engineering" \
                and self.settings()["coding_guidelines"]:
            prompt += "\n\n" + CODING_GUIDELINES
        return prompt

    def _run_task(self, code):
        task = self.get_task(code)
        employee = self._find(task["employee"])
        task["status"] = "running"
        task["updated_at"] = _now_iso(self._now_fn)
        self._save_task(task)
        try:
            messages = [{"role": "system",
                         "content": self._system_prompt(employee)}]
            messages += [{"role": m["role"],
                          "content": m["content"]}
                         for m in task["messages"]]
            route = task.get("device_route") or device_route(
                employee.get("device"))
            task["device_route"] = route
            if route == "local":
                text, meta = self._chat(employee["model"],
                                        messages)
            else:
                text, meta = self._run_on_device(
                    employee, task, messages)
                task["device_note"] = _clean(
                    meta.get("device_note"), 500)
                if meta.get("waiting"):
                    task["status"] = "waiting"
                    task["answer"] = text
                    task["error"] = ""
                    task["updated_at"] = _now_iso(self._now_fn)
                    self._save_task(task)
                    return task
            if not text:
                raise EmployeesError(
                    "The model returned an empty answer.")
            task["answer"] = text
            task["messages"].append(
                {"role": "assistant", "content": text,
                 "at": _now_iso(self._now_fn)})
            task["files"] = self._extract_files(task, text)
            task["usage"] = {
                "model": meta.get("model") or employee["model"],
                "provider": meta.get("provider"),
                "input_tokens": meta.get("input_tokens"),
                "output_tokens": meta.get("output_tokens"),
                "cost_usd": meta.get("cost_usd")}
            task["status"] = "done"
            task["error"] = ""
        except Exception as exc:  # model/transport errors surface
            task["status"] = "failed"
            task["error"] = str(exc)[:500]
        task["updated_at"] = _now_iso(self._now_fn)
        self._save_task(task)
        if (employee.get("device") or {}).get(
                "kind") == "cloud-host":
            self._set_device_status(employee["handle"],
                                    "sleeping")
        folder = self._dir(task["employee"]) / "tasks"
        folder.mkdir(parents=True, exist_ok=True)
        (folder / f"{code}.md").write_text(
            f"# {code} {task['title']}\n\n"
            f"Employee: @{task['employee']} · "
            f"Status: {task['status']}\n\n"
            f"## Task\n\n{task['prompt']}\n\n"
            f"## Answer\n\n{task['answer'] or task['error']}\n",
            encoding="utf-8")
        return task

    # -- device routing (Create Agent dialog) -------------------------
    def _set_device_status(self, handle, status):
        with self._lock:
            rows = self._registry()
            for row in rows:
                if row["handle"] == handle:
                    device = row.get("device") or {"kind": "auto"}
                    device["status"] = status
                    if status in ("waking", "running"):
                        device["last_wake_at"] = _now_iso(
                            self._now_fn)
                    row["device"] = device
            self._save("registry", rows)

    def device_status(self, handle) -> dict:
        employee = self._find(handle)
        device = employee.get("device") or {"kind": "auto"}
        return {"handle": handle, "device": device,
                "route": device_route(device)}

    def _run_on_device(self, employee, task, messages):
        """Run a task on the employee's chosen device. Returns
        (text, meta); meta["waiting"] means it started elsewhere
        (approval / terminal) and no answer is faked here."""
        if self._device_runner is not None:
            result = self._device_runner(employee, task, messages)
            if isinstance(result, dict):
                return str(result.get("text") or ""), result
            return str(result or ""), {}
        device = employee.get("device") or {}
        kind = device.get("kind")
        prompt = task["prompt"]
        if kind == "cloud-sandbox":
            url = ""
            if self.sidecar is not None:
                url = str(self.sidecar.get_settings().get(
                    "cloudSandboxUrl") or "").strip().rstrip("/")
            if not url:
                raise EmployeesError(
                    "Cloud sandbox is not set up yet — add your "
                    "sandbox (VPS) URL in Settings → Environment. "
                    "Nothing ran in the cloud.")
            body = json.dumps({
                "prompt": prompt,
                "agent": employee["handle"],
                "model": employee["model"],
                "system": messages[0]["content"][:8000],
            }).encode()
            request = urllib.request.Request(
                url + "/v1/tasks", data=body,
                headers={"Content-Type": "application/json"})
            with urllib.request.urlopen(
                    request, timeout=120) as response:
                raw = response.read().decode(
                    "utf-8", "replace")[:20000]
            text = raw
            try:
                parsed = json.loads(raw)
                if isinstance(parsed, dict):
                    text = str(parsed.get("answer")
                               or parsed.get("text")
                               or parsed.get("result") or raw)
            except ValueError:
                pass
            return text, {
                "provider": "cloud-sandbox",
                "device_note": "Ran in the cloud sandbox — its "
                               "files are discarded when the "
                               "session ends."}
        if kind == "cloud-host":
            if self.sidecar is None:
                raise EmployeesError(
                    "Cloud host needs the LocalBotz sidecar "
                    "Fleet connection.")
            self._set_device_status(employee["handle"], "waking")
            workspace = device.get("workspace") or (
                f"~/localbotz-agents/{employee['handle']}")
            command = (
                f"mkdir -p {workspace} && cd {workspace} && "
                f"localbotz assign @{employee['handle']} "
                + shlex.quote(prompt))
            fleet = self.sidecar.fleet_store()
            out = fleet.run_remote(device["host_id"], command,
                                   approved=False)
            if out.get("approval"):
                return ("Sent to your cloud host — approve the "
                        "remote run in Fleet to start it. Its "
                        f"workspace {workspace} keeps its files.",
                        {"waiting": True,
                         "provider": "cloud-host",
                         "device_note": "Waiting for approval "
                                        "in Fleet; host wakes "
                                        "on approval, sleeps "
                                        "when idle."})
            output = str(out.get("output") or "")
            if not out.get("ok"):
                raise EmployeesError(
                    "Cloud host run failed: "
                    + (out.get("error") or output or
                       "unknown error")[:300])
            return output, {
                "provider": "cloud-host",
                "device_note": f"Ran on the cloud host in "
                               f"{workspace} (files kept)."}
        if kind == "cli":
            if self.sidecar is None:
                raise EmployeesError(
                    "CLI agents run through the LocalBotz "
                    "sidecar Fleet terminal.")
            fleet = self.sidecar.fleet_store()
            terminal = fleet.start_terminal(
                "", label=employee["name"],
                agent_id=device["cli_agent"])
            session = fleet.terminal(terminal["id"])
            session.send(prompt + "\n")
            return (f"Started {device['cli_agent']} in a Fleet "
                    "terminal pane with your task — open Fleet "
                    "→ Agent IDE to watch and reply.",
                    {"waiting": True, "provider": "cli",
                     "terminal_id": terminal["id"],
                     "device_note": "Running in the installed "
                                    "CLI agent on this "
                                    "computer."})
        raise EmployeesError(f"Unknown device kind: {kind}")

    def _extract_files(self, task, text) -> list:
        files = []
        folder = self._dir(task["employee"]) / "tasks" / task["code"]
        for name, body in re.findall(
                r"```file:([A-Za-z0-9._-]{1,80})\n(.*?)```",
                text, re.S):
            safe = Path(name).name
            if not safe or safe.startswith("."):
                continue
            folder.mkdir(parents=True, exist_ok=True)
            (folder / safe).write_text(body, encoding="utf-8")
            files.append({"name": safe,
                          "path": f"tasks/{task['code']}/{safe}",
                          "size": len(body.encode())})
        return files

    def reply_task(self, code, message, actor="user",
                   run=True) -> dict:
        if self.settings()["paused"]:
            raise EmployeesError(
                "AI Employees are paused (kill switch).")
        task = self.get_task(code)
        message = str(message or "").strip()[:20_000]
        if not message:
            raise EmployeesError("Write a follow-up message.")
        task["messages"].append(
            {"role": "user", "content": message,
             "at": _now_iso(self._now_fn)})
        task["status"] = "waiting"
        task["updated_at"] = _now_iso(self._now_fn)
        self._save_task(task)
        self.audit(actor, "task_reply", code)
        if run:
            self._run_task(code)
            return self.get_task(code)
        return copy.deepcopy(task)

    def wait_task(self, code, timeout=120) -> dict:
        thread = self._threads.get(_clean(code, 20).upper())
        if thread is not None:
            thread.join(timeout=max(0, min(float(timeout), 600)))
        return self.get_task(code)

    def create_batch(self, handle, prompts, task_type="general",
                     actor="user", run=True) -> dict:
        prompts = [str(p).strip() for p in (prompts or [])
                   if str(p).strip()][:50]
        if not prompts:
            raise EmployeesError(
                "Give at least one prompt for the batch.")
        tasks = [self.create_task(handle, prompt,
                                  task_type=task_type, actor=actor,
                                  run=run)
                 for prompt in prompts]
        return {"employee": handle, "count": len(tasks),
                "tasks": tasks}

    def run_queue(self, actor="user") -> dict:
        queued = [t for t in self._load("tasks", [])
                  if t["status"] in ("queued", "waiting")]
        done = [self._run_task(t["code"])["code"] for t in queued]
        self.audit(actor, "queue_run", f"{len(done)} tasks")
        return {"ran": len(done), "codes": done}

    # -- studio (image/video via configured providers) --------------------
    def studio_generate(self, handle, kind, prompt, actor="user",
                        marketing=None, videokit=None) -> dict:
        """Image/video for an employee task. Uses the Marketing
        Studio photoshoot provider (OpenAI/Gemini image key) or
        Video Kit when configured; otherwise a plain message —
        never a fake asset."""
        employee = self._find(handle)
        kind = _clean(kind, 20).lower()
        prompt = _clean(prompt, 2000)
        if kind not in ("image", "video") or not prompt:
            raise EmployeesError(
                "Studio needs kind image or video and a prompt.")
        task = self.create_task(
            handle, f"Studio {kind}: {prompt}",
            task_type=kind, actor=actor, run=False)
        result = {"task": task["code"], "kind": kind,
                  "status": "needs_provider",
                  "message": ("No image/video provider key is "
                              "configured. Add one in Marketing "
                              "Studio → Photoshoot (OpenAI/Gemini "
                              "image) or Video Kit, then retry.")}
        if kind == "image" and marketing is not None:
            try:
                shot = marketing.photoshoot(
                    {"style": prompt, "provider": "openai"})
                if shot.get("variations"):
                    result = {"task": task["code"], "kind": kind,
                              "status": "done",
                              "variations": shot["variations"],
                              "note": shot.get("note")}
            except Exception:
                pass
        if kind == "video" and videokit is not None:
            result["message"] = (
                "Open Video Kit to render this scene; the task "
                f"{task['code']} holds the brief for "
                f"@{employee['handle']}.")
        self.audit(actor, "studio_generate",
                   f"{task['code']} {kind}")
        return result

    # -- per-agent keys / permissions --------------------------------------
    def create_agent_key(self, name, scopes, actor="user") -> dict:
        scopes = [s for s in (scopes or []) if s in SCOPES]
        if not scopes:
            raise EmployeesError(
                "Scopes must include read, generate or staff.")
        raw = "lbz_emp_" + secrets.token_urlsafe(32)
        row = {
            "id": "ek_" + uuid.uuid4().hex[:10],
            "name": _clean(name, 80) or "agent",
            "scopes": scopes,
            "key_hash": hashlib.sha256(raw.encode()).hexdigest(),
            "prefix": raw[:14] + "…",
            "created_at": _now_iso(self._now_fn),
            "last_used_at": None, "enabled": True}
        with self._lock:
            rows = self._load("agent_keys", [])
            rows.append(row)
            self._save("agent_keys", rows)
        self.audit(actor, "agent_key_create",
                   f"{row['name']} {','.join(scopes)}")
        return {**{k: v for k, v in row.items()
                   if k != "key_hash"}, "key": raw,
                "note": "Copy this key now — it is shown once."}

    def list_agent_keys(self) -> list:
        return [{k: v for k, v in row.items() if k != "key_hash"}
                for row in self._load("agent_keys", [])]

    def revoke_agent_key(self, key_id, actor="user") -> dict:
        with self._lock:
            rows = self._load("agent_keys", [])
            found = False
            for row in rows:
                if row["id"] == key_id:
                    row["enabled"] = False
                    found = True
            if not found:
                raise EmployeesError("Agent key not found.")
            self._save("agent_keys", rows)
        self.audit(actor, "agent_key_revoke", key_id)
        return {"ok": True}

    def check_key(self, raw_key, scope) -> dict:
        """Scope ladder: staff ⊃ generate ⊃ read."""
        if scope not in SCOPES:
            raise EmployeesError(f"Unknown scope: {scope}")
        digest = hashlib.sha256(
            str(raw_key or "").encode()).hexdigest()
        for row in self._load("agent_keys", []):
            if row.get("enabled") and secrets.compare_digest(
                    row.get("key_hash", ""), digest):
                granted = set(row.get("scopes") or [])
                if "staff" in granted:
                    granted |= {"generate", "read"}
                if "generate" in granted:
                    granted.add("read")
                if scope not in granted:
                    raise EmployeesError(
                        f"permission: this key needs the "
                        f"'{scope}' scope.")
                row["last_used_at"] = _now_iso(self._now_fn)
                with self._lock:
                    rows = self._load("agent_keys", [])
                    for item in rows:
                        if item["id"] == row["id"]:
                            item["last_used_at"] = \
                                row["last_used_at"]
                    self._save("agent_keys", rows)
                return {"name": row["name"],
                        "scopes": row["scopes"]}
        raise EmployeesError("permission: invalid agent key.")


try:
    from coding_guidelines import GUIDELINES_TEXT as CODING_GUIDELINES
except ImportError:  # pragma: no cover - package import path
    from .coding_guidelines import (  # type: ignore
        GUIDELINES_TEXT as CODING_GUIDELINES)


def openapi_spec() -> dict:
    def op(summary, scope):
        return {"summary": summary,
                "security": [{"agentKey": [scope]}],
                "responses": {"200": {"description": "OK"},
                              "403": {"description":
                                      "Missing scope"}}}
    return {
        "openapi": "3.0.3",
        "info": {"title": "LocalBotz AI Employees API",
                 "version": "1.0.0",
                 "description": "Employees run on hub provider "
                 "APIs / local models. Authenticate with a "
                 "per-agent key (read/generate/staff scopes) in "
                 "the X-LocalBotz-Agent-Key header."},
        "servers": [{"url": "http://127.0.0.1:18721"}],
        "components": {"securitySchemes": {"agentKey": {
            "type": "apiKey", "in": "header",
            "name": "X-LocalBotz-Agent-Key"}}},
        "paths": {
            "/v1/employees": {
                "get": op("List employees", "read"),
                "post": op("Create employee (staff)", "staff")},
            "/v1/employees/{handle}": {
                "get": op("Get employee + files", "read")},
            "/v1/employees/{handle}/model": {
                "post": op("Change model, keep employee",
                           "staff")},
            "/v1/tasks": {
                "get": op("List tasks", "read"),
                "post": op("Assign a task (generate)",
                           "generate")},
            "/v1/tasks/{code}": {
                "get": op("Task status / wait", "read")},
            "/v1/tasks/{code}/reply": {
                "post": op("Follow-up reply (generate)",
                           "generate")},
        },
    }
