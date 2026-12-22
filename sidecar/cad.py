"""AutoCAD DXF/DWG backend core for LocalBotz drawings.

Pure standard library.  DXF is read/written directly as ASCII DXF R2010
(``$ACADVER`` ``AC1024``).  DWG is a proprietary binary format and is
*never* faked here: it is converted only through an external tool the user
has installed -- LibreDWG (``dwg2dxf`` / ``dxf2dwg``) or the ODA File
Converter (``ODAFileConverter``).  When neither is present the DWG entry
points raise :class:`CadError` with a plain message and download pointers.

Canvas shapes use the ``drawings.py`` shape dict::

    {id, type, x, y, w, h, points, text, color, fill, stroke_width,
     rotation, layer_id, symbol, label}

Canvas coordinates are pixels with Y growing downwards; DXF coordinates
have Y growing upwards, so both directions flip Y (import fits the drawing
bounds into the canvas, export negates Y).

Wiring (for ``localbotz_sidecar.py``, not done here)::

    GET  /library/drawings/cad          -> detect_converters()
    POST /library/drawings/cad/import   {filename, content_base64}
                                        -> import_cad(filename, content_base64)
    POST /library/drawings/cad/export   {shapes, layers, title, format}
                                        -> export_cad(shapes, format, layers, title)

Map :class:`CadError` to HTTP 400 with ``str(exc)`` as the message.
"""

from __future__ import annotations

import base64
import binascii
import copy
import glob
import math
import os
import re
import shutil
import subprocess
import tempfile

__all__ = [
    "CadError",
    "ACI_COLORS",
    "aci_to_hex",
    "hex_to_aci",
    "parse_dxf",
    "dxf_to_shapes",
    "shapes_to_dxf",
    "detect_converters",
    "convert_dwg_to_dxf",
    "convert_dxf_to_dwg",
    "import_cad",
    "export_cad",
    "CCTV_BLOCKS",
    "DEFAULT_LAYERS",
    "DOWNLOAD_LINKS",
]

MAX_CAD_BYTES = 64 * 1024 * 1024
DEFAULT_TIMEOUT = 60.0

CCTV_BLOCKS = {  # drawings.py symbol id -> DXF block name
    "camera-bullet": "CAMERA_BULLET",
    "camera-dome": "CAMERA_DOME",
    "camera-ptz": "CAMERA_PTZ",
    "nvr": "NVR",
    "switch": "SWITCH",
}
_BLOCK_TO_SYMBOL = {v: k for k, v in CCTV_BLOCKS.items()}

DEFAULT_LAYERS = [
    {"id": "camera", "name": "CAMERA", "color": "#dc2626"},
    {"id": "cable", "name": "CABLE", "color": "#2563eb"},
    {"id": "text", "name": "TEXT", "color": "#111827"},
    {"id": "dimension", "name": "DIMENSION", "color": "#059669"},
]

DOWNLOAD_LINKS = [
    {"name": "LibreDWG", "url": "https://www.gnu.org/software/libredwg/"},
    {"name": "ODAFileConverter",
     "url": "https://www.opendesign.com/guestfiles/oda_file_converter"},
]


class CadError(ValueError):
    """Plain, user-facing CAD error (bad file, missing converter, ...)."""


# --------------------------------------------------------------------------
# ACI colours
# --------------------------------------------------------------------------

# AutoCAD Colour Index.  7 is "white/black" depending on background; on the
# (light) LocalBotz canvas it is rendered near-black so lines stay visible.
ACI_COLORS = {
    1: "#ff0000", 2: "#ffff00", 3: "#00ff00", 4: "#00ffff", 5: "#0000ff",
    6: "#ff00ff", 7: "#111827", 8: "#808080", 9: "#c0c0c0",
    250: "#333333", 251: "#5b5b5b", 252: "#828282", 253: "#adadad",
    254: "#d2d2d2", 255: "#ffffff",
}


def _aci_palette():
    """Full 1..255 palette; 10..249 approximated by hue/lightness bands."""
    import colorsys

    palette = dict(ACI_COLORS)
    lightness = [0.5, 0.65, 0.35, 0.8, 0.25, 0.55, 0.45, 0.7, 0.3, 0.6]
    for aci in range(10, 250):
        band, step = divmod(aci - 10, 10)
        hue = (band * 15.0) / 360.0
        r, g, b = colorsys.hls_to_rgb(hue, lightness[step], 1.0)
        palette[aci] = "#%02x%02x%02x" % (round(r * 255), round(g * 255),
                                          round(b * 255))
    return palette


_ACI_PALETTE = _aci_palette()


def aci_to_hex(aci, default="#111827"):
    try:
        return _ACI_PALETTE.get(abs(int(aci)), default)
    except (TypeError, ValueError):
        return default


def hex_to_aci(value, default=7):
    """Nearest ACI index for a ``#rrggbb`` colour (7 when unparseable)."""
    if not isinstance(value, str):
        return default
    text = value.strip().lstrip("#")
    if len(text) == 3:
        text = "".join(c * 2 for c in text)
    if len(text) != 6:
        return default
    try:
        target = tuple(int(text[i:i + 2], 16) for i in (0, 2, 4))
    except ValueError:
        return default
    best, best_dist = default, None
    for aci, hexval in _ACI_PALETTE.items():
        rgb = tuple(int(hexval[i:i + 2], 16) for i in (1, 3, 5))
        dist = sum((a - b) ** 2 for a, b in zip(target, rgb))
        if best_dist is None or dist < best_dist:
            best, best_dist = aci, dist
    return best


def _slug(text, fallback="layer"):
    slug = re.sub(r"[^a-z0-9]+", "_", str(text or "").strip().lower()).strip("_")
    return slug or fallback


def _dxf_name(text, fallback="LAYER"):
    name = re.sub(r'[<>/\\":;?*|=`,]', "_", str(text or "").strip())
    name = re.sub(r"\s+", "_", name).strip("_").upper()
    return name[:255] or fallback


def _f(value, default=0.0):
    try:
        out = float(value)
    except (TypeError, ValueError):
        return default
    return out if math.isfinite(out) else default


def _i(value, default=0):
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


# --------------------------------------------------------------------------
# DXF parsing
# --------------------------------------------------------------------------

_SUPPORTED = {"LINE", "LWPOLYLINE", "POLYLINE", "CIRCLE", "ARC", "TEXT",
              "MTEXT", "INSERT", "POINT"}
# Parsed for stats only -- geometry is not reconstructed.
_SKIP_COUNTED = {"SPLINE", "ELLIPSE"}


def _pairs(text):
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    pairs = []
    i = 0
    while i + 1 < len(lines) + 1 and i < len(lines):
        code_text = lines[i].strip()
        if code_text == "":
            i += 1
            continue
        if i + 1 >= len(lines):
            break
        try:
            code = int(code_text)
        except ValueError:
            i += 1
            continue
        pairs.append((code, lines[i + 1]))  # keep spaces: MTEXT chunks need them
        i += 2
    return pairs


def _sections(pairs):
    """{section_name: [(entity_type, [(code, value), ...]), ...]}"""
    sections, current, group = {}, None, None
    i = 0
    while i < len(pairs):
        code, value = pairs[i]
        value = value.strip() if code == 0 else value
        if code == 0 and value == "SECTION":
            current = pairs[i + 1][1].strip().upper() if i + 1 < len(pairs) else ""
            sections.setdefault(current, [])
            group = None
            i += 2
            continue
        if code == 0 and value == "ENDSEC":
            current, group = None, None
            i += 1
            continue
        if code == 0 and value == "EOF":
            break
        if current is None:
            i += 1
            continue
        if code == 0:
            group = (value.upper(), [])
            sections[current].append(group)
        elif group is not None:
            group[1].append((code, value))
        i += 1
    return sections


