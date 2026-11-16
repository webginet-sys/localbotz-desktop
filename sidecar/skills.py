"""Skills — reusable instruction packs (a folder with a SKILL.md).

Three scopes:

- ``marketplace`` — packs shipped with the app under ``<repo>/skills/``.
  Read-only: they can be viewed and installed (copied into Workspace),
  never edited or uninstalled.
- ``workspace`` / ``global`` — the user's own packs, stored as files
  under ``<data_dir>/skills/<scope>/<slug>/SKILL.md`` and tracked in
  the ``skills`` table. Editable and uninstallable.

A skill record is ``{id, name, description, scope, path, updated_at}``;
``path`` is relative to the skills dir it lives in (the shipped
``skills/`` dir for marketplace, ``<data_dir>/skills`` for the rest).
``get_skill`` adds the full SKILL.md text as ``content``.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import time
from pathlib import Path

MAX_CONTENT_BYTES = 100 * 1024
MAX_NAME_LEN = 80
SCOPES = ("workspace", "global")


def _marketplace_dir() -> Path:
    """The shipped packs.

    Packaged app: the Tauri shell passes the bundle's resource dir in
    LOCALBOTZ_RESOURCE_DIR and the packs live at <resources>/skills.
    Dev / frozen without that env var: <repo>/skills/ (next to this
    file's parent). A frozen PyInstaller binary has no usable
    ``__file__`` location, so the env var is the only packaged path.
    """
    resource_dir = os.environ.get("LOCALBOTZ_RESOURCE_DIR")
    if resource_dir:
        packaged = Path(resource_dir) / "skills"
        if packaged.is_dir():
            return packaged
    return Path(__file__).resolve().parents[1] / "skills"


def _store_dir(sidecar) -> Path:
    d = Path(sidecar.data_dir) / "skills"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", name.strip().lower()).strip("-")
    return slug or "skill"


def _parse_skill_md(text: str) -> tuple[str, str]:
    """(name, description) from SKILL.md text: the first ``#`` heading
    is the name, the first plain line after it is the description."""
    name, desc = "", ""
    for line in text.splitlines():
        s = line.strip()
        if not s:
            continue
        if s.startswith("# ") and not name:
            name = s[2:].strip()
            continue
        if s.startswith("#"):
            continue
        if name and not desc:
            desc = s
            break
        if not name and not desc:
            desc = s
    return name, desc


def _init(sidecar) -> None:
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS skills (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                scope TEXT NOT NULL,
                slug TEXT NOT NULL,
                path TEXT NOT NULL,
                description TEXT NOT NULL DEFAULT '',
                created_at INTEGER NOT NULL,
                updated_at INTEGER NOT NULL,
                UNIQUE(scope, slug)
            )
            """)


def _row_to_record(row) -> dict:
    return {
        "id": row["id"], "name": row["name"],
        "description": row["description"], "scope": row["scope"],
        "path": row["path"], "updated_at": int(row["updated_at"]),
    }


def _marketplace_skill(folder: Path) -> dict | None:
    md = folder / "SKILL.md"
    if not folder.is_dir() or not md.is_file():
        return None
    text = md.read_text(encoding="utf-8", errors="replace")
    name, desc = _parse_skill_md(text)
    return {
        "id": folder.name, "name": name or folder.name,
        "description": desc, "scope": "marketplace",
        "path": f"{folder.name}/SKILL.md",
        "updated_at": int(md.stat().st_mtime),
    }


def _marketplace_skills() -> list[dict]:
    mdir = _marketplace_dir()
    if not mdir.is_dir():
        return []
    out = []
    for folder in sorted(mdir.iterdir(), key=lambda p: p.name):
        skill = _marketplace_skill(folder)
        if skill:
            out.append(skill)
    return out


def _get_row(sidecar, skid: str):
    with sidecar._db_lock, sidecar._connect() as conn:
        return conn.execute(
            "SELECT * FROM skills WHERE id = ?", (skid,)).fetchone()


def _validate_name(name, filename=None) -> str:
    if not name and filename:
        name = Path(str(filename)).stem.replace("_", " ").replace("-", " ").strip()
    name = str(name or "").strip()
    if not name:
        raise ValueError("Give the skill a name.")
    if len(name) > MAX_NAME_LEN:
        raise ValueError("The skill name must be 80 characters or less.")
    return name


def _validate_content(content) -> str:
    text = content if isinstance(content, str) else ""
    if not text.strip():
        raise ValueError("The skill needs some instructions (SKILL.md text).")
    if len(text.encode("utf-8")) > MAX_CONTENT_BYTES:
        raise ValueError("The skill text must be 100 KB or less.")
    return text


