"""Design Drawings tests — CRUD/persistence, shape validation,
templates/symbols, SVG export, CCTV summary/quotation items,
save-to-Documents, AI layout (mocked model + offline fallback)
and explain. Offline only.

Run:  python3 -m pytest sidecar/tests/test_drawings.py -v
"""

import json
import math
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import drawings  # noqa: E402
from drawings import DrawingError, DrawingStore  # noqa: E402


@pytest.fixture()
def store(tmp_path):
    return DrawingStore(tmp_path)


def rect(**kw):
    return {"type": "rect", "x": 1, "y": 1, "w": 5, "h": 4, **kw}


def symbol(name, x=2, y=2, **kw):
    return {"type": "symbol", "symbol": name, "x": x, "y": y, **kw}


# -- save / load / CRUD ---------------------------------------------------

def test_create_save_load_and_index(store, tmp_path):
    created = store.create_drawing({
        "title": "Warehouse CCTV", "template": "cctv-layout",
        "space_id": "sp1", "quotation_id": "q9", "project": "Depot",
        "goal_id": "g1", "width": 30, "height": 20, "unit": "m",
        "shapes": [rect(), symbol("camera-bullet", label="CAM 1")],
    })
    assert created["id"].startswith("drw_")
    assert created["created"] and created["updated"]
    assert created["created_at"] == created["created"]
    shape = created["shapes"][1]
    assert shape["symbol"] == "camera-bullet"
    assert shape["fov_angle"] == 90 and shape["fov_range"] > 0
    assert shape["layer_id"] == "layer-1" and shape["id"]

    path = tmp_path / "library" / "drawings" / f"{created['id']}.json"
    assert json.loads(path.read_text())["title"] == "Warehouse CCTV"
    index = json.loads(
        (tmp_path / "library" / "drawings" / "index.json").read_text())
    assert [entry["id"] for entry in index] == [created["id"]]
    assert index[0]["shape_count"] == 2

    # A fresh store over the same dir loads it back identically.
    loaded = DrawingStore(tmp_path).get_drawing(created["id"])
    assert loaded["title"] == "Warehouse CCTV"
    assert loaded["quotation_id"] == "q9"
    assert len(loaded["shapes"]) == 2


def test_list_filters_update_delete_duplicate(store):
    a = store.create_drawing({"title": "Alpha plan", "project": "P1",
                              "shapes": [rect()]})
    b = store.create_from_template("office-layout", title="Beta office")
    assert b["shapes"]  # template seeded starter shapes
    assert {d["id"] for d in store.list_drawings()} == {a["id"], b["id"]}
    assert [d["id"] for d in store.list_drawings(q="alpha")] == [a["id"]]
    assert [d["id"] for d in store.list_drawings(project="P1")] == [a["id"]]
    assert [d["id"] for d in
            store.list_drawings(template="office-layout")] == [b["id"]]

    updated = store.update_drawing(a["id"], {"title": "Alpha v2",
                                             "unit": "ft"})
    assert updated["title"] == "Alpha v2" and updated["unit"] == "ft"
    assert updated["shapes"]  # partial update keeps shapes
    assert updated["created"] == a["created"]

    copy = store.duplicate_drawing(a["id"])
    assert copy["id"] != a["id"] and copy["title"] == "Alpha v2 copy"

    assert store.delete_drawing(copy["id"]) == {
        "deleted": True, "id": copy["id"]}
    with pytest.raises(DrawingError):
        store.get_drawing(copy["id"])
    with pytest.raises(DrawingError):
        store.delete_drawing(copy["id"])
    with pytest.raises(DrawingError):  # path traversal is just not found
        store.get_drawing("../../etc/passwd")


def test_create_from_template_seeds_and_explicit_shapes_win(store):
    seeded = store.create_drawing({"template": "floor-plan"})
    assert seeded["width"] == 20 and seeded["shapes"]
    assert seeded["title"] == "Floor plan"
    custom = store.create_drawing({"template": "floor-plan",
                                   "shapes": [rect()]})
    assert len(custom["shapes"]) == 1


# -- validation -------------------------------------------------------------

