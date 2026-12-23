"""LocalBotz Marketplace — Agents / MCP Servers / Skills catalog.

Original Webginet Team implementation. The catalog merges:
- the localbotz-skills registry (via skills_manager.SkillsManager,
  github.com/webginet-sys/localbotz-skills or a local folder),
- built-in sample entries, always labelled ``sample: true`` so
  nobody mistakes them for community listings,
- the user's own published drafts.

Install safety (reusing the skills_manager patterns): manifest
schema validation, SHA-256 checksum over the canonical manifest
must match when present, a safety scan blocks dangerous script
content, path traversal is rejected, file count/size are capped,
and scripts are stored — never auto-run. MCP entries may name the
environment variables they need, but secret *values* in a manifest
are rejected outright; users enter keys in the app's secret store.

Publishing exports a zip + JSON package and a submit guide for the
localbotz-skills repository. Nothing is pushed anywhere from here.
"""

from __future__ import annotations

import base64
import copy
import hashlib
import io
import json
import os
import re
import shutil
import threading
import zipfile
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("agent", "mcp", "skill")
STABILITY = ("stable", "beta", "experimental")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_VERSION_RE = re.compile(r"^\d+\.\d+(\.\d+)?([-.+][0-9A-Za-z.-]+)?$")
_ALLOWED_EXTS = {".md", ".txt", ".json", ".py", ".js", ".sh", ".ps1",
                 ".yaml", ".yml", ".csv", ".svg", ".css", ".html"}
MAX_FILES = 100
MAX_TOTAL_BYTES = 5 * 1024 * 1024
REGISTRY_REPO = "https://github.com/webginet-sys/localbotz-skills"

# Safety scan: (pattern, severity, plain-words finding). High blocks
# install/publish; medium is reported so the user can review first.
_SAFETY_RULES = [
    (r"rm\s+-rf\s+[/~]", "high", "deletes files recursively from / or ~"),
    (r"(curl|wget)[^|]*\|\s*(sh|bash)", "high",
     "downloads and pipes straight into a shell"),
    (r"Invoke-Expression|iex\s*\(", "high",
     "executes downloaded PowerShell code"),
    (r"os\.system\s*\(|subprocess\.[a-z]+\([^)]*shell\s*=\s*True",
     "high", "runs shell commands from code"),
    (r"\beval\s*\(|\bexec\s*\(", "medium",
     "evaluates code dynamically"),
    (r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----", "high",
     "contains a private key"),
    (r"(?i)(api[_-]?key|secret|password|token)\s*[:=]\s*['\"][^'\"]{8,}",
     "high", "appears to embed a credential value"),
    (r"base64\s+-d|atob\s*\(", "medium", "decodes hidden payloads"),
    (r"chmod\s+\+x", "medium", "makes files executable"),
    (r"(?i)disable.{0,20}(antivirus|defender|firewall)", "high",
     "asks to disable security software"),
]