def _first(codes, code, default=None):
    for c, v in codes:
        if c == code:
            return v
    return default


def _point(codes, x_code=10, y_code=20):
    return [_f(_first(codes, x_code)), _f(_first(codes, y_code))]


def _clean_mtext(raw):
    text = raw or ""
    text = text.replace("\\P", "\n").replace("\\~", " ")
    text = re.sub(r"\\[A-Za-z][^;\\]*;", "", text)      # \f...; \H...; etc.
    text = text.replace("{", "").replace("}", "")
    text = re.sub(r"\\(.)", r"\1", text)
    return text.strip()


def _entity_from_group(etype, codes, layer_colors):
    layer = (_first(codes, 8, "0") or "0").strip() or "0"
    aci_raw = _first(codes, 62)
    aci = _i(aci_raw, 256) if aci_raw is not None else 256
    if aci == 256:                       # ByLayer
        color, color_aci = layer_colors.get(layer, ("#111827", 7))
    elif aci == 0:                       # ByBlock
        color, color_aci = "#111827", 7
    else:
        color, color_aci = aci_to_hex(aci), abs(aci)
    ent = {"type": etype, "layer": layer, "color": color,
           "color_aci": color_aci, "handle": _first(codes, 5)}
    lineweight = _first(codes, 370)
    if lineweight is not None and _i(lineweight) > 0:
        ent["lineweight"] = _i(lineweight) / 100.0   # hundredths of mm

    if etype == "LINE":
        ent["start"] = _point(codes, 10, 20)
        ent["end"] = _point(codes, 11, 21)
    elif etype == "POINT":
        ent["position"] = _point(codes)
    elif etype in ("CIRCLE", "ARC"):
        ent["center"] = _point(codes)
        ent["radius"] = abs(_f(_first(codes, 40)))
        if etype == "ARC":
            ent["start_angle"] = _f(_first(codes, 50))
            ent["end_angle"] = _f(_first(codes, 51))
    elif etype == "LWPOLYLINE":
        points, pending_x = [], None
        for code, value in codes:
            if code == 10:
                pending_x = _f(value)
            elif code == 20 and pending_x is not None:
                points.append([pending_x, _f(value)])
                pending_x = None
        ent["points"] = points
        ent["closed"] = bool(_i(_first(codes, 70)) & 1)
    elif etype in ("TEXT", "MTEXT"):
        if etype == "MTEXT":
            chunks = [v for c, v in codes if c == 3]
            chunks.append(_first(codes, 1, "") or "")
            ent["text"] = _clean_mtext("".join(chunks))
        else:
            ent["text"] = (_first(codes, 1, "") or "").strip()
        ent["position"] = _point(codes)
        ent["height"] = abs(_f(_first(codes, 40), 2.5)) or 2.5
        ent["rotation"] = _f(_first(codes, 50))
        ent["style"] = (_first(codes, 7, "Standard") or "Standard").strip()
    elif etype == "INSERT":
        ent["block"] = (_first(codes, 2, "") or "").strip()
        ent["name"] = ent["block"]
        ent["insertion"] = _point(codes)
        ent["position"] = list(ent["insertion"])
        sx = _f(_first(codes, 41), 1.0) or 1.0
        sy = _f(_first(codes, 42), sx) or sx
        sz = _f(_first(codes, 43), 1.0) or 1.0
        ent["scale"] = [sx, sy, sz]
        ent["scale_x"], ent["scale_y"] = sx, sy
        ent["rotation"] = _f(_first(codes, 50))
        ent["attributes"] = {}
    return ent


def _assemble(groups, layer_colors, skipped):
    """Turn raw groups into entities, folding VERTEX/ATTRIB sub-groups."""
    entities = []
    i = 0
    while i < len(groups):
        etype, codes = groups[i]
        if etype in _SKIP_COUNTED or etype not in _SUPPORTED:
            if etype not in ("SEQEND", "VERTEX", "ATTRIB", "ENDBLK"):
                skipped[etype] = skipped.get(etype, 0) + 1
            i += 1
            continue
        ent = _entity_from_group(etype, codes, layer_colors)
        i += 1
        if etype == "POLYLINE":
            points = []
            while i < len(groups) and groups[i][0] in ("VERTEX", "SEQEND"):
                if groups[i][0] == "VERTEX":
                    points.append(_point(groups[i][1]))
                i += 1
                if groups[i - 1][0] == "SEQEND":
                    break
            ent["type"] = "POLYLINE"
            ent["points"] = points
            ent["closed"] = bool(_i(_first(codes, 70)) & 1)
        elif etype == "INSERT":
            while i < len(groups) and groups[i][0] in ("ATTRIB", "SEQEND"):
                if groups[i][0] == "ATTRIB":
                    tag = (_first(groups[i][1], 2, "") or "").strip()
                    if tag:
                        ent["attributes"][tag] = (_first(groups[i][1], 1, "") or "").strip()
                i += 1
                if groups[i - 1][0] == "SEQEND":
                    break
        entities.append(ent)
    return entities


def _transform_point(pt, insertion, base, sx, sy, rotation_deg):
    x = (pt[0] - base[0]) * sx
    y = (pt[1] - base[1]) * sy
    rad = math.radians(rotation_deg)
    cos_r, sin_r = math.cos(rad), math.sin(rad)
    return [insertion[0] + x * cos_r - y * sin_r,
            insertion[1] + x * sin_r + y * cos_r]


def _transform_entity(ent, insertion, base, sx, sy, rotation):
    out = copy.deepcopy(ent)
    tp = lambda p: _transform_point(p, insertion, base, sx, sy, rotation)  # noqa: E731
    scale = (abs(sx) + abs(sy)) / 2.0 or 1.0
    for key in ("start", "end", "position", "center", "insertion"):
        if isinstance(out.get(key), list):
            out[key] = tp(out[key])
    if out.get("points"):
        out["points"] = [tp(p) for p in out["points"]]
    if "radius" in out:
        out["radius"] = out["radius"] * scale
    if out["type"] == "ARC":
        out["start_angle"] = out.get("start_angle", 0.0) + rotation
        out["end_angle"] = out.get("end_angle", 0.0) + rotation
    if out["type"] in ("TEXT", "MTEXT"):
        out["height"] = out.get("height", 2.5) * scale
        out["rotation"] = out.get("rotation", 0.0) + rotation
    if out["type"] == "INSERT":
        out["position"] = list(out["insertion"])
        out["scale"] = [out["scale"][0] * sx, out["scale"][1] * sy,
                        out["scale"][2]]
        out["scale_x"], out["scale_y"] = out["scale"][0], out["scale"][1]
        out["rotation"] = out.get("rotation", 0.0) + rotation
        if out.get("entities"):
            out["entities"] = [
                _transform_entity(e, insertion, base, sx, sy, rotation)
                for e in out["entities"]]
    return out


def _resolve_inserts(entities, blocks, depth=0):
    for ent in entities:
        if ent["type"] != "INSERT" or depth > 8:
            continue
        block = blocks.get(ent["block"]) or blocks.get(ent["block"].upper())
        if not block:
            ent["entities"] = []
            continue
        sx, sy = ent["scale"][0], ent["scale"][1]
        resolved = []
        for sub in block["entities"]:
            moved = _transform_entity(sub, ent["insertion"], block["base"],
                                      sx, sy, ent["rotation"])
            resolved.append(moved)
        _resolve_inserts(resolved, blocks, depth + 1)
        ent["entities"] = resolved


