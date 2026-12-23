"""CAD (DXF/DWG) backend tests -- generated fixtures, fake converters only.

Run:  python3 -m pytest sidecar/tests/test_cad.py -v
"""

import base64
import os
import stat
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import cad  # noqa: E402
from cad import CadError  # noqa: E402


def dxf_text(*pairs):
    lines = []
    for code, value in pairs:
        lines.append("%3d" % code)
        lines.append(str(value))
    return "\n".join(lines) + "\n"


def fixture_dxf():
    return dxf_text(
        (0, "SECTION"), (2, "HEADER"),
        (9, "$ACADVER"), (1, "AC1024"),
        (0, "ENDSEC"),
        (0, "SECTION"), (2, "TABLES"),
        (0, "TABLE"), (2, "LAYER"), (70, 3),
        (0, "LAYER"), (2, "WALLS"), (70, 0), (62, 1), (6, "Continuous"),
        (0, "LAYER"), (2, "CAMERA"), (70, 0), (62, 5), (6, "Continuous"),
        (0, "LAYER"), (2, "TEXT"), (70, 0), (62, 7), (6, "Continuous"),
        (0, "ENDTAB"),
        (0, "ENDSEC"),
        (0, "SECTION"), (2, "BLOCKS"),
        (0, "BLOCK"), (8, "0"), (2, "CAMERA_BULLET"), (70, 0),
        (10, 0), (20, 0), (3, "CAMERA_BULLET"),
        (0, "LINE"), (8, "0"), (10, -5), (20, 0), (11, 5), (21, 0),
        (0, "CIRCLE"), (8, "0"), (10, 0), (20, 0), (40, 3),
        (0, "ENDBLK"), (8, "0"),
        (0, "BLOCK"), (8, "0"), (2, "CUSTOM"), (70, 0),
        (10, 0), (20, 0), (3, "CUSTOM"),
        (0, "LINE"), (8, "0"), (10, 0), (20, 0), (11, 10), (21, 0),
        (0, "ENDBLK"), (8, "0"),
        (0, "ENDSEC"),
        (0, "SECTION"), (2, "ENTITIES"),
        (0, "LINE"), (8, "WALLS"), (10, 0), (20, 0), (11, 100), (21, 0),
        (0, "LWPOLYLINE"), (8, "WALLS"), (90, 4), (70, 1),
        (10, 10), (20, 10), (10, 30), (20, 10),
        (10, 30), (20, 30), (10, 10), (20, 30),
        (0, "POLYLINE"), (8, "WALLS"), (70, 0),
        (0, "VERTEX"), (8, "WALLS"), (10, 0), (20, 50),
        (0, "VERTEX"), (8, "WALLS"), (10, 20), (20, 50),
        (0, "SEQEND"), (8, "WALLS"),
        (0, "CIRCLE"), (8, "WALLS"), (62, 3), (10, 60), (20, 25), (40, 10),
        (0, "ARC"), (8, "WALLS"), (10, 60), (20, 25), (40, 15),
        (50, 0), (51, 90),
        (0, "TEXT"), (8, "TEXT"), (10, 5), (20, 45), (40, 5),
        (1, "Gate A"), (50, 30),
        (0, "MTEXT"), (8, "TEXT"), (10, 5), (20, 38), (40, 4),
        (3, "{\\fArial;Camera "), (1, "notes\\Psecond line}"),
        (0, "POINT"), (8, "WALLS"), (10, 95), (20, 45),
        (0, "INSERT"), (8, "CAMERA"), (2, "CAMERA_BULLET"),
        (10, 80), (20, 40), (41, 1), (42, 1), (50, 0),
        (0, "ATTRIB"), (8, "CAMERA"), (10, 80), (20, 34), (40, 3),
        (1, "CAM-1"), (2, "LABEL"),
        (0, "SEQEND"), (8, "CAMERA"),
        (0, "INSERT"), (8, "WALLS"), (2, "CUSTOM"),
        (10, 20), (20, 20), (41, 2), (42, 2), (50, 90),
        (0, "SPLINE"), (8, "WALLS"), (70, 8),
        (0, "ELLIPSE"), (8, "WALLS"), (10, 50), (20, 25),
        (11, 10), (21, 0), (40, 0.5), (41, 0), (42, 6.28),
        (0, "ENDSEC"),
        (0, "EOF"),
    )


