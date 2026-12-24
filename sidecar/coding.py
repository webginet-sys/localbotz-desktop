"""LocalBotz coding backend — Webginet Team original.

Project browsing/editing, a five-stage coding-task pipeline
(Context Finder -> Planner -> Implementer -> Reviewer -> Tester) that
proposes full-file changes as diffs and writes nothing until the user
accepts per file, approval-gated command running, git status/diff/
commit, parallel-agent git worktrees (max 4 per project), an App
Builder (static / React templates, optional model generation, zip
export, honest deploy guides), and a small custom-agents SDK.

The parent sidecar wires HTTP routes to ``CodingStore``; this module
owns no routes and no frontend.

Models come only from official provider APIs (through Creator Hub via
``hub_client.chat_once``) or local models (LocalBotz Engine, model
names starting ``engine:``). There is deliberately no consumer-login
pooling, no cookie/session reuse, no proxy pool, no quota scraping, no
limit bypass and no ad-funded "free" model claim anywhere here: a
model is either a local model on the user's machine or an official
API the user configured (which may cost money).

Storage (lazy, atomic JSON writes): turns / custom agents / app
project records under ``<data_dir>/coding/``; generated apps under
``<data_dir>/appbuilder/<slug>/``; zip exports under
``<data_dir>/exports/``.

Safety posture, in plain words:
- File paths are confined to the opened project folder (no ``..``
  escapes, no absolute paths, no writing inside ``.git``).
- A coding turn never writes files. Accepting a file writes it and
  keeps the original content in the turn, so the whole turn can be
  undone. If a file changed on disk since the proposal, accepting
  refuses instead of overwriting the user's newer edit.
- Commands and git commits/merges run only with ``approved=True``.
  Commands run without a shell (argv only), with a timeout and an
  output cap, and obviously destructive commands are refused even
  when approved. That blocklist is a guard rail, not a sandbox: an
  approved command still runs with the user's own permissions.
"""

from __future__ import annotations

import difflib
import html
import json
import os
import re
import shlex
import subprocess
import threading
import time
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

MAX_TREE_DEPTH = 6
MAX_TREE_ENTRIES = 2000
MAX_READ_BYTES = 1_000_000
MAX_WRITE_CHARS = 2_000_000
MAX_SEARCH_FILE_BYTES = 512_000
MAX_CONTEXT_FILES = 8
MAX_PROPOSED_FILES = 20
MAX_PROPOSED_CHARS = 500_000
MAX_TURNS = 200
MAX_WORKTREES = 4
MAX_COMMAND_TIMEOUT = 600
DEFAULT_COMMAND_TIMEOUT = 120
MAX_OUTPUT_CHARS = 100_000
APP_TEMPLATES = ("static", "react")
PIPELINE_STAGES = ("context", "planner", "implementer", "reviewer", "tester")

SKIP_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "dist", "build", "out",
    "__pycache__", ".venv", "venv", ".next", ".nuxt", "target",
    "coverage", ".localbotz-worktrees", ".idea", ".pytest_cache",
    ".mypy_cache", ".tox", "vendor",
}

LANGUAGE_BY_EXTENSION = {
    ".py": "python", ".js": "javascript", ".mjs": "javascript",
    ".cjs": "javascript", ".jsx": "javascript", ".ts": "typescript",
    ".tsx": "typescript", ".html": "html", ".htm": "html",
    ".css": "css", ".scss": "scss", ".sass": "sass", ".less": "less",
    ".json": "json", ".jsonc": "json", ".md": "markdown",
    ".markdown": "markdown", ".txt": "text", ".yml": "yaml",
    ".yaml": "yaml", ".toml": "toml", ".ini": "ini", ".cfg": "ini",
    ".sh": "shell", ".bash": "shell", ".zsh": "shell",
    ".ps1": "powershell", ".bat": "batch", ".cmd": "batch",
    ".rs": "rust", ".go": "go", ".java": "java", ".kt": "kotlin",
    ".kts": "kotlin", ".swift": "swift", ".c": "c", ".h": "c",
    ".cpp": "cpp", ".cc": "cpp", ".cxx": "cpp", ".hpp": "cpp",
    ".cs": "csharp", ".php": "php", ".rb": "ruby", ".pl": "perl",
    ".lua": "lua", ".r": "r", ".sql": "sql", ".vue": "vue",
    ".svelte": "svelte", ".xml": "xml", ".svg": "xml",
    ".dockerfile": "dockerfile", ".env": "dotenv",
    ".gitignore": "gitignore", ".lock": "text",
}
LANGUAGE_BY_NAME = {
    "dockerfile": "dockerfile", "makefile": "makefile",
    ".gitignore": "gitignore", ".env": "dotenv",
    "cmakelists.txt": "cmake",
}

_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into",
    "make", "fix", "change", "update", "please", "should",
    "when", "then", "than", "are", "was", "were", "will", "can",
    "all", "any", "use", "using", "used", "new", "file", "files",
    "code", "app", "page", "work", "works", "working",
}

# argv[0] basenames refused even when approved.
_BLOCKED_PROGRAMS = {
    "mkfs", "mke2fs", "wipefs", "shutdown", "reboot", "halt",
    "poweroff", "init", "telinit", "diskpart", "format", "fdisk",
    "sfdisk", "parted",
}


class CodingError(ValueError):
    """Plain-words coding failure for the user."""


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def language_for_path(path: str) -> str:
    """Best-guess language name from a file name / extension."""
    name = Path(str(path or "")).name.lower()
    if name in LANGUAGE_BY_NAME:
        return LANGUAGE_BY_NAME[name]
    return LANGUAGE_BY_EXTENSION.get(Path(name).suffix, "text")


def slugify(text: str, fallback: str = "app") -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", str(text or "").lower()).strip("-")
    return (slug[:60].strip("-") or fallback)


def unified_diff(original: str, proposed: str, path: str) -> str:
    """Unified diff text for one proposed file change."""
    return "".join(difflib.unified_diff(
        (original or "").splitlines(keepends=True),
        (proposed or "").splitlines(keepends=True),
        fromfile=f"a/{path}", tofile=f"b/{path}"))


def _diff_counts(diff: str) -> tuple[int, int]:
    additions = deletions = 0
    for line in diff.splitlines():
        if line.startswith("+") and not line.startswith("+++"):
            additions += 1
        elif line.startswith("-") and not line.startswith("---"):
            deletions += 1
    return additions, deletions


def _extract_json(text: str):
    """Parse JSON from a model reply: fenced block, bare, or embedded."""
    raw = str(text or "").strip()
    candidates = []
    fenced = re.findall(r"```(?:json)?\s*(.*?)```", raw,
                        flags=re.DOTALL | re.IGNORECASE)
    candidates.extend(fenced)
    candidates.append(raw)
    start, end = raw.find("{"), raw.rfind("}")
    if start != -1 and end > start:
        candidates.append(raw[start:end + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate.strip())
        except Exception:
            continue
        if isinstance(value, dict):
            return value
    return None


def validate_agent_def(defn) -> dict:
    """Validate/normalise a custom-agent definition.

    Shape: ``{name, model, tools[], prompt}`` (``description``
    optional). Returns the cleaned dict or raises ``CodingError``
    in plain words.
    """
    if not isinstance(defn, dict):
        raise CodingError(
            "A custom agent needs a name, a model, a tools list and "
            "a prompt.")
    name = str(defn.get("name") or "").strip()[:60]
    if not name:
        raise CodingError("Every custom agent needs a name.")
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _.\-]*", name):
        raise CodingError(
            "Agent names can use letters, numbers, spaces, dots, "
            "underscores and dashes.")
    model = str(defn.get("model") or "hub-fast").strip()[:200] or "hub-fast"
    prompt = str(defn.get("prompt") or "").strip()
    if not prompt:
        raise CodingError(
            f"Agent '{name}' needs a prompt that says what it does.")
    if len(prompt) > 8000:
        raise CodingError("That agent prompt is too long (8000 "
                          "characters at most).")
    tools_in = defn.get("tools") or []
    if not isinstance(tools_in, list):
        raise CodingError("An agent's tools must be a list of tool names.")
    tools: list[str] = []
    for raw in tools_in:
        tool = str(raw or "").strip()
        if not tool:
            continue
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.\-]{0,63}", tool):
            raise CodingError(f"'{tool}' does not look like a tool name.")
        if tool not in tools:
            tools.append(tool)
    if len(tools) > 20:
        raise CodingError("A custom agent can declare at most 20 tools.")
    return {
        "name": name,
        "model": model,
        "tools": tools,
        "prompt": prompt,
        "description": str(defn.get("description") or "").strip()[:300],
    }


