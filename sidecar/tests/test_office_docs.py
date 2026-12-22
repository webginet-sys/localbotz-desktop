"""Office docs core tests — stdlib OOXML, fakes only, no network.

Run:  python3 -m pytest sidecar/tests/test_office_docs.py -v
  or: python3 -m unittest sidecar.tests.test_office_docs

openpyxl / python-docx cross-checks run only when those packages happen
to be installed; the module itself never imports them.
"""

import base64
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import office_docs as od  # noqa: E402

try:
    import openpyxl
except ImportError:  # pragma: no cover
    openpyxl = None
try:
    import docx as python_docx
except ImportError:  # pragma: no cover
    python_docx = None

# 1x1 transparent PNG
_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8Xw8AAwMCAO+ip1s"
    "AAAAASUVORK5CYII=")


def sample_workbook():
    return {"sheets": [{
        "name": "Sales",
        "rows": [
            [{"value": "Item", "bold": True, "fill": "#DCE6F1"},
             {"value": "Qty", "bold": True, "fill": "#DCE6F1"},
             {"value": "Price", "bold": True, "fill": "#DCE6F1"},
             {"value": "Total", "bold": True, "fill": "#DCE6F1"}],
            ["Camera", 2, 150.5, {"formula": "B2*C2",
                                  "number_format": "#,##0.00"}],
            ["Cable", 10, 5, "=B3*C3"],
            ["Paid?", True, None, None],
            [{"value": "Grand Total", "bold": True}, None, None,
             {"formula": "SUM(D2:D3)", "bold": True,
              "number_format": "#,##0.00"}],
        ],
        "merged_cells": ["A6:D6"],
        "column_widths": {"A": 30, "D": 16},
    }, {
        "name": "Notes",
        "rows": [["Hello", 42]],
    }]}


def sample_document():
    return {"blocks": [
        {"type": "paragraph", "style": "Title", "text": "Quarterly Report",
         "runs": [{"text": "Quarterly Report"}]},
        {"type": "paragraph", "style": "Heading1", "text": "Overview",
         "runs": [{"text": "Overview"}]},
        {"type": "paragraph", "style": "Normal",
         "runs": [{"text": "Sales were "},
                  {"text": "strong", "bold": True},
                  {"text": " and "},
                  {"text": "growing", "italic": True, "underline": True},
                  {"text": ". See "},
                  {"text": "our site",
                   "hyperlink": "https://www.webginet.com"},
                  {"text": "."}]},
        {"type": "paragraph", "style": "ListParagraph", "text": "First point",
         "runs": [{"text": "First point"}],
         "list": {"kind": "bullet", "level": 0}},
        {"type": "paragraph", "style": "ListParagraph", "text": "Step one",
         "runs": [{"text": "Step one"}],
         "list": {"kind": "number", "level": 0}},
        {"type": "table", "header": True, "rows": [
            ["Item", "Qty"], ["Camera", "2"], ["Cable", "10"]]},
    ]}


class XlsxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_values_formulas_styles(self):
        path = self.dir / "book.xlsx"
        od.write_xlsx(path, sample_workbook())
        book = od.read_xlsx(path)
        self.assertEqual([s["name"] for s in book["sheets"]],
                         ["Sales", "Notes"])
        rows = book["sheets"][0]["rows"]
        self.assertEqual(rows[0][0]["value"], "Item")
        self.assertTrue(rows[0][0]["bold"])
        self.assertEqual(rows[0][0]["fill"], "#DCE6F1")
        self.assertEqual(rows[1][0], "Camera")
        self.assertEqual(rows[1][1], 2)
        self.assertEqual(rows[1][2], 150.5)
        self.assertEqual(rows[1][3]["formula"], "B2*C2")
        self.assertEqual(rows[1][3]["value"], 301)
        self.assertEqual(rows[1][3]["number_format"], "#,##0.00")
        self.assertEqual(rows[2][3]["formula"], "B3*C3")
        self.assertEqual(rows[2][3]["value"], 50)
        self.assertIs(rows[3][1], True)
        self.assertEqual(rows[4][3]["formula"], "SUM(D2:D3)")
        self.assertEqual(rows[4][3]["value"], 351)
        self.assertTrue(rows[4][3]["bold"])
        self.assertEqual(book["sheets"][0]["merged_cells"], ["A6:D6"])
        self.assertEqual(book["sheets"][0]["column_widths"]["A"], 30)
        self.assertEqual(book["sheets"][1]["rows"], [["Hello", 42]])

    def test_recalc_on_edit(self):
        sheet = sample_workbook()["sheets"][0]
        edited = od.set_cell(sheet, "B2", 4)
        self.assertEqual(edited["rows"][1][3]["value"], 602)
        self.assertEqual(edited["rows"][4][3]["value"], 652)
        # original untouched
        self.assertEqual(sheet["rows"][1][1], 2)

    def test_bad_file(self):
        path = self.dir / "bad.xlsx"
        path.write_bytes(b"not a zip")
        with self.assertRaises(od.OfficeDocsError):
            od.read_xlsx(path)
        with self.assertRaises(od.OfficeDocsError):
            od.read_xlsx(self.dir / "missing.xlsx")

    @unittest.skipUnless(openpyxl, "openpyxl not installed")
    def test_openpyxl_can_read_ours_and_we_read_openpyxl(self):
        path = self.dir / "ours.xlsx"
        od.write_xlsx(path, sample_workbook())
        wb = openpyxl.load_workbook(path, data_only=False)
        ws = wb["Sales"]
        self.assertEqual(ws["A2"].value, "Camera")
        self.assertEqual(ws["D2"].value, "=B2*C2")
        self.assertTrue(ws["A1"].font.bold)
        self.assertEqual(ws["A1"].fill.fgColor.rgb[-6:], "DCE6F1")
        self.assertEqual(ws["D2"].number_format, "#,##0.00")
        self.assertIn("A6:D6", [str(r) for r in ws.merged_cells.ranges])

        theirs = self.dir / "theirs.xlsx"
        wb2 = openpyxl.Workbook()
        ws2 = wb2.active
        ws2.title = "Data"
        ws2["A1"] = "Name"
        ws2["A1"].font = openpyxl.styles.Font(bold=True)
        ws2["B1"] = 7
        ws2["B2"] = "=B1*6"
        ws2["C1"] = True
        wb2.save(theirs)
        book = od.read_xlsx(theirs)
        rows = book["sheets"][0]["rows"]
        self.assertEqual(book["sheets"][0]["name"], "Data")
        self.assertEqual(rows[0][0]["value"], "Name")
        self.assertTrue(rows[0][0]["bold"])
        self.assertEqual(rows[0][1], 7)
        self.assertEqual(rows[1][1]["formula"], "B1*6")
        self.assertIs(rows[0][2], True)
        # recalc fills the cached value openpyxl never wrote
        evaluated = od.evaluate_workbook(book)
        self.assertEqual(evaluated["sheets"][0]["rows"][1][1]["value"], 42)


class FormulaTests(unittest.TestCase):
    def sheet(self):
        return {"name": "S", "rows": [[10, 20], [30, None], ["x", 5]]}

    def test_aggregates_and_arithmetic(self):
        s = self.sheet()
        self.assertEqual(od.evaluate_formula("SUM(A1:B3)", s), 65)
        self.assertEqual(od.evaluate_formula("AVERAGE(A1:A2)", s), 20)
        self.assertEqual(od.evaluate_formula("COUNT(A1:B3)", s), 4)
        self.assertEqual(od.evaluate_formula("COUNTA(A1:B3)", s), 5)
        self.assertEqual(od.evaluate_formula("MIN(A1:B3)", s), 5)
        self.assertEqual(od.evaluate_formula("MAX(A1:B3)", s), 30)
        self.assertEqual(od.evaluate_formula("A1+B1*2", s), 50)
        self.assertEqual(od.evaluate_formula("(A1+B1)/3", s), 10)
        self.assertEqual(od.evaluate_formula("-A1+2^3", s), -2)
        self.assertEqual(od.evaluate_formula("50%*A1", s), 5)
        self.assertEqual(od.evaluate_formula("SUM(A1:A2,B3)", s), 45)
        self.assertEqual(od.evaluate_formula("IF(A1>5,\"big\",\"small\")", s),
                         "big")
        self.assertEqual(od.evaluate_formula("A1/0", s), "#DIV/0!")
        self.assertEqual(od.evaluate_formula("NOSUCHFN(A1)", s), "#NAME?")

    def test_sumif_countif_and_cross_sheet(self):
        book = {"sheets": [
            {"name": "Data", "rows": [["won", 100], ["lost", 50],
                                      ["won", 25]]},
            {"name": "Summary", "rows": [
                [{"formula": 'SUMIF(Data!A1:A3,"won",Data!B1:B3)'}],
                [{"formula": 'COUNTIF(Data!A1:A3,"won")'}]]}]}
        out = od.evaluate_workbook(book)
        rows = out["sheets"][1]["rows"]
        self.assertEqual(rows[0][0]["value"], 125)
        self.assertEqual(rows[1][0]["value"], 2)

    def test_circular_reference(self):
        sheet = {"name": "S", "rows": [[{"formula": "B1"},
                                        {"formula": "A1"}]]}
        out = od.evaluate_sheet(sheet)
        self.assertEqual(out["rows"][0][0]["value"], "#CIRC!")