def by_type(entities, etype):
    return [e for e in entities if e["type"] == etype]


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.parsed = cad.parse_dxf(fixture_dxf())

    def test_entities_layers_bounds_stats(self):
        p = self.parsed
        self.assertEqual(p["version"], "AC1024")
        self.assertEqual(p["bounds"]["min_x"], 0)
        self.assertEqual(p["bounds"]["min_y"], 0)
        self.assertEqual(p["bounds"]["max_x"], 100)
        self.assertEqual(p["bounds"]["max_y"], 50)
        self.assertEqual(p["stats"]["by_type"]["LINE"], 1)
        self.assertEqual(p["stats"]["by_type"]["INSERT"], 2)
        self.assertEqual(p["stats"]["skipped"], 2)
        self.assertEqual(p["stats"]["skipped_by_type"],
                         {"SPLINE": 1, "ELLIPSE": 1})
        layers = {layer["name"]: layer for layer in p["layers"]}
        self.assertEqual(layers["WALLS"]["color"], "#ff0000")   # ACI 1
        self.assertEqual(layers["CAMERA"]["color"], "#0000ff")  # ACI 5
        self.assertEqual(layers["walls" if "walls" in layers else "WALLS"]["id"],
                         "walls")

    def test_geometry_and_colours(self):
        ents = self.parsed["entities"]
        line = by_type(ents, "LINE")[0]
        self.assertEqual((line["start"], line["end"]), ([0, 0], [100, 0]))
        self.assertEqual(line["color"], "#ff0000")  # ByLayer -> WALLS red
        lw = by_type(ents, "LWPOLYLINE")[0]
        self.assertTrue(lw["closed"])
        self.assertEqual(len(lw["points"]), 4)
        poly = by_type(ents, "POLYLINE")[0]
        self.assertEqual(poly["points"], [[0, 50], [20, 50]])
        circle = by_type(ents, "CIRCLE")[0]
        self.assertEqual(circle["color"], "#00ff00")  # explicit ACI 3
        self.assertEqual(circle["radius"], 10)
        arc = by_type(ents, "ARC")[0]
        self.assertEqual((arc["start_angle"], arc["end_angle"]), (0, 90))
        text = by_type(ents, "TEXT")[0]
        self.assertEqual((text["text"], text["rotation"]), ("Gate A", 30))
        mtext = by_type(ents, "MTEXT")[0]
        self.assertEqual(mtext["text"], "Camera notes\nsecond line")

    def test_insert_resolution_and_attributes(self):
        inserts = by_type(self.parsed["entities"], "INSERT")
        cam = [e for e in inserts if e["block"] == "CAMERA_BULLET"][0]
        self.assertEqual(cam["insertion"], [80, 40])
        self.assertEqual(cam["attributes"], {"LABEL": "CAM-1"})
        self.assertEqual(len(cam["entities"]), 2)
        self.assertEqual(cam["entities"][0]["start"], [75, 40])
        custom = [e for e in inserts if e["block"] == "CUSTOM"][0]
        self.assertEqual(custom["scale"], [2, 2, 1])
        self.assertEqual(custom["rotation"], 90)
        resolved = custom["entities"][0]  # (10,0) scaled x2, rotated 90
        self.assertAlmostEqual(resolved["end"][0], 20)
        self.assertAlmostEqual(resolved["end"][1], 40)

    def test_rejects_non_dxf_and_binary(self):
        with self.assertRaises(CadError):
            cad.parse_dxf("hello world")
        with self.assertRaises(CadError):
            cad.parse_dxf(b"AutoCAD Binary DXF\x00\x01")

    def test_aci_mapping(self):
        self.assertEqual(cad.aci_to_hex(1), "#ff0000")
        self.assertEqual(cad.hex_to_aci("#ff0000"), 1)
        self.assertEqual(cad.hex_to_aci("#0000ff"), 5)
        self.assertEqual(cad.hex_to_aci("not-a-colour"), 7)