def deploy_guides(template: str = "static") -> dict:
    """Honest deploy guides (steps + commands) per target.

    LocalBotz does not host anything itself; these guides take the
    exported project to the user's own GitHub Pages / Netlify /
    Vercel / VPS account or server.
    """
    template = str(template or "static").strip().lower()
    if template not in APP_TEMPLATES:
        raise CodingError("Template must be 'static' or 'react'.")
    react = template == "react"
    build = ["npm install", "npm run build"] if react else []
    publish = "dist" if react else "the project folder itself"
    return {
        "note": ("LocalBotz does not host your app. These guides "
                 "deploy the exported project to your own account "
                 "or server; each provider's own terms and pricing "
                 "apply."),
        "template": template,
        "targets": {
            "github_pages": {
                "name": "GitHub Pages",
                "best_for": "Static sites from a GitHub repository.",
                "docs_url": "https://docs.github.com/en/pages",
                "steps": [
                    "Create a GitHub repository and push this project.",
                    ("Add a GitHub Actions workflow that runs the "
                     "build and publishes dist/." if react else
                     "In the repository, open Settings > Pages and "
                     "choose the main branch as the source."),
                    "Wait for the Pages deployment, then open the "
                    "github.io address GitHub shows you.",
                ],
                "commands": [
                    "git init", "git add .",
                    'git commit -m "First version"',
                    "git branch -M main",
                    "git remote add origin <your-repository-url>",
                    "git push -u origin main",
                ] + build,
                "publish_dir": publish,
            },
            "netlify": {
                "name": "Netlify",
                "best_for": "Drag-and-drop or git-connected static hosting.",
                "docs_url": "https://docs.netlify.com",
                "steps": [
                    "Export the zip from LocalBotz.",
                    ("Run the build, then drag the dist folder onto "
                     "Netlify's Deploys page." if react else
                     "Drag the exported folder (or zip) onto "
                     "Netlify's Deploys page."),
                    "Or connect the git repository and set the "
                    f"publish directory to {publish}.",
                ],
                "commands": build + ["npx netlify deploy --prod"
                                     + (" --dir=dist" if react else "")],
                "publish_dir": publish,
            },
            "vercel": {
                "name": "Vercel",
                "best_for": "Git-connected deploys with preview URLs.",
                "docs_url": "https://vercel.com/docs",
                "steps": [
                    "Push the project to GitHub/GitLab/Bitbucket.",
                    "Import the repository in Vercel; it detects "
                    + ("Vite automatically." if react else
                       "a static site automatically."),
                    "Deploy, then open the vercel.app address "
                    "Vercel shows you.",
                ],
                "commands": build + ["npx vercel --prod"],
                "publish_dir": publish,
            },
            "vps": {
                "name": "Your own VPS",
                "best_for": "Full control on a server you rent.",
                "docs_url": "",
                "steps": [
                    "Copy the project to the server (scp or git pull).",
                    ("Run the build on the server or upload dist/."
                     if react else
                     "No build step: the files are ready as they are."),
                    "Point your web server (nginx/Caddy/Apache) at "
                    f"{publish} and reload it.",
                    "Add HTTPS with your server's usual tool "
                    "(for example certbot) before sharing the link.",
                ],
                "commands": build + [
                    "scp -r . user@your-server:/var/www/my-app/",
                    "sudo nginx -t && sudo systemctl reload nginx",
                ],
                "publish_dir": publish,
            },
        },
    }


