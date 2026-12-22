#!/usr/bin/env python3
"""LocalBotz Files & Media Library — Spaces, documents and media.

Original Webginet implementation. Everything lives on this machine
under ``<data_dir>/library/``::

    spaces.json   Space records (name, links to skills/agents/memory)
    index.json    item index (+ tombstones for removed external items)
    documents/    owned documents
    media/images/ media/videos/ media/audio/   owned media

Owned files are copied in and belong to the library. Generated and
external content — Video Kit exports, agent artifacts and Notebook
notes — is indexed in place on every list: the library never copies,
moves or deletes those source files, and removing such an item only
removes it from the index (a tombstone keeps it from reappearing).

There is no seeded content: a fresh install starts with no spaces
and no items. Stdlib only; duration probing (ffprobe), text-to-speech
and secret lookup are injectable so the core is testable offline.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
import re
import shutil
import sqlite3
import subprocess
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path

KINDS = ("document", "image", "video", "podcast")
_KIND_ALIASES = {
    "documents": "document", "doc": "document", "docs": "document",
    "images": "image", "picture": "image", "photo": "image",
    "videos": "video", "podcasts": "podcast", "audio": "podcast",
}

# Extension allowlists per kind (no leading dot, lower case).
ALLOWED_EXTS = {
    "document": {"pdf", "md", "txt", "docx", "xlsx", "pptx", "csv",
                 "json", "html"},
    "image": {"png", "jpg", "jpeg", "gif", "webp", "svg"},
    "video": {"mp4", "mov", "webm", "mkv"},
    "podcast": {"mp3", "wav", "m4a", "ogg"},
}
TEXT_EXTS = {"md", "txt", "csv", "json", "html"}
_MB = 1024 * 1024
SIZE_LIMITS = {
    "document": 25 * _MB,
    "image": 25 * _MB,
    "podcast": 200 * _MB,
    "video": 2 * 1024 * _MB,
}
BASE64_MAX_BYTES = 30 * _MB
PREVIEW_MAX_CHARS = 200_000

CONTENT_TYPES = {
    "pdf": "application/pdf",
    "md": "text/markdown; charset=utf-8",
    "txt": "text/plain; charset=utf-8",
    "csv": "text/csv; charset=utf-8",
    "json": "application/json",
    "html": "text/html; charset=utf-8",
    "docx": ("application/vnd.openxmlformats-officedocument"
             ".wordprocessingml.document"),
    "xlsx": ("application/vnd.openxmlformats-officedocument"
             ".spreadsheetml.sheet"),
    "pptx": ("application/vnd.openxmlformats-officedocument"
             ".presentationml.presentation"),
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "gif": "image/gif",
    "webp": "image/webp",
    "svg": "image/svg+xml",
    "mp4": "video/mp4",
    "mov": "video/quicktime",
    "webm": "video/webm",
    "mkv": "video/x-matroska",
    "mp3": "audio/mpeg",
    "wav": "audio/wav",
    "m4a": "audio/mp4",
    "ogg": "audio/ogg",
}
# Artifact code files can carry other text extensions.
_TEXT_FALLBACK_EXTS = {"py", "js", "ts", "tsx", "jsx", "css", "xml",
                       "yml", "yaml", "toml", "sh", "log"}

VOICE_PROVIDERS = ("elevenlabs", "ai33")
SECRET_NAMES = {"elevenlabs": "elevenlabs-api-key",
                "ai33": "ai33-api-key"}
_PROVIDER_LABELS = {"elevenlabs": "ElevenLabs", "ai33": "ai33"}

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_COUNT_KEYS = {"document": "documents", "image": "images",
               "video": "videos", "podcast": "podcasts"}


class LibraryError(Exception):
    """User-facing library error (message is safe to show as-is)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _iso_from_ts(ts: float) -> str:
    return (datetime.fromtimestamp(ts, timezone.utc)
            .isoformat().replace("+00:00", "Z"))


def _iso_or(value, fallback: str) -> str:
    """Normalise a stored timestamp (ISO string or epoch) to ISO."""
    if isinstance(value, (int, float)) and value > 0:
        return _iso_from_ts(float(value))
    if isinstance(value, str) and value.strip():
        return value.strip()
    return fallback


def normalize_kind(kind) -> str:
    kind = str(kind or "").strip().lower()
    kind = _KIND_ALIASES.get(kind, kind)
    if kind not in KINDS:
        raise LibraryError(
            f"kind must be one of {', '.join(KINDS)}.")
    return kind


def kind_for_ext(ext: str) -> str | None:
    ext = str(ext or "").strip().lower().lstrip(".")
    for kind, exts in ALLOWED_EXTS.items():
        if ext in exts:
            return kind
    return None