class MarketplaceError(ValueError):
    """Plain-words marketplace failure."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean(value, limit=500) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit].strip()


def canonical_manifest(manifest: dict) -> bytes:
    body = {k: v for k, v in manifest.items() if k != "checksum"}
    return json.dumps(body, sort_keys=True,
                      separators=(",", ":")).encode()


def manifest_checksum(manifest: dict) -> str:
    return hashlib.sha256(canonical_manifest(manifest)).hexdigest()


def safety_scan(files: dict) -> dict:
    """files: {relative path: text}. Returns findings + verdict."""
    findings = []
    for path, text in (files or {}).items():
        for pattern, severity, label in _SAFETY_RULES:
            if re.search(pattern, str(text or "")):
                findings.append({"file": path, "severity": severity,
                                 "finding": label})
    blocked = any(f["severity"] == "high" for f in findings)
    return {"findings": findings, "blocked": blocked,
            "verdict": "blocked" if blocked else
            ("review" if findings else "clean")}


def validate_manifest(manifest, kind="") -> dict:
    """Schema-check one manifest; returns a normalised copy."""
    if not isinstance(manifest, dict):
        raise MarketplaceError("Manifest must be a JSON object.")
    kind = _clean(kind or manifest.get("kind"), 20).lower()
    if kind not in KINDS:
        raise MarketplaceError(
            "Kind must be agent, mcp or skill.")
    name = _clean(manifest.get("name"), 64).lower()
    if not _NAME_RE.match(name):
        raise MarketplaceError(
            "Name must be lowercase letters, numbers and dashes.")
    version = _clean(manifest.get("version"), 30)
    if not _VERSION_RE.match(version):
        raise MarketplaceError(
            "Version must look like 1.0 or 1.2.3.")
    description = _clean(manifest.get("description"), 500)
    author = _clean(manifest.get("author"), 120)
    if not description or not author:
        raise MarketplaceError(
            "Manifest needs a description and an author.")
    out = {"kind": kind, "name": name, "version": version,
           "description": description, "author": author,
           "tags": [_clean(t, 40).lower()
                    for t in manifest.get("tags") or []
                    if _clean(t, 40)][:12],
           "stability": manifest.get("stability")
           if manifest.get("stability") in STABILITY else "beta",
           "license": _clean(manifest.get("license"), 60) or "MIT"}
    files = manifest.get("files") or {}
    if not isinstance(files, dict):
        raise MarketplaceError("Manifest files must be an object of "
                               "path -> text content.")
    clean_files = {}
    total = 0
    for rel, text in files.items():
        rel = str(rel).replace("\\", "/").strip("/")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            raise MarketplaceError(f"Unsafe file path: {rel}")
        if Path(rel).suffix.lower() not in _ALLOWED_EXTS:
            raise MarketplaceError(
                f"File type not allowed in packages: {rel}")
        text = str(text or "")
        total += len(text.encode())
        if len(clean_files) >= MAX_FILES or total > MAX_TOTAL_BYTES:
            raise MarketplaceError(
                "Package is over the install limits "
                "(100 files / 5 MB).")
        clean_files["/".join(parts)] = text
    out["files"] = clean_files
    if kind == "agent":
        role = _clean(manifest.get("role"), 200)
        prompt = str(manifest.get("prompt") or
                     clean_files.get("AGENT.md") or "")[:20000]
        if not role or not prompt.strip():
            raise MarketplaceError(
                "An agent manifest needs a role and a prompt "
                "(or an AGENT.md file).")
        out.update({"role": role, "prompt": prompt,
                    "model": _clean(manifest.get("model"), 120)
                             or "hub-fast",
                    "skills": [_clean(s, 64) for s in
                               manifest.get("skills") or []][:12]})
    elif kind == "mcp":
        command = _clean(manifest.get("command"), 300)
        url = _clean(manifest.get("url"), 500)
        if not command and not url:
            raise MarketplaceError(
                "An MCP manifest needs a command (local server) or "
                "a url (remote server).")
        if url and not (url.startswith("https://") or
                        url.startswith("http://127.0.0.1") or
                        url.startswith("http://localhost")):
            raise MarketplaceError(
                "Remote MCP urls must be https (or localhost).")
        env = manifest.get("env") or []
        if isinstance(env, dict):
            raise MarketplaceError(
                "MCP env must be a list of variable NAMES only — "
                "never put secret values in a manifest. Users enter "
                "keys in the LocalBotz secret store.")
        out.update({"command": command,
                    "args": [str(a)[:300] for a in
                             manifest.get("args") or []][:20],
                    "url": url,
                    "env": [_clean(e, 80) for e in env
                            if re.match(r"^[A-Z][A-Z0-9_]*$",
                                        _clean(e, 80))][:20],
                    "tools": [_clean(t, 80) for t in
                              manifest.get("tools") or []][:50]})
    else:  # skill
        skill_md = clean_files.get("SKILL.md") or \
            str(manifest.get("skill_md") or "")
        if not skill_md.strip():
            raise MarketplaceError(
                "A skill manifest needs SKILL.md content.")
        try:
            from skills_manager import validate_skill_md
        except ImportError:  # package-style import fallback
            from .skills_manager import validate_skill_md  # type: ignore
        try:
            validate_skill_md(skill_md, expected_name=name)
        except Exception as exc:
            raise MarketplaceError(str(exc))
        out["files"]["SKILL.md"] = skill_md
    checksum = _clean(manifest.get("checksum"), 80).lower() \
        .removeprefix("sha256:")
    if checksum:
        out["checksum"] = checksum
    return out


def _sample_entries() -> list[dict]:
    """Built-in examples, labelled sample. Original Webginet Team
    content; ratings/activity are illustrative sample numbers."""
    def entry(kind, name, description, tags, rating, ratings,
              installs, stability, manifest_extra, files=None):
        manifest = {"kind": kind, "name": name, "version": "1.0.0",
                    "description": description,
                    "author": "Webginet Team", "tags": tags,
                    "stability": stability, "license": "MIT",
                    "files": files or {}, **manifest_extra}
        manifest = validate_manifest(manifest, kind)
        manifest["checksum"] = manifest_checksum(manifest)
        return {"id": f"sample:{kind}:{name}", "kind": kind,
                "name": name, "description": description,
                "author": "Webginet Team", "version": "1.0.0",
                "tags": tags, "sample": True, "source": "built-in",
                "rating": rating, "rating_count": ratings,
                "activity": {"installs": installs,
                             "updated_at": "2026-12-22"},
                "stability": stability,
                "checksum": manifest["checksum"],
                "manifest": manifest}

    skill_md = ("---\nname: plain-english-reports\n"
                "description: Turn dense notes into plain-English "
                "reports with clear next steps.\nversion: 1.0.0\n"
                "author: Webginet Team\n---\n\n# Plain-English "
                "reports\n\nLead with the answer, then evidence, "
                "then next steps. Short sentences. No jargon "
                "without a plain explanation.\n")
    return [
        entry("agent", "research-scout",
              "Sample agent: scans sources you give it, separates "
              "fact from claim, and cites everything.",
              ["research", "citations"], 4.8, 132, 2410, "stable",
              {"role": "Research Scout", "model": "hub-quality",
               "prompt": "You are a careful research scout. Cite "
                         "sources, separate fact from claim, and "
                         "say plainly what is uncertain."}),
        entry("agent", "support-drafter",
              "Sample agent: drafts warm, accurate support replies "
              "from your help docs; never sends without approval.",
              ["support", "writing"], 4.6, 98, 1875, "stable",
              {"role": "Support Drafter", "model": "hub-fast",
               "prompt": "Draft support replies from the provided "
                         "docs only. Warm, short, accurate. Flag "
                         "anything the docs do not cover."}),
        entry("agent", "code-reviewer",
              "Sample agent: reviews diffs for bugs, security and "
              "missing tests, in priority order.",
              ["coding", "review"], 4.7, 210, 3902, "beta",
              {"role": "Code Reviewer", "model": "hub-quality",
               "prompt": "Review code for correctness, security "
                         "and missing tests. Rank findings by "
                         "severity with file and line references."}),
        entry("mcp", "local-files-mcp",
              "Sample MCP server entry: read-only access to a "
              "folder you choose. Replace the command with your "
              "own server build.",
              ["files", "local"], 4.5, 64, 1204, "beta",
              {"command": "npx", "args": ["-y",
               "@modelcontextprotocol/server-filesystem", "."],
               "tools": ["read_file", "list_directory",
                         "search_files"]}),
        entry("mcp", "web-search-mcp",
              "Sample MCP server entry: web search through a "
              "provider you configure with your own API key.",
              ["search", "web"], 4.4, 57, 986, "experimental",
              {"command": "npx", "args": ["-y", "web-search-mcp"],
               "env": ["SEARCH_API_KEY"],
               "tools": ["web_search"]}),
        entry("skill", "plain-english-reports",
              "Sample skill: turn dense notes into plain-English "
              "reports with clear next steps.",
              ["writing", "reports"], 4.9, 176, 3210, "stable",
              {}, files={"SKILL.md": skill_md}),
    ]


class MarketplaceStore:
    """Catalog + installs under ``<data_dir>/marketplace/``.

    ``skills_manager`` (optional) supplies the localbotz-skills
    registry and performs registry skill installs with its own
    checksum validation.
    """

    def __init__(self, data_dir, skills_manager=None):
        self.root = Path(data_dir) / "marketplace"
        self.installed_root = self.root / "installed"
        self.published_root = self.root / "published"
        self.root.mkdir(parents=True, exist_ok=True)
        self._skills = skills_manager
        self._lock = threading.RLock()

    def _state(self) -> dict:
        path = self.root / "state.json"
        base = {"installed": {}, "ratings": {},
                "creator": {"name": "Webginet Team",
                            "bio": "Makers of LocalBotz — private "
                                   "AI agents on your own computer.",
                            "website": "https://localbotz.io",
                            "handle": "webginet-team"}}
        if path.exists():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    base.update({k: v for k, v in data.items()
                                 if k in base})
            except (ValueError, OSError):
                pass
        return base

    def _save(self, state) -> None:
        path = self.root / "state.json"
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
        os.replace(tmp, path)

    # -- catalog ---------------------------------------------------------
    def _registry_entries(self, source=""):
        if self._skills is None:
            return [], "Skills registry is not wired in this run."
        try:
            registry = self._skills.browse_registry(source)
        except Exception as exc:
            return [], str(exc)
        entries = []
        for raw in registry.get("entries", []):
            entries.append({
                "id": f"registry:skill:{raw['name']}",
                "kind": "skill", "name": raw["name"],
                "description": raw.get("description", ""),
                "author": raw.get("author", ""),
                "version": raw.get("version", ""),
                "tags": raw.get("tags", []), "sample": False,
                "source": "localbotz-skills registry",
                "rating": None, "rating_count": 0,
                "activity": {"installs": None, "updated_at": ""},
                "stability": "stable",
                "checksum": raw.get("checksum", ""),
                "installed": raw.get("installed", False),
                "update_available": raw.get("update_available",
                                            False),
                "registry_type": raw.get("type", "skill")})
        return entries, ""

    def catalog(self, query="", kind="", tag="", stability="",
                sort="rating", source="") -> dict:
        registry_entries, registry_error = \
            self._registry_entries(source)
        entries = _sample_entries() + registry_entries
        state = self._state()
        installed = state["installed"]
        for entry in entries:
            key = f"{entry['kind']}:{entry['name']}"
            entry["installed"] = bool(entry.get("installed")
                                      or key in installed)
            # Sample ratings are illustrative numbers, never real
            # votes: the user's own local rating is reported
            # separately and must not blend into (or move) the
            # sample rating/count.
            entry["sample_rating"] = entry["rating"] \
                if entry.get("sample") else None
            entry["sample_rating_count"] = entry["rating_count"] \
                if entry.get("sample") else 0
            entry["rating_is_sample"] = bool(entry.get("sample"))
            local = [int(s) for s in
                     (state["ratings"].get(entry["id"]) or [])
                     if isinstance(s, (int, float))
                     and 1 <= int(s) <= 5]
            entry["your_ratings"] = local
            entry["your_rating_count"] = len(local)
            entry["your_rating"] = round(sum(local) / len(local), 2) \
                if local else None
            entry.pop("manifest", None)  # catalog stays light
        needle = _clean(query, 200).lower()
        if needle:
            entries = [e for e in entries if needle in
                       f"{e['name']} {e['description']} "
                       f"{e['author']} {' '.join(e['tags'])}".lower()]
        if kind in KINDS:
            entries = [e for e in entries if e["kind"] == kind]
        if tag:
            entries = [e for e in entries
                       if tag.lower() in e["tags"]]
        if stability in STABILITY:
            entries = [e for e in entries
                       if e["stability"] == stability]
        if sort == "installs":
            entries.sort(key=lambda e: -(e["activity"]["installs"]
                                         or 0))
        elif sort == "name":
            entries.sort(key=lambda e: e["name"])
        else:
            entries.sort(key=lambda e: -(e["rating"] or 0))
        return {"entries": entries, "registry_error": registry_error,
                "registry_repo": REGISTRY_REPO,
                "note": "Entries marked sample are built-in examples "
                        "from the Webginet Team, not community "
                        "listings. Ratings/installs on samples are "
                        "illustrative sample numbers; your own "
                        "rating is stored locally and shown "
                        "separately (your_rating) — it never "
                        "changes the sample rating or count."}

    def rate(self, entry_id, stars) -> dict:
        try:
            stars = int(stars)
        except (TypeError, ValueError):
            raise MarketplaceError("Stars must be 1 to 5.")
        if not 1 <= stars <= 5:
            raise MarketplaceError("Stars must be 1 to 5.")
        with self._lock:
            state = self._state()
            state["ratings"].setdefault(str(entry_id), []).append(stars)
            self._save(state)
            mine = state["ratings"][str(entry_id)]
        return {"id": entry_id, "your_ratings": mine,
                "your_rating": round(sum(mine) / len(mine), 2),
                "your_average": round(sum(mine) / len(mine), 2),
                "your_rating_count": len(mine),
                "local_only": True,
                "note": "Saved on this computer only. Sample "
                        "ratings/counts are illustrative and are "
                        "not changed by your rating."}

    # -- install -----------------------------------------------------------
    def _find_sample(self, entry_id):
        return next((e for e in _sample_entries()
                     if e["id"] == entry_id), None)

    def install(self, entry_id="", manifest=None, source="") -> dict:
        """Install a sample / registry skill / supplied manifest.

        Blocked when: manifest schema invalid, checksum mismatch,
        or the safety scan finds high-severity content. Scripts are
        written to disk and listed, never run.
        """
        if entry_id and entry_id.startswith("registry:skill:"):
            name = entry_id.rsplit(":", 1)[-1]
            if self._skills is None:
                raise MarketplaceError(
                    "Skills registry is not wired in this run.")
            result = self._skills.install(name, source)
            return {"installed": True, "kind": "skill", "name": name,
                    "via": "skills-manager (checksum validated)",
                    "detail": result.get("skill", {})}
        if manifest is None:
            sample = self._find_sample(entry_id)
            if sample is None:
                raise MarketplaceError(
                    "Entry not found. Pick a catalog entry or "
                    "supply a manifest.")
            manifest = copy.deepcopy(sample["manifest"])
        manifest = validate_manifest(manifest)
        expected = manifest.get("checksum", "")
        actual = manifest_checksum(manifest)
        if expected and expected != actual:
            raise MarketplaceError(
                "Checksum mismatch — the package does not match "
                "its manifest checksum. Refusing to install.")
        files = dict(manifest.get("files") or {})
        if manifest["kind"] == "agent" and "AGENT.md" not in files:
            files["AGENT.md"] = (f"# {manifest['name']}\n\n"
                                 f"Role: {manifest['role']}\n"
                                 f"Model: {manifest['model']}\n\n"
                                 f"{manifest['prompt']}\n")
        if manifest["kind"] == "mcp" and "MCP.json" not in files:
            files["MCP.json"] = json.dumps({
                k: manifest.get(k) for k in
                ("command", "args", "url", "env", "tools")}, indent=1)
        scan = safety_scan(files)
        if scan["blocked"]:
            raise MarketplaceError(
                "Safety scan blocked this package: "
                + "; ".join(f"{f['file']} {f['finding']}"
                            for f in scan["findings"]
                            if f["severity"] == "high"))
        target = self.installed_root / manifest["kind"] / \
            manifest["name"]
        with self._lock:
            staging = target.with_name(
                f".{manifest['name']}.staging{os.getpid()}")
            if staging.exists():
                shutil.rmtree(staging)
            staging.mkdir(parents=True)
            (staging / "manifest.json").write_text(
                json.dumps({**manifest, "checksum": actual},
                           indent=1), encoding="utf-8")
            for rel, text in files.items():
                dest = staging / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(text, encoding="utf-8")
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging, target)
            state = self._state()
            record = {"kind": manifest["kind"],
                      "name": manifest["name"],
                      "version": manifest["version"],
                      "author": manifest["author"],
                      "checksum": actual,
                      "installed_at": _now_iso(),
                      "path": str(target),
                      "files": sorted(files),
                      "scripts": sorted(
                          f for f in files
                          if f.startswith("scripts/")),
                      "safety": scan}
            state["installed"][f"{manifest['kind']}:"
                               f"{manifest['name']}"] = record
            self._save(state)
        return {"installed": True, **record,
                "note": "Scripts (if any) were stored, never run. "
                        "Review them before enabling anything."}

    def list_installed(self) -> list[dict]:
        return sorted(self._state()["installed"].values(),
                      key=lambda r: (r["kind"], r["name"]))

    def uninstall(self, kind, name) -> dict:
        kind = _clean(kind, 20).lower()
        if kind not in KINDS or not _NAME_RE.match(name or ""):
            raise MarketplaceError("Give a valid kind and name.")
        target = self.installed_root / kind / name
        removed = False
        with self._lock:
            if target.is_dir() and target.resolve().parent == \
                    (self.installed_root / kind).resolve():
                shutil.rmtree(target)
                removed = True
            state = self._state()
            removed = state["installed"].pop(
                f"{kind}:{name}", None) is not None or removed
            self._save(state)
        return {"removed": removed, "kind": kind, "name": name}

    # -- publish + creator --------------------------------------------------
    def creator_profile(self) -> dict:
        return copy.deepcopy(self._state()["creator"])

    def update_creator_profile(self, patch) -> dict:
        patch = patch or {}
        with self._lock:
            state = self._state()
            for field, limit in (("name", 120), ("bio", 500),
                                 ("website", 300), ("handle", 64)):
                if field in patch:
                    state["creator"][field] = _clean(patch[field],
                                                     limit)
            self._save(state)
            return copy.deepcopy(state["creator"])

    def publish(self, manifest) -> dict:
        """Validate + scan + export a package (zip base64 + JSON)
        with a submit guide. Nothing leaves this computer."""
        manifest = validate_manifest(manifest)
        if not manifest.get("author"):
            manifest["author"] = self.creator_profile()["name"]
        files = dict(manifest.get("files") or {})
        if manifest["kind"] == "agent" and "AGENT.md" not in files:
            files["AGENT.md"] = (f"# {manifest['name']}\n\n"
                                 f"Role: {manifest['role']}\n\n"
                                 f"{manifest['prompt']}\n")
            manifest["files"] = files
        scan = safety_scan(files)
        if scan["blocked"]:
            raise MarketplaceError(
                "Safety scan blocked publishing: "
                + "; ".join(f"{f['file']} {f['finding']}"
                            for f in scan["findings"]
                            if f["severity"] == "high"))
        manifest["checksum"] = manifest_checksum(manifest)
        buffer = io.BytesIO()
        folder = {"agent": "agents", "mcp": "mcp",
                  "skill": "skills"}[manifest["kind"]]
        with zipfile.ZipFile(buffer, "w",
                             zipfile.ZIP_DEFLATED) as archive:
            archive.writestr(
                f"{folder}/{manifest['name']}/manifest.json",
                json.dumps(manifest, indent=1))
            for rel, text in files.items():
                archive.writestr(
                    f"{folder}/{manifest['name']}/{rel}", text)
        zip_bytes = buffer.getvalue()
        with self._lock:
            self.published_root.mkdir(parents=True, exist_ok=True)
            out = self.published_root / \
                f"{manifest['kind']}-{manifest['name']}-" \
                f"{manifest['version']}.zip"
            out.write_bytes(zip_bytes)
        registry_entry = {
            "name": manifest["name"],
            "description": manifest["description"],
            "version": manifest["version"],
            "author": manifest["author"], "type": manifest["kind"],
            "path": f"{folder}/{manifest['name']}",
            "tags": manifest["tags"],
            "checksum": manifest["checksum"],
            "files": sorted(files)}
        return {
            "published_draft": True, "manifest": manifest,
            "safety": scan, "zip_path": str(out),
            "zip_base64": base64.b64encode(zip_bytes).decode(),
            "registry_entry": registry_entry,
            "submit_guide": [
                f"Fork {REGISTRY_REPO} on GitHub.",
                f"Unzip the package so {folder}/{manifest['name']}/"
                " sits in your fork (manifest.json + files).",
                "Add the registry_entry JSON below to the "
                "registry.json list in the repo root.",
                "Open a pull request describing what it does, who "
                "made it, and confirming scripts never auto-run "
                "and no secret values are included.",
                "LocalBotz users then install it from Marketplace "
                "after checksum + safety-scan validation.",
            ]}


def make_marketplace(sidecar):
    """Factory for the parent wiring in localbotz_sidecar.py."""
    skills = None
    try:
        skills = sidecar.skills_manager()
    except Exception:
        skills = None
    return MarketplaceStore(sidecar.data_dir, skills_manager=skills)


def marketplace_routes(store, method, path, query, body):
    """Route table for the parent to wire under /marketplace/."""
    body = body if isinstance(body, dict) else {}
    query = query or {}
    try:
        if path == "/marketplace/catalog" and method == "GET":
            return 200, store.catalog(
                query.get("q", ""), query.get("kind", ""),
                query.get("tag", ""), query.get("stability", ""),
                query.get("sort", "rating"), query.get("source", ""))
        if path == "/marketplace/installed" and method == "GET":
            return 200, {"installed": store.list_installed(),
                         "creator": store.creator_profile()}
        if path == "/marketplace/install" and method == "POST":
            return 200, store.install(body.get("entry_id", ""),
                                      body.get("manifest"),
                                      body.get("source", ""))
        if path == "/marketplace/uninstall" and method == "POST":
            return 200, store.uninstall(body.get("kind"),
                                        body.get("name"))
        if path == "/marketplace/rate" and method == "POST":
            return 200, store.rate(body.get("entry_id"),
                                   body.get("stars"))
        if path == "/marketplace/publish" and method == "POST":
            return 200, store.publish(body.get("manifest") or body)
        if path == "/marketplace/creator" and method == "GET":
            return 200, {"creator": store.creator_profile()}
        if path == "/marketplace/creator" and method == "POST":
            return 200, {"creator":
                         store.update_creator_profile(body)}
    except MarketplaceError as exc:
        status = 404 if "not found" in str(exc).lower() else 400
        return status, {"error": str(exc)}
    except Exception as exc:  # skills-manager errors pass through
        if exc.__class__.__name__ == "SkillsError":
            return 400, {"error": str(exc)}
        raise
    return None
