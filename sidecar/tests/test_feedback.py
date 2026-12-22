"""Visual Feedback tests — sheets/pages, annotation CRUD + coordinate
validation, drag deltas, review loop, change list, coding payload,
image magic/size checks and package export/import. Offline only.

Run:  python3 -m pytest sidecar/tests/test_feedback.py -v
  or: python3 -m unittest sidecar.tests.test_feedback
"""

import base64
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import feedback  # noqa: E402
from feedback import FeedbackError, FeedbackStore  # noqa: E402

# 1x1 transparent PNG.
PNG_BYTES = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8"
    "AAwMCAO+ip1sAAAAASUVORK5CYII=")
PNG_URL = "data:image/png;base64," + base64.b64encode(PNG_BYTES).decode()
JPG_BYTES = b"\xff\xd8\xff\xe0" + b"\x00\x10JFIF\x00" + b"\x00" * 32
WEBP_BYTES = (b"RIFF" + (22).to_bytes(4, "little") + b"WEBPVP8X"
              + b"\x0a\x00\x00\x00\x00\x00\x00\x00"
              + (639).to_bytes(3, "little") + (479).to_bytes(3, "little"))


class FeedbackTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.store = FeedbackStore(self.dir)

    def sheet_with_page(self, **page_kw):
        sheet = self.store.create_sheet("Homepage review",
                                        project="Webginet site")
        page = self.store.add_page(sheet["id"], {
            "title": "Hero", "image_data_url": PNG_URL, **page_kw})
        return sheet, page


class TestSheetsAndPages(FeedbackTestCase):
    def test_sheet_crud_and_persistence(self):
        sheet, page = self.sheet_with_page()
        self.assertEqual(sheet["pages"], [])
        loaded = self.store.get_sheet(sheet["id"])
        self.assertEqual(loaded["pages"], [page["id"]])
        self.assertEqual(loaded["page_count"], 1)
        self.assertEqual([s["id"] for s in self.store.list_sheets()],
                         [sheet["id"]])
        renamed = self.store.update_sheet(sheet["id"], {"title": "V2"})
        self.assertEqual(renamed["title"], "V2")

        # A fresh store over the same dir sees the same data.
        again = FeedbackStore(self.dir)
        self.assertEqual(again.get_page(page["id"])["title"], "Hero")
        self.assertEqual(again.get_sheet(sheet["id"])["title"], "V2")

        image_file = self.dir / page["image_path"]
        self.assertTrue(image_file.exists())
        self.assertEqual(image_file.read_bytes(), PNG_BYTES)
        self.store.delete_sheet(sheet["id"])
        self.assertFalse(image_file.exists())
        with self.assertRaises(FeedbackError):
            self.store.get_sheet(sheet["id"])

    def test_page_fields_and_image_serving(self):
        sheet, page = self.sheet_with_page(video_timestamp_s=83,
                                           source="screen-recording")
        self.assertEqual(page["status"], "pending")
        self.assertEqual(page["review_round"], 0)
        self.assertFalse(page["changed_since_review"])
        self.assertEqual((page["width"], page["height"]), (1, 1))
        self.assertEqual(page["video_timestamp_s"], 83.0)
        self.assertTrue(page["image_path"].startswith("feedback/images/"))

        data, content_type = self.store.read_page_image(page["id"])
        self.assertEqual((data, content_type), (PNG_BYTES, "image/png"))
        self.assertTrue(self.store.page_image_data_url(
            page["id"]).startswith("data:image/png;base64,"))

    def test_jpg_and_webp_accepted(self):
        sheet = self.store.create_sheet("Formats")
        jpg = self.store.add_page(sheet["id"], {
            "title": "J", "image_base64":
                base64.b64encode(JPG_BYTES).decode(), "ext": "jpeg"})
        self.assertTrue(jpg["image_path"].endswith(".jpg"))
        webp = self.store.add_page(sheet["id"], {
            "title": "W", "image_bytes": WEBP_BYTES, "ext": "webp"})
        self.assertEqual((webp["width"], webp["height"]), (640, 480))

    def test_sheet_64_page_cap(self):
        sheet = self.store.create_sheet("Big sheet")
        for i in range(feedback.MAX_PAGES_PER_SHEET):
            self.store.add_page(sheet["id"], {"title": f"P{i}"})
        self.assertEqual(
            len(self.store.get_sheet(sheet["id"])["pages"]), 64)
        with self.assertRaises(FeedbackError) as ctx:
            self.store.add_page(sheet["id"], {"title": "one too many"})
        self.assertIn("64", str(ctx.exception))

    def test_image_magic_and_size_validation(self):
        sheet = self.store.create_sheet("Bad images")
        # Not an image at all.
        with self.assertRaises(FeedbackError):
            self.store.add_page(sheet["id"], {
                "image_bytes": b"GIF89a" + b"\x00" * 20, "ext": "png"})
        # Real PNG declared as JPG.
        with self.assertRaises(FeedbackError):
            self.store.add_page(sheet["id"], {
                "image_bytes": PNG_BYTES, "ext": "jpg"})
        # Data URL mime disagrees with content.
        lying_url = ("data:image/jpeg;base64,"
                     + base64.b64encode(PNG_BYTES).decode())
        with self.assertRaises(FeedbackError):
            self.store.add_page(sheet["id"],
                                {"image_data_url": lying_url})
        # Oversize (valid magic, over the 10 MB cap).
        big = PNG_BYTES + b"\x00" * feedback.MAX_IMAGE_BYTES
        with self.assertRaises(FeedbackError) as ctx:
            self.store.add_page(sheet["id"],
                                {"image_bytes": big, "ext": "png"})
        self.assertEqual(ctx.exception.status, 413)
        # Broken base64.
        with self.assertRaises(FeedbackError):
            self.store.add_page(sheet["id"],
                                {"image_base64": "!!!not-base64!!!",
                                 "ext": "png"})
        self.assertEqual(self.store.list_pages(sheet["id"]), [])