def sanitize_filename(filename, fallback_stem: str = "file") -> str:
    """A safe basename: directories, control characters and shell /
    header tricks are stripped, never trusted."""
    name = str(filename or "").replace("\\", "/").split("/")[-1]
    name = "".join(c for c in name
                   if c.isprintable() and c not in '<>:"|?*')
    name = name.strip().strip(".").strip()
    stem, dot, ext = name.rpartition(".")
    if not dot:
        stem, ext = name, ""
    stem = re.sub(r"\s+", " ", stem).strip(" .") or fallback_stem
    ext = re.sub(r"[^A-Za-z0-9]", "", ext).lower()[:16]
    stem = stem[:110].rstrip(" .") or fallback_stem
    return f"{stem}.{ext}" if ext else stem


def _slug(text: str, fallback: str = "file") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(text or "")).strip("-")
    return (slug[:80].rstrip("-") or fallback)


def _clean_str(value, limit: int) -> str:
    return str(value or "").strip()[:limit]


def _clean_list(value, limit: int = 100) -> list:
    if not isinstance(value, (list, tuple)):
        return []
    out = []
    for entry in value:
        text = _clean_str(entry, 200)
        if text and text not in out:
            out.append(text)
        if len(out) >= limit:
            break
    return out


def _validate_id(value, what: str = "item") -> str:
    ident = str(value or "").strip()
    if not _ID_RE.match(ident):
        # Ids are the only handle the API accepts — never a path.
        raise LibraryError(f"That {what} id is not valid.")
    return ident


def default_probe(path: str):
    """Duration in seconds via ffprobe, or None when unavailable."""
    ffprobe = shutil.which("ffprobe")
    if not ffprobe:
        return None
    try:
        proc = subprocess.run(
            [ffprobe, "-v", "error", "-show_entries",
             "format=duration", "-of",
             "default=noprint_wrappers=1:nokey=1", str(path)],
            capture_output=True, text=True, timeout=15)
        value = float((proc.stdout or "").strip())
        return value if value > 0 else None
    except Exception:
        return None