class ShapeTransformTests(unittest.TestCase):
    def test_dxf_to_shapes_y_flip_and_symbols(self):
        parsed = cad.parse_dxf(fixture_dxf())
        shapes = cad.dxf_to_shapes(parsed, canvas_width=1200,
                                   canvas_height=800, padding=40)
        for shape in shapes:
            for key in ("id", "type", "x", "y", "w", "h", "points", "text",
                        "color", "fill", "stroke_width", "rotation",
                        "layer_id", "symbol", "label"):
                self.assertIn(key, shape)
        line = [s for s in shapes if s["type"] == "line"
                and s["layer_id"] == "walls"][0]
        # Drawing is 100x50, canvas fit scale = 11.2; bottom edge (y=0 in
        # DXF) must land below the top edge on canvas (Y flipped).
        text = [s for s in shapes if s["type"] == "text"
                and s["text"] == "Gate A"][0]
        self.assertGreater(line["points"][0][1], text["y"])
        self.assertEqual(text["rotation"], -30)
        symbols = [s for s in shapes if s["type"] == "symbol"]
        self.assertEqual(len(symbols), 1)          # CUSTOM expands to a line
        self.assertEqual(symbols[0]["symbol"], "camera-bullet")
        self.assertEqual(symbols[0]["label"], "CAM-1")
        self.assertEqual(symbols[0]["layer_id"], "camera")
        self.assertTrue(any(s["type"] == "polygon" for s in shapes))
        # drawings.py has no arc/point type: arc -> freehand, point -> circle.
        self.assertTrue(any(s.get("cad_type") == "ARC"
                            and s["type"] == "freehand" for s in shapes))
        self.assertTrue(any(s.get("cad_type") == "POINT"
                            and s["type"] == "circle" for s in shapes))
        self.assertTrue(all(s["type"] in ("line", "rect", "circle", "polygon",
                                          "text", "freehand", "symbol",
                                          "dimension") for s in shapes))

    def test_empty(self):
        self.assertEqual(cad.dxf_to_shapes({"entities": [], "bounds": None}), [])


ROUND_TRIP_SHAPES = [
    {"id": "1", "type": "line", "x": 10, "y": 20, "w": 100, "h": 0,
     "points": [[10, 20], [110, 20]], "text": "", "color": "#ff0000",
     "fill": "none", "stroke_width": 2, "rotation": 0,
     "layer_id": "cable", "symbol": "", "label": ""},
    {"id": "2", "type": "rect", "x": 10, "y": 30, "w": 50, "h": 40,
     "points": [], "text": "", "color": "#0000ff", "fill": "none",
     "stroke_width": 2, "rotation": 0, "layer_id": "", "symbol": "",
     "label": ""},
    {"id": "3", "type": "circle", "x": 200, "y": 20, "w": 40, "h": 40,
     "points": [], "text": "", "color": "#00ff00", "fill": "none",
     "stroke_width": 2, "rotation": 0, "layer_id": "", "symbol": "",
     "label": ""},
    {"id": "4", "type": "polygon", "x": 10, "y": 90, "w": 60, "h": 40,
     "points": [[10, 130], [40, 90], [70, 130]], "text": "",
     "color": "#111827", "fill": "none", "stroke_width": 2, "rotation": 0,
     "layer_id": "", "symbol": "", "label": ""},
    {"id": "5", "type": "freehand", "x": 90, "y": 90, "w": 30, "h": 20,
     "points": [[90, 110], [105, 90], [120, 110]], "text": "",
     "color": "#111827", "fill": "none", "stroke_width": 2, "rotation": 0,
     "layer_id": "", "symbol": "", "label": ""},
    {"id": "6", "type": "text", "x": 10, "y": 150, "w": 80, "h": 16,
     "points": [], "text": "Gate A", "color": "#111827", "fill": "none",
     "stroke_width": 1, "rotation": 0, "layer_id": "text", "symbol": "",
     "label": "Gate A"},
    {"id": "7", "type": "dimension", "x": 10, "y": 190, "w": 100, "h": 0,
     "points": [[10, 190], [110, 190]], "text": "", "color": "#059669",
     "fill": "none", "stroke_width": 1, "rotation": 0, "layer_id": "",
     "symbol": "", "label": "100 mm"},
    {"id": "8", "type": "symbol", "x": 300, "y": 30, "w": 40, "h": 24,
     "points": [], "text": "", "color": "#dc2626", "fill": "none",
     "stroke_width": 2, "rotation": 0, "layer_id": "camera",
     "symbol": "camera-dome", "label": "CAM-1"},
    {"id": "9", "type": "symbol", "x": 360, "y": 30, "w": 80, "h": 48,
     "points": [], "text": "", "color": "#dc2626", "fill": "none",
     "stroke_width": 2, "rotation": 45, "layer_id": "",
     "symbol": "nvr", "label": ""},
]