def _entity_points(ent):
    pts = []
    etype = ent["type"]
    if etype == "LINE":
        pts = [ent["start"], ent["end"]]
    elif etype in ("LWPOLYLINE", "POLYLINE"):
        pts = list(ent.get("points") or [])
    elif etype in ("CIRCLE", "ARC"):
        cx, cy, r = ent["center"][0], ent["center"][1], ent["radius"]
        pts = [[cx - r, cy - r], [cx + r, cy + r]]
    elif etype in ("TEXT", "MTEXT", "POINT"):
        pts = [ent["position"]]
    elif etype == "INSERT":
        pts = [ent["insertion"]]
        for sub in ent.get("entities") or []:
            pts.extend(_entity_points(sub))
    return [p for p in pts if p and all(math.isfinite(v) for v in p)]


def _bounds(entities):
    pts = []
    for ent in entities:
        pts.extend(_entity_points(ent))
    if not pts:
        return None
    min_x = min(p[0] for p in pts)
    min_y = min(p[1] for p in pts)
    max_x = max(p[0] for p in pts)
    max_y = max(p[1] for p in pts)
    return {"min_x": min_x, "min_y": min_y, "max_x": max_x, "max_y": max_y,
            "width": max_x - min_x, "height": max_y - min_y}


def parse_dxf(text):
    """Parse ASCII DXF (any version; R2010 written by :func:`shapes_to_dxf`).

    Returns ``{entities, layers, bounds, stats, blocks, version}``.
    LINE, LWPOLYLINE, POLYLINE/VERTEX, CIRCLE, ARC, TEXT, MTEXT, INSERT
    (with block geometry resolved into ``entity["entities"]``, offset by
    insertion/scale/rotation) and POINT are reconstructed; SPLINE, ELLIPSE
    and anything else are counted in ``stats["skipped_by_type"]`` only.
    """
    if isinstance(text, (bytes, bytearray)):
        raw = bytes(text)
        if raw.startswith(b"AutoCAD Binary DXF"):
            raise CadError("Binary DXF is not supported; save as ASCII DXF "
                           "or convert the DWG with LibreDWG/ODA.")
        text = raw.decode("utf-8", errors="replace")
    if not isinstance(text, str) or "SECTION" not in text.upper():
        raise CadError("That file does not look like an ASCII DXF drawing.")
    pairs = _pairs(text)
    sections = _sections(pairs)

    version = None
    header = sections.get("HEADER", [])
    for _etype, codes in header:
        pass
    flat = pairs
    for idx, (code, value) in enumerate(flat):
        if code == 9 and value.strip() == "$ACADVER" and idx + 1 < len(flat):
            version = flat[idx + 1][1].strip()
            break

    # Layers from TABLES.
    layers, layer_colors = [], {}
    for etype, codes in sections.get("TABLES", []):
        if etype != "LAYER":
            continue
        name = (_first(codes, 2, "0") or "0").strip() or "0"
        aci = _i(_first(codes, 62), 7)
        flags = _i(_first(codes, 70))
        color = aci_to_hex(aci)
        layer_colors[name] = (color, abs(aci) or 7)
        layers.append({
            "id": _slug(name, "layer_0"), "name": name, "color": color,
            "color_aci": abs(aci) or 7,
            "visible": not (flags & 1) and aci >= 0,
            "frozen": bool(flags & 1),
            "line_type": (_first(codes, 6, "Continuous") or "Continuous").strip(),
        })

    # Blocks: BLOCK ... entities ... ENDBLK.
    blocks, skipped = {}, {}
    groups = sections.get("BLOCKS", [])
    i = 0
    while i < len(groups):
        etype, codes = groups[i]
        if etype != "BLOCK":
            i += 1
            continue
        name = (_first(codes, 2, "") or "").strip()
        base = _point(codes)
        inner = []
        i += 1
        while i < len(groups) and groups[i][0] != "ENDBLK":
            inner.append(groups[i])
            i += 1
        i += 1  # ENDBLK
        if name and not name.startswith("*"):
            blocks[name] = {"name": name, "base": base,
                            "entities": _assemble(inner, layer_colors, skipped)}
            blocks.setdefault(name.upper(), blocks[name])

    entities = _assemble(sections.get("ENTITIES", []), layer_colors, skipped)
    _resolve_inserts(entities, blocks)

    # Layers referenced by entities but missing from TABLES.
    known = {layer["name"] for layer in layers}
    for ent in entities:
        if ent["layer"] not in known:
            known.add(ent["layer"])
            layers.append({"id": _slug(ent["layer"], "layer_0"),
                           "name": ent["layer"], "color": ent["color"],
                           "color_aci": ent["color_aci"], "visible": True,
                           "frozen": False, "line_type": "Continuous"})
    if not layers:
        layers = [{"id": "layer_0", "name": "0", "color": "#111827",
                   "color_aci": 7, "visible": True, "frozen": False,
                   "line_type": "Continuous"}]

    by_type = {}
    for ent in entities:
        by_type[ent["type"]] = by_type.get(ent["type"], 0) + 1
    bounds = _bounds(entities)
    stats = {
        "entities": len(entities),
        "layers": len(layers),
        "bounds": bounds,
        "entity_count": len(entities),
        "total": len(entities) + sum(skipped.values()),
        "by_type": by_type,
        "skipped": sum(skipped.values()),
        "skipped_by_type": dict(skipped),
        "layer_count": len(layers),
        "block_count": len({b["name"] for b in blocks.values()}),
    }
    public_blocks = {name: block for name, block in blocks.items()
                     if name == block["name"]}
    return {"entities": entities, "layers": layers,
            "bounds": bounds, "stats": stats,
            "blocks": public_blocks, "version": version}


# --------------------------------------------------------------------------
# DXF -> canvas shapes
# --------------------------------------------------------------------------