class TestAnnotations(FeedbackTestCase):
    def test_crud_numbering_and_original_image_untouched(self):
        _, page = self.sheet_with_page()
        a1 = self.store.add_annotation(page["id"], {
            "kind": "point", "x": 0.25, "y": 0.5,
            "text": "Logo too small", "color": "#00aa55"})
        a2 = self.store.add_annotation(page["id"], {
            "kind": "box", "x": 0.1, "y": 0.1, "w": 0.3, "h": 0.2,
            "comment": "Banner overlaps nav"})
        self.assertEqual((a1["number"], a2["number"]), (1, 2))
        self.assertEqual(a2["text"], "Banner overlaps nav")
        self.assertEqual(a2["comment"], a2["text"])
        self.assertEqual(a1["status"], "pending")

        updated = self.store.update_annotation(
            page["id"], a1["id"], {"x": 0.3, "status": "done"})
        self.assertEqual(updated["x"], 0.3)
        self.assertEqual(updated["number"], 1)
        self.assertEqual(updated["text"], "Logo too small")

        self.store.delete_annotation(page["id"], a1["id"])
        a3 = self.store.add_annotation(page["id"], {
            "kind": "text", "x": 0.9, "y": 0.9, "text": "Footer note"})
        self.assertEqual(a3["number"], 3)      # numbers stay unique
        renumbered = self.store.renumber_annotations(page["id"])
        self.assertEqual([a["number"] for a in renumbered], [1, 2])

        # Annotating never modifies the stored original image.
        self.assertEqual((self.dir / page["image_path"]).read_bytes(),
                         PNG_BYTES)

    def test_coordinate_validation(self):
        _, page = self.sheet_with_page()
        bad = [
            {"kind": "point", "x": 1.2, "y": 0.5},          # > 1
            {"kind": "point", "x": -0.1, "y": 0.5},         # < 0
            {"kind": "point", "x": "0.5", "y": 0.5},        # not a number
            {"kind": "point", "x": True, "y": 0.5},         # bool
            {"kind": "point", "y": 0.5},                    # missing x
            {"kind": "box", "x": 0.8, "y": 0.1, "w": 0.3,
             "h": 0.2},                                     # past edge
            {"kind": "box", "x": 0.1, "y": 0.1, "w": 0,
             "h": 0.2},                                     # zero width
            {"kind": "circle", "x": 0.1, "y": 0.1},         # missing w/h
            {"kind": "arrow", "x": 0.1, "y": 0.1,
             "x2": 0.5},                                    # missing y2
            {"kind": "scribble", "x": 0.1, "y": 0.1},       # bad kind
            {"kind": "point", "x": 0.1, "y": 0.1,
             "color": "red;evil"},                          # bad colour
            {"kind": "point", "x": 0.1, "y": 0.1,
             "status": "maybe"},                            # bad status
        ]
        for payload in bad:
            with self.assertRaises(FeedbackError, msg=str(payload)):
                self.store.add_annotation(page["id"], payload)
        self.assertEqual(self.store.list_annotations(page["id"]), [])

    def test_drag_delta_computed_server_side(self):
        _, page = self.sheet_with_page()
        ann = self.store.add_annotation(page["id"], {
            "kind": "drag", "text": "Move the CTA",
            "drag": {"from": {"x": 0.10, "y": 0.20, "w": 0.30,
                              "h": 0.10},
                     "to": {"x": 0.25, "y": 0.15, "w": 0.40,
                            "h": 0.10}}})
        self.assertEqual(ann["drag"]["delta"],
                         {"dx": 0.15, "dy": -0.05, "dw": 0.10, "dh": 0.0})
        self.assertEqual((ann["x"], ann["y"], ann["x2"], ann["y2"]),
                         (0.10, 0.20, 0.25, 0.15))

        moved = self.store.update_annotation(page["id"], ann["id"], {
            "drag": {"from": {"x": 0.10, "y": 0.20, "w": 0.30,
                              "h": 0.10},
                     "to": {"x": 0.10, "y": 0.40, "w": 0.30,
                            "h": 0.20}}})
        self.assertEqual(moved["drag"]["delta"]["dy"], 0.20)
        self.assertEqual(moved["drag"]["delta"]["dh"], 0.10)

        with self.assertRaises(FeedbackError):
            self.store.add_annotation(page["id"], {"kind": "drag",
                                                   "x": 0.1, "y": 0.1})
        with self.assertRaises(FeedbackError):
            self.store.add_annotation(page["id"], {
                "kind": "drag",
                "drag": {"from": {"x": 0.9, "y": 0.1, "w": 0.2,
                                  "h": 0.1},
                         "to": {"x": 0.1, "y": 0.1, "w": 0.2,
                                "h": 0.1}}})


