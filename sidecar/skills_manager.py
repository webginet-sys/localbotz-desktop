"""LocalBotz Skills Manager — Webginet Team original.

Install skills and design tools from a registry repository
(github.com/webginet-sys/localbotz-skills) or a local folder into
``<data_dir>/skills/installed/`` (design tools under
``<data_dir>/skills/design/``), enable/disable them, and let agents
use enabled skills (SKILL.md injected into the system prompt when
selected, or fetched over MCP with ``skills_list`` / ``skills_get``).

Security model:
- Registry sources are only ``https://github.com/...`` /
  ``raw.githubusercontent.com`` / ``codeload.github.com`` URLs, or a
  local folder the user points at. Nothing else is fetched.
- Every install validates SKILL.md/DESIGN.md frontmatter
  (name/description/version/author) and, when the registry carries a
  checksum, the SHA-256 of the main file must match.
- Path traversal is rejected everywhere; file count and total size
  are capped; only allowlisted extensions are copied.
- Scripts shipped with a skill are stored, never auto-run. Running
  one needs explicit approval and executes argv-only (no shell)
  with a timeout.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

DEFAULT_REGISTRY_URL = "https://github.com/webginet-sys/localbotz-skills"
_ALLOWED_HOSTS = {"github.com", "raw.githubusercontent.com",
                  "codeload.github.com"}
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
_ALLOWED_EXTS = {".md", ".txt", ".json", ".py", ".js", ".sh", ".ps1",
                 ".css", ".html", ".svg", ".png", ".jpg", ".jpeg",
                 ".webp", ".yaml", ".yml", ".csv"}
MAX_FILES = 100
MAX_TOTAL_BYTES = 5 * 1024 * 1024
MAX_MD_BYTES = 200 * 1024
_MAIN_FILE = {"skill": "SKILL.md", "design": "DESIGN.md"}


class SkillsError(ValueError):
    """Plain-words skills failure for the user."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def parse_frontmatter(text: str) -> dict:
    """Simple YAML frontmatter (key: value lines) -> dict."""
    text = str(text or "")
    if not text.startswith("---"):
        return {}
    end = text.find("\n---", 3)
    if end < 0:
        return {}
    meta = {}
    for line in text[3:end].splitlines():
        if ":" in line and not line.startswith((" ", "\t", "-")):
            key, _, value = line.partition(":")
            meta[key.strip().lower()] = value.strip().strip("\"'")
    return meta


def validate_skill_md(text: str, expected_name: str = "") -> dict:
    """Frontmatter must carry name/description/version/author."""
    if len(str(text).encode("utf-8")) > MAX_MD_BYTES:
        raise SkillsError("The skill file is larger than 200 KB.")
    meta = parse_frontmatter(text)
    missing = [k for k in ("name", "description", "version", "author")
               if not meta.get(k)]
    if missing:
        raise SkillsError(
            "Skill file is missing frontmatter: "
            + ", ".join(missing) + ".")
    if not _NAME_RE.match(meta["name"]):
        raise SkillsError(
            f"Skill name '{meta['name']}' must be lowercase letters, "
            "numbers and dashes.")
    if expected_name and meta["name"] != expected_name:
        raise SkillsError(
            f"Registry says '{expected_name}' but the file says "
            f"'{meta['name']}'. Refusing to install a mismatch.")
    return meta


def registry_raw_url(source: str) -> str:
    """GitHub repo/raw URL -> raw registry.json URL (https only)."""
    source = str(source or "").strip().rstrip("/")
    parsed = urlparse(source)
    if parsed.scheme != "https" or parsed.hostname not in _ALLOWED_HOSTS:
        raise SkillsError(
            "Registry must be an https://github.com/... repository "
            "URL (or a local folder path).")
    if parsed.hostname == "raw.githubusercontent.com":
        return source if source.endswith("registry.json") \
            else source + "/registry.json"
    parts = [p for p in parsed.path.split("/") if p]
    if len(parts) < 2:
        raise SkillsError("That GitHub URL needs an owner and repo.")
    owner, repo = parts[0], parts[1].removesuffix(".git")
    branch = "main"
    if len(parts) >= 4 and parts[2] == "tree":
        branch = parts[3]
    return (f"https://raw.githubusercontent.com/{owner}/{repo}/"
            f"{branch}/registry.json")