def dxf_to_shapes(parsed, canvas_width=1200, canvas_height=800, padding=None):
    """Fit parsed DXF entities into canvas shapes (Y flipped, uniform scale).

    INSERTs of the CCTV blocks become one ``symbol`` shape; other INSERTs
    expand to their resolved block geometry.  ``layer_id`` is the slug of
    the DXF layer name, matching ``parsed["layers"][*]["id"]``.
    """
    entities = (parsed or {}).get("entities") or []
    bounds = (parsed or {}).get("bounds") or _bounds(entities)
    if not entities or not bounds:
        return []
    bw = bounds["width"] or 1.0
    bh = bounds["height"] or 1.0
    if padding is None:
        padding = min(float(canvas_width), float(canvas_height)) * 0.05
    avail_w = max(10.0, float(canvas_width) - 2 * float(padding))
    avail_h = max(10.0, float(canvas_height) - 2 * float(padding))
    scale = min(avail_w / bw, avail_h / bh)
    off_x = (float(canvas_width) - bw * scale) / 2.0
    off_y = (float(canvas_height) - bh * scale) / 2.0

    def tx(pt):
        return [round(off_x + (pt[0] - bounds["min_x"]) * scale, 3),
                round(off_y + (bounds["max_y"] - pt[1]) * scale, 3)]

    shapes = []

    def add(shape, prefix):
        shape["id"] = "%s-%d" % (prefix, len(shapes) + 1)
        shapes.append(shape)
        return shape

    def base(ent, stype):
        return {"id": "", "type": stype, "x": 0.0, "y": 0.0, "w": 0.0,
                "h": 0.0, "points": [], "text": "", "color": ent["color"],
                "fill": "none",
                "stroke_width": round(max(float(canvas_width),
                                          float(canvas_height)) / 300.0, 3),
                "rotation": 0.0, "layer_id": _slug(ent["layer"], "layer_0"),
                "symbol": "", "fov_angle": 0.0, "fov_range": 0.0,
                "label": ""}

    def bbox(shape, pts):
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        shape["x"], shape["y"] = min(xs), min(ys)
        shape["w"] = round(max(xs) - min(xs), 3)
        shape["h"] = round(max(ys) - min(ys), 3)
        return shape

    def convert(ent, prefix):
        etype = ent["type"]
        if etype == "LINE":
            pts = [tx(ent["start"]), tx(ent["end"])]
            shape = bbox(base(ent, "line"), pts)
            shape["points"] = pts
            add(shape, prefix)
        elif etype in ("LWPOLYLINE", "POLYLINE"):
            pts = [tx(p) for p in ent.get("points") or []]
            if len(pts) < 2:
                return
            # drawings.py types: closed -> polygon, open -> freehand.
            shape = bbox(base(ent, "polygon" if ent.get("closed")
                              else "freehand"), pts)
            shape["points"] = pts
            add(shape, prefix)
        elif etype == "CIRCLE":
            centre = tx(ent["center"])
            r = ent["radius"] * scale
            shape = base(ent, "circle")
            shape.update(x=round(centre[0] - r, 3), y=round(centre[1] - r, 3),
                         w=round(2 * r, 3), h=round(2 * r, 3),
                         points=[centre])
            add(shape, prefix)
        elif etype == "ARC":
            start, end = ent.get("start_angle", 0.0), ent.get("end_angle", 0.0)
            sweep = (end - start) % 360.0 or 360.0
            steps = max(8, int(sweep / 10))
            pts = []
            for s in range(steps + 1):
                ang = math.radians(start + sweep * s / steps)
                pts.append(tx([ent["center"][0] + ent["radius"] * math.cos(ang),
                               ent["center"][1] + ent["radius"] * math.sin(ang)]))
            shape = bbox(base(ent, "freehand"), pts)
            shape["cad_type"] = "ARC"
            shape["points"] = pts
            # Canvas angles run clockwise (Y down): mirror the DXF angles.
            shape["start_angle"] = -end
            shape["end_angle"] = -start
            shape["center"] = tx(ent["center"])
            shape["radius"] = round(ent["radius"] * scale, 3)
            add(shape, prefix)
        elif etype in ("TEXT", "MTEXT"):
            pos = tx(ent["position"])
            height = max(float(canvas_height) / 100.0,
                         ent.get("height", 2.5) * scale)
            shape = base(ent, "text")
            shape.update(x=pos[0], y=round(pos[1] - height, 3),
                         w=round(max(20.0, len(ent["text"]) * height * 0.6), 3),
                         h=round(height, 3), points=[pos], text=ent["text"],
                         label=ent["text"],
                         rotation=round(-ent.get("rotation", 0.0), 3),
                         layer_id=_slug(ent["layer"], "layer_0"))
            add(shape, prefix)
        elif etype == "POINT":
            pos = tx(ent["position"])
            shape = base(ent, "circle")
            shape["cad_type"] = "POINT"
            d = max(2.0, float(canvas_width) / 300.0)
            shape.update(x=round(pos[0] - d / 2, 3),
                         y=round(pos[1] - d / 2, 3), w=d, h=d, points=[pos])
            add(shape, prefix)
        elif etype == "INSERT":
            symbol = _BLOCK_TO_SYMBOL.get((ent["block"] or "").upper())
            centre = tx(ent["insertion"])
            if symbol:
                sub_bounds = _bounds(ent.get("entities") or [])
                w = max(float(canvas_width) * 0.023,
                        (sub_bounds["width"] * scale) if sub_bounds else float(canvas_width) * 0.04)
                h = max(float(canvas_height) * 0.025,
                        (sub_bounds["height"] * scale) if sub_bounds else float(canvas_height) * 0.04)
                shape = base(ent, "symbol")
                label = next((v for v in (ent.get("attributes") or {}).values()
                              if v), ent["block"])
                shape.update(x=round(centre[0] - w / 2, 3),
                             y=round(centre[1] - h / 2, 3),
                             w=round(w, 3), h=round(h, 3), points=[centre],
                             symbol=symbol, label=label,
                             rotation=round(-ent.get("rotation", 0.0), 3))
                fov = {"camera-bullet": (90.0, 8.0),
                       "camera-dome": (110.0, 6.0),
                       "camera-ptz": (60.0, 12.0)}.get(symbol)
                if fov:
                    shape["fov_angle"] = fov[0]
                    shape["fov_range"] = round(
                        fov[1] * max(float(canvas_width),
                                     float(canvas_height)) / 30.0, 3)
                add(shape, prefix)
            elif ent.get("entities"):
                for sub in ent["entities"]:
                    convert(sub, prefix)
            else:
                # Unknown block with no geometry: a labelled rect keeps it
                # visible without inventing a drawings.py symbol.
                shape = base(ent, "rect")
                d = float(canvas_width) * 0.027
                shape.update(x=round(centre[0] - d / 2, 3),
                             y=round(centre[1] - d / 2, 3), w=round(d, 3),
                             h=round(d, 3), points=[centre], label=ent["block"],
                             rotation=round(-ent.get("rotation", 0.0), 3))
                add(shape, prefix)

    for ent in entities:
        convert(ent, "cad")
    return shapes


# --------------------------------------------------------------------------
# Canvas shapes -> DXF R2010
# --------------------------------------------------------------------------

def _symbol_block(shape):
    """CCTV block name for a symbol-ish shape, else None."""
    raw = " ".join(str(shape.get(k) or "") for k in ("symbol", "type", "label"))
    key = re.sub(r"[^a-z]", "", raw.lower())
    stype = str(shape.get("type") or "").lower()
    if "ptz" in key:
        return "CAMERA_PTZ"
    if "dome" in key:
        return "CAMERA_DOME"
    if "bullet" in key:
        return "CAMERA_BULLET"
    if "nvr" in key or "recorder" in key:
        return "NVR"
    if "switch" in key:
        return "SWITCH"
    if stype in ("symbol", "cctv", "camera") or "camera" in key or "cctv" in key:
        return "CAMERA_BULLET"
    return None


def _shape_points(shape):
    pts = []
    for p in shape.get("points") or []:
        if isinstance(p, dict):
            pts.append([_f(p.get("x")), _f(p.get("y"))])
        elif isinstance(p, (list, tuple)) and len(p) >= 2:
            pts.append([_f(p[0]), _f(p[1])])
    return pts


def _rotate_points(pts, centre, rotation_deg):
    if not rotation_deg:
        return pts
    rad = math.radians(rotation_deg)
    cos_r, sin_r = math.cos(rad), math.sin(rad)
    out = []
    for x, y in pts:
        dx, dy = x - centre[0], y - centre[1]
        out.append([centre[0] + dx * cos_r - dy * sin_r,
                    centre[1] + dx * sin_r + dy * cos_r])
    return out


class _DxfWriter:
    def __init__(self):
        self.lines = []
        self._handle = 0x10

    def handle(self):
        self._handle += 1
        return "%X" % self._handle

    def pair(self, code, value):
        if isinstance(value, float):
            value = ("%.6f" % value).rstrip("0").rstrip(".") or "0"
            if value == "-0":
                value = "0"
        self.lines.append("%3d" % code)
        self.lines.append(str(value))

    def pairs(self, *items):
        for code, value in items:
            self.pair(code, value)

    def text(self):
        return "\n".join(self.lines) + "\n"