class FileLibrary:
    """Spaces + file/media index over one app data directory.

    ``sidecar`` (optional) provides the artifacts database, Agent
    Memory counts and the secret store. ``probe_fn(path) -> seconds``
    (or ``False`` to disable), ``secret_getter(name)``,
    ``tts_fns={provider: fn(text, voice_id, api_key) -> bytes}`` and
    ``memory_counter(scope) -> int`` are injection points for tests.
    """

    def __init__(self, data_dir, sidecar=None, probe_fn=None,
                 secret_getter=None, tts_fns=None, memory_counter=None):
        self.data_dir = Path(data_dir)
        self.root = self.data_dir / "library"
        self.documents_dir = self.root / "documents"
        self.media_dirs = {
            "image": self.root / "media" / "images",
            "video": self.root / "media" / "videos",
            "podcast": self.root / "media" / "audio",
        }
        self.spaces_file = self.root / "spaces.json"
        self.index_file = self.root / "index.json"
        self.sidecar = sidecar
        self.probe_fn = probe_fn  # None = ffprobe, False = disabled
        if secret_getter is not None:
            self.secret_getter = secret_getter
        elif sidecar is not None and hasattr(sidecar, "get_secret"):
            self.secret_getter = lambda name: sidecar.get_secret(name)
        else:
            self.secret_getter = lambda name: None
        self.tts_fns = dict(tts_fns or {})
        self.memory_counter = memory_counter
        self._lock = threading.RLock()
        for folder in (self.documents_dir, *self.media_dirs.values()):
            folder.mkdir(parents=True, exist_ok=True)

    # -- storage plumbing ---------------------------------------------
    @staticmethod
    def _read_json(path: Path):
        try:
            return json.loads(path.read_text(encoding="utf-8")), True
        except FileNotFoundError:
            return None, True  # missing = authoritatively empty
        except Exception:
            return None, False  # unreadable/corrupt = unknown

    @staticmethod
    def _write_json(path: Path, payload) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, indent=2), encoding="utf-8")
        tmp.replace(path)

    def _load_spaces(self) -> list:
        data, _ok = self._read_json(self.spaces_file)
        if isinstance(data, dict):
            data = data.get("spaces")
        return [s for s in data if isinstance(s, dict)] \
            if isinstance(data, list) else []

    def _save_spaces(self, spaces: list) -> None:
        self._write_json(self.spaces_file, {"spaces": spaces})

    def _load_index(self):
        data, _ok = self._read_json(self.index_file)
        if isinstance(data, list):
            data = {"items": data, "suppressed": []}
        if not isinstance(data, dict):
            data = {}
        items = [i for i in data.get("items") or []
                 if isinstance(i, dict) and i.get("id")]
        suppressed = [str(s) for s in data.get("suppressed") or []]
        return items, suppressed

    def _save_index(self, items: list, suppressed: list) -> None:
        self._write_json(self.index_file,
                         {"items": items, "suppressed": suppressed})

    def _kind_dir(self, kind: str) -> Path:
        return self.documents_dir if kind == "document" \
            else self.media_dirs[kind]

    # -- public shapes --------------------------------------------------
    @staticmethod
    def _public_item(item: dict) -> dict:
        ext = str(item.get("ext") or "")
        kind = item.get("kind") or "document"
        return {
            "id": item["id"],
            "kind": kind,
            "title": item.get("title") or "Untitled",
            "description": item.get("description") or "",
            "filename": item.get("filename") or "",
            "ext": ext,
            "size": int(item.get("size") or 0),
            "space_id": item.get("space_id") or None,
            "source": item.get("source") or "library",
            "created_at": item.get("created_at") or "",
            "updated_at": item.get("updated_at") or "",
            "duration_sec": item.get("duration_sec"),
            "path": item.get("path") or "",
            "previewable": bool(
                kind != "document" or ext in TEXT_EXTS or ext == "pdf"
                or ext in _TEXT_FALLBACK_EXTS),
            "owned": bool(item.get("owned")),
        }

    def _public_space(self, space: dict, items: list) -> dict:
        counts = {"documents": 0, "images": 0, "videos": 0,
                  "podcasts": 0, "memories": 0,
                  "skills": len(space.get("skill_ids") or []),
                  "agents": len(space.get("agent_names") or [])}
        for item in items:
            if item.get("space_id") == space["id"]:
                key = _COUNT_KEYS.get(item.get("kind") or "")
                if key:
                    counts[key] += 1
        counts["memories"] = self._memory_count(space)
        return {
            "id": space["id"],
            "name": space.get("name") or "Untitled space",
            "description": space.get("description") or "",
            "folder": space.get("folder") or None,
            "memory_scope": space.get("memory_scope") or None,
            "skill_ids": list(space.get("skill_ids") or []),
            "agent_names": list(space.get("agent_names") or []),
            "created_at": space.get("created_at") or "",
            "updated_at": space.get("updated_at") or "",
            "counts": counts,
        }

    def _memory_count(self, space: dict) -> int:
        scope = (space.get("memory_scope")
                 or f"project:{space.get('name') or ''}")
        try:
            if self.memory_counter is not None:
                return max(0, int(self.memory_counter(scope)))
            if self.sidecar is None \
                    or not hasattr(self.sidecar, "agent_memory"):
                return 0
            store = self.sidecar.agent_memory()
            try:
                memories = store.list(scope=scope, limit=1000)
            except TypeError:
                memories = store.list(scope=scope)
            return len(memories or [])
        except Exception:
            return 0

    # -- indexing -------------------------------------------------------
    def _probe(self, path: Path, kind: str):
        if kind not in ("video", "podcast") or self.probe_fn is False:
            return None
        try:
            fn = self.probe_fn or default_probe
            value = fn(str(path))
            value = float(value) if value is not None else None
            return value if value and value > 0 else None
        except Exception:
            return None

    def _candidate(self, *, kind, path: Path, source, source_key,
                   title, description="", owned=False,
                   created_at=None, updated_at=None, body=None):
        try:
            stat = path.stat() if path else None
        except OSError:
            stat = None
        if path is not None and stat is None:
            return None
        mtime = stat.st_mtime if stat else None
        stamp = _iso_from_ts(mtime) if mtime else _now_iso()
        filename = path.name if path else f"{_slug(title, 'note')}.md"
        ext = filename.rpartition(".")[2].lower() \
            if "." in filename else ""
        return {
            "kind": kind,
            "title": _clean_str(title, 200) or Path(filename).stem
                     or "Untitled",
            "description": _clean_str(description, 2000),
            "filename": filename,
            "ext": ext,
            "size": (len(body.encode("utf-8")) if body is not None
                     else int(stat.st_size)),
            "space_id": None,
            "source": source,
            "created_at": _iso_or(created_at, stamp),
            "updated_at": _iso_or(updated_at, stamp),
            "duration_sec": None,
            "path": str(path) if path else "",
            "owned": owned,
            "_source_key": source_key,
            "_mtime": mtime,
            **({"_body": body} if body is not None else {}),
        }

    def _scan_owned(self) -> list:
        found = []
        folders = {"document": self.documents_dir, **self.media_dirs}
        for kind, folder in folders.items():
            if not folder.is_dir():
                continue
            for path in sorted(folder.rglob("*")):
                # Symlinks could point outside the library; the
                # library only owns real files inside its folders.
                if path.is_symlink() or not path.is_file():
                    continue
                ext = path.suffix.lower().lstrip(".")
                if ext not in ALLOWED_EXTS[kind]:
                    continue
                rel = path.relative_to(self.root).as_posix()
                cand = self._candidate(
                    kind=kind, path=path.resolve(), source="library",
                    source_key=f"owned:{rel}", title=path.stem,
                    owned=True)
                if cand:
                    found.append(cand)
        return found

    def _resolve_external(self, raw, *bases) -> Path | None:
        text = str(raw or "").strip()
        if not text:
            return None
        path = Path(text).expanduser()
        candidates = [path] if path.is_absolute() else \
            [base / path for base in bases] + [self.data_dir / path]
        for candidate in candidates:
            try:
                if candidate.is_file():
                    return candidate.resolve()
            except OSError:
                continue
        return None

    def _scan_videokit(self):
        """(candidates, authoritative). Video Kit exports are indexed
        in place: output -> video, voiceover -> podcast."""
        projects_file = self.data_dir / "videokit" / "projects.json"
        data, ok = self._read_json(projects_file)
        if not ok:
            return [], False
        if not isinstance(data, list):
            return [], True
        found = []
        for project in data:
            if not isinstance(project, dict):
                continue
            pid = str(project.get("id") or "").strip()
            title = _clean_str(project.get("title"), 200) \
                or "Untitled video"
            for field, kind, suffix, label in (
                    ("output", "video", "", "Video Kit export"),
                    ("voiceover", "podcast", " voiceover",
                     "Video Kit voiceover")):
                path = self._resolve_external(
                    project.get(field), self.data_dir / "videokit")
                if path is None:
                    continue
                if path.suffix.lower().lstrip(".") \
                        not in ALLOWED_EXTS[kind]:
                    continue
                cand = self._candidate(
                    kind=kind, path=path, source="videokit",
                    source_key=f"videokit:{pid or path}:{field}",
                    title=f"{title}{suffix}", description=label,
                    created_at=project.get("created_at"),
                    updated_at=project.get("updated_at"))
                if cand:
                    found.append(cand)
        return found, True

    def _artifact_rows(self):
        """Rows from the sidecar artifacts table, or None when the
        database is unavailable (then artifact items are kept)."""
        sidecar = self.sidecar
        try:
            if sidecar is not None and hasattr(sidecar, "_connect"):
                lock = getattr(sidecar, "_db_lock", None)
                if lock is not None:
                    with lock, sidecar._connect() as conn:
                        return conn.execute(
                            "SELECT * FROM artifacts").fetchall()
                with sidecar._connect() as conn:
                    return conn.execute(
                        "SELECT * FROM artifacts").fetchall()
            db_path = self.data_dir / "localbotz.db"
            if db_path.is_file():
                conn = sqlite3.connect(
                    f"file:{db_path}?mode=ro", uri=True)
                try:
                    conn.row_factory = sqlite3.Row
                    return conn.execute(
                        "SELECT * FROM artifacts").fetchall()
                finally:
                    conn.close()
        except Exception:
            return None
        return None

    def _scan_artifacts(self):
        rows = self._artifact_rows()
        if rows is None:
            return [], False
        found = []
        for row in rows:
            try:
                data = dict(row)
            except Exception:
                continue
            path = self._resolve_external(data.get("path"))
            if path is None:
                continue  # path must exist
            raw_kind = str(data.get("kind") or "").strip().lower()
            kind = raw_kind if raw_kind in KINDS else "document"
            cand = self._candidate(
                kind=kind, path=path, source="artifact",
                source_key=f"artifact:{data.get('id') or path}",
                title=data.get("title") or path.stem,
                description="Agent artifact",
                created_at=data.get("created_at"),
                updated_at=data.get("updated_at"))
            if cand:
                # Keep the artifact's own filename when it has one.
                if data.get("filename"):
                    cand["filename"] = sanitize_filename(
                        data["filename"], path.stem)
                    cand["ext"] = cand["filename"].rpartition(".")[2] \
                        .lower()
                found.append(cand)
        return found, True

    def _scan_notebook(self):
        """Notebook notes as virtual documents: the body is stored in
        the index and served as text; the note itself is untouched."""
        notes_file = self.data_dir / "multiagent" / "notebook.json"
        data, ok = self._read_json(notes_file)
        if not ok:
            return [], False
        if not isinstance(data, list):
            return [], True
        found = []
        for note in data:
            if not isinstance(note, dict):
                continue
            body = str(note.get("body") or "")
            title = _clean_str(note.get("title"), 200) or "Untitled note"
            cand = self._candidate(
                kind="document", path=None, source="notebook",
                source_key=f"notebook:{note.get('id') or title}",
                title=title, description="Notebook note",
                created_at=note.get("created_at"),
                updated_at=note.get("updated_at"), body=body)
            if cand:
                found.append(cand)
        return found, True

    @staticmethod
    def _path_key(path: str) -> str:
        return os.path.normcase(os.path.abspath(path)) if path else ""

    def _refresh_locked(self):
        """Re-index owned + generated/external content. Returns
        (spaces, items, suppressed); saves the index when it changed.
        Dedupe is by source id, then by resolved path; missing
        owned/generated files are pruned."""
        spaces = self._load_spaces()
        space_ids = {s["id"] for s in spaces}
        items, suppressed = self._load_index()
        before = json.dumps({"items": items, "suppressed": suppressed},
                            sort_keys=True)
        suppressed_set = set(suppressed)

        videokit, vk_ok = self._scan_videokit()
        artifacts, art_ok = self._scan_artifacts()
        notebook, nb_ok = self._scan_notebook()
        authoritative = {"owned"}
        if vk_ok:
            authoritative.add("videokit")
        if art_ok:
            authoritative.add("artifact")
        if nb_ok:
            authoritative.add("notebook")
        candidates = self._scan_owned() + videokit + artifacts + notebook

        by_key = {i.get("_source_key"): i for i in items
                  if i.get("_source_key")}
        by_path = {self._path_key(i.get("path") or ""): i
                   for i in items if i.get("path")}
        kept, claimed = [], set()
        for cand in candidates:
            if cand["_source_key"] in suppressed_set:
                continue
            existing = by_key.get(cand["_source_key"])
            if existing is None and cand["path"]:
                existing = by_path.get(self._path_key(cand["path"]))
            if existing is not None and existing["id"] in claimed:
                continue  # same file reached via two sources
            if existing is None:
                item = {"id": f"it_{uuid.uuid4().hex[:16]}", **cand}
                if item["kind"] in ("video", "podcast") and item["path"]:
                    item["duration_sec"] = self._probe(
                        Path(item["path"]), item["kind"])
                kept.append(item)
                claimed.add(item["id"])
                continue
            claimed.add(existing["id"])
            changed_file = (
                existing.get("_mtime") != cand["_mtime"]
                or existing.get("size") != cand["size"]
                or existing.get("path") != cand["path"])
            # Source facts refresh; the user's title, description and
            # space assignment in the library are preserved. Notebook
            # notes are the exception: the note is the document, so
            # its title/body mirror the Notebook.
            for field in ("kind", "filename", "ext", "size", "path",
                          "owned", "_source_key", "_mtime"):
                existing[field] = cand[field]
            if cand["source"] == "notebook":
                existing["title"] = cand["title"]
                existing["_body"] = cand.get("_body", "")
                existing["updated_at"] = cand["updated_at"]
            elif changed_file and cand["_mtime"]:
                existing["updated_at"] = _iso_from_ts(cand["_mtime"])
            if existing.get("space_id") not in space_ids:
                existing["space_id"] = None
            if existing["kind"] in ("video", "podcast") \
                    and existing["path"] and (
                        changed_file
                        or existing.get("duration_sec") is None):
                existing["duration_sec"] = self._probe(
                    Path(existing["path"]), existing["kind"])
            if existing["kind"] not in ("video", "podcast"):
                existing["duration_sec"] = None
            kept.append(existing)

        for item in items:
            if item["id"] in claimed:
                continue
            category = "owned" if item.get("owned") \
                else str(item.get("source") or "")
            if category in authoritative:
                continue  # missing owned/generated file: prune
            if item.get("path") and not Path(item["path"]).is_file():
                continue
            if item.get("space_id") not in space_ids:
                item["space_id"] = None
            kept.append(item)

        if json.dumps({"items": kept, "suppressed": suppressed},
                      sort_keys=True) != before:
            self._save_index(kept, suppressed)
        return spaces, kept, suppressed

    def _find_space(self, spaces, space_id) -> dict:
        ident = _validate_id(space_id, "space")
        for space in spaces:
            if space["id"] == ident:
                return space
        raise LibraryError("No such space.", status=404)

    def _find_item(self, items, item_id) -> dict:
        ident = _validate_id(item_id, "item")
        for item in items:
            if item["id"] == ident:
                return item
        raise LibraryError("No such library item.", status=404)

    def _check_space_id(self, spaces, space_id):
        if space_id is None or str(space_id).strip() in ("", "unassigned"):
            return None
        return self._find_space(spaces, space_id)["id"]

    # -- spaces ---------------------------------------------------------
    def list_spaces(self) -> dict:
        with self._lock:
            spaces, items, _s = self._refresh_locked()
            return {"spaces": [self._public_space(s, items)
                               for s in spaces]}

    @staticmethod
    def _space_fields(body: dict, partial: bool) -> dict:
        fields = {}
        if not partial or "name" in body:
            name = _clean_str(body.get("name"), 120)
            if not name:
                raise LibraryError("A space needs a name.")
            fields["name"] = name
        if not partial or "description" in body:
            fields["description"] = _clean_str(
                body.get("description"), 2000)
        for key in ("folder", "memory_scope"):
            if not partial or key in body:
                fields[key] = _clean_str(body.get(key), 500) or None
        for key in ("skill_ids", "agent_names"):
            if not partial or key in body:
                fields[key] = _clean_list(body.get(key))
        return fields

    def create_space(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self._lock:
            spaces, items, _s = self._refresh_locked()
            now = _now_iso()
            space = {"id": f"sp_{uuid.uuid4().hex[:16]}",
                     **self._space_fields(body, partial=False),
                     "created_at": now, "updated_at": now}
            spaces.append(space)
            self._save_spaces(spaces)
            return {"space": self._public_space(space, items)}

    def update_space(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self._lock:
            spaces, items, _s = self._refresh_locked()
            space = self._find_space(spaces, body.get("id"))
            space.update(self._space_fields(body, partial=True))
            space["updated_at"] = _now_iso()
            self._save_spaces(spaces)
            return {"space": self._public_space(space, items)}

    def delete_space(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self._lock:
            spaces, items, suppressed = self._refresh_locked()
            space = self._find_space(spaces, body.get("id"))
            unassigned = 0
            for item in items:
                if item.get("space_id") == space["id"]:
                    item["space_id"] = None  # files are kept
                    unassigned += 1
            spaces = [s for s in spaces if s["id"] != space["id"]]
            self._save_spaces(spaces)
            self._save_index(items, suppressed)
            return {"deleted": True, "id": space["id"],
                    "unassigned": unassigned}

    # -- items ----------------------------------------------------------
    def list_items(self, kind: str = "", space: str = "",
                   q: str = "") -> dict:
        with self._lock:
            spaces, items, _s = self._refresh_locked()
            wanted_kind = normalize_kind(kind) \
                if str(kind or "").strip() else ""
            wanted_space = str(space or "").strip()
            needle = str(q or "").strip().lower()
            out = []
            for item in items:
                if wanted_kind and item.get("kind") != wanted_kind:
                    continue
                if wanted_space == "unassigned":
                    if item.get("space_id"):
                        continue
                elif wanted_space and wanted_space != "all":
                    if item.get("space_id") != wanted_space:
                        continue
                if needle and needle not in " ".join(str(
                        item.get(f) or "") for f in
                        ("title", "description", "filename",
                         "source")).lower():
                    continue
                out.append(item)
            out.sort(key=lambda i: (i.get("updated_at") or "",
                                    i.get("title") or ""), reverse=True)
            return {
                "items": [self._public_item(i) for i in out],
                "spaces": [self._public_space(s, items) for s in spaces],
            }

    def _unique_path(self, folder: Path, filename: str) -> Path:
        candidate = folder / filename
        if not candidate.exists():
            return candidate
        stem, dot, ext = filename.rpartition(".")
        for n in range(2, 10000):
            candidate = folder / f"{stem} ({n}).{ext}" if dot \
                else folder / f"{filename} ({n})"
            if not candidate.exists():
                return candidate
        return folder / f"{stem}-{uuid.uuid4().hex[:8]}.{ext}"

    def _register_owned(self, spaces, items, suppressed, *, kind,
                        path: Path, title, description, space_id,
                        source, extra=None) -> dict:
        stat = path.stat()
        now = _now_iso()
        rel = path.resolve().relative_to(self.root.resolve()).as_posix()
        item = {
            "id": f"it_{uuid.uuid4().hex[:16]}",
            "kind": kind,
            "title": _clean_str(title, 200) or path.stem,
            "description": _clean_str(description, 2000),
            "filename": path.name,
            "ext": path.suffix.lower().lstrip("."),
            "size": int(stat.st_size),
            "space_id": space_id,
            "source": source,
            "created_at": now,
            "updated_at": now,
            "duration_sec": self._probe(path, kind),
            "path": str(path.resolve()),
            "owned": True,
            "_source_key": f"owned:{rel}",
            "_mtime": stat.st_mtime,
            **(extra or {}),
        }
        items.append(item)
        self._save_index(items, suppressed)
        return {"item": self._public_item(item)}

    @staticmethod
    def _check_ext(kind: str, filename: str) -> str:
        ext = filename.rpartition(".")[2].lower() \
            if "." in filename else ""
        if ext not in ALLOWED_EXTS[kind]:
            allowed = ", ".join(sorted(ALLOWED_EXTS[kind]))
            raise LibraryError(
                f"'.{ext or '?'}' files are not accepted as "
                f"{kind}s. Allowed: {allowed}.")
        return ext

    @staticmethod
    def _check_size(kind: str, size: int) -> None:
        limit = SIZE_LIMITS[kind]
        if size > limit:
            raise LibraryError(
                f"That {kind} is too large "
                f"({size // _MB} MB; limit {limit // _MB} MB).")

    def add_item(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self._lock:
            spaces, items, suppressed = self._refresh_locked()
            space_id = self._check_space_id(spaces, body.get("space_id"))
            source_path = str(body.get("source_path") or "").strip()
            raw_filename = body.get("filename")
            if source_path and not raw_filename:
                raw_filename = Path(source_path).name
            filename = sanitize_filename(raw_filename)
            if body.get("kind"):
                kind = normalize_kind(body["kind"])
            else:
                kind = kind_for_ext(
                    filename.rpartition(".")[2].lower())
                if kind is None:
                    raise LibraryError(
                        "Could not tell what kind of file that is; "
                        "choose document, image, video or podcast.")
            self._check_ext(kind, filename)
            folder = self._kind_dir(kind)
            folder.mkdir(parents=True, exist_ok=True)
            dest = self._unique_path(folder, filename)
            source = "upload"
            if source_path:
                # Copy a local file in. The path is only ever read
                # here; later reads/deletes use the item id.
                src = Path(source_path).expanduser()
                if not src.is_file():
                    raise LibraryError(
                        "That source file does not exist.")
                self._check_ext(kind, src.name)
                self._check_size(kind, src.stat().st_size)
                try:
                    shutil.copyfile(src, dest)
                except OSError as exc:
                    dest.unlink(missing_ok=True)
                    raise LibraryError(
                        f"Could not copy that file in: {exc}")
                source = "import"
            elif body.get("content_base64") is not None:
                encoded = str(body.get("content_base64") or "")
                if encoded.startswith("data:") and "," in encoded:
                    encoded = encoded.split(",", 1)[1]
                encoded = re.sub(r"\s+", "", encoded)
                # Reject before decoding anything huge.
                if len(encoded) > (BASE64_MAX_BYTES * 4 // 3) + 1024:
                    raise LibraryError(
                        "That upload is too large "
                        f"(limit {BASE64_MAX_BYTES // _MB} MB). "
                        "Add larger files by path instead.")
                try:
                    data = base64.b64decode(encoded, validate=True)
                except (binascii.Error, ValueError):
                    raise LibraryError(
                        "That upload was not valid base64 data.")
                if len(data) > BASE64_MAX_BYTES:
                    raise LibraryError(
                        "That upload is too large "
                        f"(limit {BASE64_MAX_BYTES // _MB} MB). "
                        "Add larger files by path instead.")
                self._check_size(kind, len(data))
                dest.write_bytes(data)
            else:
                raise LibraryError(
                    "Add a file with content_base64 or source_path.")
            return self._register_owned(
                spaces, items, suppressed, kind=kind, path=dest,
                title=body.get("title") or Path(filename).stem,
                description=body.get("description"),
                space_id=space_id, source=source)

    def update_item(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self._lock:
            spaces, items, suppressed = self._refresh_locked()
            item = self._find_item(items, body.get("id"))
            if "title" in body:
                title = _clean_str(body.get("title"), 200)
                if not title:
                    raise LibraryError("An item needs a title.")
                item["title"] = title
            if "description" in body:
                item["description"] = _clean_str(
                    body.get("description"), 2000)
            if "space_id" in body:
                item["space_id"] = self._check_space_id(
                    spaces, body.get("space_id"))
            item["updated_at"] = _now_iso()
            self._save_index(items, suppressed)
            return {"item": self._public_item(item)}

    def rename_item(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        with self._lock:
            spaces, items, suppressed = self._refresh_locked()
            item = self._find_item(items, body.get("id"))
            title = _clean_str(body.get("title"), 200)
            if not title:
                raise LibraryError("An item needs a title.")
            item["title"] = title
            if item.get("owned") and item.get("path"):
                old = Path(item["path"])
                self._assert_owned_path(old)
                if old.is_file():
                    ext = item.get("ext") or old.suffix.lstrip(".")
                    filename = sanitize_filename(
                        f"{title}.{ext}", old.stem)
                    dest = self._unique_path(old.parent, filename) \
                        if filename != old.name else old
                    if dest != old:
                        old.replace(dest)
                        item["path"] = str(dest.resolve())
                        item["filename"] = dest.name
                        rel = dest.resolve().relative_to(
                            self.root.resolve()).as_posix()
                        item["_source_key"] = f"owned:{rel}"
                        item["_mtime"] = dest.stat().st_mtime
            item["updated_at"] = _now_iso()
            self._save_index(items, suppressed)
            return {"item": self._public_item(item)}

    def delete_item(self, body) -> dict:
        item_id = body.get("id") if isinstance(body, dict) else body
        with self._lock:
            _spaces, items, suppressed = self._refresh_locked()
            item = self._find_item(items, item_id)
            source_kept = not bool(item.get("owned"))
            if item.get("owned") and item.get("path"):
                path = Path(item["path"])
                self._assert_owned_path(path)
                try:
                    path.unlink(missing_ok=True)
                except OSError as exc:
                    raise LibraryError(
                        f"Could not delete that file: {exc}")
            elif item.get("_source_key") \
                    and item["_source_key"] not in suppressed:
                # Generated/external: remove from the index only and
                # remember, so re-indexing does not bring it back.
                suppressed.append(item["_source_key"])
            items = [i for i in items if i["id"] != item["id"]]
            self._save_index(items, suppressed)
            return {"deleted": True, "id": item["id"],
                    "source_kept": source_kept}

    # -- preview + file bytes -------------------------------------------
    def _assert_owned_path(self, path: Path) -> Path:
        resolved = path.resolve()
        root = self.root.resolve()
        if resolved != root and root not in resolved.parents:
            raise LibraryError(
                "That file is outside the library.", status=403)
        return resolved

    def _item_file(self, item: dict) -> Path:
        path = Path(item.get("path") or "")
        if item.get("owned"):
            path = self._assert_owned_path(path)
        if not path.is_file():
            raise LibraryError(
                "That file is no longer on disk.", status=404)
        return path

    def preview_item(self, item_id) -> dict:
        with self._lock:
            _spaces, items, _s = self._refresh_locked()
            item = self._find_item(items, item_id)
            if item.get("source") == "notebook":
                content = str(item.get("_body") or "")
            elif item.get("kind") == "document" and (
                    item.get("ext") in TEXT_EXTS
                    or item.get("ext") in _TEXT_FALLBACK_EXTS):
                path = self._item_file(item)
                # Read enough bytes for the character cap, no more.
                with path.open("rb") as handle:
                    raw = handle.read(PREVIEW_MAX_CHARS * 4 + 4)
                content = raw.decode("utf-8", "replace")
            else:
                raise LibraryError(
                    "Only text documents can be previewed as text.")
            truncated = len(content) > PREVIEW_MAX_CHARS
            return {"item": self._public_item(item),
                    "content": content[:PREVIEW_MAX_CHARS],
                    "truncated": truncated}

    def file_target(self, item_id) -> dict:
        """What the HTTP layer should serve for GET /library/file:
        ``{data|path, content_type, filename, size, headers}``.
        Looked up by id only — a user-supplied path is never read."""
        with self._lock:
            _spaces, items, _s = self._refresh_locked()
            item = self._find_item(items, item_id)
            ext = str(item.get("ext") or "")
            content_type = CONTENT_TYPES.get(ext) or (
                "text/plain; charset=utf-8"
                if ext in _TEXT_FALLBACK_EXTS
                else "application/octet-stream")
            headers = {"X-Content-Type-Options": "nosniff"}
            if ext in ("svg", "html"):
                # Uploaded markup must never run in the app's origin.
                headers["Content-Security-Policy"] = \
                    "default-src 'none'; sandbox"
            filename = sanitize_filename(item.get("filename"))
            if item.get("source") == "notebook":
                data = str(item.get("_body") or "").encode("utf-8")
                return {"data": data, "path": None,
                        "content_type": "text/markdown; charset=utf-8",
                        "filename": filename, "size": len(data),
                        "headers": headers}
            path = self._item_file(item)
            return {"data": None, "path": str(path),
                    "content_type": content_type,
                    "filename": filename,
                    "size": path.stat().st_size,
                    "headers": headers}

    def read_file(self, item_id) -> dict:
        """file_target with the bytes loaded (small files / tests)."""
        target = self.file_target(item_id)
        if target["data"] is None:
            target = {**target,
                      "data": Path(target["path"]).read_bytes()}
        return target

    # -- podcasts ---------------------------------------------------------
    def generate_podcast(self, body: dict) -> dict:
        body = body if isinstance(body, dict) else {}
        provider = str(body.get("voice_provider") or "").strip().lower()
        if provider not in VOICE_PROVIDERS:
            raise LibraryError(
                "voice_provider must be elevenlabs or ai33.")
        script = str(body.get("script") or "").strip()
        if not script:
            raise LibraryError("A podcast needs a script.")
        voice_id = str(body.get("voice_id") or "").strip()
        if not voice_id:
            raise LibraryError(
                f"{_PROVIDER_LABELS[provider]} podcast generation "
                "needs a voice_id.")
        title = _clean_str(body.get("title"), 200) or "Untitled podcast"
        with self._lock:
            spaces, _items, _s = self._refresh_locked()
            space_id = self._check_space_id(spaces, body.get("space_id"))
        try:
            api_key = self.secret_getter(SECRET_NAMES[provider])
        except Exception:
            api_key = None
        if not api_key:
            raise LibraryError(
                f"No {_PROVIDER_LABELS[provider]} API key saved yet. "
                f"Add your own key in Settings "
                f"(secret '{SECRET_NAMES[provider]}') and try again.")
        tts = self.tts_fns.get(provider)
        if tts is None:
            import videokit
            tts = (videokit.elevenlabs_tts if provider == "elevenlabs"
                   else videokit.ai33_tts)
        try:
            audio = tts(script, voice_id, api_key)
        except LibraryError:
            raise
        except Exception as exc:  # VideoKitError and friends
            raise LibraryError(str(exc) or
                               "Podcast generation failed.")
        if not audio:
            raise LibraryError(
                "Podcast generation returned no audio.")
        self._check_size("podcast", len(audio))
        with self._lock:
            spaces, items, suppressed = self._refresh_locked()
            space_id = self._check_space_id(spaces, space_id)
            folder = self.media_dirs["podcast"]
            folder.mkdir(parents=True, exist_ok=True)
            dest = self._unique_path(
                folder, f"{_slug(title, 'podcast')}.mp3")
            dest.write_bytes(audio)
            return self._register_owned(
                spaces, items, suppressed, kind="podcast", path=dest,
                title=title, description=body.get("description"),
                space_id=space_id, source="generated",
                extra={"_script": script[:50000],
                       "_voice_provider": provider,
                       "_voice_id": voice_id})