@pytest.mark.parametrize("bad", [
    {"type": "scribble", "x": 0, "y": 0},                    # bad type
    {"type": "rect", "x": "left", "y": 0, "w": 1, "h": 1},   # non-numeric
    {"type": "rect", "x": float("inf"), "y": 0, "w": 1, "h": 1},
    {"type": "rect", "x": 0, "y": 0, "w": -3, "h": 1},      # negative w
    {"type": "rect", "x": 0, "y": 0, "w": 1, "h": 1,
     "color": "red"},                                        # non-hex
    {"type": "rect", "x": 0, "y": 0, "w": 1, "h": 1,
     "fill": "#12345"},                                      # bad hex
    {"type": "text", "x": 0, "y": 0, "text": "x" * 501},    # text length
    {"type": "rect", "x": 0, "y": 0, "w": 1, "h": 1,
     "label": "x" * 201},
    {"type": "symbol", "symbol": "laser", "x": 0, "y": 0},  # bad symbol
    {"type": "symbol", "symbol": "camera-dome", "x": 0, "y": 0,
     "fov_angle": 720},
    {"type": "rect", "x": 0, "y": 0, "w": 1, "h": 1,
     "stroke_width": -1},
    {"type": "polygon", "points": [[0, 0], [1, 1]]},        # <3 points
    {"type": "freehand", "points": [[0, 0]]},                # <2 points
    {"type": "line", "points": [[0, 0], ["a", 1]]},         # bad point
    "not-a-shape",
])
def test_validation_rejects_bad_shapes(store, bad):
    with pytest.raises(DrawingError):
        store.create_drawing({"title": "Bad", "shapes": [bad]})
    assert store.list_drawings() == []  # nothing persisted


def test_validation_limits_and_drawing_fields(store):
    with pytest.raises(DrawingError):  # >2000 shapes
        store.create_drawing({"shapes": [rect()] * (drawings.MAX_SHAPES + 1)})
    with pytest.raises(DrawingError):
        store.create_drawing({"unit": "yards"})
    with pytest.raises(DrawingError):
        store.create_drawing({"template": "castle"})
    with pytest.raises(DrawingError):
        store.create_drawing({"width": 0})
    with pytest.raises(DrawingError):  # duplicate shape ids
        store.create_drawing({"shapes": [rect(id="s1"), rect(id="s1")]})


def test_validation_normalises_aliases_and_layers(store):
    created = store.create_drawing({
        "unit": "feet",
        "layers": [{"id": "cams", "name": "Cameras", "visible": True}],
        "shapes": [
            symbol("dome", layer_id="cams", color="#ABC"),
            symbol("ptz", x=5, layer_id="extra"),
            {"type": "polygon", "x": 0, "y": 0, "w": 4, "h": 3,
             "layer_id": "cams"},
        ]})
    assert created["unit"] == "ft"
    assert created["shapes"][0]["symbol"] == "camera-dome"
    assert created["shapes"][0]["color"] == "#aabbcc"
    assert created["shapes"][1]["symbol"] == "camera-ptz"
    # Undeclared layer referenced by a shape is materialised.
    assert {layer["id"] for layer in created["layers"]} == {
        "cams", "extra"}
    assert len(created["shapes"][2]["points"]) == 3


# -- templates / symbols ------------------------------------------------------

def test_templates_load(store):
    templates = store.templates()
    assert [t["template"] for t in templates] == list(drawings.TEMPLATES)
    for template in templates:
        assert template["is_template"] and template["shapes"]
        assert template["width"] > 0 and template["height"] > 0
        assert template["layers"]
        # Every starter round-trips through create + SVG.
        created = store.create_drawing(template)
        assert created["id"] != template["id"]
        ET.fromstring(store.export_svg(created["id"]))
    thumb = store.get_template("thumbnail-9-16")
    assert (thumb["width"], thumb["height"]) == (1080, 1920)
    with pytest.raises(DrawingError):
        store.get_template("castle")


def test_symbols_catalog(store):
    catalog = store.symbols()
    ids = [entry["id"] for entry in catalog]
    assert ids == ["camera-bullet", "camera-dome", "camera-ptz", "nvr",
                   "switch", "router", "pc", "door", "window", "desk",
                   "chair", "person", "arrow", "callout"]
    bullet = catalog[0]
    assert bullet["is_camera"] and bullet["fov_angle"] == 90
    assert all(entry["name"] and entry["category"] for entry in catalog)


# -- SVG / PNG note / save to library -----------------------------------------

