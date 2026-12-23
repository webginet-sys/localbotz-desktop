"""Coding guidelines — injection, project instructions, diff check.

Original Webginet Team wording of four principles (think before
coding, simplicity first, surgical changes, goal-driven execution),
inspired by Andrej Karpathy's public MIT-licensed notes; the skill
in localbotz-skills carries the full text and credit.

- Enabled by default for the Coding Agent and Engineering AI
  Employees (each with its own toggle).
- Project instructions generator: create/append AGENTS.md,
  CLAUDE.md and .cursor/rules/coding-guidelines.mdc in an opened
  project, with a project-specific section detected from the repo
  (language, test command). Preview diff + explicit approval;
  existing content is preserved — only the marked LocalBotz
  section is added or refreshed, never a silent overwrite.
- Diff checker: warns on unrelated file changes, large diffs and
  dead-code removal that was not requested.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import re
from pathlib import Path

GUIDELINES_TEXT = """## Coding guidelines
1. Think before coding: state assumptions, surface tradeoffs, and
   ask when genuinely ambiguous instead of guessing silently.
   Match the existing code's conventions.
2. Simplicity first: the minimum code that solves the stated
   problem. No speculative features, knobs or abstractions.
3. Surgical changes: touch only what the request needs; every
   changed line traces to the task. Do not refactor, reformat or
   remove unrelated code — suggest it instead.
4. Goal-driven execution: restate the goal as verifiable checks
   (a failing test first where practical), run the real test
   command, and loop until the checks pass. Say plainly what is
   unverified.