class SkillsManager:
    """Installed skills/design tools + registry browsing.

    ``fetch_fn(url) -> bytes`` is the network injection point for
    tests; the default fetches https URLs with a size cap.
    """

    def __init__(self, data_dir: Path, fetch_fn=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "skills"
        self.installed_root = self.root / "installed"
        self.design_root = self.root / "design"
        self.fetch_fn = fetch_fn
        self._lock = threading.RLock()

    # -- state ---------------------------------------------------------
    def _state(self) -> dict:
        try:
            data = json.loads(
                (self.root / "manager.json").read_text(encoding="utf-8"))
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        return {"enabled": {}, "sources": {},
                "registry_url": DEFAULT_REGISTRY_URL,
                "local_path": "", **data}

    def _save_state(self, state: dict) -> None:
        with self._lock:
            self.root.mkdir(parents=True, exist_ok=True)
            tmp = self.root / f"manager.json.tmp{os.getpid()}"
            tmp.write_text(json.dumps(state, indent=1), encoding="utf-8")
            os.replace(tmp, self.root / "manager.json")

    def settings(self) -> dict:
        state = self._state()
        return {"registry_url": state["registry_url"],
                "local_path": state["local_path"],
                "default_registry_url": DEFAULT_REGISTRY_URL}

    def update_settings(self, patch: dict) -> dict:
        state = self._state()
        if "registry_url" in (patch or {}):
            url = str(patch["registry_url"] or "").strip()
            if url:
                registry_raw_url(url)  # validate, raises plain-words
            state["registry_url"] = url or DEFAULT_REGISTRY_URL
        if "local_path" in (patch or {}):
            state["local_path"] = str(patch["local_path"] or "").strip()
        self._save_state(state)
        return self.settings()

    # -- fetching --------------------------------------------------------
    def _fetch(self, url: str) -> bytes:
        parsed = urlparse(url)
        if parsed.scheme != "https" or \
                parsed.hostname not in _ALLOWED_HOSTS:
            raise SkillsError(f"Refusing to fetch non-GitHub URL: {url}")
        if self.fetch_fn is not None:
            return self.fetch_fn(url)
        req = urllib.request.Request(
            url, headers={"User-Agent": "LocalBotz-Skills-Manager"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read(MAX_TOTAL_BYTES + 1)
        except Exception as e:
            raise SkillsError(f"Could not download {url} ({e}).")
        if len(data) > MAX_TOTAL_BYTES:
            raise SkillsError("Download is larger than the 5 MB limit.")
        return data

    # -- registry ----------------------------------------------------------
    def browse_registry(self, source: str = "") -> dict:
        """Registry entries from a GitHub repo URL or local folder."""
        state = self._state()
        source = str(source or "").strip() or state["registry_url"]
        if source.startswith("https://"):
            raw_url = registry_raw_url(source)
            try:
                payload = json.loads(self._fetch(raw_url).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise SkillsError(
                    "That repository has no readable registry.json.")
            base = raw_url.rsplit("/", 1)[0]
            origin = {"kind": "github", "source": source, "base": base}
        else:
            folder = Path(source).expanduser()
            registry_file = folder / "registry.json"
            if not registry_file.is_file():
                raise SkillsError(
                    f"No registry.json found in {folder}. Point at the "
                    "localbotz-skills folder.")
            try:
                payload = json.loads(
                    registry_file.read_text(encoding="utf-8"))
            except ValueError:
                raise SkillsError("registry.json is not valid JSON.")
            origin = {"kind": "local", "source": str(folder),
                      "base": str(folder)}
        entries = []
        for raw in payload.get("skills") or []:
            if not isinstance(raw, dict):
                continue
            name = str(raw.get("name") or "")
            if not _NAME_RE.match(name):
                continue
            entries.append({
                "name": name,
                "description": str(raw.get("description") or ""),
                "version": str(raw.get("version") or ""),
                "author": str(raw.get("author") or ""),
                "type": "design" if raw.get("type") == "design"
                        else "skill",
                # Registry path may point at the folder or at the
                # main file inside it; normalise to the folder.
                "path": re.sub(
                    r"/(SKILL|DESIGN)\.md$", "",
                    str(raw.get("path") or
                        f"{'design' if raw.get('type') == 'design' else 'skills'}/{name}")),
                "tags": [str(t) for t in raw.get("tags") or []],
                "checksum": str(raw.get("checksum") or ""),
                "files": [str(f) for f in raw.get("files") or []],
            })
        installed = {s["name"]: s for s in self.list_installed()}
        for entry in entries:
            current = installed.get(entry["name"])
            entry["installed"] = bool(current)
            entry["installed_version"] = \
                current["version"] if current else ""
            entry["update_available"] = bool(
                current and entry["version"]
                and entry["version"] != current["version"])
            entry["enabled"] = bool(current and current["enabled"])
        return {"registry": {"name": payload.get("name") or "",
                             "version": payload.get("version") or ""},
                "origin": origin, "entries": entries}

    # -- installed -----------------------------------------------------------
    def _root_for(self, entry_type: str) -> Path:
        return self.design_root if entry_type == "design" \
            else self.installed_root

    def _describe(self, folder: Path, entry_type: str,
                  state: dict) -> dict | None:
        main = folder / _MAIN_FILE[entry_type]
        if not main.is_file():
            return None
        text = main.read_text(encoding="utf-8", errors="replace")
        meta = parse_frontmatter(text)
        files = sorted(
            str(p.relative_to(folder)) for p in folder.rglob("*")
            if p.is_file())
        source = state["sources"].get(folder.name) or {}
        return {
            "name": meta.get("name") or folder.name,
            "description": meta.get("description") or "",
            "version": meta.get("version") or "",
            "author": meta.get("author") or "",
            "type": entry_type,
            "enabled": state["enabled"].get(folder.name, True),
            "files": files,
            "scripts": [f for f in files
                        if f.startswith("scripts/")],
            "source": source.get("source", ""),
            "installed_at": source.get("installed_at", ""),
        }

    def list_installed(self) -> list[dict]:
        state = self._state()
        out = []
        for entry_type in ("skill", "design"):
            root = self._root_for(entry_type)
            if not root.is_dir():
                continue
            for folder in sorted(root.iterdir(), key=lambda p: p.name):
                if folder.is_dir():
                    described = self._describe(folder, entry_type, state)
                    if described:
                        out.append(described)
        return out

    def get_installed(self, name: str) -> dict:
        name = self._check_name(name)
        state = self._state()
        for entry_type in ("skill", "design"):
            folder = self._root_for(entry_type) / name
            described = self._describe(folder, entry_type, state)
            if described:
                described["content"] = (
                    folder / _MAIN_FILE[entry_type]).read_text(
                        encoding="utf-8", errors="replace")
                return described
        raise SkillsError(f"Skill '{name}' is not installed.")

    @staticmethod
    def _check_name(name: str) -> str:
        name = str(name or "").strip()
        if not _NAME_RE.match(name):
            raise SkillsError(
                "Skill names are lowercase letters, numbers and dashes.")
        return name

    @staticmethod
    def _safe_rel(rel: str) -> Path:
        rel = str(rel or "").replace("\\", "/").strip("/")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if not parts or any(p == ".." for p in parts):
            raise SkillsError(f"Unsafe file path in registry: {rel}")
        return Path(*parts)

    # -- install / update / remove --------------------------------------------
    def install(self, name: str, source: str = "") -> dict:
        """Install (or update) one registry entry into the folder."""
        name = self._check_name(name)
        registry = self.browse_registry(source)
        entry = next((e for e in registry["entries"]
                      if e["name"] == name), None)
        if entry is None:
            raise SkillsError(
                f"'{name}' is not in that registry.")
        origin = registry["origin"]
        entry_type = entry["type"]
        main_name = _MAIN_FILE[entry_type]
        files: dict[Path, bytes] = {}
        if origin["kind"] == "local":
            folder = Path(origin["base"]) / self._safe_rel(entry["path"])
            if not folder.is_dir():
                raise SkillsError(f"Registry folder missing: {folder}")
            total = 0
            for path in sorted(folder.rglob("*")):
                if not path.is_file() or path.is_symlink():
                    continue
                rel = path.relative_to(folder)
                if path.suffix.lower() not in _ALLOWED_EXTS:
                    continue
                data = path.read_bytes()
                total += len(data)
                if len(files) >= MAX_FILES or total > MAX_TOTAL_BYTES:
                    raise SkillsError(
                        "Skill folder is larger than the install limits "
                        "(100 files / 5 MB).")
                files[rel] = data
        else:
            rel_paths = [Path(main_name)] + [
                self._safe_rel(f) for f in entry["files"]
                if f != main_name]
            total = 0
            for rel in rel_paths[:MAX_FILES]:
                if rel.suffix.lower() not in _ALLOWED_EXTS:
                    continue
                url = (f"{origin['base']}/{entry['path']}/"
                       f"{rel.as_posix()}")
                data = self._fetch(url)
                total += len(data)
                if total > MAX_TOTAL_BYTES:
                    raise SkillsError(
                        "Skill download is larger than the 5 MB limit.")
                files[rel] = data
        if Path(main_name) not in files:
            raise SkillsError(
                f"Registry entry '{name}' has no {main_name}.")
        main_bytes = files[Path(main_name)]
        if entry["checksum"]:
            digest = hashlib.sha256(main_bytes).hexdigest()
            if digest.lower() != entry["checksum"].lower() \
                    .removeprefix("sha256:"):
                raise SkillsError(
                    "Checksum mismatch — the downloaded skill does not "
                    "match the registry. Refusing to install.")
        meta = validate_skill_md(
            main_bytes.decode("utf-8", errors="replace"),
            expected_name=name)
        target = self._root_for(entry_type) / name
        with self._lock:
            staging = target.with_name(f".{name}.staging{os.getpid()}")
            if staging.exists():
                shutil.rmtree(staging)
            for rel, data in files.items():
                dest = staging / rel
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging, target)
            state = self._state()
            state["enabled"].setdefault(name, True)
            state["sources"][name] = {
                "source": origin["source"], "type": entry_type,
                "version": meta.get("version") or entry["version"],
                "installed_at": _now_iso(),
            }
            self._save_state(state)
        return {"installed": True, "skill": self.get_installed(name)}

    def remove(self, name: str) -> dict:
        name = self._check_name(name)
        removed = False
        with self._lock:
            for entry_type in ("skill", "design"):
                target = self._root_for(entry_type) / name
                # Defence in depth: only ever delete inside our roots.
                if target.resolve().parent == \
                        self._root_for(entry_type).resolve() \
                        and target.is_dir():
                    shutil.rmtree(target)
                    removed = True
            state = self._state()
            state["enabled"].pop(name, None)
            state["sources"].pop(name, None)
            self._save_state(state)
        return {"removed": removed, "name": name}

    def set_enabled(self, name: str, enabled: bool) -> dict:
        name = self._check_name(name)
        self.get_installed(name)  # raises when missing
        state = self._state()
        state["enabled"][name] = bool(enabled)
        self._save_state(state)
        return {"name": name, "enabled": bool(enabled)}

    # -- agent use ---------------------------------------------------------------
    def skills_prompt(self, names: list[str] | None = None) -> str:
        """System-prompt block with selected enabled skills injected."""
        installed = {s["name"]: s for s in self.list_installed()
                     if s["enabled"]}
        if names:
            chosen = [installed[n] for n in names if n in installed]
        else:
            chosen = []
        if not chosen:
            return ""
        blocks = ["Installed LocalBotz skills selected for this run — "
                  "follow their instructions:"]
        for skill in chosen:
            content = self.get_installed(skill["name"])["content"]
            blocks.append(f"\n## Skill: {skill['name']} "
                          f"v{skill['version']}\n{content[:6000]}")
        return "\n".join(blocks)

    def handle_mcp(self, name: str, args: dict | None = None) -> dict:
        args = args or {}
        if name == "skills_list":
            skills = self.list_installed()
            if args.get("enabled_only", True):
                skills = [s for s in skills if s["enabled"]]
            return {"skills": [{
                k: s[k] for k in ("name", "description", "version",
                                  "author", "type", "enabled", "scripts")
            } for s in skills]}
        if name == "skills_get":
            return self.get_installed(str(args.get("name") or ""))
        raise SkillsError(f"Unknown skills tool: {name}")

    # -- scripts (approval-gated, never auto-run) ----------------------------------
    def run_script(self, name: str, script: str,
                   approved: bool = False, args: list | None = None) -> dict:
        name = self._check_name(name)
        skill = self.get_installed(name)
        rel = self._safe_rel(script)
        if rel.as_posix() not in skill["scripts"]:
            raise SkillsError(
                f"'{script}' is not a script of skill '{name}'.")
        if not approved:
            return {"needs_approval": True, "ran": False,
                    "note": "Skill scripts never run automatically. "
                            "Ask the user to approve, then call again "
                            "with approved: true."}
        folder = self._root_for(skill["type"]) / name
        path = (folder / rel).resolve()
        if folder.resolve() not in path.parents:
            raise SkillsError("Script path escapes the skill folder.")
        argv = [str(a)[:500] for a in (args or [])][:10]
        if rel.suffix == ".py":
            command = [sys.executable, str(path), *argv]
        elif rel.suffix == ".js":
            command = ["node", str(path), *argv]
        else:
            raise SkillsError(
                "Only .py and .js skill scripts can run from LocalBotz; "
                "review other scripts and run them yourself.")
        try:
            proc = subprocess.run(command, capture_output=True,
                                  text=True, timeout=30, cwd=str(folder))
        except subprocess.TimeoutExpired:
            raise SkillsError("Skill script timed out after 30 seconds.")
        except FileNotFoundError as e:
            raise SkillsError(f"Could not run the script ({e}).")
        return {"ran": True, "exit_code": proc.returncode,
                "stdout": proc.stdout[-4000:],
                "stderr": proc.stderr[-2000:]}