def test_svg_contains_shapes_text_symbols_and_fov(store):
    created = store.create_drawing({
        "title": "Site <A> & B", "width": 30, "height": 20,
        "layers": [{"id": "layer-1", "name": "Main"},
                   {"id": "hidden", "name": "Hidden", "visible": False}],
        "shapes": [
            rect(),
            {"type": "text", "x": 2, "y": 6, "w": 8, "h": 1,
             "text": "Reception & lobby"},
            symbol("camera-bullet", 3, 3, label="CAM 1", rotation=45),
            symbol("nvr", 10, 10, label="Recorder"),
            {"type": "dimension", "x": 1, "y": 18, "w": 10, "h": 0,
             "text": "10 m"},
            {"type": "circle", "x": 20, "y": 2, "w": 3, "h": 3,
             "layer_id": "hidden"},
        ]})
    svg = store.export_svg(created["id"])
    root = ET.fromstring(svg)  # well-formed XML, escaped text
    assert root.tag.endswith("svg")
    assert 'viewBox="0 0 30 20"' in svg
    assert "Reception &amp; lobby" in svg
    assert "CAM 1" in svg and "Recorder" in svg and "10 m" in svg
    assert 'data-symbol="camera-bullet"' in svg
    assert 'opacity="0.18"' in svg  # FOV cone
    # Hidden-layer shape is not rendered (5 visible groups, not 6).
    assert svg.count('data-type=') == 5

    note = store.export_png_note(created["id"])
    assert note["format"] == "png" and note["rendered_by"] == "frontend"
    assert note["svg"] == svg
    assert note["width_px"] == 1600 and note["height_px"] > 0
    assert note["filename"].endswith(".png")


def test_save_to_library_writes_svg_and_json(store, tmp_path):
    created = store.create_from_template("cctv-layout", title="Depot")
    result = store.save_to_library(created["id"])
    svg_path, json_path = Path(result["svg_path"]), Path(result["json_path"])
    assert svg_path.parent == tmp_path / "library" / "documents"
    assert svg_path.read_text().startswith("<svg")
    assert json.loads(json_path.read_text())["id"] == created["id"]
    # Saving again overwrites the same pair.
    assert store.save_to_library(created["id"])["svg_path"] == \
        result["svg_path"]


# -- CCTV summary ---------------------------------------------------------------

def test_cctv_summary_counts_cable_and_quotation_items(store):
    created = store.create_drawing({
        "title": "CCTV", "template": "cctv-layout", "unit": "m",
        "width": 30, "height": 20,
        "shapes": [
            symbol("camera-bullet", 1, 1), symbol("camera-bullet", 28, 1),
            symbol("camera-dome", 10, 10), symbol("camera-ptz", 20, 10),
            symbol("nvr", 14, 17), symbol("switch", 14, 15),
            # 3-4-5 cable line = 5 m, plus a 10 m dimension = 15 raw.
            {"type": "line", "points": [[0, 0], [3, 4]],
             "label": "cable run 1"},
            {"type": "dimension", "x": 0, "y": 19, "w": 4, "h": 0,
             "text": "10 m"},
            # Unlabelled line and a plain rect do not count as cable.
            {"type": "line", "points": [[0, 0], [30, 20]]},
            rect(),
        ]})
    summary = store.cctv_summary(created["id"])
    assert summary["cameras"] == {"camera-bullet": 2, "camera-dome": 1,
                                  "camera-ptz": 1}
    assert summary["camera_total"] == 4
    assert summary["nvr"] == 1 and summary["switch"] == 1
    assert summary["cable_runs"] == 2
    assert summary["cable_length_raw"] == 15.0
    assert summary["cable_length_estimate"] == math.ceil(15 * 1.1)
    items = {(item["description"], item["qty"], item["unit"])
             for item in summary["quotation_items"]}
    assert ("Bullet camera", 2, "pcs") in items
    assert ("Dome camera", 1, "pcs") in items
    assert ("PTZ camera", 1, "pcs") in items
    assert ("NVR", 1, "pcs") in items
    assert ("Network switch", 1, "pcs") in items
    assert ("Cable (estimated, incl. 10% slack)", 17, "m") in items