class CsvTests(unittest.TestCase):
    def test_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "data.csv"
            od.write_csv(path, {"rows": [["Item", "Qty", "Price"],
                                         ["Camera", 2, 150.5],
                                         ["Cable, 5m", 10, 5]]})
            book = od.read_csv(path)
            rows = book["sheets"][0]["rows"]
            self.assertEqual(rows[0], ["Item", "Qty", "Price"])
            self.assertEqual(rows[1], ["Camera", 2, 150.5])
            self.assertEqual(rows[2], ["Cable, 5m", 10, 5])

    def test_parse_and_rows_to_csv(self):
        rows = od.parse_csv("a,b\n1,true\n")
        self.assertEqual(rows, [["a", "b"], [1, True]])
        self.assertIn("Camera,2", od.rows_to_csv([["Camera", 2]]))


class DocxTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_round_trip_paragraphs_table_styles(self):
        path = self.dir / "doc.docx"
        od.write_docx(path, sample_document())
        doc = od.read_docx(path)
        blocks = doc["blocks"]
        self.assertEqual(blocks[0]["style"].lower(), "title")
        self.assertEqual(blocks[0]["text"], "Quarterly Report")
        self.assertEqual(blocks[1]["heading_level"], 1)
        runs = blocks[2]["runs"]
        self.assertEqual(blocks[2]["text"],
                         "Sales were strong and growing. See our site.")
        strong = [r for r in runs if r["text"] == "strong"][0]
        self.assertTrue(strong["bold"])
        growing = [r for r in runs if r["text"] == "growing"][0]
        self.assertTrue(growing["italic"])
        self.assertTrue(growing["underline"])
        self.assertEqual(doc["hyperlinks"],
                         [{"text": "our site",
                           "url": "https://www.webginet.com"}])
        self.assertEqual(blocks[3]["list"]["kind"], "bullet")
        self.assertEqual(blocks[4]["list"]["kind"], "number")
        table = blocks[5]
        self.assertEqual(table["type"], "table")
        self.assertTrue(table["header"])
        self.assertEqual([c["text"] for c in table["rows"][0]],
                         ["Item", "Qty"])
        self.assertEqual(table["rows"][1][0]["text"], "Camera")
        self.assertIn("Camera\t2", od.document_text(doc))

    def test_images_extracted(self):
        path = self.dir / "img.docx"
        od.write_docx(path, {"blocks": ["With image"]})
        # graft a media part in, as Word would store it
        with zipfile.ZipFile(path, "a") as zf:
            zf.writestr("word/media/image1.png", _PNG)
        doc = od.read_docx(path)
        self.assertEqual(len(doc["images"]), 1)
        image = doc["images"][0]
        self.assertEqual(image["name"], "image1.png")
        self.assertEqual(image["size"], len(_PNG))
        self.assertTrue(image["data_uri"].startswith("data:image/png;base64,"))

    @unittest.skipUnless(python_docx, "python-docx not installed")
    def test_python_docx_can_read_ours_and_we_read_python_docx(self):
        path = self.dir / "ours.docx"
        od.write_docx(path, sample_document())
        theirs = python_docx.Document(str(path))
        texts = [p.text for p in theirs.paragraphs]
        self.assertIn("Quarterly Report", texts)
        self.assertIn("Overview", texts)
        self.assertEqual(len(theirs.tables), 1)
        self.assertEqual(theirs.tables[0].cell(1, 0).text, "Camera")

        other = self.dir / "theirs.docx"
        doc = python_docx.Document()
        doc.add_heading("From python-docx", level=2)
        para = doc.add_paragraph()
        para.add_run("bold bit").bold = True
        doc.add_paragraph("bullet one", style="List Bullet")
        table = doc.add_table(rows=2, cols=2)
        table.cell(0, 0).text = "H1"
        table.cell(1, 1).text = "v"
        doc.save(str(other))
        ours = od.read_docx(other)
        self.assertEqual(ours["blocks"][0]["heading_level"], 2)
        self.assertEqual(ours["blocks"][0]["text"], "From python-docx")
        self.assertTrue(ours["blocks"][1]["runs"][0]["bold"])
        self.assertEqual(ours["blocks"][2]["list"]["kind"], "bullet")
        self.assertEqual(ours["blocks"][3]["rows"][1][1]["text"], "v")


