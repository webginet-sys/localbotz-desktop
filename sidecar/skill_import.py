"""Import Skill dialog backend — Webginet Team original.

Three tabs, one review step:

- **GitHub**: paste any repository URL; LocalBotz lists every
  ``SKILL.md`` / ``DESIGN.md`` in the repo (via the GitHub git-trees
  API + raw files) with a preview, SHA-256 checksum and safety scan
  for each, then installs the ones the user selects. A
  ``registry.json`` in the repo root, when present, is used to verify
  checksums against the registry.
- **Link**: any https URL. GitHub/raw-markdown links parse as above;
  anything else goes through the existing Add-from-link wizard
  (draft in original wording, safety-scanned, approval to install).
- **File**: upload a ``.zip`` (every SKILL.md inside is listed) or a
  single ``.md`` skill file.

Parse results are staged server-side under
``<data_dir>/skills/import-staging/`` with a one-hour token, so the
install step re-reads (GitHub) or re-checks (upload) exactly what was
previewed: checksum must still match, block-level safety findings
refuse the install, and scripts are stored, never auto-run.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import os
import re
import secrets
import shutil
import time
import urllib.request
import zipfile
from pathlib import Path
from urllib.parse import quote, urlparse

try:
    from skills_manager import (
        MAX_FILES, MAX_MD_BYTES, MAX_TOTAL_BYTES, SkillsError,
        parse_frontmatter, validate_skill_md, _ALLOWED_EXTS, _NAME_RE)
    from add_from_link import AddFromLinkError, safety_scan, slugify
except ImportError:  # package-style import (tests)
    from .skills_manager import (  # type: ignore
        MAX_FILES, MAX_MD_BYTES, MAX_TOTAL_BYTES, SkillsError,
        parse_frontmatter, validate_skill_md, _ALLOWED_EXTS, _NAME_RE)
    from .add_from_link import (  # type: ignore
        AddFromLinkError, safety_scan, slugify)

MAX_SKILLS = 50
STAGING_TTL_SECONDS = 3600
_GITHUB_HOSTS = {"github.com", "www.github.com"}
_RAW_HOST = "raw.githubusercontent.com"
_API_HOST = "api.github.com"
_MAIN_FILES = {"SKILL.md": "skill", "DESIGN.md": "design"}
_ROOT_ASSET_DIRS = ("scripts/", "references/", "assets/", "templates/")
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")


class SkillImportError(ValueError):
    """Plain-words import failure for the user."""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _preview(text: str, limit: int = 1200) -> str:
    body = str(text or "")
    if body.startswith("---"):
        end = body.find("\n---", 3)
        if end >= 0:
            body = body[end + 4:]
    return body.strip()[:limit]


def _description_fallback(text: str) -> str:
    for line in _preview(text, 4000).splitlines():
        line = line.strip().lstrip("#").strip()
        if len(line) > 12:
            return line[:300]
    return ""


def normalise_skill_md(text: str, fallback_name: str,
                       fallback_author: str) -> tuple[str, dict, list]:
    """Return (installable_text, meta, notes).

    Real-world SKILL.md files often carry only name/description.
    Missing version/author are filled in (and reported in notes);
    a missing/invalid name falls back to the folder name slug.
    """
    notes: list[str] = []
    meta = parse_frontmatter(text)
    name = str(meta.get("name") or "").strip()
    if not _NAME_RE.match(name):
        slug = slugify(name or fallback_name)
        if slug != name:
            notes.append(f"Name set to '{slug}' (folder name) — the "
                         "file had no valid lowercase name.")
        name = slug
    description = str(meta.get("description") or "").strip() \
        or _description_fallback(text) \
        or f"Imported skill {name}."
    if not meta.get("description"):
        notes.append("Description taken from the file's first lines.")
    version = str(meta.get("version") or "").strip()
    if not version:
        version = "1.0.0"
        notes.append("Version set to 1.0.0 (none in the file).")
    author = str(meta.get("author") or "").strip()
    if not author:
        author = fallback_author or "Imported"
        notes.append(f"Author set to '{author}' (none in the file).")
    filled = {"name": name, "description": description,
              "version": version, "author": author}
    if all(str(meta.get(k) or "").strip() == filled[k]
           for k in filled):
        return text, filled, notes  # exact source bytes install
    body = text
    if body.startswith("---"):
        end = body.find("\n---", 3)
        if end >= 0:
            body = body[end + 4:].lstrip("\n")
    extra = [(k, v) for k, v in meta.items() if k not in filled]
    lines = ["---",
             f"name: {name}",
             f"description: {description}",
             f"version: {version}",
             f"author: {author}"]
    lines += [f"{k}: {v}" for k, v in extra]
    lines += ["---", "", body]
    return "\n".join(lines), filled, notes


class SkillImport:
    """Parse -> staged preview -> install selected.

    ``fetch_fn(url) -> bytes | (status, bytes)`` is the network
    injection point for tests.
    """

    def __init__(self, data_dir: Path, sidecar=None, fetch_fn=None):
        self.data_dir = Path(data_dir)
        self.sidecar = sidecar
        self.fetch_fn = fetch_fn
        self.staging_root = self.data_dir / "skills" / "import-staging"

    # -- fetching ------------------------------------------------------
    def _fetch(self, url: str) -> bytes:
        parsed = urlparse(url)
        if parsed.scheme != "https" or parsed.hostname not in (
                _GITHUB_HOSTS | {_RAW_HOST, _API_HOST}):
            raise SkillImportError(
                f"Refusing to fetch non-GitHub URL: {url}")
        if self.fetch_fn is not None:
            result = self.fetch_fn(url)
            if isinstance(result, tuple):
                status, data = result
                if status != 200:
                    raise SkillImportError(
                        f"GitHub returned {status} for {url}.")
                return data
            return result
        req = urllib.request.Request(url, headers={
            "User-Agent": "LocalBotz-Skill-Import",
            "Accept": "application/vnd.github+json"})
        try:
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = resp.read(MAX_TOTAL_BYTES + 1)
        except Exception as e:
            raise SkillImportError(
                f"Could not download from GitHub ({e}). The repo "
                "may be private, renamed, or the branch wrong.")
        if len(data) > MAX_TOTAL_BYTES:
            raise SkillImportError("Download is larger than 5 MB.")
        return data

    # -- staging ---------------------------------------------------------
    def _stage(self, source: dict, candidates: list[dict]) -> dict:
        self.staging_root.mkdir(parents=True, exist_ok=True)
        self._cleanup_staging()
        token = secrets.token_urlsafe(24)
        manifest = {"created": time.time(), "source": source,
                    "candidates": candidates}
        tmp = self.staging_root / f".{token}.tmp"
        tmp.write_text(json.dumps(manifest), encoding="utf-8")
        os.replace(tmp, self.staging_root / f"{token}.json")
        return {"token": token, "source": source,
                "candidates": [self._public(c) for c in candidates],
                "note": source.get("note", "")}

    def _cleanup_staging(self) -> None:
        try:
            for path in self.staging_root.glob("*.json"):
                if time.time() - path.stat().st_mtime \
                        > STAGING_TTL_SECONDS:
                    path.unlink(missing_ok=True)
        except OSError:
            pass

    def _load_staging(self, token: str) -> dict:
        token = str(token or "").strip()
        if not _TOKEN_RE.match(token):
            raise SkillImportError(
                "That import session expired. Parse again, then "
                "install.")
        path = self.staging_root / f"{token}.json"
        try:
            manifest = json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            raise SkillImportError(
                "That import session expired. Parse again, then "
                "install.")
        if time.time() - float(manifest.get("created") or 0) \
                > STAGING_TTL_SECONDS:
            path.unlink(missing_ok=True)
            raise SkillImportError(
                "That import session expired (1 hour). Parse again, "
                "then install.")
        return manifest

    @staticmethod
    def _public(candidate: dict) -> dict:
        return {k: v for k, v in candidate.items()
                if k not in ("files_b64", "draft", "repo")}

    def _installed_names(self) -> set:
        if self.sidecar is not None and hasattr(
                self.sidecar, "skills_manager"):
            try:
                return {s["name"] for s in
                        self.sidecar.skills_manager().list_installed()}
            except Exception:
                return set()
        return set()

    def _candidate(self, *, cid: str, entry_type: str, main_rel: str,
                   main_bytes: bytes, files: list[str],
                   script_texts: list[str], fallback_name: str,
                   fallback_author: str, source_label: str,
                   expected_checksum: str = "",
                   internal: dict | None = None) -> dict:
        text = main_bytes.decode("utf-8", "replace")
        checksum = _sha256(main_bytes)
        notes: list[str] = []
        installable = True
        if len(main_bytes) > MAX_MD_BYTES:
            installable = False
            notes.append("Skill file is larger than 200 KB.")
        try:
            _, meta, fill_notes = normalise_skill_md(
                text, fallback_name, fallback_author)
            notes += fill_notes
        except Exception as e:  # pragma: no cover - defensive
            meta = {"name": slugify(fallback_name), "description": "",
                    "version": "", "author": fallback_author}
            installable = False
            notes.append(str(e))
        warnings = safety_scan(text + "\n" + "\n".join(script_texts))
        blocked = any(w["level"] == "block" for w in warnings)
        if blocked:
            installable = False
            notes.append("Safety scan found dangerous instructions — "
                         "install refused until they are removed.")
        checksum_verified = None
        if expected_checksum:
            checksum_verified = checksum.lower() == \
                expected_checksum.lower().removeprefix("sha256:")
            if not checksum_verified:
                installable = False
                notes.append("Checksum does not match the repo "
                             "registry.json — refusing to install.")
        scripts = [f for f in files if f.startswith("scripts/")]
        candidate = {
            "id": cid,
            "name": meta["name"],
            "description": meta["description"],
            "version": meta["version"],
            "author": meta["author"],
            "type": entry_type,
            "path": main_rel,
            "source": source_label,
            "files": files,
            "scripts": scripts,
            "checksum": checksum,
            "checksum_verified": checksum_verified,
            "warnings": warnings,
            "blocked": blocked,
            "installable": installable,
            "notes": notes,
            "preview": _preview(text),
            "installed": meta["name"] in self._installed_names(),
        }
        if internal:
            candidate.update(internal)
        return candidate

    @staticmethod
    def _mark_duplicates(candidates: list[dict]) -> None:
        # Canonical copy wins: folder named after the skill, then a
        # registry-verified checksum, then the shortest path.
        def rank(candidate: dict) -> tuple:
            folder = str(Path(candidate["path"]).parent.name)
            return (folder != candidate["name"],
                    candidate.get("checksum_verified") is not True,
                    candidate["path"])

        seen: set = set()
        for candidate in sorted(candidates, key=rank):
            key = (candidate["type"], candidate["name"])
            if key in seen and candidate["installable"]:
                candidate["installable"] = False
                candidate["notes"].append(
                    "Another skill in this source has the same name "
                    "— only the first can be installed.")
            seen.add(key)

    # -- GitHub tab --------------------------------------------------------
    @staticmethod
    def _parse_github_url(url: str) -> dict:
        parsed = urlparse(str(url or "").strip())
        if parsed.scheme != "https" or \
                parsed.hostname not in _GITHUB_HOSTS:
            raise SkillImportError(
                "Paste a GitHub repository URL like "
                "https://github.com/owner/repository.")
        parts = [p for p in parsed.path.split("/") if p]
        if len(parts) < 2:
            raise SkillImportError(
                "That GitHub URL needs an owner and repository.")
        owner, repo = parts[0], parts[1].removesuffix(".git")
        branch, subpath = "", ""
        if len(parts) >= 4 and parts[2] in ("tree", "blob"):
            branch = parts[3]
            subpath = "/".join(parts[4:])
            if parts[2] == "blob" and Path(subpath).name \
                    in _MAIN_FILES:
                subpath = str(Path(subpath).parent)
                if subpath == ".":
                    subpath = ""
        return {"owner": owner, "repo": repo, "branch": branch,
                "subpath": subpath.strip("/")}

    def parse_github(self, url: str) -> dict:
        info = self._parse_github_url(url)
        owner, repo = info["owner"], info["repo"]
        branches = [info["branch"]] if info["branch"] \
            else ["main", "master"]
        tree, branch, last_error = None, "", None
        for candidate_branch in branches:
            api = (f"https://api.github.com/repos/{owner}/{repo}"
                   f"/git/trees/{quote(candidate_branch, safe='')}"
                   "?recursive=1")
            try:
                payload = json.loads(self._fetch(api).decode("utf-8"))
            except (SkillImportError, ValueError,
                    UnicodeDecodeError) as e:
                last_error = e
                continue
            tree = payload.get("tree") or []
            branch = candidate_branch
            truncated = bool(payload.get("truncated"))
            break
        if tree is None:
            raise SkillImportError(
                f"Could not read {owner}/{repo} on GitHub "
                f"({last_error}). Check the URL — private repos "
                "cannot be imported this way.")
        blobs = [str(item.get("path") or "") for item in tree
                 if isinstance(item, dict)
                 and item.get("type") == "blob"]
        subpath = info["subpath"]
        mains = [p for p in blobs
                 if Path(p).name in _MAIN_FILES
                 and (not subpath or p == subpath
                      or p.startswith(subpath.rstrip("/") + "/"))]
        mains.sort(key=lambda p: (p.count("/"), p))
        note = ""
        if truncated:
            note = ("GitHub truncated the file list for this large "
                    "repo — some skills may be missing. Paste a "
                    "folder URL to narrow it down.")
        if len(mains) > MAX_SKILLS:
            note = (note + f" Showing the first {MAX_SKILLS} of "
                    f"{len(mains)} skills found.").strip()
            mains = mains[:MAX_SKILLS]
        registry_checksums = self._registry_checksums(
            owner, repo, branch, blobs)
        raw_base = (f"https://raw.githubusercontent.com/{owner}/"
                    f"{repo}/{branch}")
        candidates = []
        for main_rel in mains:
            folder = str(Path(main_rel).parent)
            folder = "" if folder == "." else folder
            siblings = self._siblings(blobs, folder, mains)
            files = [main_rel] + [s for s in siblings
                                  if s != main_rel]
            rel_files = [f[len(folder) + 1:] if folder else f
                         for f in files]
            main_bytes = self._fetch(
                f"{raw_base}/{quote(main_rel, safe='/')}")
            script_texts = []
            for rel, full in zip(rel_files, files):
                if rel.startswith("scripts/") and \
                        Path(rel).suffix.lower() in (
                            ".py", ".js", ".sh", ".ps1", ".txt",
                            ".md"):
                    try:
                        script_texts.append(self._fetch(
                            f"{raw_base}/{quote(full, safe='/')}"
                        )[:50000].decode("utf-8", "replace"))
                    except SkillImportError:
                        pass
            expected = registry_checksums.get(folder) or \
                registry_checksums.get(main_rel) or ""
            candidates.append(self._candidate(
                cid=f"gh:{main_rel}",
                entry_type=_MAIN_FILES[Path(main_rel).name],
                main_rel=main_rel, main_bytes=main_bytes,
                files=rel_files, script_texts=script_texts,
                fallback_name=Path(folder).name or repo,
                fallback_author=owner,
                source_label=f"github.com/{owner}/{repo}",
                expected_checksum=expected,
                internal={"repo": {
                    "owner": owner, "repo": repo, "branch": branch,
                    "folder": folder, "files": files}}))
        self._mark_duplicates(candidates)
        source = {"kind": "github", "url": str(url).strip(),
                  "label": f"{owner}/{repo} @ {branch}",
                  "note": note or (
                      f"Found {len(candidates)} skill(s) in "
                      f"{owner}/{repo}. Review the preview, checksum "
                      "and safety scan, then install the ones you "
                      "want. Scripts are stored, never auto-run.")}
        if not candidates:
            source["note"] = (
                f"No SKILL.md files found in {owner}/{repo}. "
                "Skills are folders containing a SKILL.md — or use "
                "the Link tab to draft one from the README.")
        return self._stage(source, candidates)

    @staticmethod
    def _siblings(blobs: list[str], folder: str,
                  mains: list[str]) -> list[str]:
        nested = [str(Path(m).parent) for m in mains
                  if str(Path(m).parent) not in (".", folder)]
        out = []
        for path in blobs:
            if Path(path).suffix.lower() not in _ALLOWED_EXTS:
                continue
            if folder:
                if not path.startswith(folder + "/"):
                    continue
                rel = path[len(folder) + 1:]
            else:
                rel = path
                if "/" in rel and not rel.startswith(_ROOT_ASSET_DIRS):
                    continue
            if any(path == n or path.startswith(n + "/")
                   for n in nested if n != "."):
                continue
            if rel.count("/") > 3:
                continue
            out.append(path)
        return sorted(out)[:MAX_FILES]

    def _registry_checksums(self, owner: str, repo: str, branch: str,
                            blobs: list[str]) -> dict:
        if "registry.json" not in blobs:
            return {}
        try:
            payload = json.loads(self._fetch(
                f"https://raw.githubusercontent.com/{owner}/{repo}"
                f"/{branch}/registry.json").decode("utf-8"))
        except Exception:
            return {}
        out = {}
        for entry in payload.get("skills") or []:
            if isinstance(entry, dict) and entry.get("checksum"):
                path = str(entry.get("path") or "").strip("/")
                path = re.sub(r"/(SKILL|DESIGN)\.md$", "", path)
                out[path] = str(entry["checksum"])
        return out

    # -- Link tab ------------------------------------------------------------
    def parse_link(self, url: str, pasted_text: str = "") -> dict:
        url = str(url or "").strip()
        if not url:
            raise SkillImportError("Paste a link first.")
        parsed = urlparse(url)
        if parsed.hostname in _GITHUB_HOSTS:
            return self.parse_github(url)
        if parsed.hostname == _RAW_HOST or \
                parsed.path.lower().endswith((".md", ".markdown")):
            if self.sidecar is None:
                raise SkillImportError("Link reader unavailable.")
            wizard = self.sidecar.add_from_link()
            try:
                _, body = wizard._fetch(url)
            except AddFromLinkError as e:
                raise SkillImportError(str(e))
            filename = Path(parsed.path).name or "SKILL.md"
            entry_type = _MAIN_FILES.get(filename, "skill")
            candidate = self._candidate(
                cid="link:0", entry_type=entry_type,
                main_rel=filename, main_bytes=body,
                files=["SKILL.md" if entry_type == "skill"
                       else "DESIGN.md"],
                script_texts=[],
                fallback_name=Path(filename).stem,
                fallback_author=parsed.hostname or "Imported",
                source_label=url,
                internal={"files_b64": {
                    "SKILL.md" if entry_type == "skill"
                    else "DESIGN.md":
                        base64.b64encode(body).decode()}})
            self._mark_duplicates([candidate])
            return self._stage(
                {"kind": "link", "url": url, "label": url,
                 "note": "Read the linked skill file. Review the "
                         "preview, checksum and safety scan, then "
                         "install."}, [candidate])
        # Any other link: existing Add-from-link wizard drafts it.
        if self.sidecar is None:
            raise SkillImportError("Link reader unavailable.")
        wizard = self.sidecar.add_from_link()
        try:
            result = wizard.analyze(url=url,
                                    pasted_text=pasted_text)
        except AddFromLinkError as e:
            raise SkillImportError(str(e))
        draft = result.get("draft")
        if not draft:
            return {"token": "", "candidates": [],
                    "source": {"kind": "link", "url": url,
                               "label": result["source"].get(
                                   "title") or url},
                    "note": result["source"].get("note") or
                    "Paste the description/transcript text below "
                    "the link, then parse again.",
                    "needs_pasted_text": True}
        skill_md = str(draft.get("skill_md") or "")
        warnings = draft.get("warnings") or []
        candidate = {
            "id": "link:draft",
            "name": draft.get("name") or "new-skill",
            "description": draft.get("description") or "",
            "version": "1.0.0", "author": "Webginet Team",
            "type": draft.get("type") or "skill",
            "path": result["source"].get("title") or url,
            "source": url, "files": ["SKILL.md"]
            if draft.get("type") != "mcp" else [],
            "scripts": [],
            "checksum": _sha256(skill_md.encode()) if skill_md
            else "",
            "checksum_verified": None,
            "warnings": warnings,
            "blocked": bool(draft.get("blocked")),
            "installable": not draft.get("blocked"),
            "notes": ["Drafted in original wording from the link "
                      "— review before installing."] +
                     ([result["source"]["note"]]
                      if result["source"].get("note") else []),
            "preview": _preview(skill_md) or
            str(draft.get("what_it_does") or "")[:1200],
            "installed": (draft.get("name") or "")
            in self._installed_names(),
            "draft": draft,
        }
        return self._stage(
            {"kind": "link", "url": url,
             "label": result["source"].get("title") or url,
             "note": "Drafted from the link. Review it, then "
                     "install — nothing runs automatically."},
            [candidate])

    # -- File tab --------------------------------------------------------------
    def parse_file(self, filename: str, content_b64: str) -> dict:
        filename = Path(str(filename or "upload")).name
        try:
            raw = base64.b64decode(str(content_b64 or ""),
                                   validate=False)
        except Exception:
            raise SkillImportError("That upload could not be read.")
        if len(raw) > MAX_TOTAL_BYTES:
            raise SkillImportError("Uploads must be 5 MB or smaller.")
        if filename.lower().endswith(".zip"):
            return self._parse_zip(filename, raw)
        if filename.lower().endswith((".md", ".markdown", ".txt")):
            entry_type = _MAIN_FILES.get(filename, "skill")
            main_name = "DESIGN.md" if entry_type == "design" \
                else "SKILL.md"
            candidate = self._candidate(
                cid="file:0", entry_type=entry_type,
                main_rel=filename, main_bytes=raw,
                files=[main_name], script_texts=[],
                fallback_name=Path(filename).stem,
                fallback_author="Imported",
                source_label=filename,
                internal={"files_b64": {
                    main_name: base64.b64encode(raw).decode()}})
            return self._stage(
                {"kind": "file", "url": "", "label": filename,
                 "note": "Read the uploaded skill file (nothing "
                         "was run). Review, then install."},
                [candidate])
        raise SkillImportError(
            "Upload a .zip containing SKILL.md files, or a single "
            "SKILL.md / .md file.")

    def _parse_zip(self, filename: str, raw: bytes) -> dict:
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw))
        except Exception:
            raise SkillImportError("That zip file could not be opened.")
        names = [n for n in archive.namelist()
                 if not n.endswith("/")
                 and ".." not in Path(n).parts
                 and not Path(n).is_absolute()]
        mains = sorted(
            (n for n in names if Path(n).name in _MAIN_FILES),
            key=lambda p: (p.count("/"), p))[:MAX_SKILLS]
        candidates = []
        for main_rel in mains:
            folder = str(Path(main_rel).parent)
            folder = "" if folder == "." else folder
            siblings = self._siblings(names, folder, mains)
            files_b64: dict[str, str] = {}
            rel_files: list[str] = []
            script_texts: list[str] = []
            total = 0
            for full in [main_rel] + [s for s in siblings
                                      if s != main_rel]:
                rel = full[len(folder) + 1:] if folder else full
                try:
                    data = archive.read(full)
                except Exception:
                    continue
                total += len(data)
                if total > MAX_TOTAL_BYTES or \
                        len(files_b64) >= MAX_FILES:
                    raise SkillImportError(
                        "Skill folder in the zip is larger than "
                        "the install limits (100 files / 5 MB).")
                files_b64[rel] = base64.b64encode(data).decode()
                rel_files.append(rel)
                if rel.startswith("scripts/"):
                    script_texts.append(
                        data[:50000].decode("utf-8", "replace"))
            main_name = Path(main_rel).name
            candidates.append(self._candidate(
                cid=f"zip:{main_rel}",
                entry_type=_MAIN_FILES[main_name],
                main_rel=main_rel,
                main_bytes=base64.b64decode(files_b64[main_name]),
                files=rel_files, script_texts=script_texts,
                fallback_name=Path(folder).name
                or Path(filename).stem,
                fallback_author="Imported",
                source_label=filename,
                internal={"files_b64": files_b64}))
        self._mark_duplicates(candidates)
        note = (f"Found {len(candidates)} skill(s) in {filename} "
                "(nothing was run). Review, then install."
                if candidates else
                f"No SKILL.md files found in {filename}. A skill "
                "is a folder containing SKILL.md — zip that folder "
                "and try again.")
        return self._stage(
            {"kind": "file", "url": "", "label": filename,
             "note": note}, candidates)

    # -- install -----------------------------------------------------------------
    def parse(self, tab: str, url: str = "", pasted_text: str = "",
              upload: dict | None = None) -> dict:
        tab = str(tab or "github").strip().lower()
        if tab == "github":
            return self.parse_github(url)
        if tab == "link":
            return self.parse_link(url, pasted_text)
        if tab == "file":
            upload = upload or {}
            return self.parse_file(
                str(upload.get("filename") or ""),
                str(upload.get("content_b64") or ""))
        raise SkillImportError(f"Unknown import tab: {tab}")

    def install(self, token: str, ids: list) -> dict:
        manifest = self._load_staging(token)
        wanted = [str(i) for i in (ids or [])]
        if not wanted:
            raise SkillImportError("Select at least one skill.")
        by_id = {c["id"]: c for c in manifest["candidates"]}
        installed, failures = [], []
        for cid in wanted:
            candidate = by_id.get(cid)
            if candidate is None:
                failures.append({"id": cid,
                                 "error": "Not in this import."})
                continue
            try:
                installed.append(self._install_one(
                    candidate, manifest["source"]))
            except (SkillImportError, SkillsError,
                    AddFromLinkError) as e:
                failures.append({"id": cid, "name":
                                 candidate.get("name"),
                                 "error": str(e)})
        if installed and not failures:
            (self.staging_root /
             f"{str(token).strip()}.json").unlink(missing_ok=True)
        return {"installed": installed, "failures": failures}

    def _install_one(self, candidate: dict, source: dict) -> dict:
        if not candidate.get("installable"):
            raise SkillImportError(
                "This skill cannot be installed: " +
                (" ".join(candidate.get("notes") or [])
                 or "safety scan blocked it."))
        if candidate.get("draft") is not None:
            wizard = self.sidecar.add_from_link()
            result = wizard.install_draft(candidate["draft"],
                                          approved=True)
            name = (result.get("skill") or {}).get("name") \
                or candidate["name"]
            return {"name": name, "type": result.get("type"),
                    "checksum": candidate.get("checksum", ""),
                    "note": result.get("note", "")}
        files = self._candidate_files(candidate)
        entry_type = candidate["type"]
        main_name = "DESIGN.md" if entry_type == "design" \
            else "SKILL.md"
        if main_name not in files:
            raise SkillImportError(f"Import is missing {main_name}.")
        main_bytes = files[main_name]
        if _sha256(main_bytes) != candidate["checksum"]:
            raise SkillImportError(
                "The skill changed since you previewed it "
                "(checksum mismatch). Parse again and review the "
                "new version before installing.")
        text = main_bytes.decode("utf-8", "replace")
        script_texts = [data[:50000].decode("utf-8", "replace")
                        for rel, data in files.items()
                        if rel.startswith("scripts/")]
        blocks = [w for w in safety_scan(
            text + "\n" + "\n".join(script_texts))
            if w["level"] == "block"]
        if blocks:
            raise SkillImportError(
                "Safety scan blocked this skill: "
                + blocks[0]["message"])
        normalised, meta, _ = normalise_skill_md(
            text, candidate["name"], candidate["author"])
        validate_skill_md(normalised, expected_name=candidate["name"])
        files[main_name] = normalised.encode("utf-8")
        if self.sidecar is None or not hasattr(
                self.sidecar, "skills_manager"):
            raise SkillImportError("Skills Manager is unavailable.")
        manager = self.sidecar.skills_manager()
        root = manager.design_root if entry_type == "design" \
            else manager.installed_root
        target = root / meta["name"]
        staging = target.with_name(
            f".{meta['name']}.import{os.getpid()}")
        if staging.exists():
            shutil.rmtree(staging)
        try:
            for rel, data in files.items():
                rel_path = Path(rel)
                if rel_path.is_absolute() or ".." in rel_path.parts:
                    raise SkillImportError(
                        f"Unsafe file path in import: {rel}")
                dest = staging / rel_path
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            if target.exists():
                shutil.rmtree(target)
            target.parent.mkdir(parents=True, exist_ok=True)
            os.replace(staging, target)
        finally:
            if staging.exists():
                shutil.rmtree(staging, ignore_errors=True)
        state = manager._state()
        state["enabled"].setdefault(meta["name"], True)
        state["sources"][meta["name"]] = {
            "source": source.get("url") or source.get("label")
            or "skill-import",
            "type": entry_type, "version": meta["version"],
            "installed_at": "",
        }
        manager._save_state(state)
        return {"name": meta["name"], "type": entry_type,
                "version": meta["version"],
                "checksum": candidate["checksum"],
                "skill": manager.get_installed(meta["name"])}

    def _candidate_files(self, candidate: dict) -> dict[str, bytes]:
        if candidate.get("files_b64"):
            return {rel: base64.b64decode(data)
                    for rel, data in candidate["files_b64"].items()}
        repo = candidate.get("repo") or {}
        if not repo:
            raise SkillImportError("Import data is incomplete.")
        raw_base = (f"https://raw.githubusercontent.com/"
                    f"{repo['owner']}/{repo['repo']}/{repo['branch']}")
        folder = repo.get("folder") or ""
        files: dict[str, bytes] = {}
        total = 0
        for full in repo.get("files") or []:
            rel = full[len(folder) + 1:] if folder else full
            if Path(rel).suffix.lower() not in _ALLOWED_EXTS:
                continue
            data = self._fetch(
                f"{raw_base}/{quote(full, safe='/')}")
            total += len(data)
            if total > MAX_TOTAL_BYTES or len(files) >= MAX_FILES:
                raise SkillImportError(
                    "Skill download is larger than the install "
                    "limits (100 files / 5 MB).")
            files[rel] = data
        return files


def skill_import_routes(store: SkillImport, method: str, path: str,
                        query: dict, body: dict):
    """(status, payload) for /skill-import/* — wired dispatch."""
    body = body or {}
    if path == "/skill-import/parse" and method == "POST":
        return 200, store.parse(
            str(body.get("tab") or "github"),
            url=str(body.get("url") or ""),
            pasted_text=str(body.get("pasted_text") or ""),
            upload=body.get("upload") or None)
    if path == "/skill-import/install" and method == "POST":
        return 200, store.install(str(body.get("token") or ""),
                                  body.get("ids") or [])
    return None