# Block geometry in a ~40x24 box centred on the origin, facing +X.
# Each item: (kind, data) with kind line/polyline/circle/arc.
_BLOCK_GEOMETRY = {
    "CAMERA_BULLET": [
        ("polyline", ([-18, -7], [10, -7], [10, 7], [-18, 7]), True),
        ("polyline", ([10, -7], [20, -12], [20, 12], [10, 7]), False),
        ("line", ([-18, 0], [-24, 0])),
    ],
    "CAMERA_DOME": [
        ("arc", ([0, 0], 14, 0, 180)),
        ("line", ([-14, 0], [14, 0])),
        ("circle", ([0, 2], 5)),
        ("line", ([-10, -6], [10, -6])),
    ],
    "CAMERA_PTZ": [
        ("circle", ([0, 2], 13)),
        ("circle", ([0, 2], 5)),
        ("polyline", ([-12, -11], [12, -11], [12, -16], [-12, -16]), True),
    ],
    "NVR": [
        ("polyline", ([-20, -10], [20, -10], [20, 10], [-20, 10]), True),
        ("circle", ([-13, 0], 3)),
        ("line", ([-4, 0], [14, 0])),
        ("line", ([-4, -5], [14, -5])),
    ],
    "SWITCH": [
        ("polyline", ([-20, -9], [20, -9], [20, 9], [-20, 9]), True),
        ("polyline", ([-16, -4], [-8, -4], [-8, 4], [-16, 4]), True),
        ("polyline", ([-4, -4], [4, -4], [4, 4], [-4, 4]), True),
        ("polyline", ([8, -4], [16, -4], [16, 4], [8, 4]), True),
    ],
}


def _write_entity(w, etype, layer, aci, owner, body):
    w.pairs((0, etype), (5, w.handle()), (330, owner),
            (100, "AcDbEntity"), (8, layer))
    if aci is not None and aci != 256:
        w.pair(62, aci)
    body(w)


def _lwpolyline_body(points, closed):
    def body(w):
        w.pairs((100, "AcDbPolyline"), (90, len(points)),
                (70, 1 if closed else 0), (43, 0.0))
        for x, y in points:
            w.pairs((10, float(x)), (20, float(y)))
    return body


def _block_entities(w, block_name, owner):
    for item in _BLOCK_GEOMETRY[block_name]:
        kind = item[0]
        if kind == "line":
            (x1, y1), (x2, y2) = item[1]
            _write_entity(w, "LINE", "0", 256, owner, lambda w, a=(x1, y1, x2, y2):
                          w.pairs((100, "AcDbLine"), (10, float(a[0])),
                                  (20, float(a[1])), (30, 0.0),
                                  (11, float(a[2])), (21, float(a[3])),
                                  (31, 0.0)))
        elif kind == "polyline":
            _write_entity(w, "LWPOLYLINE", "0", 256, owner,
                          _lwpolyline_body([list(p) for p in item[1]], item[2]))
        elif kind == "circle":
            (cx, cy), r = item[1]
            _write_entity(w, "CIRCLE", "0", 256, owner,
                          lambda w, c=(cx, cy, r): w.pairs(
                              (100, "AcDbCircle"), (10, float(c[0])),
                              (20, float(c[1])), (30, 0.0), (40, float(c[2]))))
        elif kind == "arc":
            (cx, cy), r, start, end = item[1]
            _write_entity(w, "ARC", "0", 256, owner,
                          lambda w, c=(cx, cy, r, start, end): w.pairs(
                              (100, "AcDbCircle"), (10, float(c[0])),
                              (20, float(c[1])), (30, 0.0), (40, float(c[2])),
                              (100, "AcDbArc"), (50, float(c[3])),
                              (51, float(c[4]))))