class TemplateTests(unittest.TestCase):
    def test_word_templates(self):
        listing = od.list_templates()
        self.assertEqual({t["id"] for t in listing["word"]},
                         {"letter", "quotation-cover", "meeting-minutes",
                          "proposal", "report"})
        self.assertEqual({t["id"] for t in listing["excel"]},
                         {"sales-report", "quotation-items"})
        for name in ("letter", "quotation-cover", "meeting-minutes",
                     "proposal", "report"):
            doc = od.word_template(name, {"company": "Webginet Enterprise "
                                          "Private Limited",
                                          "client": "Acme",
                                          "items": [{"description": "Camera",
                                                     "qty": 2,
                                                     "unit_price": 100}]})
            self.assertTrue(doc["blocks"], name)
            with tempfile.TemporaryDirectory() as tmp:
                path = Path(tmp) / f"{name}.docx"
                result = od.create_word_template(
                    path, name, {"company": "Webginet", "client": "Acme"})
                self.assertTrue(Path(result["path"]).is_file())
                self.assertTrue(od.read_docx(path)["blocks"])
        with self.assertRaises(od.OfficeDocsError):
            od.word_template("nope")

    def test_sales_report_from_entries(self):
        entries = [
            {"date": "2026-12-01", "client": "Acme", "product": "CCTV",
             "amount": 1000, "currency": "QAR", "status": "won",
             "salesperson": "David", "notes": ""},
            {"date": "2026-12-15", "client": "Beta", "product": "CCTV",
             "amount": 500, "currency": "QAR", "status": "quote",
             "salesperson": "David", "notes": ""},
            {"date": "2026-11-20", "client": "Gamma", "product": "Access",
             "amount": 250, "currency": "QAR", "status": "paid",
             "salesperson": "Sara", "notes": ""},
        ]
        book = od.sales_report_workbook(entries, month="2026-12")
        sales = book["sheets"][0]
        self.assertEqual(sales["name"], "Sales")
        total_row = sales["rows"][-1]
        self.assertEqual(total_row[0]["value"], "TOTAL")
        self.assertEqual(total_row[4]["value"], 1500)
        summary_text = od.rows_to_csv(
            [[od._cell_value(c) for c in row]
             for row in book["sheets"][1]["rows"]])
        self.assertIn("won,1,1000", summary_text)
        self.assertIn("David,2,1500", summary_text)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sales.xlsx"
            od.create_excel_template(path, "sales-report",
                                     {"entries": entries})
            reread = od.read_xlsx(path)
            self.assertEqual(reread["sheets"][0]["rows"][-1][4]["value"],
                             1750)

    def test_quotation_items_sheet(self):
        book = od.quotation_items_workbook(
            [{"description": "Bullet camera", "unit": "pcs", "qty": 68,
              "unit_price": 100},
             {"description": "Dome camera", "unit": "pcs", "qty": 305,
              "unit_price": 80, "discount_percent": 10}],
            currency="QAR", tax_rate=0, client="Acme", number="Q-1")
        rows = book["sheets"][0]["rows"]
        flat = [od._cell_value(c) for row in rows for c in row]
        self.assertIn(6800, flat)          # 68 * 100
        self.assertIn(21960, flat)         # 305 * 80 * 0.9
        self.assertIn(28760, flat)         # grand total
        # and it imports back as items
        items = od.sheet_to_items(book)
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["description"], "Bullet camera")
        self.assertEqual(items[0]["qty"], 68)
        self.assertEqual(items[1]["discount_percent"], 10)