# -- public API (called by the routes in localbotz_sidecar.py) --------
def list_skills(sidecar) -> dict:
    """{"marketplace": [...], "workspace": [...], "global": [...]}."""
    _init(sidecar)
    with sidecar._db_lock, sidecar._connect() as conn:
        rows = conn.execute(
            "SELECT * FROM skills ORDER BY scope, name").fetchall()
    out = {"marketplace": _marketplace_skills(), "workspace": [], "global": []}
    for row in rows:
        out[row["scope"]].append(_row_to_record(row))
    return out


def import_skill(sidecar, body: dict) -> dict:
    """Import a skill from text the UI sends (it reads a user-picked
    file with the browser File API; the sidecar never opens user
    paths). Body: {name, scope, source: "text"|"file", content?,
    filename?}."""
    _init(sidecar)
    body = body or {}
    scope = str(body.get("scope") or "").strip()
    if scope not in SCOPES:
        raise ValueError("Pick where the skill lives: Workspace or Global.")
    if str(body.get("source") or "text") not in ("text", "file"):
        raise ValueError("Unknown import source.")
    name = _validate_name(body.get("name"), body.get("filename"))
    content = _validate_content(body.get("content"))
    slug = _slug(name)
    with sidecar._db_lock, sidecar._connect() as conn:
        clash = conn.execute(
            "SELECT id FROM skills WHERE scope = ? AND "
            "(LOWER(name) = LOWER(?) OR slug = ?)",
            (scope, name, slug)).fetchone()
        if clash:
            raise ValueError(
                f"A {scope} skill named '{name}' already exists.")
    store = _store_dir(sidecar)
    folder = store / scope / slug
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(content, encoding="utf-8")
    _, desc = _parse_skill_md(content)
    if not desc:
        desc = ""
    now = int(time.time())
    record = {
        "id": "skill_" + secrets.token_hex(8),
        "name": name, "description": desc, "scope": scope,
        "path": f"{scope}/{slug}/SKILL.md",
        "updated_at": now,
    }
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute(
            "INSERT INTO skills (id, name, scope, slug, path, description, "
            "created_at, updated_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
            (record["id"], name, scope, slug, record["path"], desc, now, now))
    return record


def get_skill(sidecar, skid: str) -> dict | None:
    """The record plus the full SKILL.md text as ``content``."""
    _init(sidecar)
    for skill in _marketplace_skills():
        if skill["id"] == skid:
            text = (_marketplace_dir() / skid / "SKILL.md").read_text(
                encoding="utf-8", errors="replace")
            return {**skill, "content": text}
    row = _get_row(sidecar, skid)
    if not row:
        return None
    record = _row_to_record(row)
    path = _store_dir(sidecar) / row["path"]
    record["content"] = (path.read_text(encoding="utf-8", errors="replace")
                         if path.is_file() else "")
    return record


def update_skill(sidecar, skid: str, body: dict) -> dict | None:
    """Rename and/or replace the SKILL.md content (workspace/global
    only)."""
    _init(sidecar)
    if any(s["id"] == skid for s in _marketplace_skills()):
        raise ValueError("Shipped skills cannot be edited.")
    row = _get_row(sidecar, skid)
    if not row:
        return None
    body = body or {}
    patch: dict = {}
    if "name" in body:
        name = _validate_name(body.get("name"))
        with sidecar._db_lock, sidecar._connect() as conn:
            clash = conn.execute(
                "SELECT id FROM skills WHERE scope = ? AND LOWER(name) = LOWER(?) "
                "AND id != ?", (row["scope"], name, skid)).fetchone()
        if clash:
            raise ValueError(
                f"A {row['scope']} skill named '{name}' already exists.")
        patch["name"] = name
    if "content" in body:
        content = _validate_content(body.get("content"))
        path = _store_dir(sidecar) / row["path"]
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        _, desc = _parse_skill_md(content)
        patch["description"] = desc
    if not patch:
        return _row_to_record(row)
    patch["updated_at"] = int(time.time())
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute(
            "UPDATE skills SET " + ", ".join(f"{k} = ?" for k in patch) +
            " WHERE id = ?", (*patch.values(), skid))
    return _row_to_record(_get_row(sidecar, skid))


def delete_skill(sidecar, skid: str) -> bool:
    """Remove the row and its folder (workspace/global only)."""
    _init(sidecar)
    if any(s["id"] == skid for s in _marketplace_skills()):
        raise ValueError("Shipped skills cannot be uninstalled.")
    row = _get_row(sidecar, skid)
    if not row:
        return False
    with sidecar._db_lock, sidecar._connect() as conn:
        conn.execute("DELETE FROM skills WHERE id = ?", (skid,))
    shutil.rmtree(_store_dir(sidecar) / row["path"].rsplit("/", 1)[0],
                  ignore_errors=True)
    return True