def shapes_to_dxf(shapes, layers=None, title="LocalBotz Drawing"):
    """Serialise canvas shapes as ASCII DXF R2010 (AC1024).

    Always defines layers ``0``, ``CAMERA``, ``CABLE``, ``TEXT`` and
    ``DIMENSION`` (plus any supplied/custom layers) and the CCTV blocks
    ``CAMERA_BULLET``/``CAMERA_DOME``/``CAMERA_PTZ``/``NVR``/``SWITCH``;
    symbol shapes become INSERTs of those blocks.  Canvas Y is negated so
    the drawing is the right way up in AutoCAD.
    """
    shapes = [s for s in (shapes or []) if isinstance(s, dict)]

    # ---- layer table -----------------------------------------------------
    layer_defs = {}   # DXF name -> {color, visible}
    layer_id_to_name = {}
    for layer in DEFAULT_LAYERS:
        layer_defs[layer["name"]] = {"color": layer["color"], "visible": True}
        layer_id_to_name[layer["id"]] = layer["name"]
    layer_defs["0"] = {"color": "#111827", "visible": True}
    layer_id_to_name["layer_0"] = "0"
    layer_id_to_name["0"] = "0"
    for layer in layers or []:
        if not isinstance(layer, dict):
            continue
        name = _dxf_name(layer.get("name") or layer.get("id"))
        layer_defs[name] = {
            "color": layer.get("color") or "#111827",
            "visible": layer.get("visible", True) is not False,
        }
        if layer.get("id"):
            layer_id_to_name[str(layer["id"])] = name
        layer_id_to_name[_slug(name)] = name

    def shape_layer(shape, block=None):
        layer_id = str(shape.get("layer_id") or shape.get("layerId") or "")
        if layer_id and layer_id not in ("layer_0", "0"):
            name = layer_id_to_name.get(layer_id) or _dxf_name(layer_id)
            layer_defs.setdefault(name, {"color": shape.get("color")
                                         or "#111827", "visible": True})
            return name
        if block:
            return "CAMERA"
        stype = str(shape.get("type") or "").lower()
        if stype in ("text", "label"):
            return "TEXT"
        if stype == "dimension":
            return "DIMENSION"
        if "cable" in str(shape.get("label") or "").lower() or stype == "cable":
            return "CABLE"
        return "0"

    # Pre-register custom layers so TABLES is complete before ENTITIES.
    resolved = []
    for shape in shapes:
        block = _symbol_block(shape)
        resolved.append((shape, block, shape_layer(shape, block)))

    def dy(y):
        return -float(y)

    # ---- extents ----------------------------------------------------------
    xs, ys = [], []
    for shape, _block, _layer in resolved:
        pts = _shape_points(shape)
        if pts:
            xs.extend(p[0] for p in pts)
            ys.extend(dy(p[1]) for p in pts)
        x, y = _f(shape.get("x")), _f(shape.get("y"))
        xs.extend([x, x + _f(shape.get("w"))])
        ys.extend([dy(y), dy(y + _f(shape.get("h")))])
    ext_min = [min(xs) if xs else 0.0, min(ys) if ys else 0.0]
    ext_max = [max(xs) if xs else 0.0, max(ys) if ys else 0.0]

    w = _DxfWriter()
    block_record_names = ["*Model_Space", "*Paper_Space"] + list(CCTV_BLOCKS.values())
    # Handles allocated up-front so cross-references line up.
    table_handles = {name: w.handle() for name in
                     ("VPORT", "LTYPE", "LAYER", "STYLE", "VIEW", "UCS",
                      "APPID", "DIMSTYLE", "BLOCK_RECORD")}
    block_record_handles = {name: w.handle() for name in block_record_names}
    model_owner = block_record_handles["*Model_Space"]

    w.pairs((999, "LocalBotz drawing: %s" % str(title or "LocalBotz Drawing")[:120]))
    w.pairs((0, "SECTION"), (2, "HEADER"))
    w.pairs((9, "$ACADVER"), (1, "AC1024"))
    w.pairs((9, "$DWGCODEPAGE"), (3, "ANSI_1252"))
    w.pairs((9, "$INSUNITS"), (70, 0))
    w.pairs((9, "$EXTMIN"), (10, ext_min[0]), (20, ext_min[1]), (30, 0.0))
    w.pairs((9, "$EXTMAX"), (10, ext_max[0]), (20, ext_max[1]), (30, 0.0))
    w.pairs((0, "ENDSEC"))

    # ---- TABLES -----------------------------------------------------------
    w.pairs((0, "SECTION"), (2, "TABLES"))

    def table(name, entries):
        w.pairs((0, "TABLE"), (2, name), (5, table_handles[name]),
                (330, 0), (100, "AcDbSymbolTable"), (70, len(entries)))
        for entry in entries:
            entry()
        w.pair(0, "ENDTAB")

    def simple_entry(etype, name, extra):
        def entry():
            w.pairs((0, etype), (5, w.handle()), (330, table_handles[
                {"VPORT": "VPORT", "LTYPE": "LTYPE", "STYLE": "STYLE",
                 "APPID": "APPID", "DIMSTYLE": "DIMSTYLE",
                 "BLOCK_RECORD": "BLOCK_RECORD"}[etype]]),
                (100, "AcDbSymbolTableRecord"))
            extra()
        return entry

    table("VPORT", [simple_entry("VPORT", "*Active", lambda: w.pairs(
        (100, "AcDbViewportTableRecord"), (2, "*Active"), (70, 0),
        (10, 0.0), (20, 0.0), (11, 1.0), (21, 1.0), (12, 0.0), (22, 0.0),
        (13, 0.0), (23, 0.0), (14, 10.0), (24, 10.0), (15, 10.0), (25, 10.0),
        (16, 0.0), (26, 0.0), (36, 1.0), (17, 0.0), (27, 0.0), (37, 0.0),
        (40, 100.0), (41, 1.5), (42, 50.0), (43, 0.0), (44, 0.0),
        (50, 0.0), (51, 0.0), (71, 0), (72, 100), (73, 1), (74, 3),
        (75, 0), (76, 0), (77, 0), (78, 0)))])
    table("LTYPE", [simple_entry("LTYPE", "Continuous", lambda: w.pairs(
        (100, "AcDbLinetypeTableRecord"), (2, "Continuous"), (70, 0),
        (3, "Solid line"), (72, 65), (73, 0), (40, 0.0)))])

    def layer_entry(name, info):
        def entry():
            aci = hex_to_aci(info["color"])
            if not info["visible"]:
                aci = -abs(aci)
            w.pairs((0, "LAYER"), (5, w.handle()),
                    (330, table_handles["LAYER"]),
                    (100, "AcDbSymbolTableRecord"),
                    (100, "AcDbLayerTableRecord"), (2, name), (70, 0),
                    (62, aci), (6, "Continuous"), (370, -3))
        return entry

    ordered_layers = ["0", "CAMERA", "CABLE", "TEXT", "DIMENSION"] + \
        [n for n in layer_defs if n not in
         ("0", "CAMERA", "CABLE", "TEXT", "DIMENSION")]
    table("LAYER", [layer_entry(n, layer_defs[n]) for n in ordered_layers])
    table("STYLE", [simple_entry("STYLE", "Standard", lambda: w.pairs(
        (100, "AcDbTextStyleTableRecord"), (2, "Standard"), (70, 0),
        (40, 0.0), (41, 1.0), (50, 0.0), (71, 0), (42, 2.5),
        (3, "txt"), (4, "")))])
    table("VIEW", [])
    table("UCS", [])
    table("APPID", [simple_entry("APPID", "ACAD", lambda: w.pairs(
        (100, "AcDbRegAppTableRecord"), (2, "ACAD"), (70, 0)))])
    table("DIMSTYLE", [simple_entry("DIMSTYLE", "Standard", lambda: w.pairs(
        (100, "AcDbDimStyleTableRecord"), (2, "Standard"), (70, 0)))])

    def block_record_entry(name):
        def entry():
            w.pairs((0, "BLOCK_RECORD"), (5, block_record_handles[name]),
                    (330, table_handles["BLOCK_RECORD"]),
                    (100, "AcDbSymbolTableRecord"),
                    (100, "AcDbBlockTableRecord"), (2, name))
        return entry

    table("BLOCK_RECORD", [block_record_entry(n) for n in block_record_names])
    w.pairs((0, "ENDSEC"))

    # ---- BLOCKS -----------------------------------------------------------
    w.pairs((0, "SECTION"), (2, "BLOCKS"))
    for name in block_record_names:
        owner = block_record_handles[name]
        w.pairs((0, "BLOCK"), (5, w.handle()), (330, owner),
                (100, "AcDbEntity"), (8, "0"), (100, "AcDbBlockBegin"),
                (2, name), (70, 0), (10, 0.0), (20, 0.0), (30, 0.0),
                (3, name), (1, ""))
        if name in _BLOCK_GEOMETRY:
            _block_entities(w, name, owner)
        w.pairs((0, "ENDBLK"), (5, w.handle()), (330, owner),
                (100, "AcDbEntity"), (8, "0"), (100, "AcDbBlockEnd"))
    w.pairs((0, "ENDSEC"))

    # ---- ENTITIES ---------------------------------------------------------
    w.pairs((0, "SECTION"), (2, "ENTITIES"))
    for shape, block, layer in resolved:
        _write_shape(w, shape, block, layer, model_owner)
    w.pairs((0, "ENDSEC"), (0, "EOF"))
    return w.text()