class TestReviewLoop(FeedbackTestCase):
    def test_only_pending_and_changed_need_review(self):
        sheet = self.store.create_sheet("Review")
        pages = [self.store.add_page(sheet["id"], {"title": t})
                 for t in ("A", "B", "C")]
        self.store.set_page_status(pages[0]["id"], "done")
        self.store.set_page_status(pages[1]["id"], "done")
        needing = self.store.pages_needing_review(sheet["id"])
        self.assertEqual([p["title"] for p in needing], ["C"])

        changed = self.store.mark_changed(pages[0]["id"])
        self.assertEqual(changed["status"], "changed")
        self.assertTrue(changed["changed_since_review"])
        needing = self.store.pages_needing_review(sheet["id"])
        self.assertEqual([p["title"] for p in needing], ["A", "C"])

        done = self.store.set_page_status(pages[0]["id"], "done")
        self.assertFalse(done["changed_since_review"])
        with self.assertRaises(FeedbackError):
            self.store.set_page_status(pages[0]["id"], "archived")

    def test_group_comments(self):
        _, page = self.sheet_with_page()
        comment = self.store.add_group_comment(
            page["id"], {"author": "David", "text": "Client wants blue"})
        self.assertEqual(comment["author"], "David")
        self.assertTrue(comment["ts"])
        self.store.add_group_comment(page["id"], "Agreed",
                                     author="Team")
        comments = self.store.list_group_comments(page["id"])
        self.assertEqual([c["text"] for c in comments],
                         ["Client wants blue", "Agreed"])
        with self.assertRaises(FeedbackError):
            self.store.add_group_comment(page["id"], {"text": "  "})