class ImportHelperTests(unittest.TestCase):
    def test_sheet_to_items(self):
        rows = [["Description", "Qty", "Unit", "Unit Price"],
                ["Camera", 2, "pcs", "150.50"],
                ["Cable", "10", "m", 5],
                ["", None, None, None],
                ["Grand Total", None, None, 351]]
        items = od.sheet_to_items(rows)
        self.assertEqual(items, [
            {"description": "Camera", "qty": 2, "unit": "pcs",
             "unit_price": 150.5, "discount_percent": 0},
            {"description": "Cable", "qty": 10, "unit": "m",
             "unit_price": 5, "discount_percent": 0}])

    def test_sheet_to_sales(self):
        rows = [["Date", "Client", "Product", "Amount", "Currency",
                 "Status", "Salesperson"],
                ["2026-12-01", "Acme", "CCTV", "1,000.00", "qar",
                 "Confirmed", "David"],
                ["01/12/2026", "Beta", "Access", 250, "", "pending", "Sara"],
                ["", "TOTAL", "", 1250, "", "", ""]]
        entries = od.sheet_to_sales(rows)
        self.assertEqual(len(entries), 2)
        self.assertEqual(entries[0]["amount"], 1000)
        self.assertEqual(entries[0]["currency"], "QAR")
        self.assertEqual(entries[0]["status"], "won")
        self.assertEqual(entries[1]["status"], "sent")
        self.assertEqual(entries[1]["date"], "2026-12-01")


class AgentHelperTests(unittest.TestCase):
    def test_summarize_and_clean_without_chat_fn(self):
        sheet = {"name": "Data", "rows": [["Item", "Amount"],
                                          [" Camera ", 100],
                                          ["Camera", 100],
                                          [None, None],
                                          ["Cable", 50]]}
        summary = od.summarize_sheet(sheet)
        self.assertIn("Amount", summary["summary"])
        self.assertEqual(summary["stats"]["numeric_columns"][0]["sum"], 250)
        self.assertTrue(summary["requires_approval"])
        self.assertFalse(summary["applied"])

        cleaned = od.clean_data(sheet)
        self.assertEqual(cleaned["stats"]["empty_rows"], 1)
        self.assertEqual(cleaned["stats"]["duplicate_rows"], 1)
        self.assertEqual(cleaned["cleaned_rows"],
                         [["Item", "Amount"], ["Camera", 100],
                          ["Cable", 50]])
        self.assertEqual(sheet["rows"][1][0], " Camera ")  # untouched

    def test_chat_fn_injection(self):
        prompts = []

        def fake_chat(prompt):
            prompts.append(prompt)
            return "AI reply"

        sheet = {"name": "S", "rows": [["A", 1]]}
        self.assertEqual(od.summarize_sheet(sheet, chat_fn=fake_chat)
                         ["summary"], "AI reply")
        draft = od.draft_document("Write a follow-up", chat_fn=fake_chat,
                                  kind="letter")
        self.assertEqual(draft["draft"], "AI reply")
        self.assertTrue(draft["document"]["blocks"])
        rewritten = od.rewrite_document("hello world", "make it formal",
                                        chat_fn=fake_chat)
        self.assertEqual(rewritten["draft"], "AI reply")
        self.assertTrue(rewritten["changed"])
        summary = od.summarize_document("One. Two. Three. Four.",
                                        chat_fn=fake_chat)
        self.assertEqual(summary["summary"], "AI reply")
        self.assertEqual(len(prompts), 4)

    def test_document_helpers_without_chat_fn(self):
        draft = od.draft_document("", kind="proposal",
                                  data={"company": "Webginet"})
        self.assertIn("Proposal", draft["draft"])
        rewritten = od.rewrite_document("same text", "formal")
        self.assertFalse(rewritten["changed"])
        summary = od.summarize_document("First point. Second point. "
                                        "Third point. Fourth point.")
        self.assertIn("First point.", summary["summary"])


class BackupTests(unittest.TestCase):
    def test_backup_file(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Quotation.xlsx"
            od.write_xlsx(path, sample_workbook())
            backup = od.backup_file(path)
            self.assertTrue(Path(backup).is_file())
            self.assertRegex(Path(backup).name,
                             r"^Quotation_\d{8}_\d{6}\.xlsx$")
            self.assertEqual(od.read_xlsx(backup)["sheets"][0]["name"],
                             "Sales")
            with self.assertRaises(od.OfficeDocsError):
                od.backup_file(Path(tmp) / "missing.xlsx")


if __name__ == "__main__":
    unittest.main()
