#!/usr/bin/env python3
"""LocalBotz Design Drawings — backend core (Webginet Team).

Floor plans, office/CCTV layouts, network diagrams, flowcharts and
video thumbnails as plain JSON under
``<data_dir>/library/drawings/{id}.json`` plus an ``index.json`` of
summaries. Coordinates live in the drawing's own unit space: a
30 x 20 ``m`` CCTV layout is drawn in metres, a 1080 x 1920 thumbnail
in pixels (``unit`` still records m/ft for dimension/cable maths).

A drawing is ``{id, title, template, space_id, quotation_id, project,
goal_id, width, height, unit, shapes[], layers[], created, updated}``
(plus ``created_at``/``updated_at`` aliases). A shape is ``{id, type,
x, y, w, h, points[], text, color, fill, stroke_width, rotation,
layer_id, symbol, fov_angle, fov_range, label}`` with type one of
line/rect/circle/polygon/text/freehand/symbol/dimension. ``points``
are ``[x, y]`` pairs. ``rotation`` is degrees clockwise (SVG sense);
for cameras it is also the direction the FOV cone points (0 = east).

AI helpers use an injectable ``chat_fn(messages) -> str | {"text": …}``
and fall back to Creator Hub's ``hub-cheap`` alias via
``hub_client.chat_once`` when a sidecar is supplied. ``ai_layout``
never fails for being offline: it falls back to a heuristic starter
layout and says so (``source: "fallback"``). PNG export is a frontend
job (canvas render of the SVG); the backend returns the SVG plus a
note via :meth:`DrawingStore.export_png_note`.

Stdlib only.
"""

from __future__ import annotations

import copy
import json
import math
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from xml.sax.saxutils import escape as _xml_escape

SHAPE_TYPES = ("line", "rect", "circle", "polygon", "text",
               "freehand", "symbol", "dimension")
TEMPLATES = ("floor-plan", "office-layout", "cctv-layout",
             "network-diagram", "flowchart", "thumbnail-9-16",
             "thumbnail-16-9")
UNITS = ("m", "ft")
MAX_SHAPES = 2000
MAX_POINTS = 2000
MAX_LAYERS = 50
MAX_TEXT = 500
MAX_LABEL = 200
_COORD_LIMIT = 100_000.0
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{0,79}$")
_HEX_RE = re.compile(r"^#(?:[0-9a-fA-F]{3}|[0-9a-fA-F]{6}|"
                     r"[0-9a-fA-F]{8})$")
_NUMBER_RE = re.compile(r"-?\d+(?:\.\d+)?")

# Symbol catalog: id -> (name, category, default w, default h) in
# metres on a ~30-unit-wide plan; scaled to the canvas when placed
# without an explicit size.
_SYMBOL_DEFS = {
    "camera-bullet": ("Bullet camera", "cctv", 1.4, 0.7),
    "camera-dome": ("Dome camera", "cctv", 1.0, 1.0),
    "camera-ptz": ("PTZ camera", "cctv", 1.1, 1.1),
    "nvr": ("NVR", "cctv", 2.0, 1.0),
    "switch": ("Network switch", "network", 1.8, 0.8),
    "router": ("Router", "network", 1.6, 0.9),
    "pc": ("PC", "office", 1.4, 1.1),
    "door": ("Door", "building", 1.2, 1.2),
    "window": ("Window", "building", 1.8, 0.5),
    "desk": ("Desk", "office", 2.2, 1.1),
    "chair": ("Chair", "office", 0.9, 0.9),
    "person": ("Person", "people", 0.8, 1.4),
    "arrow": ("Arrow", "annotation", 2.0, 0.6),
    "callout": ("Callout", "annotation", 3.0, 1.4),
}
SYMBOLS = tuple(_SYMBOL_DEFS)
CAMERA_SYMBOLS = ("camera-bullet", "camera-dome", "camera-ptz")
_SYMBOL_ALIASES = {
    "bullet": "camera-bullet", "bullet-camera": "camera-bullet",
    "dome": "camera-dome", "dome-camera": "camera-dome",
    "ptz": "camera-ptz", "ptz-camera": "camera-ptz",
    "camera": "camera-dome", "cctv-camera": "camera-dome",
    "computer": "pc", "workstation": "pc", "laptop": "pc",
    "poe-switch": "switch", "network-switch": "switch",
    "dvr": "nvr", "recorder": "nvr",
}
_CAMERA_FOV = {"camera-bullet": (90.0, 8.0), "camera-dome": (110.0, 6.0),
               "camera-ptz": (60.0, 12.0)}
_TEMPLATE_ALIASES = {
    "floor_plan": "floor-plan", "floorplan": "floor-plan",
    "office": "office-layout", "cctv": "cctv-layout",
    "network": "network-diagram", "flow-chart": "flowchart",
    "thumbnail": "thumbnail-9-16", "thumbnail-9x16": "thumbnail-9-16",
    "thumbnail-16x9": "thumbnail-16-9", "blank": "", "custom": "",
    "none": "",
}
_UNIT_ALIASES = {"m": "m", "metre": "m", "metres": "m", "meter": "m",
                 "meters": "m", "ft": "ft", "foot": "ft", "feet": "ft"}