class WriteTests(unittest.TestCase):
    def setUp(self):
        self.dxf = cad.shapes_to_dxf(
            ROUND_TRIP_SHAPES,
            layers=[{"id": "walls", "name": "Walls", "color": "#ff0000"}],
            title="Site Plan")
        self.parsed = cad.parse_dxf(self.dxf)

    def test_r2010_sections_blocks_layers(self):
        for token in ("AC1024", "HEADER", "TABLES", "BLOCKS", "ENTITIES",
                      "EOF", "CAMERA_BULLET", "CAMERA_DOME", "CAMERA_PTZ",
                      "NVR", "SWITCH"):
            self.assertIn(token, self.dxf)
        layer_names = {layer["name"] for layer in self.parsed["layers"]}
        self.assertTrue({"0", "CAMERA", "CABLE", "TEXT", "DIMENSION",
                         "WALLS"} <= layer_names)
        self.assertEqual(set(self.parsed["blocks"]),
                         {"CAMERA_BULLET", "CAMERA_DOME", "CAMERA_PTZ",
                          "NVR", "SWITCH"})
        self.assertEqual(self.parsed["stats"]["skipped"], 0)

    def test_round_trip_geometry(self):
        ents = self.parsed["entities"]
        line = [e for e in by_type(ents, "LINE") if e["layer"] == "CABLE"][0]
        self.assertEqual((line["start"], line["end"]),
                         ([10, -20], [110, -20]))  # canvas Y negated
        self.assertEqual(line["color"], "#ff0000")
        rect = [e for e in by_type(ents, "LWPOLYLINE") if e["closed"]
                and len(e["points"]) == 4][0]
        self.assertIn([10, -30], rect["points"])
        self.assertIn([60, -70], rect["points"])
        circle = by_type(ents, "CIRCLE")[0]
        self.assertEqual(circle["center"], [220, -40])
        self.assertEqual(circle["radius"], 20)
        polygon = [e for e in by_type(ents, "LWPOLYLINE") if e["closed"]
                   and len(e["points"]) == 3][0]
        self.assertIn([40, -90], polygon["points"])
        freehand = [e for e in by_type(ents, "LWPOLYLINE")
                    if not e["closed"]][0]
        self.assertEqual(len(freehand["points"]), 3)
        texts = {e["text"]: e for e in by_type(ents, "TEXT")}
        self.assertIn("Gate A", texts)
        self.assertEqual(texts["Gate A"]["layer"], "TEXT")
        self.assertIn("100 mm", texts)
        self.assertEqual(texts["100 mm"]["layer"], "DIMENSION")
        self.assertIn("CAM-1", texts)

    def test_cctv_inserts(self):
        inserts = by_type(self.parsed["entities"], "INSERT")
        self.assertEqual({e["block"] for e in inserts},
                         {"CAMERA_DOME", "NVR"})
        dome = [e for e in inserts if e["block"] == "CAMERA_DOME"][0]
        self.assertEqual(dome["insertion"], [320, -42])
        self.assertEqual(dome["layer"], "CAMERA")
        self.assertTrue(dome["entities"])  # block geometry resolved
        nvr = [e for e in inserts if e["block"] == "NVR"][0]
        self.assertEqual(nvr["scale"][0], 2.0)
        self.assertEqual(nvr["rotation"], -45)  # canvas clockwise -> DXF CCW


