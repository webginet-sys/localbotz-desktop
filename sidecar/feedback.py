#!/usr/bin/env python3
"""LocalBotz Visual Feedback — backend core (Webginet Team, original).

Annotate screenshots / video frames, group them into project sheets,
turn the marks into an editable numbered change list, hand that list
(plus the original images) to a coding agent, then re-review only the
pages that changed.

Storage layout under ``<data_dir>``::

    feedback/store.json            sheets + pages + annotations (JSON)
    feedback/images/<page>.<ext>   original images, never modified
    exports/feedback-<slug>.zip    exported packages

Annotations live only in the JSON store, so the uploaded image file is
byte-for-byte the original. Coordinates are normalised floats in
``0..1`` (origin top-left), independent of the image's pixel size.

Stdlib only. The router/frontend wiring lives elsewhere; this module
is a plain store object the parent can expose over HTTP and MCP.
"""

from __future__ import annotations

import base64
import binascii
import copy
import io
import json
import math
import os
import re
import struct
import threading
import uuid
import zipfile
from datetime import datetime, timezone
from pathlib import Path

MAX_PAGES_PER_SHEET = 64
MAX_ANNOTATIONS_PER_PAGE = 500
MAX_IMAGE_BYTES = 10 * 1024 * 1024          # 10 MB per image
MAX_PACKAGE_BYTES = 128 * 1024 * 1024       # import zip size cap
MAX_PACKAGE_ENTRIES = 200
MAX_FEEDBACK_JSON_BYTES = 5 * 1024 * 1024
MAX_TITLE = 200
MAX_TEXT = 2000
MAX_AUTHOR = 100

ANNOTATION_KINDS = ("point", "box", "circle", "arrow", "text", "drag")
PAGE_STATUSES = ("pending", "done", "changed")
ANNOTATION_STATUSES = ("pending", "done")
IMAGE_EXTS = ("png", "jpg", "webp")
_CONTENT_TYPES = {"png": "image/png", "jpg": "image/jpeg",
                  "webp": "image/webp"}
_MIME_TO_EXT = {v: k for k, v in _CONTENT_TYPES.items()}
_MIME_TO_EXT["image/jpg"] = "jpg"
_DEFAULT_COLOR = "#e5484d"
_EPS = 1e-9

_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_COLOR_RE = re.compile(r"^(?:#[0-9a-fA-F]{3,8}|[A-Za-z]{1,32})$")
_DATA_URL_RE = re.compile(
    r"^data:([^;,]+)?(;base64)?,(.*)$", re.DOTALL)