class TestChangeListAndPayload(FeedbackTestCase):
    def build(self):
        sheet, page = self.sheet_with_page(video_timestamp_s=83)
        self.store.add_annotation(page["id"], {
            "kind": "point", "x": 0.25, "y": 0.5,
            "text": "Logo too small"})
        self.store.add_annotation(page["id"], {
            "kind": "drag", "text": "Move the CTA right and down",
            "drag": {"from": {"x": 0.10, "y": 0.20, "w": 0.30,
                              "h": 0.10},
                     "to": {"x": 0.25, "y": 0.35, "w": 0.40,
                            "h": 0.10}}})
        done = self.store.add_annotation(page["id"], {
            "kind": "box", "x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2,
            "text": "Already fixed"})
        self.store.update_annotation(page["id"], done["id"],
                                     {"status": "done"})
        self.store.add_group_comment(page["id"],
                                     {"author": "David",
                                      "text": "Keep the brand colours"})
        return sheet, page

    def test_change_list_content(self):
        sheet, page = self.build()
        result = self.store.generate_change_list(sheet["id"])
        text = result["text"]
        self.assertIn("Change list — Homepage review", text)
        self.assertIn("edit freely", text)
        self.assertIn("Page: Hero (video 01:23)", text)
        self.assertIn("#1] point at x 25.0%, y 50.0%", text)
        self.assertIn("Logo too small", text)
        self.assertIn("move right 15.0%", text)
        self.assertIn("move down 15.0%", text)
        self.assertIn("widen by 10.0%", text)
        self.assertIn("Group note (David): Keep the brand colours", text)
        self.assertNotIn("Already fixed", text)   # done items skipped

        self.assertEqual(len(result["items"]), 2)
        drag_item = result["items"][1]
        self.assertEqual(drag_item["page"], "Hero")
        self.assertEqual(drag_item["number"], 2)
        self.assertEqual(drag_item["kind"], "drag")
        self.assertEqual(drag_item["video_timestamp"], "01:23")
        self.assertIn("move right", drag_item["delta_summary"])
        self.assertIn("x 10.0%", drag_item["coords_summary"])

        with_done = self.store.generate_change_list(
            sheet["id"], include_done=True)
        self.assertEqual(len(with_done["items"]), 3)
        # Page-scoped form works too.
        by_page = self.store.generate_change_list(page_id=page["id"])
        self.assertEqual(len(by_page["items"]), 2)

    def test_coding_task_payload_marks_sent(self):
        sheet, page = self.build()
        self.store.set_page_status(page["id"], "changed")
        payload = self.store.coding_task_payload(sheet["id"],
                                                 project="Webginet site")
        self.assertIn("Webginet site", payload["task_text"])
        self.assertIn("Logo too small", payload["task_text"])
        self.assertIn("must not be modified", payload["task_text"])
        self.assertEqual(payload["image_paths"],
                         [str((self.dir / page["image_path"]).resolve())])
        feedback_json = payload["feedback_json"]
        self.assertEqual(feedback_json["sheet"]["title"],
                         "Homepage review")
        self.assertEqual(len(feedback_json["pages"]), 1)
        self.assertEqual(
            len(feedback_json["pages"][0]["annotations"]), 3)
        self.assertEqual(feedback_json["pages"][0]["image_path"],
                         page["image_path"])

        after = self.store.get_page(page["id"])
        self.assertEqual(after["status"], "pending")
        self.assertFalse(after["changed_since_review"])
        self.assertEqual(after["review_round"], 1)
        self.assertTrue(after["sent_at"])
        self.assertEqual(payload["sent_at"], after["sent_at"])
        self.assertEqual(self.store.get_sheet(sheet["id"])["sent_at"],
                         after["sent_at"])

        # Preview mode has no side effects.
        preview = self.store.coding_task_payload(sheet["id"],
                                                 mark_sent=False)
        self.assertEqual(self.store.get_page(page["id"])["review_round"],
                         1)
        self.assertIn("Logo too small", preview["task_text"])