class ConverterTests(unittest.TestCase):
    def test_detect_absent(self):
        status = cad.detect_converters(which=lambda name: None,
                                       exists=lambda path: False,
                                       globber=lambda pattern: [])
        self.assertFalse(status["available"])
        self.assertFalse(status["can_import_dwg"])
        self.assertEqual(status["tools"], {"dwg2dxf": None, "dxf2dwg": None,
                                           "ODAFileConverter": None})
        self.assertIn("LibreDWG", status["message"])
        self.assertEqual([link["name"] for link in status["download_links"]],
                         ["LibreDWG", "ODAFileConverter"])
        for link in status["download_links"]:
            self.assertTrue(link["url"].startswith("https://"))

    def test_detect_windows_oda_path(self):
        status = cad.detect_converters(
            which=lambda name: None,
            exists=lambda path: path.endswith(
                r"ODA\ODAFileConverter\ODAFileConverter.exe")
            and "Program Files\\" in path,
            globber=lambda pattern: [])
        self.assertTrue(status["available"])
        self.assertTrue(status["can_import_dwg"])
        self.assertTrue(status["can_export_dwg"])

    def test_dwg_absent_raises_plain_error_never_fakes(self):
        empty = {"dwg2dxf": None, "dxf2dwg": None, "ODAFileConverter": None}
        with self.assertRaises(CadError) as ctx:
            cad.convert_dwg_to_dxf(b"AC1024....", tools=empty)
        self.assertIn("LibreDWG", str(ctx.exception))
        with self.assertRaises(CadError):
            cad.convert_dxf_to_dwg(fixture_dxf(), tools=empty)
        with self.assertRaises(CadError):
            cad.export_cad(ROUND_TRIP_SHAPES, format="dwg", tools=empty)

    def _fake_script(self, folder, name, body):
        path = os.path.join(folder, name)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write("#!%s\n%s\n" % (sys.executable, body))
        os.chmod(path, os.stat(path).st_mode | stat.S_IEXEC)
        return path

    def test_fake_converter_script_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            dwg2dxf = self._fake_script(
                tmp, "dwg2dxf",
                "import sys\n"
                "out = sys.argv[sys.argv.index('-o') + 1]\n"
                "open(out, 'w').write(%r)\n" % fixture_dxf())
            dxf2dwg = self._fake_script(
                tmp, "dxf2dwg",
                "import sys\n"
                "out = sys.argv[sys.argv.index('-o') + 1]\n"
                "open(out, 'wb').write(b'AC1024-fake-dwg')\n")
            tools = {"dwg2dxf": dwg2dxf, "dxf2dwg": dxf2dwg,
                     "ODAFileConverter": None}
            dxf = cad.convert_dwg_to_dxf(b"AC1024....", tools=tools)
            self.assertIn("CAMERA_BULLET", dxf)
            dwg = cad.convert_dxf_to_dwg(dxf, tools=tools)
            self.assertEqual(dwg, b"AC1024-fake-dwg")

            imported = cad.import_cad(
                "site.dwg",
                content_base64=base64.b64encode(b"AC1024....").decode(),
                tools=tools)
            self.assertEqual(imported["format"], "dwg")
            self.assertTrue(imported["shapes"])
            exported = cad.export_cad(ROUND_TRIP_SHAPES, format="dwg",
                                      title="Site Plan", tools=tools)
            self.assertEqual(exported["filename"], "site_plan.dwg")
            self.assertEqual(base64.b64decode(exported["content_base64"]),
                             b"AC1024-fake-dwg")

    def test_injectable_runner_and_oda_argv(self):
        calls = []

        def runner(argv, timeout):
            calls.append((argv, timeout))
            out_dir = argv[2]
            with open(os.path.join(out_dir, "drawing.dxf"), "w") as fh:
                fh.write(fixture_dxf())
            return SimpleNamespace(returncode=0, stderr="")

        tools = {"dwg2dxf": None, "dxf2dwg": None,
                 "ODAFileConverter": "/opt/oda/ODAFileConverter"}
        dxf = cad.convert_dwg_to_dxf(b"AC1024....", runner=runner,
                                     timeout=12, tools=tools)
        self.assertIn("ENTITIES", dxf)
        argv, timeout = calls[0]
        self.assertEqual(argv[0], "/opt/oda/ODAFileConverter")
        self.assertEqual(argv[3:6], ["ACAD2010", "DXF", "0"])
        self.assertEqual(argv[7], "*.DWG")
        self.assertEqual(timeout, 12)

    def test_converter_failure_is_cad_error(self):
        def runner(argv, timeout):
            return SimpleNamespace(returncode=3, stderr="bad dwg file")
        tools = {"dwg2dxf": "/bin/dwg2dxf", "dxf2dwg": None,
                 "ODAFileConverter": None}
        with self.assertRaises(CadError) as ctx:
            cad.convert_dwg_to_dxf(b"AC1024....", runner=runner, tools=tools)
        self.assertIn("bad dwg file", str(ctx.exception))


class ImportExportTests(unittest.TestCase):
    def test_import_dxf_base64_and_bytes(self):
        encoded = base64.b64encode(fixture_dxf().encode()).decode()
        result = cad.import_cad("plan.dxf", encoded)
        self.assertEqual(result["format"], "dxf")
        self.assertEqual(result["filename"], "plan.dxf")
        self.assertTrue(result["shapes"])
        self.assertEqual(result["bounds"]["max_x"], 100)
        result2 = cad.import_cad("plan.dxf", fixture_dxf().encode())
        self.assertEqual(result2["stats"]["entity_count"],
                         result["stats"]["entity_count"])

    def test_import_rejects_bad_inputs(self):
        with self.assertRaises(CadError):
            cad.import_cad("plan.pdf", b"%PDF")
        with self.assertRaises(CadError):
            cad.import_cad("plan.dwg", b"not a dwg")
        with self.assertRaises(CadError):
            cad.import_cad("plan.dxf", content_base64="!!!not-base64!!!")

    def test_export_dxf(self):
        result = cad.export_cad(ROUND_TRIP_SHAPES, format="dxf",
                                title="Site Plan")
        self.assertEqual(result["filename"], "site_plan.dxf")
        self.assertIn("AC1024", result["content"])
        self.assertEqual(base64.b64decode(result["content_base64"]).decode(),
                         result["content"])
        with self.assertRaises(CadError):
            cad.export_cad([], format="pdf")


if __name__ == "__main__":
    unittest.main()