def test_cctv_summary_template_and_no_cable(store):
    created = store.create_from_template("cctv-layout")
    summary = store.cctv_summary(created["id"])
    assert summary["camera_total"] == 4
    assert summary["nvr"] == 1 and summary["switch"] == 1
    assert summary["cable_length_estimate"] > 0

    empty = store.create_drawing({"title": "Blank", "shapes": [rect()]})
    summary = store.cctv_summary(empty["id"])
    assert summary["camera_total"] == 0
    assert summary["cable_length_estimate"] == 0
    assert summary["quotation_items"] == []


# -- AI layout --------------------------------------------------------------------

def test_ai_layout_mock_validates_and_clamps(tmp_path):
    seen = {}

    def chat_fn(messages):
        seen["messages"] = messages
        return {"text": json.dumps({"title": "AI warehouse", "shapes": [
            rect(x=-50, y=999, w=500, h=5, color="red",
                 text="x" * 900),
            symbol("camera-bullet", 1, 1, label="CAM 1", rotation=45),
            {"type": "scribble", "x": 0, "y": 0},       # skipped
            {"type": "symbol", "symbol": "laser"},      # skipped
            {"type": "line", "points": [[1, 1], [14, 15]],
             "label": "cable"},
        ]})}

    store = DrawingStore(tmp_path, chat_fn=chat_fn)
    created = store.ai_layout("warehouse with cameras", "cctv-layout")
    assert created["source"] == "ai"
    assert created["title"] == "AI warehouse"
    assert created["template"] == "cctv-layout"
    assert len(created["shapes"]) == 3  # two unusable shapes skipped
    clamped = created["shapes"][0]
    assert clamped["x"] == 0 and clamped["y"] == created["height"]
    assert clamped["w"] <= created["width"]
    assert clamped["color"] == "#111827"  # bad colour fell back
    assert len(clamped["text"]) == drawings.MAX_TEXT
    assert "strict JSON" in seen["messages"][0]["content"]
    # Persisted like any drawing; source/note are not stored.
    loaded = store.get_drawing(created["id"])
    assert "source" not in loaded and len(loaded["shapes"]) == 3
    assert store.cctv_summary(created["id"])["camera_total"] == 1


def test_ai_layout_fallback_offline_and_bad_json(tmp_path):
    offline = DrawingStore(tmp_path / "a")
    created = offline.ai_layout(
        "4 bullet cameras, 2 dome cameras and 1 nvr for a warehouse",
        "cctv-layout")
    assert created["source"] == "fallback" and created["note"]
    summary = offline.cctv_summary(created["id"])
    assert summary["cameras"]["camera-bullet"] == 4
    assert summary["cameras"]["camera-dome"] == 2
    assert summary["nvr"] == 1 and summary["switch"] == 1
    assert summary["cable_length_estimate"] > 0

    def broken(messages):
        return "Sure! Here is a lovely layout (not JSON)."

    store = DrawingStore(tmp_path / "b", chat_fn=broken)
    created = store.ai_layout("office with 6 desks and 6 chairs",
                              "office-layout")
    assert created["source"] == "fallback"
    counts = {}
    for shape in created["shapes"]:
        if shape["type"] == "symbol":
            counts[shape["symbol"]] = counts.get(shape["symbol"], 0) + 1
    assert counts["desk"] == 6 and counts["chair"] == 6

    def raising(messages):
        raise RuntimeError("hub offline")

    store = DrawingStore(tmp_path / "c", chat_fn=raising)
    created = store.ai_layout("My Big Video", "thumbnail-9-16")
    assert created["source"] == "fallback"
    assert any("MY BIG VIDEO" in (s["text"] or "")
               for s in created["shapes"])
    with pytest.raises(DrawingError):
        store.ai_layout("   ")


# -- explain -----------------------------------------------------------------------

def test_explain_rule_based_and_ai(tmp_path):
    store = DrawingStore(tmp_path / "a")
    created = store.create_from_template("cctv-layout", title="Depot")
    result = store.explain(created["id"])
    assert result["source"] == "rules"
    assert "Depot" in result["explanation"]
    assert "4 camera" in result["explanation"]
    assert result["summary"]["symbols"]["camera-bullet"] == 2

    ai_store = DrawingStore(
        tmp_path / "b",
        chat_fn=lambda messages: "Four cameras watch the depot.")
    created = ai_store.create_from_template("cctv-layout")
    result = ai_store.explain(created["id"])
    assert result["source"] == "ai"
    assert result["explanation"] == "Four cameras watch the depot."