class TestPackages(FeedbackTestCase):
    def build(self):
        sheet, page = self.sheet_with_page(video_timestamp_s=5)
        self.store.add_annotation(page["id"], {
            "kind": "arrow", "x": 0.1, "y": 0.1, "x2": 0.4, "y2": 0.4,
            "text": "Point at pricing"})
        self.store.add_group_comment(page["id"], "Ship it",
                                     author="David")
        return sheet, page

    def test_export_import_round_trip(self):
        sheet, page = self.build()
        exported = self.store.export_package(sheet["id"])
        path = Path(exported["path"])
        self.assertEqual(path.parent, self.dir / "exports")
        self.assertEqual(exported["filename"],
                         "feedback-homepage-review.zip")
        with zipfile.ZipFile(path) as zf:
            names = zf.namelist()
            manifest = json.loads(zf.read("feedback.json"))
        self.assertIn("feedback.json", names)
        self.assertTrue(any(n.startswith("images/") and n.endswith(".png")
                            for n in names))
        self.assertEqual(manifest["sheet"]["title"], "Homepage review")

        # Import into a fresh store: new ids, same content.
        with tempfile.TemporaryDirectory() as other:
            store2 = FeedbackStore(Path(other))
            imported = store2.import_package(str(path))
            self.assertNotEqual(imported["id"], sheet["id"])
            self.assertEqual(imported["title"], "Homepage review")
            self.assertEqual(len(imported["pages_detail"]), 1)
            new_page = imported["pages_detail"][0]
            self.assertNotEqual(new_page["id"], page["id"])
            self.assertEqual(new_page["video_timestamp_s"], 5.0)
            self.assertEqual(len(new_page["annotations"]), 1)
            self.assertEqual(new_page["annotations"][0]["text"],
                             "Point at pricing")
            self.assertEqual(new_page["group_comments"][0]["text"],
                             "Ship it")
            data, content_type = store2.read_page_image(new_page["id"])
            self.assertEqual((data, content_type),
                             (PNG_BYTES, "image/png"))

        # Base64 import into the same store also works.
        encoded = base64.b64encode(path.read_bytes()).decode()
        again = self.store.import_package(encoded)
        self.assertNotEqual(again["id"], sheet["id"])
        self.assertEqual(len(self.store.list_sheets()), 2)

    def test_import_rejects_traversal_and_junk(self):
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("feedback.json",
                        json.dumps({"sheet": {"title": "X"},
                                    "pages": []}))
            zf.writestr("../evil.txt", "boom")
        with self.assertRaises(FeedbackError):
            self.store.import_package(buffer.getvalue())
        self.assertFalse((self.dir.parent / "evil.txt").exists())

        with self.assertRaises(FeedbackError):
            self.store.import_package(b"this is not a zip")
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as zf:
            zf.writestr("readme.txt", "no manifest here")
        with self.assertRaises(FeedbackError):
            self.store.import_package(buffer.getvalue())
        self.assertEqual(self.store.list_sheets(), [])


class TestMcpHelpers(FeedbackTestCase):
    def test_list_and_get_feedback(self):
        sheet, page = self.sheet_with_page()
        self.store.add_annotation(page["id"], {
            "kind": "point", "x": 0.5, "y": 0.5, "text": "Centre"})
        summaries = self.store.list_feedback()
        self.assertEqual(len(summaries), 1)
        summary = summaries[0]
        self.assertEqual(summary["page_count"], 1)
        self.assertEqual(summary["annotation_count"], 1)
        self.assertEqual(summary["pending_pages"], 1)
        self.assertEqual(summary["done_pages"], 0)

        full = self.store.get_feedback(sheet["id"])
        self.assertEqual(full["sheet"]["id"], sheet["id"])
        self.assertEqual(full["pages"][0]["annotations"][0]["text"],
                         "Centre")


if __name__ == "__main__":
    unittest.main()