Tradeoff: caution over speed on non-trivial work; for trivial
fixes, use judgment and keep it light."""

SECTION_START = "<!-- localbotz:coding-guidelines:start -->"
SECTION_END = "<!-- localbotz:coding-guidelines:end -->"
TARGETS = {
    "agents": "AGENTS.md",
    "claude": "CLAUDE.md",
    "cursor": ".cursor/rules/coding-guidelines.mdc",
}
_LARGE_FILES = 8
_LARGE_LINES = 600
_DEAD_CODE_WORDS = ("dead code", "unused", "cleanup", "clean up",
                    "remove old", "delete old", "refactor")


class GuidelinesError(ValueError):
    pass


def detect_project(root) -> dict:
    """Language / framework / test + build commands from repo files."""
    root = Path(root)
    languages, test_command, build_command = [], "", ""
    markers = [
        ("package.json", "JavaScript/TypeScript"),
        ("pyproject.toml", "Python"), ("requirements.txt", "Python"),
        ("setup.py", "Python"), ("Cargo.toml", "Rust"),
        ("go.mod", "Go"), ("pom.xml", "Java"),
        ("build.gradle", "Java/Kotlin"), ("composer.json", "PHP"),
        ("Gemfile", "Ruby"), ("*.csproj", "C#"),
        ("pubspec.yaml", "Dart/Flutter"),
    ]
    for marker, language in markers:
        found = list(root.glob(marker)) if "*" in marker else \
            [root / marker] if (root / marker).is_file() else []
        if found and language not in languages:
            languages.append(language)
    package = root / "package.json"
    if package.is_file():
        try:
            scripts = (json.loads(package.read_text(
                encoding="utf-8")).get("scripts") or {})
        except (OSError, ValueError):
            scripts = {}
        if scripts.get("test"):
            test_command = "npm test"
        if scripts.get("build"):
            build_command = "npm run build"
    if not test_command:
        if (root / "pytest.ini").is_file() or \
                (root / "tests").is_dir() and \
                "Python" in languages:
            test_command = "python -m pytest"
        elif (root / "Cargo.toml").is_file():
            test_command = "cargo test"
            build_command = build_command or "cargo build"
        elif (root / "go.mod").is_file():
            test_command = "go test ./..."
            build_command = build_command or "go build ./..."
        elif (root / "pom.xml").is_file():
            test_command = "mvn test"
        elif (root / "Makefile").is_file():
            makefile = (root / "Makefile").read_text(
                encoding="utf-8", errors="replace")
            if re.search(r"(?m)^test\s*:", makefile):
                test_command = "make test"
            if re.search(r"(?m)^build\s*:", makefile):
                build_command = build_command or "make build"
    has_git = (root / ".git").exists()
    return {"name": root.name, "languages": languages,
            "test_command": test_command,
            "build_command": build_command, "is_git": has_git}


def _section(detected: dict, target: str) -> str:
    lines = [SECTION_START, ""]
    if target == "cursor":
        lines += ["---",
                  "description: Coding guidelines for this project",
                  "alwaysApply: true", "---", ""]
    lines += [f"# Project instructions — {detected['name']}", ""]
    if detected["languages"]:
        lines.append("- Language: "
                     + ", ".join(detected["languages"]))
    if detected["test_command"]:
        lines.append(f"- Test command: `{detected['test_command']}`"
                     " — run it and read the output before "
                     "calling work done.")
    if detected["build_command"]:
        lines.append(f"- Build command: "
                     f"`{detected['build_command']}`")
    if detected["is_git"]:
        lines.append("- Version control: git — keep diffs small "
                     "and reviewable, one concern per commit.")
    lines += ["", GUIDELINES_TEXT, "",
              "_Section maintained by LocalBotz (Webginet Team). "
              "Edit outside the markers freely; regenerating "
              "refreshes only this section._", "", SECTION_END, ""]
    return "\n".join(lines)


def _merge(existing: str, section: str) -> tuple[str, str]:
    """(new_content, action) preserving everything outside markers."""
    if not existing.strip():
        return section, "create"
    start = existing.find(SECTION_START)
    end = existing.find(SECTION_END)
    if start != -1 and end != -1 and end > start:
        end += len(SECTION_END)
        merged = existing[:start] + section.rstrip("\n") \
            + existing[end:]
        if not merged.endswith("\n"):
            merged += "\n"
        return merged, "refresh-section"
    merged = existing.rstrip("\n") + "\n\n" + section
    return merged, "append"


def preview_instructions(root, targets=None) -> dict:
    root = Path(root)
    if not root.is_dir():
        raise GuidelinesError(f"Project folder not found: {root}")
    chosen = [t for t in (targets or list(TARGETS))
              if t in TARGETS]
    if not chosen:
        raise GuidelinesError(
            "Pick at least one of: agents, claude, cursor.")
    detected = detect_project(root)
    files = []
    for target in chosen:
        rel = TARGETS[target]
        path = root / rel
        existing = path.read_text(encoding="utf-8",
                                  errors="replace") \
            if path.is_file() else ""
        merged, action = _merge(existing, _section(detected,
                                                   target))
        diff = "".join(difflib.unified_diff(
            existing.splitlines(keepends=True),
            merged.splitlines(keepends=True),
            fromfile=f"a/{rel}", tofile=f"b/{rel}"))
        files.append({
            "target": target, "path": rel, "action": action,
            "exists": path.is_file(),
            "diff": diff[:60_000],
            "current_hash": hashlib.sha256(
                existing.encode()).hexdigest(),
            "new_hash": hashlib.sha256(
                merged.encode()).hexdigest(),
            "_merged": merged,
        })
    return {"project": str(root), "detected": detected,
            "files": files}


def apply_instructions(root, targets=None, approved=False,
                       expected_hashes=None) -> dict:
    """Write only with explicit approval; if a file changed since
    preview (hash mismatch), stop instead of overwriting."""
    if not approved:
        raise GuidelinesError(
            "Preview the diff and approve before writing project "
            "instructions. Nothing was written.")
    preview = preview_instructions(root, targets)
    expected = expected_hashes or {}
    for item in preview["files"]:
        wanted = expected.get(item["path"])
        if wanted and wanted != item["current_hash"]:
            raise GuidelinesError(
                f"{item['path']} changed since the preview. "
                "Preview again — nothing was written.")
    written = []
    for item in preview["files"]:
        path = Path(root) / item["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(item["_merged"], encoding="utf-8")
        written.append({"path": item["path"],
                        "action": item["action"]})
    return {"written": written, "detected": preview["detected"]}


def public_preview(preview: dict) -> dict:
    """Preview without the full merged content."""
    return {"project": preview["project"],
            "detected": preview["detected"],
            "files": [{k: v for k, v in item.items()
                       if not k.startswith("_")}
                      for item in preview["files"]]}


def check_diff(changes, task="", context_paths=None) -> list:
    """Warn on unrelated files, large diffs, unrequested
    dead-code removal. changes: [{path, additions, deletions,
    diff?}] or unified-diff strings."""
    normalised = []
    for change in changes or []:
        if isinstance(change, str):
            paths = re.findall(r"(?m)^\+\+\+ b/(.+)$", change)
            additions = sum(1 for line in change.splitlines()
                            if line.startswith("+")
                            and not line.startswith("+++"))
            deletions = sum(1 for line in change.splitlines()
                            if line.startswith("-")
                            and not line.startswith("---"))
            for path in paths or ["(unknown)"]:
                normalised.append({"path": path,
                                   "additions": additions,
                                   "deletions": deletions})
        elif isinstance(change, dict):
            normalised.append({
                "path": str(change.get("path") or ""),
                "additions": int(change.get("additions") or 0),
                "deletions": int(change.get("deletions") or 0)})
    warnings = []
    total = sum(c["additions"] + c["deletions"]
                for c in normalised)
    if len(normalised) > _LARGE_FILES or total > _LARGE_LINES:
        warnings.append({
            "kind": "large_diff",
            "message": f"Large diff: {len(normalised)} files, "
                       f"{total} changed lines. Consider splitting "
                       "into smaller, reviewable steps "
                       "(surgical changes)."})
    task_lower = str(task or "").lower()
    context = {str(p) for p in (context_paths or [])}
    task_words = {w for w in re.findall(r"[a-z0-9]+", task_lower)
                  if len(w) > 3}
    for change in normalised:
        path = change["path"]
        stem = Path(path).stem.lower()
        related = path in context or stem in task_words or \
            any(part.lower() in task_words
                for part in Path(path).parts)
        if context and not related:
            warnings.append({
                "kind": "unrelated_file", "path": path,
                "message": f"{path} was not in the task context "
                           "— check it really belongs in this "
                           "change (surgical changes)."})
        deleted_only = change["deletions"] >= 20 and \
            change["additions"] <= max(2, change["deletions"] // 10)
        if deleted_only and not any(
                word in task_lower for word in _DEAD_CODE_WORDS):
            warnings.append({
                "kind": "dead_code_removal", "path": path,
                "message": f"{path} mostly deletes code "
                           f"({change['deletions']} lines) but "
                           "the task did not ask for cleanup/"
                           "dead-code removal — confirm before "
                           "accepting."})
    return warnings