class CodingStore:
    """Coding features over one app data directory.

    ``chat_fn(model, messages) -> {text, tokens, cost_usd, provider,
    model}`` is the injection point for tests and the parent; the
    default routes ``engine:`` models to the LocalBotz Engine and
    everything else to Creator Hub (official provider APIs only).
    """

    def __init__(self, data_dir, sidecar=None, chat_fn=None):
        # Tolerate CodingStore(dir, chat_fn) positional use.
        if callable(sidecar) and chat_fn is None:
            chat_fn, sidecar = sidecar, None
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "coding"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self._lock = threading.RLock()

    # -- storage helpers -------------------------------------------------
    def _read_json(self, name: str, default):
        try:
            return json.loads((self.root / name).read_text(encoding="utf-8"))
        except Exception:
            return default

    def _write_json(self, name: str, value) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + f".tmp{os.getpid()}")
        tmp.write_text(json.dumps(value, ensure_ascii=False, indent=1),
                       encoding="utf-8")
        os.replace(tmp, path)

    # -- coding guidelines (on by default, toggleable) --------------------
    def guidelines_enabled(self) -> bool:
        stored = self._read_json("settings.json", {})
        return stored.get("coding_guidelines", True) is not False

    def set_guidelines(self, enabled=True) -> dict:
        stored = self._read_json("settings.json", {})
        stored["coding_guidelines"] = bool(enabled)
        self._write_json("settings.json", stored)
        return {"coding_guidelines": bool(enabled)}

    # -- chat plumbing ---------------------------------------------------
    def _default_chat(self, model: str, messages: list[dict]) -> dict:
        if model.startswith("engine:"):
            if self.sidecar is None:
                raise CodingError(
                    "LocalBotz Engine is not connected in this run, "
                    f"so '{model}' cannot answer.")
            text, tokens = self.sidecar.engine().chat(messages)
            return {"text": text, "tokens": tokens, "cost_usd": 0.0,
                    "provider": "LocalBotz Engine", "model": model}
        if self.sidecar is None:
            raise CodingError(
                "No model connection in this run. Open LocalBotz so "
                "Creator Hub or LocalBotz Engine can answer, or pick "
                "a local engine: model.")
        try:
            import hub_client
        except ImportError:  # package-style import fallback
            from . import hub_client  # type: ignore
        return hub_client.chat_once(self.sidecar, model, messages)

    def _chat(self, model: str, messages: list[dict]) -> dict:
        """One model call, normalised; failures raise CodingError."""
        fn = self.chat_fn or self._default_chat
        try:
            result = fn(model, messages)
        except CodingError:
            raise
        except Exception as e:
            raise CodingError(str(e) or e.__class__.__name__) from e
        if isinstance(result, str):
            result = {"text": result}
        result = result or {}
        try:
            tokens = int(result.get("tokens") or 0)
        except (TypeError, ValueError):
            tokens = 0
        cost = result.get("cost_usd")
        try:
            cost_usd = float(cost) if cost is not None else None
        except (TypeError, ValueError):
            cost_usd = None
        return {
            "text": str(result.get("text") or ""),
            "tokens": tokens,
            "cost_usd": cost_usd,
            "provider": str(result.get("provider") or ""),
            "model": str(result.get("model") or model),
        }

    def _has_model(self) -> bool:
        return self.chat_fn is not None or self.sidecar is not None

    # ---------------------------------------------------------- projects
    @staticmethod
    def _project_root(project) -> Path:
        raw = str(project or "").strip()
        if not raw:
            raise CodingError("Choose a project folder first.")
        root = Path(raw).expanduser()
        if not root.exists():
            raise CodingError(f"That folder does not exist: {raw}")
        if not root.is_dir():
            raise CodingError(f"That is a file, not a folder: {raw}")
        return root.resolve()

    @staticmethod
    def _safe_path(root: Path, rel_path) -> tuple[Path, str]:
        """Resolve ``rel_path`` inside ``root`` or raise CodingError."""
        rel = str(rel_path or "").strip().replace("\\", "/")
        if not rel or "\x00" in rel:
            raise CodingError("Choose a file inside the project first.")
        if rel.startswith("/") or re.match(r"^[A-Za-z]:", rel):
            raise CodingError(
                "Use a path inside the project folder, not a full "
                "path on the computer.")
        parts = [p for p in rel.split("/") if p not in ("", ".")]
        if not parts:
            raise CodingError("Choose a file inside the project first.")
        if ".git" in parts:
            raise CodingError(
                "Files inside .git are git's own bookkeeping and "
                "cannot be edited here.")
        candidate = (root / Path(*parts)).resolve()
        if candidate != root and root not in candidate.parents:
            raise CodingError(
                "That path points outside the project folder, so it "
                "is blocked.")
        return candidate, candidate.relative_to(root).as_posix()

    def open_project(self, project) -> dict:
        """Validate a folder and return its tree + git summary."""
        root = self._project_root(project)
        tree, truncated, count = self._tree(root)
        is_git = (root / ".git").exists()
        branch = ""
        if is_git:
            try:
                branch = self._git(root, ["branch", "--show-current"]
                                   ).strip()
            except CodingError:
                branch = ""
        return {
            "path": str(root),
            "name": root.name,
            "tree": tree,
            "file_count": count,
            "truncated": truncated,
            "is_git": is_git,
            "branch": branch,
        }

    def _tree(self, root: Path, max_depth: int = MAX_TREE_DEPTH,
              max_entries: int = MAX_TREE_ENTRIES):
        state = {"count": 0, "truncated": False}

        def walk(folder: Path, depth: int) -> list[dict]:
            nodes = []
            try:
                entries = sorted(
                    folder.iterdir(),
                    key=lambda p: (not p.is_dir(), p.name.lower()))
            except OSError:
                return nodes
            for entry in entries:
                if state["count"] >= max_entries:
                    state["truncated"] = True
                    break
                rel = entry.relative_to(root).as_posix()
                if entry.is_dir() and not entry.is_symlink():
                    if entry.name in SKIP_DIRS:
                        continue
                    state["count"] += 1
                    node = {"name": entry.name, "path": rel,
                            "type": "dir", "children": []}
                    if depth < max_depth:
                        node["children"] = walk(entry, depth + 1)
                    elif any(entry.iterdir()):
                        state["truncated"] = True
                    nodes.append(node)
                elif entry.is_file() or entry.is_symlink():
                    state["count"] += 1
                    try:
                        size = entry.stat().st_size
                    except OSError:
                        size = 0
                    nodes.append({
                        "name": entry.name, "path": rel, "type": "file",
                        "language": language_for_path(entry.name),
                        "size": size,
                    })
            return nodes

        tree = walk(root, 1)
        return tree, state["truncated"], state["count"]

    def file_tree(self, project, max_depth: int = MAX_TREE_DEPTH,
                  max_entries: int = MAX_TREE_ENTRIES) -> list[dict]:
        """Nested file tree (noise folders skipped, depth/size capped)."""
        root = self._project_root(project)
        tree, _truncated, _count = self._tree(
            root, max(1, int(max_depth)), max(1, int(max_entries)))
        return tree

    def read_file(self, project, rel_path) -> dict:
        root = self._project_root(project)
        path, rel = self._safe_path(root, rel_path)
        return self._read_text_file(path, rel)

    @staticmethod
    def _read_text_file(path: Path, rel: str) -> dict:
        if not path.exists():
            raise CodingError(f"There is no file at {rel} yet.")
        if path.is_dir():
            raise CodingError(f"{rel} is a folder, not a file.")
        try:
            raw = path.read_bytes()
        except OSError as e:
            raise CodingError(f"Could not read {rel}: {e}") from e
        if len(raw) > MAX_READ_BYTES:
            raise CodingError(
                f"{rel} is too large to open here "
                f"({len(raw) // 1024} KB; limit "
                f"{MAX_READ_BYTES // 1024} KB).")
        if b"\x00" in raw[:8192]:
            raise CodingError(f"{rel} looks like a binary file, so "
                              "it cannot be edited as text.")
        return {
            "path": rel,
            "language": language_for_path(rel),
            "content": raw.decode("utf-8", "replace"),
            "size": len(raw),
        }

    def write_file(self, project, rel_path, content) -> dict:
        """Direct user edit of one file (pipeline changes use turns)."""
        root = self._project_root(project)
        path, rel = self._safe_path(root, rel_path)
        return self._write_text_file(path, rel, content)

    @staticmethod
    def _write_text_file(path: Path, rel: str, content) -> dict:
        text = str(content if content is not None else "")
        if len(text) > MAX_WRITE_CHARS:
            raise CodingError("That file content is too large to save "
                              "here.")
        created = not path.exists()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except OSError as e:
            raise CodingError(f"Could not save {rel}: {e}") from e
        return {"path": rel, "language": language_for_path(rel),
                "size": len(text.encode("utf-8")), "created": created}

    # ---------------------------------------------------- context finder
    def search_context(self, project, query,
                       limit: int = MAX_CONTEXT_FILES) -> list[dict]:
        """Keyword-search project files; return relevant snippets."""
        root = self._project_root(project)
        keywords = [w for w in re.findall(r"[a-z0-9_]{3,}",
                                          str(query or "").lower())
                    if w not in _STOPWORDS]
        keywords = list(dict.fromkeys(keywords))[:24]
        if not keywords:
            return []
        results = []
        for path in self._walk_files(root):
            rel = path.relative_to(root).as_posix()
            name_hits = sum(3 for kw in keywords if kw in rel.lower())
            try:
                if path.stat().st_size > MAX_SEARCH_FILE_BYTES:
                    continue
                text = path.read_text(encoding="utf-8", errors="replace")
            except OSError:
                continue
            if "\x00" in text[:8192]:
                continue
            low = text.lower()
            hits = {kw: low.count(kw) for kw in keywords if kw in low}
            score = name_hits + sum(min(n, 10) for n in hits.values())
            if score <= 0:
                continue
            snippet_lines = []
            for lineno, line in enumerate(text.splitlines(), 1):
                if any(kw in line.lower() for kw in hits):
                    snippet_lines.append(f"{lineno}: {line.strip()[:200]}")
                if len(snippet_lines) >= 6:
                    break
            if not snippet_lines:
                # Filename-only match: show the head of the file.
                snippet_lines = [
                    f"{lineno}: {line.strip()[:200]}"
                    for lineno, line in enumerate(
                        text.splitlines()[:6], 1) if line.strip()]
            results.append({
                "path": rel,
                "language": language_for_path(rel),
                "score": score,
                "keywords": sorted(hits),
                "snippet": "\n".join(snippet_lines),
            })
        results.sort(key=lambda r: (-r["score"], r["path"]))
        return results[:max(1, int(limit))]

    def _walk_files(self, root: Path):
        for folder, dirs, files in os.walk(root):
            dirs[:] = [d for d in dirs if d not in SKIP_DIRS]
            for name in files:
                yield Path(folder) / name

    # --------------------------------------------------------- pipeline
    def run_task(self, project, task, model: str = "hub-fast",
                 models: dict | None = None,
                 guidelines: bool | None = None,
                 design_brief: str = "") -> dict:
        """Run the five-stage pipeline; return a pending TURN.

        Nothing is written to the project. The turn's proposed file
        changes carry unified diffs and wait for accept/reject.
        ``models`` may override the model per stage, e.g.
        ``{"planner": "hub-cheap", "implementer": "hub-quality"}``.
        """
        root = self._project_root(project)
        task = str(task or "").strip()
        if not task:
            raise CodingError("Describe the coding task first.")
        brief = str(design_brief or "").strip()[:20000]
        if brief:
            task = brief + "\n\n## Coding task\n" + task
        task = task[:40000]
        stage_models = {stage: str((models or {}).get(stage)
                                   or model or "hub-fast")
                        for stage in PIPELINE_STAGES}

        context_files = self.search_context(root, task)
        context_block = "\n\n".join(
            f"--- {c['path']} (score {c['score']})\n{c['snippet']}"
            for c in context_files) or "(no keyword matches found)"
        tree_names = []
        for path in self._walk_files(root):
            tree_names.append(path.relative_to(root).as_posix())
            if len(tree_names) >= 300:
                break
        tree_block = "\n".join(sorted(tree_names)) or "(empty project)"

        stages: list[dict] = []
        use_guidelines = self.guidelines_enabled() \
            if guidelines is None else bool(guidelines)
        guideline_block = ""
        if use_guidelines:
            try:
                from coding_guidelines import GUIDELINES_TEXT
            except ImportError:  # pragma: no cover
                from .coding_guidelines import GUIDELINES_TEXT  # type: ignore
            guideline_block = "\n\n" + GUIDELINES_TEXT

        def stage(name: str, role_prompt: str, user_text: str,
                  required: bool = False) -> str:
            entry = {"name": name, "model": stage_models[name],
                     "text": "", "tokens": 0, "cost_usd": None,
                     "provider": "", "error": None, "ts": _now_iso()}
            try:
                result = self._chat(stage_models[name], [
                    {"role": "system", "content": role_prompt},
                    {"role": "user", "content": user_text},
                ])
                entry.update(text=result["text"],
                             tokens=result["tokens"],
                             cost_usd=result["cost_usd"],
                             provider=result["provider"],
                             model=result["model"])
            except CodingError as e:
                entry["error"] = str(e)
                stages.append(entry)
                if required:
                    raise
                return ""
            stages.append(entry)
            return entry["text"]

        context_text = stage(
            "context",
            "You are the Context Finder in a LocalBotz coding team. "
            "From the keyword-search snippets, name the files that "
            "matter for this task and why, briefly. Do not write code.",
            f"Task:\n{task}\n\nProject files:\n{tree_block}\n\n"
            f"Keyword-search snippets:\n{context_block}")
        stages[-1]["context_files"] = [c["path"] for c in context_files]

        plan_text = stage(
            "planner",
            "You are the Planner in a LocalBotz coding team. Write a "
            "short, concrete plan: which files to create or change "
            "and what each change does. Do not write the code itself."
            + guideline_block,
            f"Task:\n{task}\n\nContext findings:\n"
            f"{context_text or context_block}")

        # Full content of the most relevant files for the implementer.
        file_blocks, budget = [], 60000
        for hit in context_files[:6]:
            try:
                content = self.read_file(root, hit["path"])["content"]
            except CodingError:
                continue
            content = content[:12000]
            if len(content) > budget:
                content = content[:budget]
            budget -= len(content)
            file_blocks.append(f"--- {hit['path']}\n{content}")
            if budget <= 0:
                break

        implementer_text = stage(
            "implementer",
            "You are the Implementer in a LocalBotz coding team. "
            "Reply with ONLY a JSON object, no prose outside it: "
            '{"summary": "what you changed", "files": '
            '[{"path": "relative/path", "content": "the complete '
            'new file content"}]}. Give the FULL content of every '
            "file you create or change, never a diff or a fragment. "
            "Paths are relative to the project folder. Keep changes "
            "focused on the task." + guideline_block,
            f"Task:\n{task}\n\nPlan:\n{plan_text or '(no plan)'}\n\n"
            f"Project files:\n{tree_block}\n\n"
            "Relevant file contents:\n"
            + ("\n\n".join(file_blocks) or "(none)"),
            required=True)

        parsed = _extract_json(implementer_text)
        if not parsed or not isinstance(parsed.get("files"), list):
            raise CodingError(
                "The model did not return usable file changes (it "
                "must reply with JSON listing full file contents). "
                "Nothing was written. Try again, or pick a stronger "
                "model for the Implementer stage.")
        summary = str(parsed.get("summary") or "").strip()[:2000]
        changes = self._proposed_changes(root, parsed["files"])
        if not changes:
            raise CodingError(
                "The model proposed no actual changes to the project "
                "files. Nothing was written.")

        diff_block = "\n\n".join(c["diff"] for c in changes)[:40000]
        stage(
            "reviewer",
            "You are the Reviewer in a LocalBotz coding team. Review "
            "the proposed diff for bugs, missed requirements and "
            "risky changes. Be specific and brief; say clearly if it "
            "looks good." + guideline_block,
            f"Task:\n{task}\n\nSummary: {summary}\n\n"
            f"Proposed diff:\n{diff_block}")
        stage(
            "tester",
            "You are the Tester in a LocalBotz coding team. Say how "
            "to verify this change: exact test commands to run and "
            "what to check by hand. You do not run anything yourself; "
            "the user approves commands before they run.",
            f"Task:\n{task}\n\nSummary: {summary}\n\n"
            f"Proposed diff:\n{diff_block}")

        costs = [s["cost_usd"] for s in stages if s["cost_usd"] is not None]
        turn = {
            "id": f"turn_{uuid.uuid4().hex[:12]}",
            "task": task,
            "project": str(root),
            "model": str(model or "hub-fast"),
            "status": "pending",
            "summary": summary,
            "stages": stages,
            "changes": changes,
            "coding_guidelines": use_guidelines,
            "diff_warnings": self._diff_warnings(
                changes, task,
                [c["path"] for c in context_files]),
            "totals": {
                "tokens": sum(s["tokens"] for s in stages),
                "cost_usd": round(sum(costs), 6) if costs else None,
            },
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        with self._lock:
            turns = self._turns()
            turns.append(turn)
            self._write_json("turns.json", turns[-MAX_TURNS:])
        return turn

    @staticmethod
    def _diff_warnings(changes, task, context_paths) -> list:
        try:
            from coding_guidelines import check_diff
        except ImportError:  # pragma: no cover
            from .coding_guidelines import check_diff  # type: ignore
        return check_diff(changes, task=task,
                          context_paths=context_paths)

    def _proposed_changes(self, root: Path, files_in: list) -> list[dict]:
        if len(files_in) > MAX_PROPOSED_FILES:
            raise CodingError(
                f"The model proposed {len(files_in)} files; at most "
                f"{MAX_PROPOSED_FILES} per turn are accepted. Ask for "
                "a smaller step.")
        changes, seen = [], set()
        for raw in files_in:
            if not isinstance(raw, dict):
                raise CodingError(
                    "The model returned a file entry we cannot read. "
                    "Nothing was written.")
            content = raw.get("content")
            if not isinstance(content, str):
                raise CodingError(
                    "The model returned a file without full text "
                    "content. Nothing was written.")
            if len(content) > MAX_PROPOSED_CHARS:
                raise CodingError(
                    "The model proposed a file that is too large to "
                    "review here. Nothing was written.")
            path, rel = self._safe_path(root, raw.get("path"))
            if rel in seen:
                raise CodingError(
                    f"The model proposed {rel} twice. Nothing was "
                    "written.")
            seen.add(rel)
            original = None
            if path.exists():
                if path.is_dir():
                    raise CodingError(
                        f"The model tried to overwrite the folder "
                        f"{rel}. Nothing was written.")
                original = self._read_text_file(path, rel)["content"]
                if original == content:
                    continue  # unchanged: not a change
            diff = unified_diff(original or "", content, rel)
            additions, deletions = _diff_counts(diff)
            changes.append({
                "path": rel,
                "language": language_for_path(rel),
                "is_new": original is None,
                "original_content": original,
                "proposed_content": content,
                "diff": diff,
                "additions": additions,
                "deletions": deletions,
                "status": "pending",
            })
        return changes

    # ------------------------------------------------------------ turns
    def _turns(self) -> list[dict]:
        data = self._read_json("turns.json", [])
        return data if isinstance(data, list) else []

    def list_turns(self, project=None) -> list[dict]:
        """Turn summaries, newest first (full turn via get_turn)."""
        turns = self._turns()
        if project:
            root = str(self._project_root(project))
            turns = [t for t in turns if t.get("project") == root]
        return [{
            "id": t.get("id"), "task": str(t.get("task") or "")[:200],
            "project": t.get("project"), "status": t.get("status"),
            "summary": str(t.get("summary") or "")[:300],
            "model": t.get("model"), "totals": t.get("totals") or {},
            "changes": [{
                "path": c.get("path"), "is_new": c.get("is_new"),
                "status": c.get("status"),
                "additions": c.get("additions"),
                "deletions": c.get("deletions"),
            } for c in t.get("changes") or []],
            "created_at": t.get("created_at"),
            "updated_at": t.get("updated_at"),
        } for t in reversed(turns)]

    def get_turn(self, turn_id: str) -> dict | None:
        for turn in self._turns():
            if turn.get("id") == turn_id:
                return turn
        return None

    def _require_turn(self, turn_id: str) -> tuple[list[dict], dict]:
        turns = self._turns()
        for turn in turns:
            if turn.get("id") == turn_id:
                return turns, turn
        raise CodingError("That coding turn no longer exists.")

    @staticmethod
    def _turn_status(turn: dict) -> str:
        statuses = [c.get("status") for c in turn.get("changes") or []]
        if not statuses:
            return turn.get("status") or "pending"
        if "pending" in statuses:
            return ("partially_accepted" if "accepted" in statuses
                    else "pending")
        if all(s == "accepted" for s in statuses):
            return "accepted"
        if "accepted" in statuses:
            return "partially_accepted"
        if "undone" in statuses:
            return "undone"
        return "rejected"

    def _save_turn(self, turns: list[dict], turn: dict) -> dict:
        turn["status"] = self._turn_status(turn)
        turn["updated_at"] = _now_iso()
        self._write_json("turns.json", turns)
        return turn

    @staticmethod
    def _find_change(turn: dict, path) -> dict:
        wanted = str(path or "").strip().replace("\\", "/")
        for change in turn.get("changes") or []:
            if change.get("path") == wanted:
                return change
        raise CodingError(
            f"This turn has no proposed change for '{wanted}'.")

    def _check_acceptable(self, root: Path, change: dict) -> Path:
        path, _rel = self._safe_path(root, change["path"])
        original = change.get("original_content")
        if original is None:
            if path.exists():
                raise CodingError(
                    f"{change['path']} was created on disk after this "
                    "proposal, so accepting would overwrite it. "
                    "Review the file, then run the task again.")
        else:
            if not path.exists():
                raise CodingError(
                    f"{change['path']} was deleted on disk after this "
                    "proposal, so it cannot be accepted as-is.")
            current = self._read_text_file(path, change["path"])["content"]
            if current != original:
                raise CodingError(
                    f"{change['path']} changed on disk after this "
                    "proposal, so accepting would overwrite newer "
                    "edits. Run the task again to get a fresh diff.")
        return path

    def accept_file(self, turn_id: str, path) -> dict:
        """Write one proposed file; original stays backed up in turn."""
        with self._lock:
            turns, turn = self._require_turn(turn_id)
            change = self._find_change(turn, path)
            if change["status"] == "accepted":
                return turn
            if change["status"] == "rejected":
                raise CodingError(
                    f"{change['path']} was rejected in this turn. Run "
                    "the task again if you want it back.")
            root = self._project_root(turn["project"])
            target = self._check_acceptable(root, change)
            self._write_text_file(target, change["path"],
                                  change["proposed_content"])
            change["status"] = "accepted"
            change["accepted_at"] = _now_iso()
            return self._save_turn(turns, turn)

    def reject_file(self, turn_id: str, path) -> dict:
        """Mark one proposed file rejected; nothing is written."""
        with self._lock:
            turns, turn = self._require_turn(turn_id)
            change = self._find_change(turn, path)
            if change["status"] == "accepted":
                raise CodingError(
                    f"{change['path']} is already written. Undo the "
                    "turn to take it back.")
            change["status"] = "rejected"
            return self._save_turn(turns, turn)

    def accept_all(self, turn_id: str) -> dict:
        """Write every pending/undone file (all checked first)."""
        with self._lock:
            turns, turn = self._require_turn(turn_id)
            root = self._project_root(turn["project"])
            todo = [c for c in turn["changes"]
                    if c["status"] in ("pending", "undone")]
            targets = [(c, self._check_acceptable(root, c)) for c in todo]
            for change, target in targets:
                self._write_text_file(target, change["path"],
                                      change["proposed_content"])
                change["status"] = "accepted"
                change["accepted_at"] = _now_iso()
            return self._save_turn(turns, turn)

    def reject_all(self, turn_id: str) -> dict:
        """Reject every not-yet-accepted file in the turn."""
        with self._lock:
            turns, turn = self._require_turn(turn_id)
            for change in turn["changes"]:
                if change["status"] in ("pending", "undone"):
                    change["status"] = "rejected"
            return self._save_turn(turns, turn)

    def undo_turn(self, turn_id: str) -> dict:
        """Restore backups / delete created files for accepted changes."""
        with self._lock:
            turns, turn = self._require_turn(turn_id)
            root = self._project_root(turn["project"])
            accepted = [c for c in turn["changes"]
                        if c["status"] == "accepted"]
            if not accepted:
                raise CodingError(
                    "Nothing from this turn has been accepted yet, so "
                    "there is nothing to undo.")
            # Check everything before touching anything.
            plan = []
            for change in accepted:
                path, _rel = self._safe_path(root, change["path"])
                if not path.exists():
                    raise CodingError(
                        f"{change['path']} is missing on disk, so undo "
                        "cannot verify it. Nothing was changed.")
                current = self._read_text_file(
                    path, change["path"])["content"]
                if current != change["proposed_content"]:
                    raise CodingError(
                        f"{change['path']} was edited after accepting, "
                        "so undo would lose those edits. Nothing was "
                        "changed.")
                plan.append((change, path))
            for change, path in plan:
                if change.get("original_content") is None:
                    path.unlink()
                else:
                    self._write_text_file(path, change["path"],
                                          change["original_content"])
                change["status"] = "undone"
                change["undone_at"] = _now_iso()
            return self._save_turn(turns, turn)

    # --------------------------------------------------------- commands
    def run_command(self, project, command, approved: bool = False,
                    timeout: int = DEFAULT_COMMAND_TIMEOUT) -> dict:
        """Run one command in the project folder, approval required.

        No shell: the command is split into argv (or pass a list).
        Shell operators are refused so what runs is exactly what the
        user approved.
        """
        root = self._project_root(project)
        if approved is not True:
            raise CodingError(
                "Commands only run after you approve them. Review the "
                "command, then approve it to run.")
        if isinstance(command, (list, tuple)):
            argv = [str(a) for a in command if str(a) != ""]
            display = " ".join(shlex.quote(a) for a in argv)
        else:
            display = str(command or "").strip()
            if re.search(r"(&&|\|\||[;|<>`])|\$\(", display):
                raise CodingError(
                    "Run one plain command at a time: shell operators "
                    "like &&, ;, | and > are not supported here.")
            try:
                argv = shlex.split(display, posix=(os.name != "nt"))
            except ValueError:
                raise CodingError(
                    "That command has unbalanced quotes, so it cannot "
                    "be read safely.")
        if not argv:
            raise CodingError("Write a command to run first.")
        self._check_destructive(root, argv)
        timeout = max(1, min(int(timeout or DEFAULT_COMMAND_TIMEOUT),
                             MAX_COMMAND_TIMEOUT))
        started = time.monotonic()
        try:
            proc = subprocess.run(
                argv, cwd=str(root), shell=False, timeout=timeout,
                capture_output=True, text=True, errors="replace")
            returncode, stdout, stderr, timed_out = (
                proc.returncode, proc.stdout or "", proc.stderr or "",
                False)
        except subprocess.TimeoutExpired as e:
            returncode, timed_out = None, True
            stdout = (e.stdout.decode("utf-8", "replace")
                      if isinstance(e.stdout, bytes) else e.stdout or "")
            stderr = (e.stderr.decode("utf-8", "replace")
                      if isinstance(e.stderr, bytes) else e.stderr or "")
        except FileNotFoundError:
            raise CodingError(
                f"'{argv[0]}' is not installed or not on the PATH, "
                "so the command could not start.")
        except OSError as e:
            raise CodingError(f"The command could not start: {e}")
        truncated = (len(stdout) > MAX_OUTPUT_CHARS
                     or len(stderr) > MAX_OUTPUT_CHARS)
        return {
            "command": display,
            "argv": argv,
            "cwd": str(root),
            "returncode": returncode,
            "stdout": stdout[:MAX_OUTPUT_CHARS],
            "stderr": stderr[:MAX_OUTPUT_CHARS],
            "output": (stdout + stderr)[:MAX_OUTPUT_CHARS],
            "truncated": truncated,
            "timed_out": timed_out,
            "duration_s": round(time.monotonic() - started, 3),
        }

    @staticmethod
    def _check_destructive(root: Path, argv: list[str]) -> None:
        program = Path(argv[0]).name.lower()
        program = re.sub(r"\.(exe|bat|cmd|com)$", "", program)
        if program in _BLOCKED_PROGRAMS or program.startswith("mkfs"):
            raise CodingError(
                f"'{argv[0]}' is blocked: it can wipe disks or shut "
                "the machine down, and LocalBotz will not run it.")
        if program == "dd" and any(a.startswith("of=/dev/")
                                   for a in argv[1:]):
            raise CodingError(
                "Writing straight to a disk device with dd is blocked.")
        if program in ("rm", "rmdir", "del", "erase"):
            flags = "".join(a[1:] for a in argv[1:]
                            if a.startswith("-") and not a.startswith("--"))
            long_flags = [a for a in argv[1:] if a.startswith("--")]
            recursive = "r" in flags or "R" in flags \
                or "--recursive" in long_flags
            targets = [a for a in argv[1:] if not a.startswith("-")]
            for target in targets:
                cleaned = target.rstrip("/*")
                if target in ("/", "/*", "~", "~/", "*", ".", "..") \
                        or cleaned in ("", "~"):
                    raise CodingError(
                        "That delete targets everything, so it is "
                        "blocked.")
                if recursive:
                    resolved = (root / target).resolve() \
                        if not Path(target).expanduser().is_absolute() \
                        else Path(target).expanduser().resolve()
                    if resolved == root or resolved in root.parents \
                            or resolved == Path.home().resolve():
                        raise CodingError(
                            "Deleting the project folder itself (or a "
                            "folder containing it) is blocked. Delete "
                            "a subfolder inside the project instead.")

    # -------------------------------------------------------------- git
    def _git(self, root: Path, args: list[str],
             timeout: int = 60) -> str:
        env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
        try:
            proc = subprocess.run(
                ["git", "-C", str(root), *args], shell=False,
                timeout=timeout, capture_output=True, text=True,
                errors="replace", env=env)
        except FileNotFoundError:
            raise CodingError(
                "Git is not installed on this computer, so git "
                "features cannot run.")
        except subprocess.TimeoutExpired:
            raise CodingError("Git took too long and was stopped.")
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout or "").strip()
            raise CodingError(
                f"Git could not do that: {detail[:500]}"
                if detail else "Git could not do that.")
        return proc.stdout or ""

    def _git_root(self, project) -> Path:
        root = self._project_root(project)
        try:
            top = self._git(root, ["rev-parse", "--show-toplevel"]).strip()
        except CodingError:
            raise CodingError(
                f"{root.name} is not a git repository yet. Run "
                "'git init' there (with approval) to use git "
                "features.")
        return Path(top).resolve()

    def git_status(self, project) -> dict:
        """Branch + changed files from ``git status --porcelain``."""
        root = self._git_root(project)
        branch = self._git(root, ["branch", "--show-current"]).strip()
        if not branch:
            head = self._git(root, ["rev-parse", "--short", "HEAD"]
                             ).strip()
            branch = f"(detached at {head})" if head else ""
        changed = []
        for line in self._git(root, ["status", "--porcelain=v1"]
                              ).splitlines():
            if len(line) < 4:
                continue
            index_status, worktree_status = line[0], line[1]
            path = line[3:].strip().strip('"')
            if " -> " in path:
                path = path.split(" -> ", 1)[1]
            changed.append({
                "path": path,
                "index_status": index_status,
                "worktree_status": worktree_status,
                "status": (index_status + worktree_status).strip()
                          or "modified",
                "untracked": index_status == "?" and worktree_status == "?",
            })
        return {"project": str(root), "is_git": True, "branch": branch,
                "changed": changed, "clean": not changed}

    def git_diff(self, project, path=None) -> dict:
        """Diff of the working tree against HEAD (untracked excluded)."""
        root = self._git_root(project)
        args = ["diff", "HEAD", "--"]
        rel = None
        if path:
            _abs, rel = self._safe_path(root, path)
            args.append(rel)
        try:
            diff = self._git(root, args)
        except CodingError:
            # No commits yet: HEAD does not exist.
            diff = self._git(root, ["diff", "--"] + ([rel] if rel else []))
            diff += self._git(root, ["diff", "--cached", "--"]
                              + ([rel] if rel else []))
        truncated = len(diff) > MAX_OUTPUT_CHARS
        return {"project": str(root), "path": rel,
                "diff": diff[:MAX_OUTPUT_CHARS], "truncated": truncated,
                "note": "Untracked (new) files are not in this diff."}

    def git_commit(self, project, message, paths=None,
                   approved: bool = False) -> dict:
        """Stage selected paths (or all) and commit, approval required."""
        root = self._git_root(project)
        if approved is not True:
            raise CodingError(
                "Commits only happen after you approve them. Review "
                "the changes, then approve the commit.")
        message = str(message or "").strip()
        if not message:
            raise CodingError("Write a commit message first.")
        if paths:
            rels = [self._safe_path(root, p)[1] for p in paths]
            self._git(root, ["add", "--", *rels])
        else:
            self._git(root, ["add", "-A"])
        staged = self._git(root, ["diff", "--cached", "--name-only"]
                           ).strip()
        if not staged:
            raise CodingError(
                "There is nothing staged to commit. Make a change "
                "first, or check the selected files.")
        try:
            output = self._git(root, ["commit", "-m", message])
        except CodingError as e:
            if "user.name" in str(e) or "user.email" in str(e) \
                    or "identity" in str(e).lower():
                raise CodingError(
                    "Git does not know your name/email yet. Set them "
                    "once with: git config --global user.name "
                    "\"Your Name\" and git config --global user.email "
                    "\"you@example.com\".")
            raise
        commit = self._git(root, ["rev-parse", "--short", "HEAD"]).strip()
        status = self.git_status(root)
        return {"project": str(root), "commit": commit,
                "message": message, "branch": status["branch"],
                "files": staged.splitlines(), "output": output.strip()}

    # -------------------------------------------------------- worktrees
    @staticmethod
    def _worktree_name(name) -> str:
        cleaned = str(name or "").strip()
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._\-]{0,63}", cleaned) \
                or ".." in cleaned:
            raise CodingError(
                "Worktree names can use letters, numbers, dots, "
                "underscores and dashes (64 characters at most).")
        return cleaned

    def _worktree_entries(self, root: Path) -> list[dict]:
        raw = self._git(root, ["worktree", "list", "--porcelain"])
        entries, current = [], {}
        for line in raw.splitlines() + [""]:
            if not line.strip():
                if current.get("path"):
                    entries.append(current)
                current = {}
                continue
            key, _, value = line.partition(" ")
            if key == "worktree":
                current["path"] = value.strip()
            elif key == "HEAD":
                current["head"] = value.strip()
            elif key == "branch":
                current["branch"] = value.strip().removeprefix(
                    "refs/heads/")
            elif key in ("bare", "detached", "locked", "prunable"):
                current[key] = value.strip() or True
        result = []
        for entry in entries:
            branch = entry.get("branch", "")
            is_agent = branch.startswith("localbotz/")
            result.append({
                "path": entry.get("path", ""),
                "branch": branch,
                "head": (entry.get("head") or "")[:12],
                "name": branch.removeprefix("localbotz/")
                        if is_agent else "",
                "is_main": Path(entry.get("path", "")).resolve() == root
                           if entry.get("path") else False,
                "is_agent_worktree": is_agent,
            })
        return result

    def list_worktrees(self, project,
                       include_main: bool = False) -> list[dict]:
        """Parallel-agent worktrees for a project (main on request)."""
        root = self._git_root(project)
        entries = self._worktree_entries(root)
        if include_main:
            return entries
        return [e for e in entries if e["is_agent_worktree"]]

    def create_worktree(self, project, name) -> dict:
        """Create ``.localbotz-worktrees/<name>`` beside the project.

        Branch ``localbotz/<name>``. At most 4 agent worktrees per
        project (the UI should guide people to 2-4 parallel agents).
        Reuses the branch if a previous worktree of that name was
        removed, so work on the branch is never lost.
        """
        root = self._git_root(project)
        name = self._worktree_name(name)
        existing = self.list_worktrees(root)
        if any(e["name"] == name for e in existing):
            raise CodingError(
                f"A worktree named '{name}' already exists for this "
                "project.")
        if len(existing) >= MAX_WORKTREES:
            raise CodingError(
                f"This project already has {MAX_WORKTREES} agent "
                "worktrees, which is the limit. Remove or merge one "
                "before starting another agent.")
        target = root.parent / ".localbotz-worktrees" / name
        if target.exists():
            raise CodingError(
                f"The folder {target} already exists. Remove it or "
                "pick another worktree name.")
        branch = f"localbotz/{name}"
        branch_exists = True
        try:
            self._git(root, ["rev-parse", "--verify", "--quiet",
                             f"refs/heads/{branch}"])
        except CodingError:
            branch_exists = False
        target.parent.mkdir(parents=True, exist_ok=True)
        if branch_exists:
            self._git(root, ["worktree", "add", str(target), branch])
        else:
            self._git(root, ["worktree", "add", "-b", branch,
                             str(target), "HEAD"])
        return {"name": name, "path": str(target.resolve()),
                "branch": branch, "project": str(root),
                "reused_branch": branch_exists}

    def _find_worktree(self, root: Path, name: str) -> dict:
        for entry in self.list_worktrees(root):
            if entry["name"] == name:
                return entry
        raise CodingError(
            f"There is no agent worktree named '{name}' for this "
            "project.")

    def remove_worktree(self, project, name,
                        force: bool = False) -> dict:
        """Remove a worktree folder; its branch is kept for merging."""
        root = self._git_root(project)
        name = self._worktree_name(name)
        entry = self._find_worktree(root, name)
        args = ["worktree", "remove"]
        if force:
            args.append("--force")
        args.append(entry["path"])
        try:
            self._git(root, args)
        except CodingError as e:
            if not force and ("modified" in str(e)
                              or "untracked" in str(e)):
                raise CodingError(
                    f"Worktree '{name}' has uncommitted changes. "
                    "Commit them, or remove with force to throw them "
                    "away.")
            raise
        return {"name": name, "path": entry["path"],
                "branch": entry["branch"], "branch_kept": True,
                "removed": True}

    def compare_worktrees(self, project) -> list[dict]:
        """Diff stat per agent worktree against its merge base."""
        root = self._git_root(project)
        compared = []
        for entry in self.list_worktrees(root):
            wt = Path(entry["path"])
            try:
                base = self._git(root, ["merge-base", "HEAD",
                                        entry["branch"]]).strip()
            except CodingError:
                base = entry["branch"]
            stat = self._git(wt, ["diff", "--stat", base]).strip() \
                if wt.exists() else ""
            files, additions, deletions = [], 0, 0
            if wt.exists():
                for line in self._git(wt, ["diff", "--numstat", base]
                                      ).splitlines():
                    parts = line.split("\t")
                    if len(parts) < 3:
                        continue
                    add = int(parts[0]) if parts[0].isdigit() else 0
                    delete = int(parts[1]) if parts[1].isdigit() else 0
                    additions += add
                    deletions += delete
                    files.append({"path": parts[2], "additions": add,
                                  "deletions": delete})
            untracked = []
            if wt.exists():
                for line in self._git(wt, ["status", "--porcelain=v1"]
                                      ).splitlines():
                    if line.startswith("?? "):
                        untracked.append(line[3:].strip().strip('"'))
            compared.append({
                **entry,
                "base": base[:12],
                "stat": stat,
                "files": files,
                "untracked": untracked,
                "additions": additions,
                "deletions": deletions,
                "changed_files": len(files) + len(untracked),
            })
        return compared

    def merge_worktree(self, project, name,
                       approved: bool = False) -> dict:
        """Merge ``localbotz/<name>`` into the project's branch."""
        root = self._git_root(project)
        name = self._worktree_name(name)
        if approved is not True:
            raise CodingError(
                "Merging only happens after you approve it. Compare "
                "the worktree diff first, then approve the merge.")
        entry = self._find_worktree(root, name)
        status = self.git_status(root)
        if not status["clean"]:
            raise CodingError(
                "The main project folder has uncommitted changes. "
                "Commit or stash them before merging, so nothing is "
                "mixed up.")
        wt_dirty = []
        wt = Path(entry["path"])
        if wt.exists():
            wt_dirty = [line[3:] for line in self._git(
                wt, ["status", "--porcelain=v1"]).splitlines()
                if len(line) > 3]
        try:
            output = self._git(
                root, ["merge", "--no-ff", entry["branch"],
                       "-m", f"Merge agent worktree {name} "
                             f"({entry['branch']})"])
        except CodingError as e:
            try:
                self._git(root, ["merge", "--abort"])
            except CodingError:
                pass
            raise CodingError(
                f"Merging '{name}' hit a conflict, so the merge was "
                "undone and nothing changed. Resolve it by hand in "
                f"the worktree, or ask an agent to. ({str(e)[:300]})")
        return {
            "name": name, "branch": entry["branch"],
            "into_branch": status["branch"],
            "commit": self._git(root, ["rev-parse", "--short", "HEAD"]
                                ).strip(),
            "output": output.strip(),
            "uncommitted_in_worktree": wt_dirty,
            "note": ("Uncommitted files in the worktree are not "
                     "merged; commit them there first if you want "
                     "them." if wt_dirty else ""),
        }

    # ------------------------------------------------------- app builder
    def _apps(self) -> list[dict]:
        data = self._read_json("apps.json", [])
        return data if isinstance(data, list) else []

    def _app_dir(self, slug: str) -> Path:
        return self.data_dir / "appbuilder" / slug

    def generate_app(self, name, description: str = "",
                     template: str = "static", model: str | None = None,
                     use_model: bool = True,
                     design_brief: str = "") -> dict:
        """Create an app project under ``data_dir/appbuilder/<slug>``.

        If a model is available (and ``use_model``), the model is
        asked for JSON files; otherwise — or if its reply is unusable
        — a deterministic template incorporating the description is
        generated. ``generated_by`` honestly says "model" or
        "template".
        """
        name = str(name or "").strip()[:80]
        if not name:
            raise CodingError("Give the app a name first.")
        description = str(description or "").strip()[:2000]
        brief = str(design_brief or "").strip()[:8000]
        if brief:
            description = (description + "\n\n" + brief)[:10000]
        template = str(template or "static").strip().lower()
        if template not in APP_TEMPLATES:
            raise CodingError("Template must be 'static' or 'react'.")
        base_slug = slugify(name)
        slug, suffix = base_slug, 2
        while self._app_dir(slug).exists():
            slug = f"{base_slug}-{suffix}"
            suffix += 1
        app_dir = self._app_dir(slug)

        files = None
        generated_by, used_model, model_note = "template", "", ""
        if use_model and self._has_model():
            used_model = str(model or "hub-fast")
            try:
                result = self._chat(used_model, [
                    {"role": "system", "content":
                     "You are the LocalBotz App Builder. Reply with "
                     "ONLY a JSON object: {\"files\": [{\"path\": "
                     "\"relative/path\", \"content\": \"full file "
                     "content\"}]}. Build a small, complete, working "
                     f"{template} app"
                     + (" (React + Vite, src/App.jsx entry)."
                        if template == "react" else
                        " (plain HTML/CSS/JS, index.html entry).")
                     + " No external CDNs, no placeholder lorem ipsum."},
                    {"role": "user", "content":
                     f"App name: {name}\nDescription: "
                     f"{description or name}"},
                ])
                parsed = _extract_json(result["text"])
                candidate = self._validate_app_files(
                    (parsed or {}).get("files"))
                if candidate and any(p == "index.html"
                                     for p, _c in candidate):
                    files, generated_by = candidate, "model"
                    used_model = result["model"]
                else:
                    model_note = ("The model reply did not contain a "
                                  "usable app, so the built-in template "
                                  "was used instead.")
            except CodingError as e:
                model_note = (f"The model could not generate the app "
                              f"({e}), so the built-in template was "
                              "used instead.")
        if files is None:
            files = self._template_files(name, description, template)
            used_model = ""

        app_dir.mkdir(parents=True, exist_ok=True)
        for rel, content in files:
            target, clean_rel = self._safe_path(app_dir.resolve(), rel)
            self._write_text_file(target, clean_rel, content)
        record = {
            "id": slug,
            "slug": slug,
            "name": name,
            "description": description,
            "template": template,
            "path": str(app_dir.resolve()),
            "generated_by": generated_by,
            "model": used_model,
            "note": model_note,
            "files": [rel for rel, _c in files],
            "created_at": _now_iso(),
            "updated_at": _now_iso(),
        }
        with self._lock:
            apps = self._apps()
            apps.append(record)
            self._write_json("apps.json", apps)
        return record

    def _validate_app_files(self, files_in):
        if not isinstance(files_in, list) or not files_in:
            return None
        if len(files_in) > MAX_PROPOSED_FILES:
            return None
        files, seen = [], set()
        for raw in files_in:
            if not isinstance(raw, dict) \
                    or not isinstance(raw.get("content"), str) \
                    or len(raw["content"]) > MAX_PROPOSED_CHARS:
                return None
            try:
                _abs, rel = self._safe_path(
                    (self.data_dir / "appbuilder").resolve(),
                    raw.get("path"))
            except CodingError:
                return None
            if rel in seen:
                return None
            seen.add(rel)
            files.append((rel, raw["content"]))
        return files

    @staticmethod
    def _template_files(name: str, description: str,
                        template: str) -> list[tuple[str, str]]:
        desc = description or f"A small app called {name}."
        readme = (
            f"# {name}\n\n{desc}\n\n"
            "Generated by the LocalBotz App Builder built-in template "
            "(no model was used). Edit the files, export the zip, and "
            "follow the deploy guide for GitHub Pages, Netlify, "
            "Vercel or your own VPS. LocalBotz does not host apps.\n")
        if template == "react":
            jsx_desc = desc.replace("{", "{{").replace("}", "}}")
            return [
                ("package.json", json.dumps({
                    "name": slugify(name), "private": True,
                    "version": "0.1.0", "type": "module",
                    "scripts": {"dev": "vite", "build": "vite build",
                                "preview": "vite preview"},
                    "dependencies": {"react": "^18.3.1",
                                     "react-dom": "^18.3.1"},
                    "devDependencies": {
                        "@vitejs/plugin-react": "^4.3.1",
                        "vite": "^5.4.0"},
                }, indent=2) + "\n"),
                ("vite.config.js",
                 "import { defineConfig } from 'vite';\n"
                 "import react from '@vitejs/plugin-react';\n\n"
                 "export default defineConfig({\n"
                 "  plugins: [react()],\n});\n"),
                ("index.html",
                 "<!doctype html>\n<html lang=\"en\">\n<head>\n"
                 "  <meta charset=\"UTF-8\" />\n"
                 "  <meta name=\"viewport\" content=\"width=device-width, "
                 "initial-scale=1.0\" />\n"
                 f"  <title>{html.escape(name)}</title>\n</head>\n"
                 "<body>\n  <div id=\"root\"></div>\n"
                 "  <script type=\"module\" src=\"/src/main.jsx\">"
                 "</script>\n</body>\n</html>\n"),
                ("src/main.jsx",
                 "import React from 'react';\n"
                 "import { createRoot } from 'react-dom/client';\n"
                 "import App from './App.jsx';\n"
                 "import './styles.css';\n\n"
                 "createRoot(document.getElementById('root'))"
                 ".render(<App />);\n"),
                ("src/App.jsx",
                 "export default function App() {\n"
                 "  return (\n    <main className=\"app\">\n"
                 f"      <h1>{html.escape(name)}</h1>\n"
                 f"      <p>{html.escape(jsx_desc)}</p>\n"
                 "      <p>Edit src/App.jsx to make it yours.</p>\n"
                 "    </main>\n  );\n}\n"),
                ("src/styles.css",
                 "body { font-family: system-ui, sans-serif; "
                 "margin: 0; }\n"
                 ".app { max-width: 720px; margin: 0 auto; "
                 "padding: 48px 20px; }\n"),
                ("README.md", readme +
                 "\nRun locally: `npm install`, then `npm run dev`. "
                 "Build for hosting: `npm run build` (output in "
                 "`dist/`).\n"),
            ]
        return [
            ("index.html",
             "<!doctype html>\n<html lang=\"en\">\n<head>\n"
             "  <meta charset=\"UTF-8\" />\n"
             "  <meta name=\"viewport\" content=\"width=device-width, "
             "initial-scale=1.0\" />\n"
             f"  <title>{html.escape(name)}</title>\n"
             "  <link rel=\"stylesheet\" href=\"styles.css\" />\n"
             "</head>\n<body>\n  <main class=\"app\">\n"
             f"    <h1>{html.escape(name)}</h1>\n"
             f"    <p>{html.escape(desc)}</p>\n"
             "    <button id=\"counter\" type=\"button\">"
             "Clicked 0 times</button>\n"
             "  </main>\n  <script src=\"app.js\"></script>\n"
             "</body>\n</html>\n"),
            ("styles.css",
             "body { font-family: system-ui, sans-serif; margin: 0; }\n"
             ".app { max-width: 720px; margin: 0 auto; "
             "padding: 48px 20px; }\n"
             "button { padding: 10px 18px; border-radius: 8px; "
             "cursor: pointer; }\n"),
            ("app.js",
             "// " + name.replace("\n", " ") + "\n"
             "let count = 0;\n"
             "const button = document.getElementById('counter');\n"
             "button.addEventListener('click', () => {\n"
             "  count += 1;\n"
             "  button.textContent = `Clicked ${count} "
             "${count === 1 ? 'time' : 'times'}`;\n});\n"),
            ("README.md", readme +
             "\nOpen `index.html` in a browser, or serve the folder "
             "with any static host.\n"),
        ]

    def _require_app(self, slug) -> tuple[dict, Path]:
        slug = slugify(str(slug or ""), fallback="")
        for record in self._apps():
            if record.get("slug") == slug:
                app_dir = self._app_dir(slug)
                if not app_dir.is_dir():
                    raise CodingError(
                        "That app's folder is missing on disk.")
                return record, app_dir.resolve()
        raise CodingError("That app project no longer exists.")

    def list_apps(self) -> list[dict]:
        """App project records, newest first, files refreshed."""
        apps = []
        for record in reversed(self._apps()):
            app_dir = self._app_dir(record.get("slug", ""))
            refreshed = dict(record)
            if app_dir.is_dir():
                refreshed["files"] = sorted(
                    p.relative_to(app_dir).as_posix()
                    for p in self._walk_files(app_dir))
            apps.append(refreshed)
        return apps

    def get_app(self, slug) -> dict:
        record, app_dir = self._require_app(slug)
        result = dict(record)
        result["files"] = sorted(
            p.relative_to(app_dir).as_posix()
            for p in self._walk_files(app_dir))
        return result

    def app_files(self, slug) -> list[dict]:
        """File list for one app: path, language, size."""
        _record, app_dir = self._require_app(slug)
        files = []
        for path in sorted(self._walk_files(app_dir)):
            rel = path.relative_to(app_dir).as_posix()
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
            files.append({"path": rel,
                          "language": language_for_path(rel),
                          "size": size})
        return files

    def read_app_file(self, slug, rel_path) -> dict:
        _record, app_dir = self._require_app(slug)
        path, rel = self._safe_path(app_dir, rel_path)
        return self._read_text_file(path, rel)

    def write_app_file(self, slug, rel_path, content) -> dict:
        record, app_dir = self._require_app(slug)
        path, rel = self._safe_path(app_dir, rel_path)
        result = self._write_text_file(path, rel, content)
        with self._lock:
            apps = self._apps()
            for item in apps:
                if item.get("slug") == record.get("slug"):
                    item["updated_at"] = _now_iso()
            self._write_json("apps.json", apps)
        return result

    def export_app_zip(self, slug) -> dict:
        """Zip the app into ``data_dir/exports/<slug>.zip``."""
        record, app_dir = self._require_app(slug)
        exports = self.data_dir / "exports"
        exports.mkdir(parents=True, exist_ok=True)
        zip_path = exports / f"{record['slug']}.zip"
        names = []
        with zipfile.ZipFile(zip_path, "w",
                             zipfile.ZIP_DEFLATED) as archive:
            for path in sorted(self._walk_files(app_dir)):
                rel = path.relative_to(app_dir).as_posix()
                archive.write(path, rel)
                names.append(rel)
        return {"slug": record["slug"], "path": str(zip_path.resolve()),
                "filename": zip_path.name,
                "size": zip_path.stat().st_size, "files": names}

    def deploy_guides(self, template: str = "static") -> dict:
        return deploy_guides(template)

    # ---------------------------------------------------- custom agents
    def validate_agent_def(self, defn) -> dict:
        return validate_agent_def(defn)

    def _agents(self) -> list[dict]:
        data = self._read_json("agents.json", [])
        return data if isinstance(data, list) else []

    def save_custom_agent(self, defn) -> dict:
        """Create or replace (by name) a custom agent definition."""
        cleaned = validate_agent_def(defn)
        with self._lock:
            agents = self._agents()
            existing = next(
                (a for a in agents
                 if str(a.get("name", "")).lower()
                 == cleaned["name"].lower()), None)
            now = _now_iso()
            record = {**cleaned,
                      "created_at": (existing or {}).get("created_at")
                      or now,
                      "updated_at": now}
            if existing:
                agents[agents.index(existing)] = record
            else:
                agents.append(record)
            self._write_json("agents.json", agents)
            return record

    # Friendly alias for route wiring.
    create_custom_agent = save_custom_agent

    def list_custom_agents(self) -> list[dict]:
        return self._agents()

    def get_custom_agent(self, name) -> dict | None:
        wanted = str(name or "").strip().lower()
        for agent in self._agents():
            if str(agent.get("name", "")).lower() == wanted:
                return agent
        return None

    def delete_custom_agent(self, name) -> bool:
        wanted = str(name or "").strip().lower()
        with self._lock:
            agents = self._agents()
            kept = [a for a in agents
                    if str(a.get("name", "")).lower() != wanted]
            if len(kept) == len(agents):
                return False
            self._write_json("agents.json", kept)
            return True

    def run_custom_agent(self, name, input_text: str = "", **kwargs) -> dict:
        """Run a saved custom agent once via the chat route.

        Declared tools are named in the prompt; this runner does not
        execute tools itself (tool execution stays behind the app's
        normal approval flow).
        """
        if not input_text and "input" in kwargs:
            input_text = kwargs["input"]
        agent = self.get_custom_agent(name)
        if agent is None:
            raise CodingError(
                f"There is no custom agent named '{name}'. Save it "
                "first, then run it.")
        input_text = str(input_text or "").strip()
        if not input_text:
            raise CodingError(
                f"Give agent '{agent['name']}' some input to work on.")
        tools_note = ""
        if agent.get("tools"):
            tools_note = (
                "\n\nTools declared for this agent: "
                + ", ".join(agent["tools"])
                + ". They are not executed automatically in this run; "
                "say when you would use one.")
        result = self._chat(agent["model"], [
            {"role": "system",
             "content": agent["prompt"] + tools_note},
            {"role": "user", "content": input_text[:20000]},
        ])
        return {
            "agent": agent["name"],
            "model": result["model"],
            "provider": result["provider"],
            "text": result["text"],
            "tokens": result["tokens"],
            "cost_usd": result["cost_usd"],
            "tools_declared": list(agent.get("tools") or []),
            "ts": _now_iso(),
        }