def _write_shape(w, shape, block, layer, owner):
    stype = str(shape.get("type") or "").lower()
    x, y = _f(shape.get("x")), _f(shape.get("y"))
    width, height = _f(shape.get("w")), _f(shape.get("h"))
    rotation = _f(shape.get("rotation"))
    colour = shape.get("color") or shape.get("stroke")
    aci = hex_to_aci(colour) if colour else 256
    pts = _shape_points(shape)
    centre = [x + width / 2.0, y + height / 2.0]

    def dxf_pts(canvas_pts):
        rotated = _rotate_points(canvas_pts, centre, rotation)
        return [[p[0], -p[1]] for p in rotated]

    if block:
        scale = max(0.1, (width or 40.0) / 40.0)
        scale_y = max(0.1, (height or 24.0) / 24.0) if height else scale
        _write_entity(w, "INSERT", layer, aci, owner, lambda w: w.pairs(
            (100, "AcDbBlockReference"), (2, block),
            (10, centre[0]), (20, -centre[1]), (30, 0.0),
            (41, scale), (42, scale_y), (43, 1.0), (50, -rotation)))
        label = str(shape.get("label") or "").strip()
        if label and label.upper() != block:
            label_h = max(0.2, min(12.0, (height or 24.0) * 0.4))
            _write_text(w, label, centre[0],
                        -(y + height + label_h * 1.4), label_h, 0.0,
                        "TEXT", aci, owner)
        return

    if stype in ("line", "arrow", "cable") or (stype == "dimension" and pts):
        line_pts = pts[:2] if len(pts) >= 2 else [[x, y], [x + width, y + height]]
        p1, p2 = dxf_pts(line_pts)
        line_layer = "DIMENSION" if stype == "dimension" else layer
        _write_entity(w, "LINE", line_layer, aci, owner, lambda w: w.pairs(
            (100, "AcDbLine"), (10, p1[0]), (20, p1[1]), (30, 0.0),
            (11, p2[0]), (21, p2[1]), (31, 0.0)))
        if stype == "dimension":
            label = str(shape.get("label") or shape.get("text") or "").strip()
            if not label:
                dist = math.hypot(line_pts[1][0] - line_pts[0][0],
                                  line_pts[1][1] - line_pts[0][1])
                label = "%.0f" % dist
            mid = [(p1[0] + p2[0]) / 2.0, (p1[1] + p2[1]) / 2.0]
            dist = math.hypot(line_pts[1][0] - line_pts[0][0],
                              line_pts[1][1] - line_pts[0][1])
            _write_text(w, label, mid[0],
                        mid[1] + max(0.2, min(6.0, dist * 0.06)),
                        max(0.2, min(12.0, dist * 0.08)), 0.0,
                        "DIMENSION", aci, owner)
        return

    if stype in ("rect", "rectangle", "box"):
        corners = [[x, y], [x + width, y], [x + width, y + height],
                   [x, y + height]]
        _write_entity(w, "LWPOLYLINE", layer, aci, owner,
                      _lwpolyline_body(dxf_pts(corners), True))
        return

    if stype in ("circle", "ellipse", "oval"):
        r = max(0.1, width / 2.0)
        if stype == "circle" or abs(width - height) < 0.01:
            _write_entity(w, "CIRCLE", layer, aci, owner, lambda w: w.pairs(
                (100, "AcDbCircle"), (10, centre[0]), (20, -centre[1]),
                (30, 0.0), (40, r)))
        else:
            _write_entity(w, "ELLIPSE", layer, aci, owner, lambda w: w.pairs(
                (100, "AcDbEllipse"), (10, centre[0]), (20, -centre[1]),
                (30, 0.0), (11, r), (21, 0.0), (31, 0.0),
                (40, max(0.01, (height / 2.0) / r)), (41, 0.0),
                (42, 6.283185307179586)))
        return

    if stype == "arc":
        if shape.get("center") and shape.get("radius"):
            c = shape["center"]
            cx, cy = _f(c[0]), -_f(c[1])
            start = -_f(shape.get("end_angle"))
            end = -_f(shape.get("start_angle"))
            _write_entity(w, "ARC", layer, aci, owner, lambda w: w.pairs(
                (100, "AcDbCircle"), (10, cx), (20, cy), (30, 0.0),
                (40, _f(shape.get("radius"))), (100, "AcDbArc"),
                (50, start), (51, end)))
        elif len(pts) >= 2:
            _write_entity(w, "LWPOLYLINE", layer, aci, owner,
                          _lwpolyline_body(dxf_pts(pts), False))
        return

    if stype in ("polygon", "polyline", "freehand", "pen", "path", "draw"):
        if len(pts) >= 2:
            _write_entity(w, "LWPOLYLINE", layer, aci, owner,
                          _lwpolyline_body(dxf_pts(pts),
                                           stype == "polygon"))
        return

    if stype in ("text", "label") or shape.get("text"):
        text = str(shape.get("text") or shape.get("label") or "")
        if text:
            _write_text(w, text, x, -(y + (height or 12.0)),
                        max(4.0, height or 12.0), -rotation,
                        layer if layer != "0" else "TEXT", aci, owner)
        return

    if stype == "point":
        _write_entity(w, "POINT", layer, aci, owner, lambda w: w.pairs(
            (100, "AcDbPoint"), (10, centre[0]), (20, -centre[1]), (30, 0.0)))
        return

    # Unknown shape with geometry: keep it as a polyline/rect, never drop it.
    if len(pts) >= 2:
        _write_entity(w, "LWPOLYLINE", layer, aci, owner,
                      _lwpolyline_body(dxf_pts(pts), False))
    elif width and height:
        corners = [[x, y], [x + width, y], [x + width, y + height],
                   [x, y + height]]
        _write_entity(w, "LWPOLYLINE", layer, aci, owner,
                      _lwpolyline_body(dxf_pts(corners), True))


def _write_text(w, text, x, y, height, rotation, layer, aci, owner):
    text = str(text)
    if "\n" in text or len(text) > 250:
        flat = text.replace("\r\n", "\n").replace("\n", "\\P")
        chunks = [flat[i:i + 250] for i in range(0, len(flat), 250)]

        def body(w):
            w.pairs((100, "AcDbMText"), (10, float(x)), (20, float(y)),
                    (30, 0.0), (40, float(height)), (41, 0.0), (71, 1),
                    (72, 1))
            for chunk in chunks[:-1]:
                w.pair(3, chunk)
            w.pair(1, chunks[-1] if chunks else "")
            w.pairs((7, "Standard"), (50, float(rotation)))
        _write_entity(w, "MTEXT", layer, aci, owner, body)
    else:
        _write_entity(w, "TEXT", layer, aci, owner, lambda w: w.pairs(
            (100, "AcDbText"), (10, float(x)), (20, float(y)), (30, 0.0),
            (40, float(height)), (1, text), (50, float(rotation)),
            (7, "Standard")))


# --------------------------------------------------------------------------
# DWG conversion via LibreDWG / ODA File Converter (never faked)
# --------------------------------------------------------------------------

_WINDOWS_ODA_PATTERNS = [
    r"C:\Program Files\ODA\ODAFileConverter\ODAFileConverter.exe",
    r"C:\Program Files\ODA\*\ODAFileConverter.exe",
    r"C:\Program Files (x86)\ODA\ODAFileConverter\ODAFileConverter.exe",
    r"C:\Program Files (x86)\ODA\*\ODAFileConverter.exe",
    r"C:\ODA\ODAFileConverter\ODAFileConverter.exe",
]
_WINDOWS_LIBREDWG_DIRS = [
    r"C:\Program Files\LibreDWG",
    r"C:\Program Files (x86)\LibreDWG",
    r"C:\LibreDWG",
]


def _find_tool(name, which, exists, globber):
    found = which(name)
    if found:
        return found
    if name == "ODAFileConverter":
        for pattern in _WINDOWS_ODA_PATTERNS:
            if "*" in pattern:
                matches = sorted(globber(pattern))
                if matches:
                    return matches[-1]
            elif exists(pattern):
                return pattern
    if name in ("dwg2dxf", "dxf2dwg"):
        for folder in _WINDOWS_LIBREDWG_DIRS:
            candidate = folder + "\\" + name + ".exe"
            if exists(candidate):
                return candidate
    return None


def detect_converters(which=None, exists=None, globber=None):
    """Locate DWG converters on PATH and in common Windows install folders.

    ``which``/``exists``/``globber`` are injectable for tests.  Returns
    ``{available, can_import_dwg, can_export_dwg, tools, message,
    download_links}`` where ``tools`` maps ``dwg2dxf``/``dxf2dwg``/
    ``ODAFileConverter`` to a path or ``None``.
    """
    which = which or shutil.which
    exists = exists or os.path.exists
    globber = globber or glob.glob
    tools = {name: _find_tool(name, which, exists, globber)
             for name in ("dwg2dxf", "dxf2dwg", "ODAFileConverter")}
    can_import = bool(tools["dwg2dxf"] or tools["ODAFileConverter"])
    can_export = bool(tools["dxf2dwg"] or tools["ODAFileConverter"])
    if can_import and can_export:
        via = "LibreDWG" if tools["dwg2dxf"] and tools["dxf2dwg"] \
            else "ODA File Converter"
        message = "DWG import/export available via %s." % via
    elif can_import or can_export:
        message = ("DWG %s available, but DWG %s needs LibreDWG or the "
                   "ODA File Converter installed."
                   % ("import" if can_import else "export",
                      "export" if can_import else "import"))
    else:
        message = ("DWG needs a converter: install LibreDWG (dwg2dxf/"
                   "dxf2dwg) or the free ODA File Converter, then retry. "
                   "DXF works without any converter.")
    return {"available": can_import or can_export,
            "can_import_dwg": can_import, "can_export_dwg": can_export,
            "tools": tools, "message": message,
            "download_links": [dict(link) for link in DOWNLOAD_LINKS]}