class DrawingError(Exception):
    """User-facing drawing error (message is safe to show as-is)."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat().replace("+00:00", "Z")


def _new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


def _clean_str(value, limit: int = 500) -> str:
    if value is None:
        return ""
    return str(value).strip()[:limit]


def _slug(text: str, fallback: str = "drawing") -> str:
    slug = re.sub(r"[^A-Za-z0-9]+", "-", str(text or "")).strip("-")
    return slug[:80].rstrip("-") or fallback


def _fmt(value: float) -> str:
    text = f"{float(value):.3f}".rstrip("0").rstrip(".")
    return text if text not in ("-0", "") else "0"


def normalize_template(value) -> str:
    text = _clean_str(value, 60).lower().replace(" ", "-")
    text = _TEMPLATE_ALIASES.get(text, text)
    if text and text not in TEMPLATES:
        raise DrawingError(
            "template must be one of: " + ", ".join(TEMPLATES)
            + " (or blank for a custom drawing).")
    return text


def normalize_symbol(value) -> str:
    text = _clean_str(value, 60).lower().replace("_", "-").replace(" ", "-")
    text = _SYMBOL_ALIASES.get(text, text)
    if text not in _SYMBOL_DEFS:
        raise DrawingError(
            "symbol must be one of: " + ", ".join(SYMBOLS) + ".")
    return text


def _num(value, field: str, default=0.0, lo=-_COORD_LIMIT,
         hi=_COORD_LIMIT, clamp: bool = False) -> float:
    if value is None or value == "":
        return float(default)
    if isinstance(value, bool):
        if clamp:
            return float(default)
        raise DrawingError(f"{field} must be a number.")
    try:
        number = float(value)
    except (TypeError, ValueError):
        if clamp:
            return float(default)
        raise DrawingError(f"{field} must be a number.")
    if not math.isfinite(number):
        if clamp:
            return float(default)
        raise DrawingError(f"{field} must be a finite number.")
    if clamp:
        return min(hi, max(lo, number))
    if number < lo or number > hi:
        raise DrawingError(f"{field} must be between {_fmt(lo)} and "
                           f"{_fmt(hi)}.")
    return number


def _color(value, field: str, default: str, clamp: bool = False) -> str:
    text = _clean_str(value, 32).lower()
    if not text:
        return default
    if text in ("none", "transparent"):
        return "none"
    if _HEX_RE.match(text):
        if len(text) == 4:  # #rgb -> #rrggbb
            text = "#" + "".join(c * 2 for c in text[1:])
        return text
    if clamp:
        return default
    raise DrawingError(
        f"{field} must be a hex colour like #1f6feb (or 'none').")


def _points(value, clamp: bool = False) -> list:
    if value is None or value == "":
        return []
    if not isinstance(value, (list, tuple)):
        if clamp:
            return []
        raise DrawingError("points must be a list of [x, y] pairs.")
    if len(value) > MAX_POINTS:
        if not clamp:
            raise DrawingError(
                f"A shape can have at most {MAX_POINTS} points.")
        value = value[:MAX_POINTS]
    points = []
    for entry in value:
        if isinstance(entry, dict):
            raw_x, raw_y = entry.get("x"), entry.get("y")
        elif isinstance(entry, (list, tuple)) and len(entry) >= 2:
            raw_x, raw_y = entry[0], entry[1]
        else:
            if clamp:
                continue
            raise DrawingError("Each point must be an [x, y] pair.")
        points.append([
            _num(raw_x, "point x", clamp=clamp),
            _num(raw_y, "point y", clamp=clamp),
        ])
    return points


def _text_field(value, field: str, limit: int, clamp: bool) -> str:
    if value is None:
        return ""
    text = str(value)
    if len(text) > limit:
        if not clamp:
            raise DrawingError(
                f"{field} is too long (max {limit} characters).")
        text = text[:limit]
    return text.strip() if field == "label" else text


def validate_shape(raw, *, canvas=None, clamp: bool = False) -> dict:
    """Normalise one shape or raise :class:`DrawingError`.

    With ``clamp=True`` (AI output) out-of-range numbers are clamped,
    bad colours/text fall back/truncate, and only a shape with no
    usable type/symbol/points still raises so the caller can skip it.
    ``canvas`` is ``(width, height)`` used for size/stroke defaults
    and, when clamping, for keeping the shape on the canvas.
    """
    if not isinstance(raw, dict):
        raise DrawingError("Each shape must be an object.")
    shape_type = _clean_str(raw.get("type"), 30).lower()
    if shape_type not in SHAPE_TYPES:
        raise DrawingError(
            "shape type must be one of: " + ", ".join(SHAPE_TYPES) + ".")
    width, height = (canvas or (30.0, 20.0))
    scale = max(width, height) / 30.0 or 1.0
    shape_id = _clean_str(raw.get("id"), 80)
    if shape_id and not _ID_RE.match(shape_id):
        if not clamp:
            raise DrawingError("shape id contains invalid characters.")
        shape_id = ""
    symbol = ""
    if shape_type == "symbol" or raw.get("symbol"):
        symbol = normalize_symbol(raw.get("symbol"))
    default_w = default_h = 0.0
    if shape_type == "symbol":
        default_w = _SYMBOL_DEFS[symbol][2] * scale
        default_h = _SYMBOL_DEFS[symbol][3] * scale
    elif shape_type == "text":
        default_w, default_h = width / 4.0, max(height / 20.0, 0.5)
    signed = shape_type in ("line", "dimension")
    lo = -_COORD_LIMIT if signed else 0.0
    w = _num(raw.get("w"), "shape w", default_w, lo, _COORD_LIMIT, clamp)
    h = _num(raw.get("h"), "shape h", default_h, lo, _COORD_LIMIT, clamp)
    points = _points(raw.get("points"), clamp=clamp)
    if shape_type == "polygon" and not points:
        points = [[0, 0], [1, 0], [0.5, 1]]  # replaced below from box
        x0 = _num(raw.get("x"), "shape x", 0, clamp=clamp)
        y0 = _num(raw.get("y"), "shape y", 0, clamp=clamp)
        points = [[x0, y0], [x0 + w, y0], [x0 + w / 2.0, y0 + h]]
    if shape_type == "polygon" and len(points) < 3:
        raise DrawingError("A polygon needs at least 3 points.")
    if shape_type == "freehand" and len(points) < 2:
        raise DrawingError("A freehand shape needs at least 2 points.")
    if shape_type in ("line", "dimension") and points and len(points) < 2:
        if clamp:
            points = []
        else:
            raise DrawingError(
                f"A {shape_type} needs 2 points (or x/y/w/h).")
    x = _num(raw.get("x"), "shape x", points[0][0] if points else 0,
             clamp=clamp)
    y = _num(raw.get("y"), "shape y", points[0][1] if points else 0,
             clamp=clamp)
    if clamp:  # keep AI shapes on the canvas
        x = min(max(x, 0.0), width)
        y = min(max(y, 0.0), height)
        w = min(max(w, -width), width)
        h = min(max(h, -height), height)
        points = [[min(max(px, 0.0), width), min(max(py, 0.0), height)]
                  for px, py in points]
    fov_angle, fov_range = _CAMERA_FOV.get(symbol, (0.0, 0.0))
    shape = {
        "id": shape_id or _new_id("shp"),
        "type": shape_type,
        "x": x, "y": y, "w": w, "h": h,
        "points": points,
        "text": _text_field(raw.get("text"), "text", MAX_TEXT, clamp),
        "color": _color(raw.get("color"), "color", "#111827", clamp),
        "fill": _color(raw.get("fill"), "fill", "none", clamp),
        "stroke_width": _num(
            raw.get("stroke_width"), "stroke_width",
            max(width, height) / 300.0, 0, 1000, clamp),
        "rotation": _num(raw.get("rotation"), "rotation", 0,
                         -360, 360, clamp),
        "layer_id": _clean_str(raw.get("layer_id"), 80) or "layer-1",
        "symbol": symbol,
        "fov_angle": _num(raw.get("fov_angle"), "fov_angle",
                          fov_angle, 0, 360, clamp),
        "fov_range": _num(raw.get("fov_range"), "fov_range",
                          fov_range * scale if fov_range else 0,
                          0, _COORD_LIMIT, clamp),
        "label": _text_field(raw.get("label"), "label", MAX_LABEL, clamp),
    }
    if shape["layer_id"] and not _ID_RE.match(shape["layer_id"]):
        if not clamp:
            raise DrawingError("layer_id contains invalid characters.")
        shape["layer_id"] = "layer-1"
    return shape


def _normalise_layers(raw, clamp: bool = False) -> list:
    if raw is None or raw == "":
        return [{"id": "layer-1", "name": "Layer 1",
                 "visible": True, "locked": False}]
    if not isinstance(raw, (list, tuple)):
        if clamp:
            return _normalise_layers(None)
        raise DrawingError("layers must be a list.")
    if len(raw) > MAX_LAYERS and not clamp:
        raise DrawingError(f"A drawing can have at most {MAX_LAYERS} layers.")
    layers, seen = [], set()
    for entry in list(raw)[:MAX_LAYERS]:
        if isinstance(entry, str):
            entry = {"name": entry}
        if not isinstance(entry, dict):
            if clamp:
                continue
            raise DrawingError("Each layer must be an object.")
        layer_id = _clean_str(entry.get("id"), 80) or _new_id("layer")
        if not _ID_RE.match(layer_id):
            if not clamp:
                raise DrawingError("layer id contains invalid characters.")
            layer_id = _new_id("layer")
        if layer_id in seen:
            if not clamp:
                raise DrawingError(f"Duplicate layer id '{layer_id}'.")
            continue
        seen.add(layer_id)
        layers.append({
            "id": layer_id,
            "name": _clean_str(entry.get("name"), 120) or layer_id,
            "visible": bool(entry.get("visible", True)),
            "locked": bool(entry.get("locked", False)),
        })
    return layers or _normalise_layers(None)


def validate_drawing(data, base: dict | None = None) -> dict:
    """Normalise a drawing payload (partial when ``base`` is given)."""
    if not isinstance(data, dict):
        raise DrawingError("A drawing must be an object.")
    drawing = copy.deepcopy(base) if base else {}
    if "title" in data or base is None:
        drawing["title"] = (_clean_str(data.get("title"), 200)
                            or "Untitled drawing")
    if "template" in data or base is None:
        drawing["template"] = normalize_template(data.get("template"))
    for field in ("space_id", "quotation_id", "project", "goal_id"):
        if field in data or base is None:
            drawing[field] = _clean_str(data.get(field), 200)
    for field, default in (("width", 30.0), ("height", 20.0)):
        if field in data or base is None:
            drawing[field] = _num(data.get(field), field, default,
                                  0.01, _COORD_LIMIT)
    if "unit" in data or base is None:
        unit = _clean_str(data.get("unit"), 20).lower() or "m"
        unit = _UNIT_ALIASES.get(unit, unit)
        if unit not in UNITS:
            raise DrawingError("unit must be 'm' or 'ft'.")
        drawing["unit"] = unit
    if "layers" in data or base is None:
        drawing["layers"] = _normalise_layers(data.get("layers"))
    if "shapes" in data or base is None:
        raw_shapes = data.get("shapes") or []
        if not isinstance(raw_shapes, (list, tuple)):
            raise DrawingError("shapes must be a list.")
        if len(raw_shapes) > MAX_SHAPES:
            raise DrawingError(
                f"A drawing can have at most {MAX_SHAPES} shapes.")
        canvas = (drawing["width"], drawing["height"])
        shapes, seen = [], set()
        for raw in raw_shapes:
            shape = validate_shape(raw, canvas=canvas)
            if shape["id"] in seen:
                raise DrawingError(f"Duplicate shape id '{shape['id']}'.")
            seen.add(shape["id"])
            shapes.append(shape)
        drawing["shapes"] = shapes
    # Shapes may reference a layer the payload did not declare; keep
    # the reference and materialise the layer instead of dropping work.
    known = {layer["id"] for layer in drawing["layers"]}
    for shape in drawing["shapes"]:
        if shape["layer_id"] not in known:
            if len(drawing["layers"]) >= MAX_LAYERS:
                raise DrawingError(
                    f"A drawing can have at most {MAX_LAYERS} layers.")
            drawing["layers"].append({
                "id": shape["layer_id"], "name": shape["layer_id"],
                "visible": True, "locked": False})
            known.add(shape["layer_id"])
    return drawing


# ------------------------------------------------------------- templates
def _shape(shape_type, x=0, y=0, w=0, h=0, **kw) -> dict:
    return {"type": shape_type, "x": x, "y": y, "w": w, "h": h, **kw}


def _sym(symbol, x, y, label="", **kw) -> dict:
    return _shape("symbol", x, y, symbol=symbol,
                  label=label or _SYMBOL_DEFS[symbol][0], **kw)


def _text(text, x, y, w, h, **kw) -> dict:
    return _shape("text", x, y, w, h, text=text, **kw)


def _cable(x1, y1, x2, y2, label="cable") -> dict:
    return _shape("line", x1, y1, x2 - x1, y2 - y1,
                  points=[[x1, y1], [x2, y2]], label=label,
                  color="#2563eb")


def _starter(template: str) -> dict:
    """One starter drawing per template (fresh dict every call)."""
    layers = [{"id": "layer-1", "name": "Layer 1",
               "visible": True, "locked": False}]
    base = {"id": f"template-{template}", "template": template,
            "space_id": "", "quotation_id": "", "project": "",
            "goal_id": "", "unit": "m", "layers": layers,
            "is_template": True}
    if template == "floor-plan":
        base.update(title="Floor plan", width=20, height=15,
                    description="Rooms, doors, windows and a dimension.")
        base["shapes"] = [
            _shape("rect", 1, 1, 18, 13, color="#111827"),
            _shape("rect", 1, 1, 8, 7), _shape("rect", 9, 1, 10, 7),
            _shape("rect", 1, 8, 11, 6), _shape("rect", 12, 8, 7, 6),
            _text("Bedroom", 2, 2, 5, 0.9), _text("Living", 10.5, 2, 5, 0.9),
            _text("Kitchen", 2, 9, 5, 0.9), _text("Bath", 13, 9, 4, 0.9),
            _sym("door", 8.4, 7.4), _sym("door", 11.4, 10),
            _sym("window", 3, 0.8), _sym("window", 14, 0.8),
            _sym("window", 4, 13.7),
            _shape("dimension", 1, 14.5, 18, 0, text="18 m",
                   label="width"),
        ]
    elif template == "office-layout":
        base.update(title="Office layout", width=24, height=16,
                    description="Desks, chairs, PCs and a meeting corner.")
        shapes = [_shape("rect", 0.5, 0.5, 23, 15),
                  _text("Office", 1.2, 1, 6, 1),
                  _sym("door", 11.4, 14.3), _sym("window", 4, 0.3),
                  _sym("window", 17, 0.3)]
        for row, y in enumerate((3.5, 7.5, 11.5)):
            for col, x in enumerate((2, 7, 12, 17)):
                n = row * 4 + col + 1
                shapes += [_sym("desk", x, y, f"Desk {n}"),
                           _sym("chair", x + 0.6, y + 1.3, ""),
                           _sym("pc", x + 0.4, y - 0.2, "")]
        base["shapes"] = shapes
    elif template == "cctv-layout":
        base.update(title="CCTV layout", width=30, height=20,
                    description="Cameras with FOV cones, NVR, switch "
                                "and cable runs for the quotation.")
        base["shapes"] = [
            _shape("rect", 1, 1, 28, 18),
            _text("Building", 2, 1.6, 7, 1.1),
            _sym("camera-bullet", 1.4, 1.4, "CAM 1", rotation=45),
            _sym("camera-bullet", 27.2, 1.4, "CAM 2", rotation=135),
            _sym("camera-dome", 9, 9, "CAM 3", rotation=90),
            _sym("camera-dome", 20, 9, "CAM 4", rotation=90),
            _sym("nvr", 13.5, 16.5, "NVR"),
            _sym("switch", 13.6, 14.6, "PoE switch"),
            _cable(2.1, 1.8, 14.5, 15), _cable(27.9, 1.8, 14.5, 15),
            _cable(9.5, 9.5, 14.5, 15), _cable(20.5, 9.5, 14.5, 15),
            _cable(14.5, 15.4, 14.5, 16.5),
            _sym("door", 14.4, 18.4, "Entrance"),
        ]
    elif template == "network-diagram":
        base.update(title="Network diagram", width=24, height=16,
                    description="Router, switch and PCs with cable runs.")
        shapes = [_sym("router", 10.5, 1, "Router"),
                  _sym("switch", 10.6, 4, "Switch"),
                  _cable(11.3, 1.9, 11.5, 4)]
        for i, x in enumerate((2, 7, 12, 17)):
            shapes += [_sym("pc", x, 9, f"PC {i + 1}"),
                       _cable(11.5, 4.8, x + 0.7, 9)]
        shapes.append(_text("Office LAN", 1, 13.5, 8, 1))
        base["shapes"] = shapes
    elif template == "flowchart":
        base.update(title="Flowchart", width=20, height=14,
                    description="Start, process, decision and end boxes.")
        base["shapes"] = [
            _shape("rect", 7.5, 0.8, 5, 1.6, fill="#dbeafe"),
            _text("Start", 8.5, 1.2, 3, 0.9),
            _shape("rect", 7.5, 4, 5, 1.6), _text("Process", 8.3, 4.4, 3.4, 0.9),
            _shape("polygon", 7.5, 7.2, 5, 2.2,
                   points=[[10, 7.2], [12.5, 8.3], [10, 9.4], [7.5, 8.3]],
                   fill="#fef3c7"),
            _text("OK?", 9.2, 7.9, 1.6, 0.8),
            _shape("rect", 7.5, 11, 5, 1.6, fill="#dcfce7"),
            _text("Done", 8.7, 11.4, 2.6, 0.9),
            _shape("line", 10, 2.4, 0, 1.6, points=[[10, 2.4], [10, 4]]),
            _shape("line", 10, 5.6, 0, 1.6, points=[[10, 5.6], [10, 7.2]]),
            _shape("line", 10, 9.4, 0, 1.6, points=[[10, 9.4], [10, 11]]),
            _sym("arrow", 12.8, 8, "No — retry", rotation=180),
        ]
    elif template == "thumbnail-9-16":
        base.update(title="Thumbnail 9:16", width=1080, height=1920,
                    description="Vertical video thumbnail / Reel cover.")
        base["shapes"] = [
            _shape("rect", 0, 0, 1080, 1920, fill="#111827",
                   color="#111827"),
            _shape("rect", 60, 120, 960, 620, fill="#2563eb",
                   color="#2563eb"),
            _text("YOUR TITLE\nHERE", 90, 180, 900, 480, color="#ffffff"),
            _text("Subtitle goes here", 90, 820, 900, 110,
                  color="#ffffff"),
            _shape("circle", 340, 1080, 400, 400, fill="#f59e0b",
                   color="#f59e0b"),
            _text("WATCH NOW", 190, 1620, 700, 130, color="#f59e0b"),
        ]
    elif template == "thumbnail-16-9":
        base.update(title="Thumbnail 16:9", width=1920, height=1080,
                    description="YouTube-style landscape thumbnail.")
        base["shapes"] = [
            _shape("rect", 0, 0, 1920, 1080, fill="#111827",
                   color="#111827"),
            _shape("rect", 80, 80, 1100, 620, fill="#2563eb",
                   color="#2563eb"),
            _text("YOUR TITLE\nHERE", 120, 140, 1020, 420,
                  color="#ffffff"),
            _text("Subtitle goes here", 120, 780, 1100, 100,
                  color="#ffffff"),
            _shape("circle", 1380, 240, 420, 420, fill="#f59e0b",
                   color="#f59e0b"),
            _text("WATCH NOW", 1330, 760, 520, 110, color="#f59e0b"),
        ]
    else:  # pragma: no cover - guarded by normalize_template
        raise DrawingError(f"Unknown template '{template}'.")
    # Starter shapes go through the same validation as user shapes.
    canvas = (base["width"], base["height"])
    base["shapes"] = [validate_shape(s, canvas=canvas)
                      for s in base["shapes"]]
    return base


_TEMPLATE_META = {
    "floor-plan": "Floor plan", "office-layout": "Office layout",
    "cctv-layout": "CCTV layout", "network-diagram": "Network diagram",
    "flowchart": "Flowchart", "thumbnail-9-16": "Thumbnail 9:16",
    "thumbnail-16-9": "Thumbnail 16:9",
}


def symbols_catalog() -> list:
    """The placeable-symbol catalog (fresh dicts every call)."""
    catalog = []
    for symbol, (name, category, w, h) in _SYMBOL_DEFS.items():
        entry = {"id": symbol, "symbol": symbol, "name": name,
                 "label": name, "category": category,
                 "default_w": w, "default_h": h}
        if symbol in _CAMERA_FOV:
            entry["fov_angle"], entry["fov_range"] = _CAMERA_FOV[symbol]
            entry["is_camera"] = True
        catalog.append(entry)
    return catalog


# ------------------------------------------------------------------- SVG
def _esc(value) -> str:
    return _xml_escape(str(value or ""), {'"': "&quot;"})


def _line_points(shape) -> tuple:
    points = shape.get("points") or []
    if len(points) >= 2:
        return points[0], points[-1]
    x, y = shape["x"], shape["y"]
    return [x, y], [x + shape["w"], y + shape["h"]]


def _polyline_length(points) -> float:
    return sum(math.hypot(b[0] - a[0], b[1] - a[1])
               for a, b in zip(points, points[1:]))


def _shape_length(shape) -> float:
    points = shape.get("points") or []
    if len(points) >= 2:
        return _polyline_length(points)
    return math.hypot(shape.get("w", 0), shape.get("h", 0))


def _fov_cone(shape) -> str:
    angle = float(shape.get("fov_angle") or 0)
    radius = float(shape.get("fov_range") or 0)
    if angle <= 0 or radius <= 0:
        return ""
    cx = shape["x"] + shape["w"] / 2.0
    cy = shape["y"] + shape["h"] / 2.0
    color = shape["color"] if shape["color"] != "none" else "#2563eb"
    if angle >= 360:
        return (f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" '
                f'r="{_fmt(radius)}" fill="{color}" opacity="0.15"/>')
    direction = math.radians(float(shape.get("rotation") or 0))
    half = math.radians(angle) / 2.0
    p1 = (cx + radius * math.cos(direction - half),
          cy + radius * math.sin(direction - half))
    p2 = (cx + radius * math.cos(direction + half),
          cy + radius * math.sin(direction + half))
    large = 1 if angle > 180 else 0
    return (f'<path d="M {_fmt(cx)} {_fmt(cy)} L {_fmt(p1[0])} '
            f'{_fmt(p1[1])} A {_fmt(radius)} {_fmt(radius)} 0 {large} 1 '
            f'{_fmt(p2[0])} {_fmt(p2[1])} Z" fill="{color}" '
            f'opacity="0.18" stroke="{color}" stroke-opacity="0.35" '
            f'stroke-width="{_fmt(shape["stroke_width"] / 2)}"/>')


def _glyph(shape, font: float) -> str:
    """A labelled pictogram for one symbol shape (unrotated box)."""
    x, y, w, h = shape["x"], shape["y"], shape["w"], shape["h"]
    cx, cy = x + w / 2.0, y + h / 2.0
    color = shape["color"] if shape["color"] != "none" else "#111827"
    fill = shape["fill"] if shape["fill"] != "none" else "#ffffff"
    sw = _fmt(shape["stroke_width"])
    common = f'stroke="{color}" stroke-width="{sw}"'
    symbol = shape["symbol"]
    parts = []
    if symbol == "camera-bullet":
        parts.append(f'<rect x="{_fmt(x)}" y="{_fmt(y + h * 0.2)}" '
                     f'width="{_fmt(w * 0.75)}" height="{_fmt(h * 0.6)}" '
                     f'rx="{_fmt(h * 0.15)}" fill="{fill}" {common}/>')
        parts.append(f'<circle cx="{_fmt(x + w * 0.85)}" cy="{_fmt(cy)}" '
                     f'r="{_fmt(h * 0.3)}" fill="{color}"/>')
    elif symbol == "camera-dome":
        parts.append(f'<path d="M {_fmt(x)} {_fmt(cy)} A {_fmt(w / 2)} '
                     f'{_fmt(h / 2)} 0 0 0 {_fmt(x + w)} {_fmt(cy)} Z" '
                     f'fill="{fill}" {common}/>')
        parts.append(f'<circle cx="{_fmt(cx)}" cy="{_fmt(cy)}" '
                     f'r="{_fmt(min(w, h) * 0.18)}" fill="{color}"/>')
        parts.append(f'<line x1="{_fmt(x)}" y1="{_fmt(cy)}" '
                     f'x2="{_fmt(x + w)}" y2="{_fmt(cy)}" {common}/>')
    elif symbol == "camera-ptz":
        parts.append(f'<line x1="{_fmt(cx)}" y1="{_fmt(y)}" '
                     f'x2="{_fmt(cx)}" y2="{_fmt(y + h * 0.3)}" {common}/>')
        parts.append(f'<circle cx="{_fmt(cx)}" cy="{_fmt(y + h * 0.62)}" '
                     f'r="{_fmt(min(w, h) * 0.36)}" fill="{fill}" {common}/>')
        parts.append(f'<circle cx="{_fmt(cx + w * 0.12)}" '
                     f'cy="{_fmt(y + h * 0.62)}" '
                     f'r="{_fmt(min(w, h) * 0.14)}" fill="{color}"/>')
    elif symbol in ("nvr", "switch", "router"):
        parts.append(f'<rect x="{_fmt(x)}" y="{_fmt(y + h * 0.2)}" '
                     f'width="{_fmt(w)}" height="{_fmt(h * 0.6)}" '
                     f'rx="{_fmt(h * 0.1)}" fill="{fill}" {common}/>')
        for i in range(4):
            px = x + w * (0.12 + i * 0.2)
            parts.append(f'<circle cx="{_fmt(px)}" cy="{_fmt(cy)}" '
                         f'r="{_fmt(min(w, h) * 0.06)}" fill="{color}"/>')
        if symbol == "router":
            for dx in (-0.25, 0.25):
                parts.append(
                    f'<line x1="{_fmt(cx + w * dx)}" y1="{_fmt(y + h * 0.2)}" '
                    f'x2="{_fmt(cx + w * dx * 1.6)}" y2="{_fmt(y)}" {common}/>')
    elif symbol == "pc":
        parts.append(f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" '
                     f'height="{_fmt(h * 0.75)}" fill="{fill}" {common}/>')
        parts.append(f'<line x1="{_fmt(cx)}" y1="{_fmt(y + h * 0.75)}" '
                     f'x2="{_fmt(cx)}" y2="{_fmt(y + h)}" {common}/>')
        parts.append(f'<line x1="{_fmt(x + w * 0.25)}" y1="{_fmt(y + h)}" '
                     f'x2="{_fmt(x + w * 0.75)}" y2="{_fmt(y + h)}" {common}/>')
    elif symbol == "door":
        parts.append(f'<path d="M {_fmt(x)} {_fmt(y + h)} A {_fmt(w)} '
                     f'{_fmt(h)} 0 0 1 {_fmt(x + w)} {_fmt(y)}" fill="none" '
                     f'stroke="{color}" stroke-width="{sw}" '
                     f'stroke-dasharray="{_fmt(w * 0.08)}"/>')
        parts.append(f'<line x1="{_fmt(x)}" y1="{_fmt(y + h)}" '
                     f'x2="{_fmt(x + w)}" y2="{_fmt(y + h)}" {common}/>')
        parts.append(f'<line x1="{_fmt(x)}" y1="{_fmt(y + h)}" '
                     f'x2="{_fmt(x)}" y2="{_fmt(y)}" {common}/>')
    elif symbol == "window":
        parts.append(f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" '
                     f'height="{_fmt(h)}" fill="{fill}" {common}/>')
        parts.append(f'<line x1="{_fmt(cx)}" y1="{_fmt(y)}" x2="{_fmt(cx)}" '
                     f'y2="{_fmt(y + h)}" {common}/>')
        parts.append(f'<line x1="{_fmt(x)}" y1="{_fmt(cy)}" '
                     f'x2="{_fmt(x + w)}" y2="{_fmt(cy)}" {common}/>')
    elif symbol == "desk":
        parts.append(f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" '
                     f'height="{_fmt(h)}" fill="{fill}" {common}/>')
        parts.append(f'<line x1="{_fmt(x + w * 0.08)}" y1="{_fmt(y + h)}" '
                     f'x2="{_fmt(x + w * 0.08)}" y2="{_fmt(y + h * 1.15)}" '
                     f'{common}/>')
        parts.append(f'<line x1="{_fmt(x + w * 0.92)}" y1="{_fmt(y + h)}" '
                     f'x2="{_fmt(x + w * 0.92)}" y2="{_fmt(y + h * 1.15)}" '
                     f'{common}/>')
    elif symbol == "chair":
        parts.append(f'<rect x="{_fmt(x + w * 0.15)}" y="{_fmt(y + h * 0.35)}" '
                     f'width="{_fmt(w * 0.7)}" height="{_fmt(h * 0.55)}" '
                     f'fill="{fill}" {common}/>')
        parts.append(f'<line x1="{_fmt(x + w * 0.15)}" y1="{_fmt(y)}" '
                     f'x2="{_fmt(x + w * 0.85)}" y2="{_fmt(y)}" {common}/>')
    elif symbol == "person":
        parts.append(f'<circle cx="{_fmt(cx)}" cy="{_fmt(y + h * 0.2)}" '
                     f'r="{_fmt(min(w, h) * 0.2)}" fill="{fill}" {common}/>')
        parts.append(f'<path d="M {_fmt(cx)} {_fmt(y + h * 0.4)} '
                     f'L {_fmt(cx)} {_fmt(y + h * 0.7)} '
                     f'M {_fmt(x)} {_fmt(y + h * 0.55)} '
                     f'L {_fmt(x + w)} {_fmt(y + h * 0.55)} '
                     f'M {_fmt(cx)} {_fmt(y + h * 0.7)} '
                     f'L {_fmt(x + w * 0.2)} {_fmt(y + h)} '
                     f'M {_fmt(cx)} {_fmt(y + h * 0.7)} '
                     f'L {_fmt(x + w * 0.8)} {_fmt(y + h)}" fill="none" '
                     f'{common}/>')
    elif symbol == "arrow":
        parts.append(f'<line x1="{_fmt(x)}" y1="{_fmt(cy)}" '
                     f'x2="{_fmt(x + w * 0.8)}" y2="{_fmt(cy)}" {common}/>')
        parts.append(f'<polygon points="{_fmt(x + w)},{_fmt(cy)} '
                     f'{_fmt(x + w * 0.72)},{_fmt(y)} '
                     f'{_fmt(x + w * 0.72)},{_fmt(y + h)}" fill="{color}"/>')
    elif symbol == "callout":
        parts.append(f'<rect x="{_fmt(x)}" y="{_fmt(y)}" width="{_fmt(w)}" '
                     f'height="{_fmt(h * 0.8)}" rx="{_fmt(h * 0.18)}" '
                     f'fill="{fill}" {common}/>')
        parts.append(f'<polygon points="{_fmt(x + w * 0.3)},'
                     f'{_fmt(y + h * 0.8)} {_fmt(x + w * 0.45)},'
                     f'{_fmt(y + h * 0.8)} {_fmt(x + w * 0.32)},'
                     f'{_fmt(y + h)}" fill="{fill}" {common}/>')
        text = shape.get("text") or shape.get("label") or ""
        if text:
            parts.append(
                f'<text x="{_fmt(cx)}" y="{_fmt(y + h * 0.48)}" '
                f'font-size="{_fmt(font)}" text-anchor="middle" '
                f'fill="{color}">{_esc(text)}</text>')
    label = shape.get("label") or _SYMBOL_DEFS[symbol][0]
    if symbol != "callout" or not (shape.get("text") or shape.get("label")):
        parts.append(
            f'<text x="{_fmt(cx)}" y="{_fmt(y + h + font * 1.15)}" '
            f'font-size="{_fmt(font)}" text-anchor="middle" '
            f'fill="{color}">{_esc(label)}</text>')
    return "".join(parts)


def _shape_svg(shape, drawing) -> str:
    width, height = drawing["width"], drawing["height"]
    base_font = max(width, height) / 45.0
    color, fill = shape["color"], shape["fill"]
    sw = _fmt(shape["stroke_width"])
    common = (f'stroke="{color}" stroke-width="{sw}" '
              f'stroke-linecap="round" stroke-linejoin="round"')
    shape_type = shape["type"]
    body = ""
    if shape_type == "line":
        a, b = _line_points(shape)
        body = (f'<line x1="{_fmt(a[0])}" y1="{_fmt(a[1])}" '
                f'x2="{_fmt(b[0])}" y2="{_fmt(b[1])}" {common}/>')
        if shape.get("label"):
            body += (f'<text x="{_fmt((a[0] + b[0]) / 2)}" '
                     f'y="{_fmt((a[1] + b[1]) / 2 - base_font * 0.3)}" '
                     f'font-size="{_fmt(base_font * 0.75)}" '
                     f'text-anchor="middle" fill="{color}">'
                     f'{_esc(shape["label"])}</text>')
    elif shape_type == "rect":
        body = (f'<rect x="{_fmt(shape["x"])}" y="{_fmt(shape["y"])}" '
                f'width="{_fmt(shape["w"])}" height="{_fmt(shape["h"])}" '
                f'fill="{fill}" {common}/>')
    elif shape_type == "circle":
        body = (f'<ellipse cx="{_fmt(shape["x"] + shape["w"] / 2)}" '
                f'cy="{_fmt(shape["y"] + shape["h"] / 2)}" '
                f'rx="{_fmt(abs(shape["w"]) / 2)}" '
                f'ry="{_fmt(abs(shape["h"]) / 2)}" fill="{fill}" {common}/>')
    elif shape_type in ("polygon", "freehand"):
        points = " ".join(f"{_fmt(px)},{_fmt(py)}"
                           for px, py in shape["points"])
        tag = "polygon" if shape_type == "polygon" else "polyline"
        body = (f'<{tag} points="{points}" '
                f'fill="{fill if shape_type == "polygon" else "none"}" '
                f'{common}/>')
    elif shape_type == "text":
        lines = str(shape.get("text") or "").split("\n") or [""]
        font = (shape["h"] / len(lines) * 0.72 if shape["h"] > 0
                else base_font)
        tspans = "".join(
            f'<tspan x="{_fmt(shape["x"])}" dy="{_fmt(font * 1.15) if i else 0}">'
            f'{_esc(line)}</tspan>' for i, line in enumerate(lines))
        body = (f'<text x="{_fmt(shape["x"])}" '
                f'y="{_fmt(shape["y"] + font)}" '
                f'font-size="{_fmt(font)}" font-weight="600" '
                f'fill="{color if color != "none" else "#111827"}">'
                f'{tspans}</text>')
    elif shape_type == "dimension":
        a, b = _line_points(shape)
        dx, dy = b[0] - a[0], b[1] - a[1]
        length = math.hypot(dx, dy) or 1.0
        tick = max(width, height) / 60.0
        nx, ny = -dy / length * tick, dx / length * tick
        label = (shape.get("text") or shape.get("label")
                 or f"{_fmt(length)} {drawing['unit']}")
        body = (
            f'<line x1="{_fmt(a[0])}" y1="{_fmt(a[1])}" x2="{_fmt(b[0])}" '
            f'y2="{_fmt(b[1])}" {common}/>'
            f'<line x1="{_fmt(a[0] - nx)}" y1="{_fmt(a[1] - ny)}" '
            f'x2="{_fmt(a[0] + nx)}" y2="{_fmt(a[1] + ny)}" {common}/>'
            f'<line x1="{_fmt(b[0] - nx)}" y1="{_fmt(b[1] - ny)}" '
            f'x2="{_fmt(b[0] + nx)}" y2="{_fmt(b[1] + ny)}" {common}/>'
            f'<text x="{_fmt((a[0] + b[0]) / 2)}" '
            f'y="{_fmt((a[1] + b[1]) / 2 - base_font * 0.35)}" '
            f'font-size="{_fmt(base_font * 0.8)}" text-anchor="middle" '
            f'fill="{color}" stroke="#ffffff" '
            f'stroke-width="{_fmt(base_font * 0.18)}" '
            f'paint-order="stroke">{_esc(label)}</text>')
    elif shape_type == "symbol":
        font = max(min(shape["w"], shape["h"]) * 0.3, base_font * 0.55)
        cone = _fov_cone(shape) if shape["symbol"] in CAMERA_SYMBOLS else ""
        glyph = _glyph(shape, font)
        rotation = float(shape.get("rotation") or 0)
        # The cone already points along rotation; rotate only the
        # glyph, and skip it for cameras so the lens stays readable
        # unless the user explicitly rotated a non-camera symbol.
        if rotation and shape["symbol"] not in CAMERA_SYMBOLS:
            cx = shape["x"] + shape["w"] / 2.0
            cy = shape["y"] + shape["h"] / 2.0
            glyph = (f'<g transform="rotate({_fmt(rotation)} {_fmt(cx)} '
                     f'{_fmt(cy)})">{glyph}</g>')
        body = cone + glyph
    if shape_type not in ("symbol",) and float(shape.get("rotation") or 0):
        cx = shape["x"] + shape["w"] / 2.0
        cy = shape["y"] + shape["h"] / 2.0
        body = (f'<g transform="rotate({_fmt(shape["rotation"])} '
                f'{_fmt(cx)} {_fmt(cy)})">{body}</g>')
    label = shape.get("label") or shape.get("text") or shape["type"]
    return (f'<g id="{_esc(shape["id"])}" data-type="{_esc(shape_type)}" '
            f'data-symbol="{_esc(shape.get("symbol") or "")}">'
            f'<title>{_esc(label)}</title>{body}</g>')


def drawing_to_svg(drawing: dict) -> str:
    """Full standalone SVG string for a (validated) drawing dict."""
    width, height = float(drawing["width"]), float(drawing["height"])
    hidden = {layer["id"] for layer in drawing.get("layers", [])
              if not layer.get("visible", True)}
    # Pixel-sized canvases keep their size; metre plans render at a
    # readable 1200px on the long edge, viewBox keeps true units.
    if max(width, height) >= 200:
        out_w, out_h = width, height
    else:
        out_w = 1200.0
        out_h = 1200.0 * height / width if width else 800.0
    parts = [
        f'<svg xmlns="http://www.w3.org/2000/svg" '
        f'width="{_fmt(out_w)}" height="{_fmt(out_h)}" '
        f'viewBox="0 0 {_fmt(width)} {_fmt(height)}" role="img">',
        f'<title>{_esc(drawing.get("title") or "Drawing")}</title>',
        f'<rect x="0" y="0" width="{_fmt(width)}" '
        f'height="{_fmt(height)}" fill="#ffffff"/>',
        '<g font-family="system-ui, -apple-system, Segoe UI, sans-serif">',
    ]
    for shape in drawing.get("shapes", []):
        if shape.get("layer_id") in hidden:
            continue
        parts.append(_shape_svg(shape, drawing))
    parts.append("</g></svg>")
    return "".join(parts)


# ------------------------------------------------------------------ store
class DrawingStore:
    """Design Drawings store. See module docstring for the contract.

    ``chat_fn(messages) -> str | {"text": …}`` is injectable; without
    it a supplied ``sidecar`` is used via Creator Hub ``hub-cheap``.
    """

    def __init__(self, data_dir, sidecar=None, chat_fn=None):
        self.data_dir = Path(data_dir)
        self.dir = self.data_dir / "library" / "drawings"
        self.documents_dir = self.data_dir / "library" / "documents"
        self.sidecar = sidecar
        self.chat_fn = chat_fn
        self._lock = threading.RLock()
        with self._lock:
            self.dir.mkdir(parents=True, exist_ok=True)
            if not self._index_path.exists():
                self._write_index(self._scan())

    # ---------------------------------------------------------- storage
    @property
    def _index_path(self) -> Path:
        return self.dir / "index.json"

    def _path(self, drawing_id) -> Path:
        drawing_id = _clean_str(drawing_id, 80)
        if not _ID_RE.match(drawing_id):
            raise DrawingError("Drawing not found.", status=404)
        return self.dir / f"{drawing_id}.json"

    @staticmethod
    def _atomic_write(path: Path, text: str) -> None:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, path)

    @staticmethod
    def _summary(drawing: dict) -> dict:
        return {key: drawing.get(key) for key in (
            "id", "title", "template", "space_id", "quotation_id",
            "project", "goal_id", "width", "height", "unit",
            "created", "updated", "created_at", "updated_at")} | {
            "shape_count": len(drawing.get("shapes") or []),
            "layer_count": len(drawing.get("layers") or [])}

    def _scan(self) -> list:
        """All readable drawings on disk (index.json excluded)."""
        drawings = []
        if self.dir.is_dir():
            for path in sorted(self.dir.glob("*.json")):
                if path.name == "index.json":
                    continue
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue  # a corrupt file must not break listing
                if isinstance(data, dict) and data.get("id"):
                    drawings.append(data)
        drawings.sort(key=lambda d: str(d.get("updated") or ""),
                      reverse=True)
        return drawings

    def _write_index(self, drawings: list) -> None:
        self._atomic_write(
            self._index_path,
            json.dumps([self._summary(d) for d in drawings],
                       indent=2, ensure_ascii=False))

    def _persist(self, drawing: dict) -> dict:
        self._atomic_write(
            self._path(drawing["id"]),
            json.dumps(drawing, indent=2, ensure_ascii=False))
        self._write_index(self._scan())
        return copy.deepcopy(drawing)

    @staticmethod
    def _stamp(drawing: dict, created: bool = False) -> dict:
        now = _now_iso()
        if created:
            drawing["created"] = drawing.get("created") or now
        drawing.setdefault("created", now)
        drawing["updated"] = now
        drawing["created_at"] = drawing["created"]
        drawing["updated_at"] = now
        return drawing

    def _resolve(self, drawing_or_id) -> dict:
        if isinstance(drawing_or_id, dict):
            drawing = validate_drawing(drawing_or_id)
            drawing["id"] = _clean_str(drawing_or_id.get("id"), 80)
            return drawing
        return self.get_drawing(drawing_or_id)

    # -------------------------------------------------------------- CRUD
    def create_drawing(self, data=None, **kwargs) -> dict:
        payload = dict(data) if isinstance(data, dict) else {}
        payload.update(kwargs)
        payload.pop("id", None)  # ids are always generated here
        payload.pop("is_template", None)
        payload.pop("description", None)
        template = normalize_template(payload.get("template"))
        if template and "shapes" not in payload:
            starter = _starter(template)
            for key in ("title", "width", "height", "unit", "layers",
                        "shapes"):
                payload.setdefault(key, starter[key])
        drawing = validate_drawing(payload)
        drawing["id"] = _new_id("drw")
        self._stamp(drawing, created=True)
        with self._lock:
            return self._persist(drawing)

    def create_from_template(self, template, data=None, **kwargs) -> dict:
        payload = dict(data) if isinstance(data, dict) else {}
        payload.update(kwargs)
        payload["template"] = template
        return self.create_drawing(payload)

    def get_drawing(self, drawing_id) -> dict:
        path = self._path(drawing_id)
        if not path.exists():
            raise DrawingError("Drawing not found.", status=404)
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            raise DrawingError(
                f"Drawing file {path.name} could not be read. "
                "It has not been changed.")
        if not isinstance(data, dict):
            raise DrawingError(
                f"Drawing file {path.name} could not be read. "
                "It has not been changed.")
        drawing = validate_drawing(data)
        drawing["id"] = _clean_str(data.get("id"), 80) or path.stem
        drawing["created"] = _clean_str(data.get("created"), 60)
        drawing["updated"] = _clean_str(data.get("updated"), 60)
        drawing["created_at"] = drawing["created"]
        drawing["updated_at"] = drawing["updated"]
        return drawing

    def list_drawings(self, q=None, template=None, space_id=None,
                      quotation_id=None, project=None,
                      goal_id=None) -> list:
        with self._lock:
            drawings = self._scan()
            self._write_index(drawings)  # self-heal a stale index
        wanted_template = (normalize_template(template)
                           if template else None)
        needle = _clean_str(q, 200).lower()
        out = []
        for drawing in drawings:
            if wanted_template is not None and \
                    drawing.get("template") != wanted_template:
                continue
            if space_id and drawing.get("space_id") != space_id:
                continue
            if quotation_id and \
                    drawing.get("quotation_id") != quotation_id:
                continue
            if project and drawing.get("project") != project:
                continue
            if goal_id and drawing.get("goal_id") != goal_id:
                continue
            if needle and needle not in " ".join(str(
                    drawing.get(k) or "") for k in
                    ("title", "project", "template")).lower():
                continue
            out.append(self._summary(drawing))
        return out

    def update_drawing(self, drawing_id, data=None, **kwargs) -> dict:
        payload = dict(data) if isinstance(data, dict) else {}
        payload.update(kwargs)
        payload.pop("id", None)
        payload.pop("is_template", None)
        payload.pop("description", None)
        payload.pop("created", None)
        payload.pop("created_at", None)
        with self._lock:
            existing = self.get_drawing(drawing_id)
            drawing = validate_drawing(payload, base=existing)
            drawing["id"] = existing["id"]
            drawing["created"] = existing["created"]
            self._stamp(drawing)
            return self._persist(drawing)

    def delete_drawing(self, drawing_id) -> dict:
        with self._lock:
            path = self._path(drawing_id)
            if not path.exists():
                raise DrawingError("Drawing not found.", status=404)
            path.unlink()
            self._write_index(self._scan())
            return {"deleted": True, "id": path.stem}

    def duplicate_drawing(self, drawing_id, title=None) -> dict:
        source = self.get_drawing(drawing_id)
        payload = {key: copy.deepcopy(source[key]) for key in (
            "title", "template", "space_id", "quotation_id", "project",
            "goal_id", "width", "height", "unit", "shapes", "layers")}
        payload["title"] = _clean_str(title, 200) or \
            f"{source['title']} copy"
        return self.create_drawing(payload)

    # Short aliases for route wiring convenience.
    create = create_drawing
    get = get_drawing
    list = list_drawings
    update = update_drawing
    delete = delete_drawing
    duplicate = duplicate_drawing

    # -------------------------------------------------- templates/symbols
    def templates(self) -> list:
        """Starter drawings for every template (not persisted)."""
        return [_starter(name) for name in TEMPLATES]

    list_templates = templates

    def get_template(self, template) -> dict:
        name = normalize_template(template)
        if not name:
            raise DrawingError(
                "template must be one of: " + ", ".join(TEMPLATES) + ".")
        return _starter(name)

    def symbols(self) -> list:
        return symbols_catalog()

    list_symbols = symbols

    # ------------------------------------------------------------- export
    def export_svg(self, drawing_id) -> str:
        """Full standalone SVG string for the drawing."""
        return drawing_to_svg(self._resolve(drawing_id))

    def export_png_note(self, drawing_id) -> dict:
        """PNG is rendered by the frontend from the SVG (canvas).

        Returns the SVG plus the pixel size to render at: pixel-sized
        canvases (thumbnails) keep their size, metre plans render at
        1600px on the long edge.
        """
        drawing = self._resolve(drawing_id)
        width, height = drawing["width"], drawing["height"]
        if max(width, height) >= 200:
            px_w, px_h = round(width), round(height)
        else:
            scale = 1600.0 / max(width, height)
            px_w, px_h = round(width * scale), round(height * scale)
        return {
            "id": drawing["id"], "format": "png",
            "rendered_by": "frontend",
            "note": "Backend does not rasterise: render the SVG to PNG "
                    "in the frontend (canvas / ImageBitmap) at "
                    "width_px x height_px, then download/save it.",
            "svg": drawing_to_svg(drawing),
            "width": width, "height": height, "unit": drawing["unit"],
            "width_px": px_w, "height_px": px_h,
            "filename": f"{_slug(drawing['title'])}.png",
        }

    def save_to_library(self, drawing_id) -> dict:
        """Copy the drawing into Documents as SVG + JSON.

        Writes ``<data_dir>/library/documents/{slug}-{id}.svg/.json``
        (the folder is created if the Files library has not made it
        yet) so the pair shows up with the user's documents. Saving
        again overwrites the same pair.
        """
        drawing = self._resolve(drawing_id)
        stem = f"{_slug(drawing['title'])}-{drawing['id']}"
        svg_path = self.documents_dir / f"{stem}.svg"
        json_path = self.documents_dir / f"{stem}.json"
        with self._lock:
            self._atomic_write(svg_path, drawing_to_svg(drawing))
            self._atomic_write(
                json_path,
                json.dumps(drawing, indent=2, ensure_ascii=False))
        return {"id": drawing["id"], "saved": True,
                "documents_dir": str(self.documents_dir),
                "svg_path": str(svg_path), "json_path": str(json_path),
                "svg_filename": svg_path.name,
                "json_filename": json_path.name}

    # ------------------------------------------------------- CCTV summary
    def cctv_summary(self, drawing_id) -> dict:
        """Camera/NVR/switch counts + cable estimate + quote items.

        Cable length comes from dimension shapes (a number in the
        dimension text, e.g. "12 m", wins over its drawn length) and
        from line/freehand shapes labelled "cable" (label, text or
        layer name). The estimate adds 10% slack and rounds up to a
        whole unit. Lengths are in the drawing's unit.
        """
        drawing = self._resolve(drawing_id)
        layer_names = {layer["id"]: layer["name"].lower()
                       for layer in drawing["layers"]}
        counts: dict = {}
        cable_raw = 0.0
        cable_runs = 0
        for shape in drawing["shapes"]:
            if shape["type"] == "symbol" and shape["symbol"]:
                counts[shape["symbol"]] = counts.get(shape["symbol"], 0) + 1
            labelled_cable = "cable" in " ".join((
                shape.get("label") or "", shape.get("text") or "",
                layer_names.get(shape["layer_id"], ""))).lower()
            if shape["type"] == "dimension":
                match = _NUMBER_RE.search(shape.get("text") or "")
                cable_raw += (abs(float(match.group()))
                              if match else _shape_length(shape))
                cable_runs += 1
            elif shape["type"] in ("line", "freehand") and labelled_cable:
                cable_raw += _shape_length(shape)
                cable_runs += 1
        cameras = {name: counts.get(name, 0) for name in CAMERA_SYMBOLS}
        cable_estimate = math.ceil(cable_raw * 1.1) if cable_raw else 0
        items = []
        for symbol in CAMERA_SYMBOLS + ("nvr", "switch", "router"):
            if counts.get(symbol):
                items.append({
                    "description": _SYMBOL_DEFS[symbol][0],
                    "qty": counts[symbol], "unit": "pcs",
                    "symbol": symbol})
        if cable_estimate:
            items.append({
                "description": "Cable (estimated, incl. 10% slack)",
                "qty": cable_estimate, "unit": drawing["unit"],
                "symbol": "cable"})
        return {
            "id": drawing["id"], "title": drawing["title"],
            "unit": drawing["unit"],
            "cameras": cameras,
            "camera_total": sum(cameras.values()),
            "nvr": counts.get("nvr", 0),
            "switch": counts.get("switch", 0),
            "router": counts.get("router", 0),
            "symbol_counts": counts,
            "cable_runs": cable_runs,
            "cable_length_raw": round(cable_raw, 2),
            "cable_length_estimate": cable_estimate,
            "cable_length": cable_estimate,
            "quotation_items": items,
            "note": ("Cable from dimension shapes and lines labelled "
                     "'cable', +10% slack, rounded up."
                     if cable_runs else
                     "No dimension or 'cable'-labelled lines, so no "
                     "cable estimate. Label cable runs 'cable' or add "
                     "dimension shapes."),
        }


    # ---------------------------------------------------------------- AI
    def _chat(self, messages: list) -> str:
        """One hub-cheap (or injected) chat turn -> plain text."""
        if self.chat_fn is not None:
            result = self.chat_fn(messages)
        elif self.sidecar is not None:
            try:
                import hub_client
            except ImportError:  # package-style import
                from . import hub_client  # type: ignore
            result = hub_client.chat_once(self.sidecar, "hub-cheap",
                                          messages)
        else:
            raise DrawingError("No model connection configured.")
        if isinstance(result, dict) and "shapes" in result:
            return json.dumps(result)
        text = (str(result.get("text") or "") if isinstance(result, dict)
                else str(result or "")).strip()
        if not text:
            raise DrawingError("The model returned an empty reply.")
        return text

    def ai_layout(self, description, template=None, title=None,
                  **meta) -> dict:
        """Create a drawing from a text description.

        Tries the model first (strict JSON shapes, validated and
        clamped to the canvas; unusable shapes are skipped). Offline,
        on a model error, or on unparseable output it falls back to a
        heuristic starter layout. Either way the drawing is saved and
        returned with ``source`` ("ai" | "fallback") and ``note``
        added to the returned copy only.
        """
        description = _clean_str(description, 2000)
        if not description:
            raise DrawingError("Describe the layout to generate.")
        template = normalize_template(template) if template else ""
        starter = _starter(template) if template else None
        width = float(meta.pop("width", starter["width"] if starter else 30))
        height = float(meta.pop("height",
                                 starter["height"] if starter else 20))
        unit = meta.pop("unit", starter["unit"] if starter else "m")
        note = ""
        shapes = None
        ai_title = ""
        try:
            text = self._chat([
                {"role": "system", "content":
                 "You generate drawing layouts as strict JSON only — "
                 "no markdown, no explanation."},
                {"role": "user", "content": _ai_layout_prompt(
                    description, template, width, height, unit)},
            ])
            parsed = _parse_ai_json(text)
            raw_shapes = (parsed.get("shapes") if isinstance(parsed, dict)
                          else parsed)
            if not isinstance(raw_shapes, list):
                raise DrawingError("Model JSON had no shapes list.")
            ai_title = _clean_str(
                parsed.get("title") if isinstance(parsed, dict) else "",
                200)
            shapes = []
            for raw in raw_shapes[:MAX_SHAPES]:
                try:
                    shapes.append(validate_shape(
                        raw, canvas=(width, height), clamp=True))
                except DrawingError:
                    continue  # skip unusable AI shapes, keep the rest
            if not shapes:
                raise DrawingError("Model returned no usable shapes.")
        except Exception as exc:  # offline / bad JSON -> heuristic
            shapes = _heuristic_layout(description, template,
                                       width, height)
            note = ("Generated offline with the built-in starter "
                    f"layout ({_clean_str(exc, 160) or 'no model'}). "
                    "Edit freely, or retry with a model connected.")
        drawing = self.create_drawing({
            "title": _clean_str(title, 200) or ai_title
                     or _clean_str(description, 80),
            "template": template, "width": width, "height": height,
            "unit": unit, "shapes": shapes,
            **{k: meta[k] for k in
               ("space_id", "quotation_id", "project", "goal_id")
               if k in meta},
        })
        drawing["source"] = "fallback" if note else "ai"
        drawing["note"] = note or "Generated by the model; shapes were " \
                                  "validated and clamped to the canvas."
        return drawing

    def explain(self, drawing_id) -> dict:
        """Plain-language explanation: model if reachable, else rules."""
        drawing = self._resolve(drawing_id)
        summary = _rule_summary(drawing)
        try:
            text = self._chat([
                {"role": "system", "content":
                 "You explain technical drawings briefly and plainly "
                 "for a small-business owner. No markdown headings."},
                {"role": "user", "content":
                 "Explain this drawing in 3-6 sentences: what it "
                 "shows, the key items and counts, and anything to "
                 "check before using it.\n"
                 + json.dumps(summary, ensure_ascii=False)},
            ])
            return {"id": drawing["id"], "explanation": text,
                    "source": "ai", "summary": summary}
        except Exception:
            return {"id": drawing["id"],
                    "explanation": _rule_explanation(drawing, summary),
                    "source": "rules", "summary": summary}


def _ai_layout_prompt(description, template, width, height, unit) -> str:
    return (
        f"Create a {template or 'drawing'} layout for: {description}\n"
        f"Canvas: width={_fmt(width)}, height={_fmt(height)}, "
        f"unit={unit}. Coordinates are in canvas units, origin top-left.\n"
        "Reply with ONLY this JSON shape:\n"
        '{"title": "...", "shapes": [{"type": "rect|line|circle|'
        'polygon|text|freehand|symbol|dimension", "x": 0, "y": 0, '
        '"w": 0, "h": 0, "points": [[x, y]], "text": "", '
        '"color": "#111827", "fill": "none", "stroke_width": 0.1, '
        '"rotation": 0, "layer_id": "layer-1", "symbol": "", '
        '"fov_angle": 0, "fov_range": 0, "label": ""}]}\n'
        "Symbol shapes need symbol one of: " + ", ".join(SYMBOLS) + ". "
        "Cameras get fov_angle/fov_range and rotation = the direction "
        "they face in degrees (0=east, 90=south). Label cable runs "
        "between cameras/switch/NVR with label \"cable\" on line shapes "
        "so cable length can be estimated. Use at most 80 shapes, hex "
        "colours only, short labels. Start with a border rect.")


def _parse_ai_json(text: str):
    cleaned = text.strip()
    cleaned = re.sub(r"^```(?:json)?\s*|\s*```$", "", cleaned,
                     flags=re.IGNORECASE)
    try:
        return json.loads(cleaned)
    except ValueError:
        pass
    start = min((i for i in (cleaned.find("{"), cleaned.find("["))
                 if i >= 0), default=-1)
    end = max(cleaned.rfind("}"), cleaned.rfind("]"))
    if start < 0 or end <= start:
        raise DrawingError("Model reply was not JSON.")
    try:
        return json.loads(cleaned[start:end + 1])
    except ValueError:
        raise DrawingError("Model reply was not valid JSON.")


_NUMBER_WORDS = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5,
                 "six": 6, "seven": 7, "eight": 8, "nine": 9, "ten": 10,
                 "a": 1, "an": 1}
_COUNT_PATTERNS = (
    ("camera-bullet", r"bullet(?:\s+cameras?)?"),
    ("camera-dome", r"dome(?:\s+cameras?)?"),
    ("camera-ptz", r"ptz(?:\s+cameras?)?"),
    ("nvr", r"nvrs?|dvrs?|recorders?"),
    ("switch", r"(?:poe\s+)?switch(?:es)?"),
    ("router", r"routers?"),
    ("pc", r"pcs?|computers?|workstations?|laptops?"),
    ("desk", r"desks?|tables?"),
    ("chair", r"chairs?"),
    ("door", r"doors?|entrances?"),
    ("window", r"windows?"),
    ("person", r"people|persons?|staff"),
    ("camera-dome", r"cameras?|cctv"),  # generic camera -> dome
)


def _requested_counts(description: str) -> dict:
    text = description.lower()
    counts: dict = {}
    for symbol, pattern in _COUNT_PATTERNS:
        for match in re.finditer(
                r"\b(\d+|" + "|".join(_NUMBER_WORDS) + r")\s+"
                r"(?:\w+\s+){0,2}?(?:" + pattern + r")\b", text):
            raw = match.group(1)
            count = int(raw) if raw.isdigit() else _NUMBER_WORDS[raw]
            counts[symbol] = counts.get(symbol, 0) + min(count, 50)
            # Blank the matched span so "4 bullet cameras" is not
            # counted again as generic cameras.
            text = (text[:match.start()] + " " * len(match.group())
                    + text[match.end():])
    return counts


def _heuristic_layout(description, template, width, height) -> list:
    """Offline starter layout from counts named in the description."""
    canvas = (width, height)
    scale = max(width, height) / 30.0 or 1.0
    if template.startswith("thumbnail"):
        starter = _starter(template)
        shapes = copy.deepcopy(starter["shapes"])
        for shape in shapes:
            if shape["type"] == "text" and "TITLE" in shape["text"]:
                shape["text"] = _clean_str(description, 60).upper()
                break
        return [validate_shape(s, canvas=canvas, clamp=True)
                for s in shapes]
    if template == "flowchart":
        steps = [s.strip() for s in re.split(
            r"->|→|\bthen\b|,|;", description, flags=re.IGNORECASE)
            if s.strip()][:6] or ["Start", "Process", "Done"]
        shapes, box_w, box_h = [], width * 0.36, height / (len(steps) + 2)
        for i, step in enumerate(steps):
            y = box_h * (i + 0.6)
            shapes.append(_shape("rect", (width - box_w) / 2, y,
                                 box_w, box_h * 0.72,
                                 fill="#dbeafe" if i == 0 else "none"))
            shapes.append(_text(_clean_str(step, 60),
                                (width - box_w) / 2 + scale, y + box_h * 0.14,
                                box_w - 2 * scale, box_h * 0.45))
            if i:
                shapes.append(_shape(
                    "line", width / 2, y - box_h * 0.28, 0, box_h * 0.28,
                    points=[[width / 2, y - box_h * 0.28],
                            [width / 2, y]]))
        return [validate_shape(s, canvas=canvas, clamp=True)
                for s in shapes]
    counts = _requested_counts(description)
    if not counts:
        if template:
            return copy.deepcopy(_starter(template)["shapes"])
        counts = {"desk": 4, "chair": 4, "pc": 2, "door": 1}
    if template == "cctv-layout":
        counts.setdefault("nvr", 1)
        counts.setdefault("switch", 1)
    margin = scale
    shapes = [_shape("rect", margin, margin, width - 2 * margin,
                     height - 2 * margin),
              _text(_clean_str(description, 80), margin * 1.5,
                    margin * 1.2, width - 3 * margin, scale * 1.1)]
    placed: dict = {}
    items = [(symbol, i) for symbol, count in counts.items()
             for i in range(count)]
    cols = max(1, math.ceil(math.sqrt(len(items) * width / max(height, 1))))
    cell_w = (width - 2 * margin) / cols
    rows = math.ceil(len(items) / cols)
    cell_h = (height - 4 * margin) / max(rows, 1)
    for index, (symbol, nth) in enumerate(items):
        col, row = index % cols, index // cols
        def_w, def_h = _SYMBOL_DEFS[symbol][2] * scale, \
            _SYMBOL_DEFS[symbol][3] * scale
        x = margin + col * cell_w + max((cell_w - def_w) / 2, 0)
        y = 3 * margin + row * cell_h + max((cell_h - def_h) / 2, 0)
        label = _SYMBOL_DEFS[symbol][0]
        if counts[symbol] > 1:
            label = f"{label} {nth + 1}"
        rotation = 90 if symbol in CAMERA_SYMBOLS else 0
        shapes.append(_sym(symbol, x, y, label, w=def_w, h=def_h,
                           rotation=rotation))
        placed.setdefault(symbol, []).append(
            (x + def_w / 2, y + def_h / 2))
    # Cable runs: cameras/PCs back to the switch (or NVR/router).
    hub = (placed.get("switch") or placed.get("nvr")
           or placed.get("router") or [None])[0]
    if hub:
        for symbol in CAMERA_SYMBOLS + ("pc",):
            for point in placed.get(symbol, []):
                shapes.append(_cable(point[0], point[1], hub[0], hub[1]))
        if placed.get("switch") and placed.get("nvr"):
            shapes.append(_cable(*placed["switch"][0], *placed["nvr"][0]))
    return [validate_shape(s, canvas=canvas, clamp=True)
            for s in shapes[:MAX_SHAPES]]


def _rule_summary(drawing: dict) -> dict:
    by_type: dict = {}
    by_symbol: dict = {}
    labels = []
    for shape in drawing["shapes"]:
        by_type[shape["type"]] = by_type.get(shape["type"], 0) + 1
        if shape["type"] == "symbol" and shape["symbol"]:
            by_symbol[shape["symbol"]] = \
                by_symbol.get(shape["symbol"], 0) + 1
        text = shape.get("label") or shape.get("text")
        if text and len(labels) < 30:
            labels.append(_clean_str(text, 80))
    return {"title": drawing["title"], "template": drawing["template"],
            "width": drawing["width"], "height": drawing["height"],
            "unit": drawing["unit"],
            "shape_count": len(drawing["shapes"]),
            "shapes_by_type": by_type, "symbols": by_symbol,
            "layers": [layer["name"] for layer in drawing["layers"]],
            "labels": labels}


def _rule_explanation(drawing: dict, summary: dict) -> str:
    size = (f"{_fmt(drawing['width'])} x {_fmt(drawing['height'])} "
            f"{drawing['unit']}")
    kind = _TEMPLATE_META.get(drawing["template"], "Custom drawing")
    parts = [f"\"{drawing['title']}\" is a {kind.lower()} on a {size} "
             f"canvas with {summary['shape_count']} shape(s) across "
             f"{len(drawing['layers'])} layer(s)."]
    if summary["symbols"]:
        listed = ", ".join(
            f"{count} x {_SYMBOL_DEFS[symbol][0]}"
            for symbol, count in sorted(summary["symbols"].items()))
        parts.append(f"It places: {listed}.")
    cameras = sum(summary["symbols"].get(s, 0) for s in CAMERA_SYMBOLS)
    if cameras:
        parts.append(
            f"{cameras} camera(s) are shown with their field-of-view "
            "cones; check the cones cover entrances and blind spots, "
            "and label cable runs 'cable' so the CCTV summary can "
            "estimate cable for the quotation.")
    other = {t: c for t, c in summary["shapes_by_type"].items()
             if t != "symbol"}
    if other:
        parts.append("Other elements: " + ", ".join(
            f"{c} {t}" for t, c in sorted(other.items())) + ".")
    if not drawing["shapes"]:
        parts.append("The canvas is empty — add shapes or start from "
                     "a template.")
    return " ".join(parts)