class FeedbackError(Exception):
    """User-facing feedback error (message is safe to show as-is)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _slug(text: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")
    return (slug[:60].strip("-") or "feedback")


def _is_number(value) -> bool:
    return (isinstance(value, (int, float))
            and not isinstance(value, bool)
            and math.isfinite(value))


def _clean_text(value, field: str, limit: int, default: str = "") -> str:
    if value is None:
        return default
    if not isinstance(value, str):
        raise FeedbackError(f"{field} must be text")
    value = value.strip()
    if len(value) > limit:
        raise FeedbackError(f"{field} is too long (max {limit} characters)")
    return value


def _fmt_mmss(seconds) -> str | None:
    if seconds is None:
        return None
    total = int(round(float(seconds)))
    return f"{total // 60:02d}:{total % 60:02d}"


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%"


# ----------------------------------------------------------------------
# Image validation / dimensions
# ----------------------------------------------------------------------

def detect_image_ext(data: bytes) -> str | None:
    """Return 'png'/'jpg'/'webp' from magic bytes, else None."""
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if len(data) >= 12 and data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    return None


def _image_dimensions(data: bytes, ext: str):
    """Best-effort (width, height) from the header; (None, None) if
    the header is too short or unfamiliar. Never raises."""
    try:
        if ext == "png" and len(data) >= 24 and data[12:16] == b"IHDR":
            width, height = struct.unpack(">II", data[16:24])
            return width or None, height or None
        if ext == "jpg":
            i = 2
            while i + 9 < len(data):
                if data[i] != 0xFF:
                    i += 1
                    continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2):      # SOF0/1/2
                    height, width = struct.unpack(">HH", data[i + 5:i + 9])
                    return width or None, height or None
                if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:
                    i += 2
                    continue
                length = struct.unpack(">H", data[i + 2:i + 4])[0]
                if length < 2:
                    break
                i += 2 + length
        if ext == "webp" and len(data) >= 30:
            chunk = data[12:16]
            if chunk == b"VP8X":
                width = int.from_bytes(data[24:27], "little") + 1
                height = int.from_bytes(data[27:30], "little") + 1
                return width, height
            if chunk == b"VP8L" and len(data) >= 25:
                bits = int.from_bytes(data[21:25], "little")
                return (bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1
            if chunk == b"VP8 " and len(data) >= 30:
                width = struct.unpack("<H", data[26:28])[0] & 0x3FFF
                height = struct.unpack("<H", data[28:30])[0] & 0x3FFF
                return width or None, height or None
    except Exception:
        pass
    return None, None


def _decode_base64(value, field: str) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    if not isinstance(value, str):
        raise FeedbackError(f"{field} must be a base64 string")
    text = re.sub(r"\s+", "", value)
    try:
        return base64.b64decode(text, validate=True)
    except (binascii.Error, ValueError):
        raise FeedbackError(f"{field} is not valid base64")


def _validate_image(data: bytes, declared_ext: str | None) -> str:
    """Check size + magic bytes; return the real extension."""
    if not data:
        raise FeedbackError("image is empty")
    if len(data) > MAX_IMAGE_BYTES:
        raise FeedbackError(
            f"image is too large (max {MAX_IMAGE_BYTES // (1024 * 1024)} MB)",
            status=413)
    ext = detect_image_ext(data)
    if ext is None:
        raise FeedbackError(
            "unsupported image: only PNG, JPG and WebP are accepted")
    if declared_ext:
        declared = declared_ext.lower().lstrip(".")
        if declared == "jpeg":
            declared = "jpg"
        if declared not in IMAGE_EXTS:
            raise FeedbackError(
                "unsupported image type: only PNG, JPG and WebP "
                "are accepted")
        if declared != ext:
            raise FeedbackError(
                f"image content is {ext} but was declared as {declared}")
    return ext


# ----------------------------------------------------------------------
# Coordinate validation
# ----------------------------------------------------------------------

def _coord(value, field: str) -> float:
    if not _is_number(value):
        raise FeedbackError(f"{field} must be a number between 0 and 1")
    value = float(value)
    if value < -_EPS or value > 1 + _EPS:
        raise FeedbackError(f"{field} must be between 0 and 1 "
                            "(normalised coordinates)")
    return min(1.0, max(0.0, value))


def _size(value, field: str) -> float:
    value = _coord(value, field)
    if value <= 0:
        raise FeedbackError(f"{field} must be greater than 0")
    return value


def _rect(data, field: str) -> dict:
    if not isinstance(data, dict):
        raise FeedbackError(f"{field} must be an object with x, y, w, h")
    rect = {"x": _coord(data.get("x"), f"{field}.x"),
            "y": _coord(data.get("y"), f"{field}.y"),
            "w": _size(data.get("w"), f"{field}.w"),
            "h": _size(data.get("h"), f"{field}.h")}
    if rect["x"] + rect["w"] > 1 + 1e-6 or rect["y"] + rect["h"] > 1 + 1e-6:
        raise FeedbackError(f"{field} extends beyond the image")
    return rect


def _validate_annotation(raw: dict, existing: dict | None = None) -> dict:
    """Normalise + validate annotation fields (id/number/timestamps are
    handled by the caller). Raises FeedbackError on bad input."""
    kind = raw.get("kind") or (existing or {}).get("kind") or "point"
    if kind not in ANNOTATION_KINDS:
        raise FeedbackError(
            f"kind must be one of {', '.join(ANNOTATION_KINDS)}")
    ann = {"kind": kind}

    drag = raw.get("drag", (existing or {}).get("drag"))
    if kind == "drag":
        if not isinstance(drag, dict):
            raise FeedbackError(
                "drag annotations need drag.from and drag.to rectangles")
        frm = _rect(drag.get("from"), "drag.from")
        to = _rect(drag.get("to"), "drag.to")
        ann["drag"] = {
            "from": frm, "to": to,
            "delta": {"dx": round(to["x"] - frm["x"], 6),
                      "dy": round(to["y"] - frm["y"], 6),
                      "dw": round(to["w"] - frm["w"], 6),
                      "dh": round(to["h"] - frm["h"], 6)}}
        # Anchor fields mirror the source rect / target origin so
        # generic renderers can place the mark without drag maths.
        ann.update(x=frm["x"], y=frm["y"], w=frm["w"], h=frm["h"],
                   x2=to["x"], y2=to["y"])
    else:
        ann["drag"] = None
        base = existing or {}
        def pick(field):
            return raw[field] if field in raw else base.get(field)

        if pick("x") is None or pick("y") is None:
            raise FeedbackError(f"{kind} annotations need x and y")
        ann["x"] = _coord(pick("x"), "x")
        ann["y"] = _coord(pick("y"), "y")
        for field in ("w", "h"):
            value = pick(field)
            if kind in ("box", "circle") and value is None:
                raise FeedbackError(f"{kind} annotations need w and h")
            ann[field] = _size(value, field) if value is not None else None
        if ann["w"] is not None and ann["x"] + ann["w"] > 1 + 1e-6:
            raise FeedbackError("annotation extends beyond the image width")
        if ann["h"] is not None and ann["y"] + ann["h"] > 1 + 1e-6:
            raise FeedbackError("annotation extends beyond the image height")
        for field in ("x2", "y2"):
            value = pick(field)
            if kind == "arrow" and value is None:
                raise FeedbackError("arrow annotations need x2 and y2")
            ann[field] = _coord(value, field) if value is not None else None

    text = raw.get("text", raw.get("comment"))
    if text is None and existing:
        text = existing.get("text", "")
    text = _clean_text(text, "text", MAX_TEXT)
    ann["text"] = text
    ann["comment"] = text

    color = raw.get("color", (existing or {}).get("color") or _DEFAULT_COLOR)
    if not isinstance(color, str) or not _COLOR_RE.match(color.strip()):
        raise FeedbackError("color must be a hex value like #e5484d")
    ann["color"] = color.strip()

    status = raw.get("status", (existing or {}).get("status") or "pending")
    if status not in ANNOTATION_STATUSES:
        raise FeedbackError(
            f"annotation status must be one of "
            f"{', '.join(ANNOTATION_STATUSES)}")
    ann["status"] = status
    return ann


# ----------------------------------------------------------------------
# Human-readable summaries (change list)
# ----------------------------------------------------------------------

def _coords_summary(ann: dict) -> str:
    kind = ann["kind"]
    if kind == "drag" and ann.get("drag"):
        frm, to = ann["drag"]["from"], ann["drag"]["to"]
        return (f"from x {_pct(frm['x'])}, y {_pct(frm['y'])}, "
                f"w {_pct(frm['w'])}, h {_pct(frm['h'])} "
                f"to x {_pct(to['x'])}, y {_pct(to['y'])}, "
                f"w {_pct(to['w'])}, h {_pct(to['h'])}")
    if kind == "arrow":
        return (f"from x {_pct(ann['x'])}, y {_pct(ann['y'])} "
                f"to x {_pct(ann['x2'])}, y {_pct(ann['y2'])}")
    if kind in ("box", "circle"):
        return (f"x {_pct(ann['x'])}, y {_pct(ann['y'])}, "
                f"w {_pct(ann['w'])}, h {_pct(ann['h'])}")
    return f"x {_pct(ann['x'])}, y {_pct(ann['y'])}"


def _delta_summary(ann: dict) -> str | None:
    if ann["kind"] != "drag" or not ann.get("drag"):
        return None
    d = ann["drag"]["delta"]
    parts = []
    if abs(d["dx"]) > _EPS:
        parts.append(f"move {'right' if d['dx'] > 0 else 'left'} "
                     f"{_pct(abs(d['dx']))}")
    if abs(d["dy"]) > _EPS:
        parts.append(f"move {'down' if d['dy'] > 0 else 'up'} "
                     f"{_pct(abs(d['dy']))}")
    if abs(d["dw"]) > _EPS:
        parts.append(f"{'widen' if d['dw'] > 0 else 'narrow'} "
                     f"by {_pct(abs(d['dw']))}")
    if abs(d["dh"]) > _EPS:
        parts.append(f"{'taller' if d['dh'] > 0 else 'shorter'} "
                     f"by {_pct(abs(d['dh']))}")
    return ", ".join(parts) if parts else "no movement"


# ----------------------------------------------------------------------
# Store
# ----------------------------------------------------------------------

class FeedbackStore:
    """Sheets/pages/annotations persisted as JSON under ``data_dir``."""

    def __init__(self, data_dir, sidecar=None):
        self.data_dir = Path(data_dir)
        self.sidecar = sidecar
        self.root = self.data_dir / "feedback"
        self.images_dir = self.root / "images"
        self.exports_dir = self.data_dir / "exports"
        self.store_path = self.root / "store.json"
        self._lock = threading.RLock()
        self.images_dir.mkdir(parents=True, exist_ok=True)
        self._data = self._load()

    # -- persistence ---------------------------------------------------

    def _load(self) -> dict:
        if not self.store_path.exists():
            return {"version": 1, "sheets": {}, "pages": {}}
        try:
            data = json.loads(self.store_path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise FeedbackError(f"feedback store is unreadable: {exc}",
                                status=500)
        if not isinstance(data, dict):
            raise FeedbackError("feedback store is corrupt", status=500)
        data.setdefault("version", 1)
        data.setdefault("sheets", {})
        data.setdefault("pages", {})
        return data

    def _save(self) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.store_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(self._data, indent=2, ensure_ascii=False),
                       encoding="utf-8")
        os.replace(tmp, self.store_path)

    # -- lookups ---------------------------------------------------------

    def _sheet(self, sheet_id) -> dict:
        sheet = self._data["sheets"].get(sheet_id or "")
        if sheet is None:
            raise FeedbackError("sheet not found", status=404)
        return sheet

    def _page(self, page_id) -> dict:
        page = self._data["pages"].get(page_id or "")
        if page is None:
            raise FeedbackError("page not found", status=404)
        return page

    @staticmethod
    def _public(record: dict) -> dict:
        return copy.deepcopy(record)

    # -- sheets ----------------------------------------------------------

    def create_sheet(self, title=None, data: dict | None = None,
                     **kw) -> dict:
        """create_sheet(title, project=...) or create_sheet({title,...})"""
        if isinstance(title, dict):
            data, title = title, None
        payload = {**(data or {}), **kw}
        if title is not None:
            payload["title"] = title
        with self._lock:
            now = _now_iso()
            sheet = {
                "id": _new_id("sheet"),
                "title": _clean_text(payload.get("title"), "title",
                                     MAX_TITLE, "Untitled sheet")
                         or "Untitled sheet",
                "project": _clean_text(payload.get("project"), "project",
                                       MAX_TITLE) or None,
                "pages": [],
                "sent_at": None,
                "created_at": now,
                "updated_at": now,
            }
            self._data["sheets"][sheet["id"]] = sheet
            self._save()
            return self._sheet_view(sheet)

    def _sheet_view(self, sheet: dict) -> dict:
        view = self._public(sheet)
        view["page_count"] = len(sheet["pages"])
        return view

    def list_sheets(self) -> list[dict]:
        with self._lock:
            sheets = sorted(self._data["sheets"].values(),
                            key=lambda s: s["created_at"])
            return [self._sheet_view(s) for s in sheets]

    def get_sheet(self, sheet_id: str,
                  include_pages: bool = False) -> dict:
        with self._lock:
            sheet = self._sheet(sheet_id)
            view = self._sheet_view(sheet)
            if include_pages:
                view["pages_detail"] = [
                    self._public(self._data["pages"][pid])
                    for pid in sheet["pages"]
                    if pid in self._data["pages"]]
            return view

    def update_sheet(self, sheet_id: str, data: dict | None = None,
                     **kw) -> dict:
        payload = {**(data or {}), **kw}
        with self._lock:
            sheet = self._sheet(sheet_id)
            if "title" in payload:
                sheet["title"] = (_clean_text(payload["title"], "title",
                                              MAX_TITLE)
                                  or sheet["title"])
            if "project" in payload:
                sheet["project"] = (_clean_text(payload["project"],
                                                "project", MAX_TITLE)
                                    or None)
            sheet["updated_at"] = _now_iso()
            self._save()
            return self._sheet_view(sheet)

    def delete_sheet(self, sheet_id: str) -> dict:
        with self._lock:
            sheet = self._sheet(sheet_id)
            for page_id in list(sheet["pages"]):
                page = self._data["pages"].pop(page_id, None)
                if page:
                    self._remove_image_file(page)
            del self._data["sheets"][sheet_id]
            self._save()
            return {"deleted": True, "id": sheet_id}

    # -- pages -----------------------------------------------------------

    def _extract_image(self, payload: dict):
        """Return (bytes, ext) or (None, None) when no image supplied."""
        declared = payload.get("ext") or payload.get("image_ext")
        raw = None
        if payload.get("image_data_url"):
            match = _DATA_URL_RE.match(str(payload["image_data_url"]))
            if not match:
                raise FeedbackError("image_data_url is not a data URL")
            mime, is_b64, body = match.groups()
            if mime and mime.lower() in _MIME_TO_EXT:
                declared = declared or _MIME_TO_EXT[mime.lower()]
            elif mime and mime.lower().startswith("image/"):
                raise FeedbackError(
                    "unsupported image type: only PNG, JPG and WebP "
                    "are accepted")
            if not is_b64:
                raise FeedbackError("image_data_url must be base64-encoded")
            raw = _decode_base64(body, "image_data_url")
        elif payload.get("image_base64") is not None:
            raw = _decode_base64(payload["image_base64"], "image_base64")
        elif payload.get("image_bytes") is not None:
            raw = payload["image_bytes"]
            if not isinstance(raw, (bytes, bytearray)):
                raise FeedbackError("image_bytes must be bytes")
            raw = bytes(raw)
        if raw is None:
            return None, None
        return raw, _validate_image(raw, declared)

    @staticmethod
    def _video_timestamp(payload: dict):
        value = payload.get("video_timestamp_s",
                            payload.get("video_timestamp"))
        if value is None:
            return None
        if not _is_number(value) or float(value) < 0:
            raise FeedbackError(
                "video_timestamp_s must be a non-negative number")
        return float(value)

    def add_page(self, sheet_id: str, data: dict | None = None,
                 **kw) -> dict:
        """add_page(sheet_id, {title, image_data_url |
        image_base64+ext | image_bytes, video_timestamp_s, source,
        width, height})"""
        payload = {**(data or {}), **kw}
        with self._lock:
            sheet = self._sheet(sheet_id)
            if len(sheet["pages"]) >= MAX_PAGES_PER_SHEET:
                raise FeedbackError(
                    f"a sheet holds at most {MAX_PAGES_PER_SHEET} pages")
            raw, ext = self._extract_image(payload)
            width = height = None
            for field in ("width", "height"):
                value = payload.get(field)
                if value is not None:
                    if (not isinstance(value, int)
                            or isinstance(value, bool) or value <= 0):
                        raise FeedbackError(
                            f"{field} must be a positive integer")
            width, height = payload.get("width"), payload.get("height")
            page_id = _new_id("page")
            image_path = None
            if raw is not None:
                parsed_w, parsed_h = _image_dimensions(raw, ext)
                width = width or parsed_w
                height = height or parsed_h
                filename = f"{page_id}.{ext}"
                (self.images_dir / filename).write_bytes(raw)
                image_path = f"feedback/images/{filename}"
            now = _now_iso()
            page = {
                "id": page_id,
                "sheet_id": sheet_id,
                "title": _clean_text(payload.get("title"), "title",
                                     MAX_TITLE, "Untitled page")
                         or "Untitled page",
                "image_path": image_path,
                "width": width,
                "height": height,
                "video_timestamp_s": self._video_timestamp(payload),
                "source": _clean_text(payload.get("source"), "source",
                                      MAX_TITLE) or None,
                "status": "pending",
                "group_comments": [],
                "annotations": [],
                "review_round": 0,
                "changed_since_review": False,
                "sent_at": None,
                "created_at": now,
                "updated_at": now,
            }
            self._data["pages"][page_id] = page
            sheet["pages"].append(page_id)
            sheet["updated_at"] = now
            self._save()
            return self._public(page)

    def get_page(self, page_id: str) -> dict:
        with self._lock:
            return self._public(self._page(page_id))

    def list_pages(self, sheet_id: str) -> list[dict]:
        with self._lock:
            sheet = self._sheet(sheet_id)
            return [self._public(self._data["pages"][pid])
                    for pid in sheet["pages"]
                    if pid in self._data["pages"]]

    def update_page(self, page_id: str, data: dict | None = None,
                    **kw) -> dict:
        payload = {**(data or {}), **kw}
        with self._lock:
            page = self._page(page_id)
            if "title" in payload:
                page["title"] = (_clean_text(payload["title"], "title",
                                             MAX_TITLE) or page["title"])
            if "source" in payload:
                page["source"] = (_clean_text(payload["source"], "source",
                                              MAX_TITLE) or None)
            if ("video_timestamp_s" in payload
                    or "video_timestamp" in payload):
                page["video_timestamp_s"] = self._video_timestamp(payload)
            if "status" in payload:
                self._apply_page_status(page, payload["status"])
            page["updated_at"] = _now_iso()
            self._touch_sheet(page["sheet_id"])
            self._save()
            return self._public(page)

    def _remove_image_file(self, page: dict) -> None:
        rel = page.get("image_path")
        if not rel:
            return
        path = (self.data_dir / rel).resolve()
        if self.images_dir.resolve() in path.parents and path.exists():
            path.unlink()

    def delete_page(self, page_id: str) -> dict:
        with self._lock:
            page = self._page(page_id)
            sheet = self._data["sheets"].get(page["sheet_id"])
            if sheet and page_id in sheet["pages"]:
                sheet["pages"].remove(page_id)
                sheet["updated_at"] = _now_iso()
            self._remove_image_file(page)
            del self._data["pages"][page_id]
            self._save()
            return {"deleted": True, "id": page_id}

    def _touch_sheet(self, sheet_id: str) -> None:
        sheet = self._data["sheets"].get(sheet_id)
        if sheet:
            sheet["updated_at"] = _now_iso()

    # -- image serving ---------------------------------------------------

    def read_page_image(self, page_id: str):
        """Return (bytes, content_type) for the page's original image."""
        with self._lock:
            page = self._page(page_id)
            rel = page.get("image_path")
            if not rel:
                raise FeedbackError("page has no image", status=404)
            path = (self.data_dir / rel).resolve()
            if self.images_dir.resolve() not in path.parents:
                raise FeedbackError("image path is invalid", status=500)
            if not path.exists():
                raise FeedbackError("image file is missing", status=404)
            ext = path.suffix.lower().lstrip(".")
            return path.read_bytes(), _CONTENT_TYPES.get(
                ext, "application/octet-stream")

    def page_image_data_url(self, page_id: str) -> str:
        data, content_type = self.read_page_image(page_id)
        encoded = base64.b64encode(data).decode("ascii")
        return f"data:{content_type};base64,{encoded}"

    get_page_image_data_url = page_image_data_url

    # -- annotations -----------------------------------------------------

    def add_annotation(self, page_id: str, data: dict | None = None,
                       **kw) -> dict:
        payload = {**(data or {}), **kw}
        with self._lock:
            page = self._page(page_id)
            if len(page["annotations"]) >= MAX_ANNOTATIONS_PER_PAGE:
                raise FeedbackError(
                    f"a page holds at most {MAX_ANNOTATIONS_PER_PAGE} "
                    "annotations")
            fields = _validate_annotation(payload)
            number = max((a["number"] for a in page["annotations"]),
                         default=0) + 1
            now = _now_iso()
            ann = {"id": _new_id("ann"), "number": number, **fields,
                   "created_at": now, "updated_at": now}
            page["annotations"].append(ann)
            page["updated_at"] = now
            self._touch_sheet(page["sheet_id"])
            self._save()
            return self._public(ann)

    def list_annotations(self, page_id: str) -> list[dict]:
        with self._lock:
            page = self._page(page_id)
            return self._public(sorted(page["annotations"],
                                       key=lambda a: a["number"]))

    def _annotation(self, page: dict, annotation_id: str) -> dict:
        for ann in page["annotations"]:
            if ann["id"] == annotation_id:
                return ann
        raise FeedbackError("annotation not found", status=404)

    def update_annotation(self, page_id: str, annotation_id: str,
                          data: dict | None = None, **kw) -> dict:
        payload = {**(data or {}), **kw}
        with self._lock:
            page = self._page(page_id)
            ann = self._annotation(page, annotation_id)
            fields = _validate_annotation(payload, existing=ann)
            ann.update(fields)          # id/number/created_at unchanged
            ann["updated_at"] = _now_iso()
            page["updated_at"] = ann["updated_at"]
            self._touch_sheet(page["sheet_id"])
            self._save()
            return self._public(ann)

    def delete_annotation(self, page_id: str,
                          annotation_id: str) -> dict:
        with self._lock:
            page = self._page(page_id)
            ann = self._annotation(page, annotation_id)
            page["annotations"].remove(ann)
            page["updated_at"] = _now_iso()
            self._touch_sheet(page["sheet_id"])
            self._save()
            return {"deleted": True, "id": annotation_id}

    def renumber_annotations(self, page_id: str) -> list[dict]:
        """Close numbering gaps, keeping the current order."""
        with self._lock:
            page = self._page(page_id)
            ordered = sorted(page["annotations"],
                             key=lambda a: a["number"])
            for index, ann in enumerate(ordered, start=1):
                ann["number"] = index
            page["annotations"] = ordered
            page["updated_at"] = _now_iso()
            self._save()
            return self._public(ordered)

    # -- review loop -------------------------------------------------------

    @staticmethod
    def _apply_page_status(page: dict, status) -> None:
        if status not in PAGE_STATUSES:
            raise FeedbackError(
                f"page status must be one of {', '.join(PAGE_STATUSES)}")
        page["status"] = status
        if status == "done":
            page["changed_since_review"] = False
        elif status == "changed":
            page["changed_since_review"] = True

    def set_page_status(self, page_id: str, status: str) -> dict:
        with self._lock:
            page = self._page(page_id)
            self._apply_page_status(page, status)
            page["updated_at"] = _now_iso()
            self._touch_sheet(page["sheet_id"])
            self._save()
            return self._public(page)

    def mark_changed(self, page_id: str) -> dict:
        """Flag a page as changed since its last review, so it comes
        back into the re-review list."""
        return self.set_page_status(page_id, "changed")

    mark_page_changed = mark_changed

    def pages_needing_review(self, sheet_id: str | None = None
                             ) -> list[dict]:
        """Pending and changed pages only — done pages stay out."""
        with self._lock:
            if sheet_id:
                pages = self.list_pages(sheet_id)
            else:
                pages = [self._public(p)
                         for p in self._data["pages"].values()]
            return [p for p in pages if p["status"] in ("pending",
                                                        "changed")]

    def add_group_comment(self, page_id: str, data=None, **kw) -> dict:
        """add_group_comment(page_id, {author, text}) or
        add_group_comment(page_id, text, author=...)"""
        if isinstance(data, str):
            data = {"text": data}
        payload = {**(data or {}), **kw}
        with self._lock:
            page = self._page(page_id)
            text = _clean_text(payload.get("text"), "text", MAX_TEXT)
            if not text:
                raise FeedbackError("comment text is required")
            comment = {
                "id": _new_id("comment"),
                "author": _clean_text(payload.get("author"), "author",
                                      MAX_AUTHOR, "Reviewer") or "Reviewer",
                "text": text,
                "ts": _now_iso(),
            }
            page["group_comments"].append(comment)
            page["updated_at"] = comment["ts"]
            self._touch_sheet(page["sheet_id"])
            self._save()
            return self._public(comment)

    def list_group_comments(self, page_id: str) -> list[dict]:
        with self._lock:
            return self._public(self._page(page_id)["group_comments"])

    # -- change list -------------------------------------------------------

    def _resolve_scope(self, sheet_id, page_id):
        """Return (sheet, [pages]) for a sheet- or page-scoped call.
        A lone positional id may name either a sheet or a page."""
        if page_id:
            page = self._page(page_id)
            return self._sheet(page["sheet_id"]), [page]
        if sheet_id in self._data["pages"] \
                and sheet_id not in self._data["sheets"]:
            page = self._data["pages"][sheet_id]
            return self._sheet(page["sheet_id"]), [page]
        sheet = self._sheet(sheet_id)
        pages = [self._data["pages"][pid] for pid in sheet["pages"]
                 if pid in self._data["pages"]]
        return sheet, pages

    def generate_change_list(self, sheet_id: str | None = None,
                             page_id: str | None = None,
                             include_done: bool = False) -> dict:
        """Deterministic, editable plain-text change list built from
        the annotations (no model involved). Done annotations are
        skipped unless ``include_done`` is set."""
        with self._lock:
            sheet, pages = self._resolve_scope(sheet_id, page_id)
            items = []
            lines = [f"Change list — {sheet['title']}",
                     "(Generated from the annotations — edit freely "
                     "before sending.)", ""]
            counter = 0
            for page in pages:
                anns = [a for a in sorted(page["annotations"],
                                          key=lambda a: a["number"])
                        if include_done or a["status"] != "done"]
                stamp = _fmt_mmss(page.get("video_timestamp_s"))
                if not anns and not page["group_comments"]:
                    continue
                header = f"Page: {page['title']}"
                if stamp:
                    header += f" (video {stamp})"
                lines.append(header)
                for ann in anns:
                    counter += 1
                    coords = _coords_summary(ann)
                    delta = _delta_summary(ann)
                    comment = ann.get("text") or "(no comment)"
                    item = {
                        "page": page["title"],
                        "page_id": page["id"],
                        "number": ann["number"],
                        "annotation_id": ann["id"],
                        "kind": ann["kind"],
                        "coords_summary": coords,
                        "coords": coords,
                        "delta_summary": delta,
                        "delta": delta,
                        "video_timestamp": stamp,
                        "video_timestamp_s":
                            page.get("video_timestamp_s"),
                        "comment": ann.get("text") or "",
                    }
                    items.append(item)
                    line = (f"{counter}. [{page['title']} "
                            f"#{ann['number']}] {ann['kind']} at "
                            f"{coords}")
                    if stamp:
                        line += f" (video {stamp})"
                    if delta:
                        line += f" — {delta}"
                    line += f": {comment}"
                    lines.append(line)
                for comment in page["group_comments"]:
                    lines.append(f"   Group note "
                                 f"({comment['author']}): "
                                 f"{comment['text']}")
                lines.append("")
            if not items:
                lines.append("No pending changes.")
            return {"sheet_id": sheet["id"],
                    "page_id": page_id,
                    "text": "\n".join(lines).strip() + "\n",
                    "items": items}

    # -- coding-agent payload ----------------------------------------------

    def coding_task_payload(self, sheet_id: str | None = None,
                            page_id: str | None = None,
                            project: str | None = None,
                            mark_sent: bool = True) -> dict:
        """Payload the UI/parent hands to a coding task. By default
        this records ``sent_at``, bumps each included page's review
        round and returns the pages to ``pending`` (awaiting review
        of the fix); pass ``mark_sent=False`` for a pure preview."""
        with self._lock:
            sheet, pages = self._resolve_scope(sheet_id, page_id)
            change_list = self.generate_change_list(
                sheet_id=sheet["id"],
                page_id=pages[0]["id"] if page_id or len(pages) == 1
                and sheet_id in self._data["pages"] else None)
            sent_at = _now_iso() if mark_sent else sheet.get("sent_at")
            feedback_pages = []
            image_paths = []
            for page in pages:
                if mark_sent:
                    page["sent_at"] = sent_at
                    page["status"] = "pending"
                    page["changed_since_review"] = False
                    page["review_round"] = page.get("review_round", 0) + 1
                    page["updated_at"] = sent_at
                feedback_pages.append({
                    "id": page["id"],
                    "title": page["title"],
                    "image_path": page.get("image_path"),
                    "video_timestamp_s": page.get("video_timestamp_s"),
                    "status": page["status"],
                    "review_round": page.get("review_round", 0),
                    "group_comments": copy.deepcopy(
                        page["group_comments"]),
                    "annotations": copy.deepcopy(sorted(
                        page["annotations"], key=lambda a: a["number"])),
                })
                if page.get("image_path"):
                    image_paths.append(
                        str((self.data_dir / page["image_path"]).resolve()))
            if mark_sent:
                sheet["sent_at"] = sent_at
                sheet["updated_at"] = sent_at
                self._save()
            project_name = project or sheet.get("project")
            task_lines = [
                "Apply the visual feedback changes below"
                + (f" to the project \"{project_name}\"."
                   if project_name else "."),
                "Coordinates are percentages of the screenshot size "
                "(origin top-left). The original screenshots are "
                "listed in image_paths and must not be modified. "
                "Work through the numbered items in order and report "
                "what you changed for each number.",
                "",
                change_list["text"].rstrip(),
            ]
            return {
                "sheet_id": sheet["id"],
                "page_id": page_id,
                "project": project_name,
                "sent_at": sent_at,
                "task_text": "\n".join(task_lines) + "\n",
                "change_list": change_list,
                "feedback_json": {
                    "sheet": {"id": sheet["id"],
                              "title": sheet["title"],
                              "project": sheet.get("project"),
                              "sent_at": sent_at},
                    "pages": feedback_pages,
                },
                "image_paths": image_paths,
            }

    # -- export / import -----------------------------------------------------

    def export_package(self, sheet_id: str) -> dict:
        """Write exports/feedback-<slug>.zip with feedback.json and
        images/. Returns {path, filename, sheet_id, size}."""
        with self._lock:
            sheet, pages = self._resolve_scope(sheet_id, None)
            self.exports_dir.mkdir(parents=True, exist_ok=True)
            filename = f"feedback-{_slug(sheet['title'])}.zip"
            path = self.exports_dir / filename
            exported_pages = []
            for page in pages:
                entry = copy.deepcopy(page)
                entry["image_file"] = (Path(page["image_path"]).name
                                       if page.get("image_path") else None)
                exported_pages.append(entry)
            manifest = {
                "format": "localbotz-feedback",
                "version": 1,
                "exported_at": _now_iso(),
                "sheet": {k: sheet[k] for k in
                          ("id", "title", "project", "created_at",
                           "updated_at", "sent_at")},
                "pages": exported_pages,
            }
            tmp = path.with_suffix(".zip.tmp")
            with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("feedback.json",
                            json.dumps(manifest, indent=2,
                                       ensure_ascii=False))
                for page in pages:
                    if page.get("image_path"):
                        source = self.data_dir / page["image_path"]
                        if source.exists():
                            zf.write(source,
                                     f"images/{source.name}")
            os.replace(tmp, path)
            return {"path": str(path), "filename": filename,
                    "sheet_id": sheet["id"], "size": path.stat().st_size}

    def import_package(self, source) -> dict:
        """Import a package from a zip path, raw bytes, base64 string,
        or {path|zip_path|base64|zip_base64}. Traversal-safe; the new
        sheet/pages/annotations all get fresh ids."""
        raw = self._package_bytes(source)
        if len(raw) > MAX_PACKAGE_BYTES:
            raise FeedbackError("package is too large", status=413)
        try:
            archive = zipfile.ZipFile(io.BytesIO(raw))
        except zipfile.BadZipFile:
            raise FeedbackError("package is not a valid zip file")
        with archive:
            infos = archive.infolist()
            if len(infos) > MAX_PACKAGE_ENTRIES:
                raise FeedbackError("package has too many files")
            names = {}
            total = 0
            for info in infos:
                name = info.filename.replace("\\", "/")
                if (name.startswith("/") or ".." in name.split("/")
                        or re.match(r"^[A-Za-z]:", name)):
                    raise FeedbackError(
                        f"unsafe path in package: {info.filename}")
                if info.is_dir():
                    continue
                total += info.file_size
                if total > MAX_PACKAGE_BYTES:
                    raise FeedbackError("package contents are too large",
                                        status=413)
                names[name] = info
            if "feedback.json" not in names:
                raise FeedbackError("package has no feedback.json")
            info = names["feedback.json"]
            if info.file_size > MAX_FEEDBACK_JSON_BYTES:
                raise FeedbackError("feedback.json is too large",
                                    status=413)
            try:
                manifest = json.loads(archive.read(info).decode("utf-8"))
            except (ValueError, UnicodeDecodeError):
                raise FeedbackError("feedback.json is not valid JSON")
            if not isinstance(manifest, dict) \
                    or not isinstance(manifest.get("pages"), list):
                raise FeedbackError("feedback.json has no pages list")
            if len(manifest["pages"]) > MAX_PAGES_PER_SHEET:
                raise FeedbackError(
                    f"a sheet holds at most {MAX_PAGES_PER_SHEET} pages")

            # Validate every page/image before writing anything.
            prepared = []
            for entry in manifest["pages"]:
                if not isinstance(entry, dict):
                    raise FeedbackError("package page is not an object")
                image_raw = image_ext = None
                image_file = entry.get("image_file") or (
                    Path(entry["image_path"]).name
                    if entry.get("image_path") else None)
                if image_file:
                    key = f"images/{Path(str(image_file)).name}"
                    if key not in names:
                        raise FeedbackError(
                            f"package is missing {key}")
                    member = names[key]
                    if member.file_size > MAX_IMAGE_BYTES:
                        raise FeedbackError("packaged image is too large",
                                            status=413)
                    image_raw = archive.read(member)
                    declared = Path(key).suffix
                    image_ext = _validate_image(image_raw, declared)
                annotations = []
                for ann in entry.get("annotations") or []:
                    if not isinstance(ann, dict):
                        raise FeedbackError(
                            "package annotation is not an object")
                    fields = _validate_annotation(ann)
                    number = ann.get("number")
                    annotations.append((fields, number))
                if len(annotations) > MAX_ANNOTATIONS_PER_PAGE:
                    raise FeedbackError("too many annotations on a page")
                comments = []
                for comment in entry.get("group_comments") or []:
                    if isinstance(comment, dict) and comment.get("text"):
                        comments.append({
                            "author": _clean_text(
                                comment.get("author"), "author",
                                MAX_AUTHOR, "Reviewer") or "Reviewer",
                            "text": _clean_text(comment["text"], "text",
                                                MAX_TEXT)})
                status = entry.get("status")
                prepared.append({
                    "title": _clean_text(entry.get("title"), "title",
                                         MAX_TITLE, "Untitled page")
                             or "Untitled page",
                    "image_raw": image_raw, "image_ext": image_ext,
                    "width": entry.get("width")
                             if isinstance(entry.get("width"), int)
                             and not isinstance(entry.get("width"), bool)
                             and entry["width"] > 0 else None,
                    "height": entry.get("height")
                              if isinstance(entry.get("height"), int)
                              and not isinstance(entry.get("height"), bool)
                              and entry["height"] > 0 else None,
                    "video_timestamp_s": self._video_timestamp(entry),
                    "source": _clean_text(entry.get("source"), "source",
                                          MAX_TITLE) or None,
                    "status": status if status in PAGE_STATUSES
                              else "pending",
                    "review_round": entry.get("review_round")
                                    if isinstance(entry.get("review_round"),
                                                  int) else 0,
                    "annotations": annotations,
                    "group_comments": comments,
                })

        sheet_meta = manifest.get("sheet") or {}
        with self._lock:
            sheet = self.create_sheet(
                _clean_text(sheet_meta.get("title"), "title", MAX_TITLE,
                            "Imported sheet") or "Imported sheet",
                project=_clean_text(sheet_meta.get("project"), "project",
                                    MAX_TITLE) or None)
            written = []
            try:
                for entry in prepared:
                    payload = {"title": entry["title"],
                               "video_timestamp_s":
                                   entry["video_timestamp_s"],
                               "source": entry["source"],
                               "width": entry["width"],
                               "height": entry["height"]}
                    if entry["image_raw"] is not None:
                        payload["image_bytes"] = entry["image_raw"]
                        payload["ext"] = entry["image_ext"]
                    page = self.add_page(sheet["id"], payload)
                    written.append(page["id"])
                    stored = self._data["pages"][page["id"]]
                    stored["status"] = entry["status"]
                    stored["changed_since_review"] = \
                        entry["status"] == "changed"
                    stored["review_round"] = entry["review_round"]
                    used_numbers = set()
                    for fields, number in entry["annotations"]:
                        if (not isinstance(number, int)
                                or isinstance(number, bool)
                                or number < 1 or number in used_numbers):
                            number = max(used_numbers, default=0) + 1
                        used_numbers.add(number)
                        now = _now_iso()
                        stored["annotations"].append({
                            "id": _new_id("ann"), "number": number,
                            **fields, "created_at": now,
                            "updated_at": now})
                    for comment in entry["group_comments"]:
                        stored["group_comments"].append({
                            "id": _new_id("comment"), **comment,
                            "ts": _now_iso()})
                self._save()
            except Exception:
                for page_id in written:
                    page = self._data["pages"].pop(page_id, None)
                    if page:
                        self._remove_image_file(page)
                self._data["sheets"].pop(sheet["id"], None)
                self._save()
                raise
            return self.get_sheet(sheet["id"], include_pages=True)

    @staticmethod
    def _package_bytes(source) -> bytes:
        if isinstance(source, (bytes, bytearray)):
            return bytes(source)
        if isinstance(source, dict):
            for key in ("path", "zip_path"):
                if source.get(key):
                    return FeedbackStore._package_bytes(source[key])
            for key in ("base64", "zip_base64", "data"):
                if source.get(key):
                    return _decode_base64(source[key], "package")
            raise FeedbackError(
                "package needs a path or base64 content")
        if isinstance(source, (str, os.PathLike)):
            path = Path(source)
            if path.exists() and path.is_file():
                if path.stat().st_size > MAX_PACKAGE_BYTES:
                    raise FeedbackError("package is too large", status=413)
                return path.read_bytes()
            if isinstance(source, str) and len(source) > 100:
                return _decode_base64(source, "package")
            raise FeedbackError("package file not found", status=404)
        raise FeedbackError("unsupported package source")

    # -- MCP data helpers ----------------------------------------------------

    def list_feedback(self) -> list[dict]:
        """Sheet summaries for MCP / list views."""
        with self._lock:
            summaries = []
            for sheet in self.list_sheets():
                pages = [self._data["pages"][pid]
                         for pid in sheet["pages"]
                         if pid in self._data["pages"]]
                summaries.append({
                    "id": sheet["id"],
                    "title": sheet["title"],
                    "project": sheet.get("project"),
                    "page_count": len(pages),
                    "annotation_count": sum(
                        len(p["annotations"]) for p in pages),
                    "pending_pages": sum(
                        1 for p in pages if p["status"] == "pending"),
                    "changed_pages": sum(
                        1 for p in pages if p["status"] == "changed"),
                    "done_pages": sum(
                        1 for p in pages if p["status"] == "done"),
                    "sent_at": sheet.get("sent_at"),
                    "created_at": sheet["created_at"],
                    "updated_at": sheet["updated_at"],
                })
            return summaries

    def get_feedback(self, sheet_id: str) -> dict:
        """Full sheet + pages (with annotations) for MCP / detail views."""
        with self._lock:
            sheet = self.get_sheet(sheet_id)
            return {"sheet": sheet, "pages": self.list_pages(sheet_id)}