def _default_runner(argv, timeout):
    return subprocess.run(argv, capture_output=True, text=True,
                          timeout=timeout, check=False)


def _run_converter(argv, runner, timeout):
    try:
        result = (runner or _default_runner)(list(argv), timeout)
    except subprocess.TimeoutExpired:
        raise CadError("The DWG converter timed out after %ss." % timeout)
    except OSError as exc:
        raise CadError("Could not run the DWG converter: %s" % exc)
    if isinstance(result, dict):
        returncode = result.get("returncode", 0)
        stderr = result.get("stderr") or ""
    else:
        returncode = getattr(result, "returncode", 0)
        stderr = getattr(result, "stderr", "") or ""
    if returncode not in (0, None):
        detail = str(stderr).strip().splitlines()
        raise CadError("The DWG converter failed (exit %s)%s"
                       % (returncode, ": " + detail[-1][:200] if detail else ""))


def _convert(data, in_ext, out_ext, runner, timeout, tools):
    """Shared LibreDWG/ODA conversion. ``data`` bytes in, bytes out."""
    status = detect_converters() if tools is None else None
    tools = tools if tools is not None else status["tools"]
    libredwg = tools.get("dwg2dxf" if in_ext == ".dwg" else "dxf2dwg")
    oda = tools.get("ODAFileConverter")
    if not libredwg and not oda:
        raise CadError(
            "DWG conversion is not available: install LibreDWG "
            "(https://www.gnu.org/software/libredwg/) or the free ODA File "
            "Converter (https://www.opendesign.com/guestfiles/"
            "oda_file_converter), then retry. DXF works without a converter.")
    with tempfile.TemporaryDirectory(prefix="localbotz-cad-") as tmp:
        in_dir = os.path.join(tmp, "in")
        out_dir = os.path.join(tmp, "out")
        os.makedirs(in_dir)
        os.makedirs(out_dir)
        in_path = os.path.join(in_dir, "drawing" + in_ext)
        out_path = os.path.join(out_dir, "drawing" + out_ext)
        with open(in_path, "wb") as fh:
            fh.write(data)
        if libredwg:
            argv = [libredwg, "-o", out_path, in_path]
        else:
            # ODAFileConverter <in_dir> <out_dir> <version> <type>
            #                  <recurse> <audit> [filter]
            argv = [oda, in_dir, out_dir, "ACAD2010",
                    out_ext.lstrip(".").upper(), "0", "1",
                    "*" + in_ext.upper()]
        _run_converter(argv, runner, timeout)
        # ODA may preserve case differently; accept any matching output.
        produced = out_path
        if not os.path.exists(produced):
            matches = [os.path.join(out_dir, n) for n in os.listdir(out_dir)
                       if n.lower().endswith(out_ext)]
            produced = matches[0] if matches else produced
        if not os.path.exists(produced) or os.path.getsize(produced) == 0:
            raise CadError("The DWG converter produced no output file.")
        with open(produced, "rb") as fh:
            return fh.read()


def convert_dwg_to_dxf(data, runner=None, timeout=DEFAULT_TIMEOUT, tools=None):
    """DWG bytes -> DXF text via LibreDWG/ODA. Raises CadError if absent.

    ``runner(argv, timeout)`` is injectable (default ``subprocess.run``);
    ``tools`` overrides converter detection (e.g. a fake script path).
    """
    if not isinstance(data, (bytes, bytearray)) or not data:
        raise CadError("No DWG data was supplied.")
    out = _convert(bytes(data), ".dwg", ".dxf", runner, timeout, tools)
    return out.decode("utf-8", errors="replace")


def convert_dxf_to_dwg(text, runner=None, timeout=DEFAULT_TIMEOUT, tools=None):
    """DXF text -> DWG bytes via LibreDWG/ODA. Raises CadError if absent."""
    if not isinstance(text, str) or not text.strip():
        raise CadError("No DXF data was supplied.")
    return _convert(text.encode("utf-8"), ".dxf", ".dwg",
                    runner, timeout, tools)


# --------------------------------------------------------------------------
# Import / export entry points
# --------------------------------------------------------------------------

def _coerce_bytes(content, content_base64):
    if content_base64:
        try:
            return base64.b64decode(content_base64, validate=True)
        except (binascii.Error, ValueError):
            raise CadError("The uploaded CAD file was not valid base64.")
    if isinstance(content, (bytes, bytearray)):
        return bytes(content)
    if isinstance(content, str):
        if "SECTION" in content.upper()[:4096]:
            return content.encode("utf-8")       # raw DXF text
        try:
            return base64.b64decode(content, validate=True)
        except (binascii.Error, ValueError):
            return content.encode("utf-8")
    raise CadError("No CAD file content was supplied.")


def import_cad(filename, content=None, content_base64=None, runner=None,
               timeout=DEFAULT_TIMEOUT, tools=None,
               canvas_width=1200, canvas_height=800):
    """Import a .dxf (direct) or .dwg (via converter) drawing.

    ``content`` may be raw bytes, a base64 string, or DXF text; or pass
    ``content_base64=``.  Returns ``{format, filename, stats, layers,
    bounds, shapes, entities}`` with shapes ready for the canvas.
    """
    name = os.path.basename(str(filename or "drawing.dxf"))
    ext = os.path.splitext(name)[1].lower()
    if ext not in (".dxf", ".dwg"):
        raise CadError("Only .dxf and .dwg drawings can be imported "
                       "(got %r)." % (ext or name))
    raw = _coerce_bytes(content, content_base64)
    if len(raw) > MAX_CAD_BYTES:
        raise CadError("That CAD file is too large (limit %d MB)."
                       % (MAX_CAD_BYTES // (1024 * 1024)))
    if ext == ".dwg":
        if not raw.startswith(b"AC1"):
            raise CadError("That file does not look like a DWG drawing "
                           "(missing AC10xx header).")
        dxf_text = convert_dwg_to_dxf(raw, runner=runner, timeout=timeout,
                                      tools=tools)
        fmt = "dwg"
    else:
        dxf_text = raw
        fmt = "dxf"
    parsed = parse_dxf(dxf_text)
    return {"format": fmt, "filename": name, "stats": parsed["stats"],
            "layers": parsed["layers"], "bounds": parsed["bounds"],
            "shapes": dxf_to_shapes(parsed, canvas_width, canvas_height),
            "entities": parsed["entities"], "version": parsed["version"]}


def export_cad(shapes, format="dxf", layers=None, title="LocalBotz Drawing",
               runner=None, timeout=DEFAULT_TIMEOUT, tools=None):
    """Export canvas shapes to DXF (direct) or DWG (via converter).

    Returns ``{filename, format, content, content_base64}`` -- ``content``
    holds the DXF text (``None`` for DWG, whose bytes are in
    ``content_base64``).  DWG without a converter raises CadError.
    """
    fmt = str(format or "dxf").strip().lower().lstrip(".")
    if fmt not in ("dxf", "dwg"):
        raise CadError("CAD export format must be 'dxf' or 'dwg' (got %r)."
                       % format)
    dxf_text = shapes_to_dxf(shapes, layers=layers, title=title)
    stem = _slug(title, "drawing") or "drawing"
    if fmt == "dxf":
        return {"filename": stem + ".dxf", "format": "dxf",
                "content": dxf_text,
                "content_base64": base64.b64encode(
                    dxf_text.encode("utf-8")).decode("ascii")}
    dwg_bytes = convert_dxf_to_dwg(dxf_text, runner=runner, timeout=timeout,
                                   tools=tools)
    return {"filename": stem + ".dwg", "format": "dwg", "content": None,
            "content_base64": base64.b64encode(dwg_bytes).decode("ascii")}
