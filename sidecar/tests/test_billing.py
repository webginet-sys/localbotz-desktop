"""LocalBotz Office billing tests — quotations, invoices, catalog.

Run:  python3 -m pytest sidecar/tests/test_billing.py -v
  or: python3 -m unittest sidecar.tests.test_billing
"""

import base64
import sys
import tempfile
import unittest
from datetime import date
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import billing  # noqa: E402
from billing import BillingError, BillingStore  # noqa: E402

PNG_1PX = base64.b64encode(
    b"\x89PNG\r\n\x1a\n" + b"\x00" * 32).decode("ascii")


class BillingCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data_dir = Path(self.tmp.name)
        self.clock = [date(2026, 12, 22)]
        self.store = self.make_store()

    def make_store(self, sidecar=None):
        return BillingStore(self.data_dir, sidecar=sidecar,
                            today_fn=lambda: self.clock[0])

    def quote(self, **overrides):
        body = {
            "client": {"name": "Acme Facilities",
                       "company": "Acme LLC",
                       "email": "ops@acme.example"},
            "title": "Office fit-out",
            "items": [{"description": "Cameras", "qty": 2,
                       "unit": "pcs", "unit_price": 100}],
        }
        body.update(overrides)
        return self.store.create_quotation(body)["quotation"]

    def invoice(self, **overrides):
        body = {
            "client": {"name": "Acme Facilities"},
            "title": "Monthly support",
            "items": [{"description": "Support", "qty": 1,
                       "unit": "lot", "unit_price": 100}],
        }
        body.update(overrides)
        return self.store.create_invoice(body)["invoice"]


class CompanyTests(BillingCase):
    def test_defaults(self):
        company = self.store.get_company()["company"]
        self.assertEqual(company["name"],
                         "Webginet Enterprise Private Limited")
        self.assertEqual(company["website"], "www.webginet.com")
        self.assertEqual(company["logo_path"], "")
        self.assertEqual(company["currency"], "USD")
        self.assertEqual(company["tax_rate"], 0)
        self.assertEqual(company["validity_days"], 30)
        self.assertTrue(company["terms"])
        for field in ("address", "phone", "email", "tax_id",
                      "bank_details"):
            self.assertEqual(company[field], "")

    def test_update_and_persistence(self):
        self.store.update_company({
            "currency": "qar", "tax_rate": 5, "validity_days": 45,
            "bank_details": "IBAN on file", "email": "a@b.example"})
        company = self.make_store().get_company()["company"]
        self.assertEqual(company["currency"], "QAR")
        self.assertEqual(company["tax_rate"], 5)
        self.assertEqual(company["validity_days"], 45)
        # New documents inherit the company defaults.
        quote = self.quote()
        self.assertEqual(quote["currency"], "QAR")
        self.assertEqual(quote["tax_rate"], 5)
        self.assertEqual(quote["validity_days"], 45)
        with self.assertRaises(BillingError):
            self.store.update_company({"name": "  "})
        with self.assertRaises(BillingError):
            self.store.update_company({"currency": "US D!"})

    def test_logo_upload_and_data_uri(self):
        result = self.store.set_logo("logo.png", PNG_1PX)
        self.assertEqual(result["logo_path"], "logo.png")
        self.assertTrue(result["logo_data_uri"].startswith(
            "data:image/png;base64,"))
        self.assertTrue(
            (self.data_dir / "office" / "billing" / "logo.png")
            .is_file())
        self.assertTrue(
            self.make_store().logo_data_uri().startswith("data:"))
        svg = base64.b64encode(
            b'<svg xmlns="http://www.w3.org/2000/svg"></svg>'
        ).decode("ascii")
        self.store.set_logo("mark.svg", svg)
        self.assertEqual(self.store.get_logo()["logo_path"], "logo.svg")
        self.assertFalse(
            (self.data_dir / "office" / "billing" / "logo.png")
            .exists())
        self.store.remove_logo()
        self.assertEqual(self.store.logo_data_uri(), "")

    def test_logo_validation(self):
        with self.assertRaises(BillingError):
            self.store.set_logo("logo.gif", PNG_1PX)
        with self.assertRaises(BillingError):
            self.store.set_logo("logo.png", "not-base64!!")
        with self.assertRaises(BillingError):  # fake png
            self.store.set_logo(
                "logo.png",
                base64.b64encode(b"plain text").decode("ascii"))
        evil_svg = base64.b64encode(
            b"<svg><script>alert(1)</script></svg>").decode("ascii")
        with self.assertRaises(BillingError):
            self.store.set_logo("logo.svg", evil_svg)
        big = base64.b64encode(
            b"\x89PNG\r\n\x1a\n" + b"\x00" * (2 * 1024 * 1024)
        ).decode("ascii")
        with self.assertRaises(BillingError):
            self.store.set_logo("logo.png", big)


class MathTests(BillingCase):
    def test_line_then_overall_then_tax(self):
        quote = self.quote(
            items=[
                {"description": "A", "qty": 2, "unit": "pcs",
                 "unit_price": 100, "discount_percent": 10},
                {"description": "B", "qty": 1, "unit": "lot",
                 "unit_price": 50},
            ],
            discount_percent=10, tax_rate=5)
        self.assertEqual(quote["items"][0]["line_total"], 180.0)
        self.assertEqual(quote["subtotal"], 250.0)          # gross
        self.assertEqual(quote["line_discount_total"], 20.0)
        self.assertEqual(quote["overall_discount_total"], 23.0)
        self.assertEqual(quote["discount_total"], 43.0)
        self.assertEqual(quote["taxable_amount"], 207.0)
        self.assertEqual(quote["tax_total"], 10.35)
        self.assertEqual(quote["total"], 217.35)
        self.assertAlmostEqual(
            quote["subtotal"] - quote["discount_total"]
            + quote["tax_total"], quote["total"])

    def test_rounding_half_up(self):
        totals = billing.compute_totals(
            [{"description": "X", "qty": 3, "unit_price": "33.333"}])
        self.assertEqual(totals["total"], 100.0)
        totals = billing.compute_totals(
            [{"description": "X", "qty": 1, "unit_price": "10.005"}])
        self.assertEqual(totals["total"], 10.01)

    def test_validation(self):
        for body in (
                {"items": [{"description": "A", "qty": -1}]},
                {"items": [{"description": "A", "unit_price": -5}]},
                {"items": [{"description": "A",
                            "discount_percent": 101}]},
                {"items": [{"qty": 1}]},               # no description
                {"items": "nope"},
                {"discount_percent": 150},
                {"tax_rate": "abc"},
                {"status": "pending"},
                {"issue_date": "22/12/2026"}):
            with self.assertRaises(BillingError, msg=str(body)):
                self.store.create_quotation(body)


class QuotationTests(BillingCase):
    def test_numbering_sequence_and_year(self):
        first = self.quote()
        second = self.quote()
        self.assertEqual(first["number"], "QT-2026-0001")
        self.assertEqual(second["number"], "QT-2026-0002")
        self.assertEqual(self.invoice()["number"], "INV-2026-0001")
        # Numbers are never reused after a delete.
        self.store.delete_quotation(second["id"])
        self.assertEqual(self.quote()["number"], "QT-2026-0003")
        # A new year starts its own sequence; old data persists.
        self.clock[0] = date(2027, 1, 5)
        store = self.make_store()
        quote = store.create_quotation({"items": []})["quotation"]
        self.assertEqual(quote["number"], "QT-2027-0001")
        self.assertEqual(
            len(store.list_quotations()["quotations"]), 3)

    def test_crud_update_search(self):
        quote = self.quote(goal_id="goal_1", sales_id="sale_1",
                           document_ids=["doc_1", "doc_1"])
        self.assertEqual(quote["status"], "draft")
        self.assertEqual(quote["valid_until"], "2027-01-21")
        self.assertEqual(quote["document_ids"], ["doc_1"])
        self.assertEqual(quote["goal_id"], "goal_1")
        self.assertEqual(quote["sales_id"], "sale_1")

        updated = self.store.update_quotation(quote["id"], {
            "status": "sent",
            "items": [{"description": "Cameras", "qty": 3,
                       "unit_price": 100}],
        })["quotation"]
        self.assertEqual(updated["status"], "sent")
        self.assertEqual(updated["total"], 300.0)
        self.assertEqual(updated["number"], quote["number"])

        self.assertEqual(
            len(self.store.list_quotations(status="sent")
                ["quotations"]), 1)
        self.assertEqual(
            len(self.store.list_quotations(q="acme")["quotations"]), 1)
        self.assertEqual(
            len(self.store.list_quotations(q="nobody")
                ["quotations"]), 0)
        # Lookup by number works too.
        self.assertEqual(
            self.store.get_quotation(quote["number"])
            ["quotation"]["id"], quote["id"])
        with self.assertRaises(BillingError):
            self.store.get_quotation("qt_missing")

    def test_duplicate(self):
        quote = self.quote(status="accepted")
        copy = self.store.duplicate_quotation(quote["id"])["quotation"]
        self.assertNotEqual(copy["id"], quote["id"])
        self.assertEqual(copy["number"], "QT-2026-0002")
        self.assertEqual(copy["status"], "draft")
        self.assertEqual(copy["total"], quote["total"])
        self.assertEqual(copy["client"], quote["client"])
        self.assertEqual(copy["invoice_ids"], [])

    def test_auto_expiry_on_list(self):
        sent = self.quote(status="sent", validity_days=10)
        draft = self.quote(validity_days=10)
        self.clock[0] = date(2027, 1, 2)  # past valid_until
        rows = {q["id"]: q for q in
                self.store.list_quotations()["quotations"]}
        self.assertEqual(rows[sent["id"]]["status"], "expired")
        self.assertEqual(rows[draft["id"]]["status"], "draft")
        # Expiry is persisted, not just displayed.
        again = self.make_store().get_quotation(sent["id"])
        self.assertEqual(again["quotation"]["status"], "expired")


class InvoiceTests(BillingCase):
    def test_convert_quotation(self):
        quote = self.quote(status="sent")
        result = self.store.convert_quotation(quote["id"])
        invoice = result["invoice"]
        self.assertEqual(invoice["number"], "INV-2026-0001")
        self.assertEqual(invoice["quotation_id"], quote["id"])
        self.assertEqual(invoice["quotation_number"], quote["number"])
        self.assertEqual(invoice["total"], quote["total"])
        self.assertEqual(invoice["client"], quote["client"])
        self.assertEqual(invoice["status"], "unpaid")
        self.assertEqual(invoice["balance"], invoice["total"])
        self.assertEqual(result["quotation"]["status"], "accepted")
        self.assertEqual(result["quotation"]["invoice_ids"],
                         [invoice["id"]])

    def test_convert_rejects_draft_rejected_expired(self):
        for status in ("draft", "rejected"):
            quote = self.quote(status=status)
            with self.assertRaises(BillingError):
                self.store.convert_quotation(quote["id"])
        expired = self.quote(status="sent", validity_days=1)
        self.clock[0] = date(2027, 1, 10)
        with self.assertRaises(BillingError):
            self.store.convert_quotation(expired["id"])

    def test_payments_balance_and_status(self):
        invoice = self.invoice()  # total 100, due in 30 days
        self.assertEqual(invoice["status"], "unpaid")
        result = self.store.add_payment(invoice["id"], {
            "amount": 40, "method": "bank transfer",
            "date": "2026-12-23"})
        invoice = result["invoice"]
        self.assertEqual(invoice["status"], "partial")
        self.assertEqual(invoice["paid_amount"], 40.0)
        self.assertEqual(invoice["balance"], 60.0)
        payment_id = result["payment"]["id"]

        with self.assertRaises(BillingError):  # overpayment
            self.store.add_payment(invoice["id"], {"amount": 61})
        with self.assertRaises(BillingError):  # zero payment
            self.store.add_payment(invoice["id"], {"amount": 0})

        invoice = self.store.add_payment(
            invoice["id"], {"amount": 60})["invoice"]
        self.assertEqual(invoice["status"], "paid")
        self.assertEqual(invoice["balance"], 0.0)

        invoice = self.store.delete_payment(
            invoice["id"], payment_id)["invoice"]
        self.assertEqual(invoice["status"], "partial")
        self.assertEqual(invoice["balance"], 40.0)
        with self.assertRaises(BillingError):
            self.store.delete_payment(invoice["id"], "pay_missing")

    def test_overdue_transitions(self):
        invoice = self.invoice(due_days=5)
        self.assertEqual(invoice["status"], "unpaid")
        self.clock[0] = date(2027, 1, 10)  # past due
        invoice = self.store.get_invoice(invoice["id"])["invoice"]
        self.assertEqual(invoice["status"], "overdue")
        self.assertTrue(invoice["is_overdue"])
        self.assertEqual(invoice["payment_status"], "unpaid")

        invoice = self.store.add_payment(
            invoice["id"], {"amount": 25})["invoice"]
        self.assertEqual(invoice["status"], "overdue")
        self.assertEqual(invoice["payment_status"], "partial")
        self.assertEqual(invoice["balance"], 75.0)

        invoice = self.store.add_payment(
            invoice["id"], {"amount": 75})["invoice"]
        self.assertEqual(invoice["status"], "paid")
        self.assertFalse(invoice["is_overdue"])
        self.assertEqual(
            len(self.store.list_invoices(status="paid")
                ["invoices"]), 1)

    def test_invoice_update_recomputes(self):
        invoice = self.invoice()
        self.store.add_payment(invoice["id"], {"amount": 100})
        updated = self.store.update_invoice(invoice["id"], {
            "items": [{"description": "Support", "qty": 2,
                       "unit_price": 100}]})["invoice"]
        self.assertEqual(updated["total"], 200.0)
        self.assertEqual(updated["status"], "partial")
        self.assertEqual(updated["balance"], 100.0)
        with self.assertRaises(BillingError):
            # Shrinking the total below payments already made.
            self.store.update_invoice(invoice["id"], {
                "items": [{"description": "Support", "qty": 1,
                           "unit_price": 50}]})


class CatalogTemplateTests(BillingCase):
    def test_catalog_crud(self):
        item = self.store.create_catalog_item({
            "name": "Dome camera", "description": "4MP dome",
            "unit": "pcs", "unit_price": 250,
            "category": "CCTV"})["item"]
        self.assertTrue(item["id"].startswith("cat_"))
        self.store.create_catalog_item(
            {"name": "Consulting hour", "unit_price": 80})
        self.assertEqual(
            len(self.store.list_catalog()["catalog"]), 2)
        self.assertEqual(
            len(self.store.list_catalog(category="cctv")
                ["catalog"]), 1)
        self.assertEqual(
            self.store.list_catalog()["categories"],
            ["CCTV", "General"])
        updated = self.store.update_catalog_item(
            item["id"], {"unit_price": 275})["item"]
        self.assertEqual(updated["unit_price"], 275.0)
        self.assertEqual(updated["name"], "Dome camera")
        self.store.delete_catalog_item(item["id"])
        self.assertEqual(
            len(self.store.list_catalog()["catalog"]), 1)
        with self.assertRaises(BillingError):
            self.store.create_catalog_item({"name": " "})
        with self.assertRaises(BillingError):
            self.store.create_catalog_item(
                {"name": "X", "unit_price": -1})

    def test_templates(self):
        templates = self.store.list_templates()["templates"]
        self.assertEqual([t["id"] for t in templates],
                         ["general", "cctv-security", "it-services",
                          "video-production"])
        cctv = next(t for t in templates
                    if t["id"] == "cctv-security")
        text = " ".join(i["description"].lower()
                        for i in cctv["items"])
        for word in ("building", "camera", "nvr", "cabling",
                     "installation"):
            self.assertIn(word, text)
        self.assertTrue(all(i["qty"] == 0 and i["unit_price"] == 0
                            for i in cctv["items"]))

        result = self.store.create_from_template(
            "cctv-security",
            {"client": {"name": "Acme Facilities"}})
        quote = result["quotation"]
        self.assertEqual(quote["status"], "draft")
        self.assertEqual(quote["title"], "CCTV / Security System")
        self.assertEqual(len(quote["items"]), len(cctv["items"]))
        self.assertEqual(quote["client"]["name"], "Acme Facilities")
        with self.assertRaises(BillingError):
            self.store.create_from_template("nope")


class ExportTests(BillingCase):
    def setUp(self):
        super().setUp()
        self.store.update_company(
            {"bank_details": "Bank: Example\nAccount: 123"})
        self.store.set_logo("logo.png", PNG_1PX)
        self.quote_doc = self.quote(
            client={"name": "<script>alert(1)</script> Co"},
            discount_percent=10, tax_rate=5)

    def test_export_html(self):
        html_text = self.store.export_html(
            "quotation", self.quote_doc["id"])
        self.assertIn("Webginet Enterprise Private Limited", html_text)
        self.assertIn("www.webginet.com", html_text)
        self.assertIn(self.quote_doc["number"], html_text)
        self.assertIn("Cameras", html_text)
        self.assertIn("data:image/png;base64,", html_text)
        self.assertIn("Bank details", html_text)
        self.assertIn("Terms", html_text)
        # 200 gross - 10% overall = 180, +5% tax = 189.
        self.assertIn("USD 189.00", html_text)
        # Client input is escaped, never raw markup.
        self.assertNotIn("<script>alert(1)</script>", html_text)
        self.assertIn("&lt;script&gt;", html_text)

    def test_export_csv(self):
        csv_text = self.store.export_csv("quote", self.quote_doc["id"])
        self.assertIn("Webginet Enterprise Private Limited", csv_text)
        self.assertIn(self.quote_doc["number"], csv_text)
        self.assertIn("Cameras", csv_text)
        self.assertIn("Subtotal,200.00", csv_text)
        self.assertIn("Total,189.00", csv_text)

    def test_export_invoice_html_shows_balance(self):
        invoice = self.invoice()
        self.store.add_payment(invoice["id"],
                               {"amount": 30, "method": "cash"})
        html_text = self.store.export_html("invoice", invoice["id"])
        self.assertIn("Balance due", html_text)
        self.assertIn("USD 70.00", html_text)
        self.assertIn("Payments", html_text)
        csv_text = self.store.export_csv("invoice", invoice["id"])
        self.assertIn("Balance,70.00", csv_text)

    def test_export_pdf_graceful(self):
        result = self.store.export_pdf(
            "quotation", self.quote_doc["id"])
        self.assertEqual(result["content_type"], "application/pdf")
        self.assertTrue(result["filename"].endswith(".pdf"))
        if result["available"]:
            self.assertTrue(result["data"].startswith(b"%PDF"))
        else:
            # reportlab is optional; absence is a note, not a crash.
            self.assertIsNone(result["data"])
            self.assertIn("reportlab", result["note"])

    def test_export_unknown_kind_or_id(self):
        with self.assertRaises(BillingError):
            self.store.export_html("receipt", self.quote_doc["id"])
        with self.assertRaises(BillingError):
            self.store.export_html("quotation", "qt_missing")

    def test_save_to_documents_fallback(self):
        result = self.store.save_to_documents(
            "quotation", self.quote_doc["id"])
        self.assertEqual(result["source"], "library_documents")
        path = Path(result["path"])
        self.assertEqual(path.parent,
                         self.data_dir / "library" / "documents")
        self.assertTrue(path.is_file())
        self.assertIn(self.quote_doc["number"],
                      path.read_text(encoding="utf-8"))

    def test_save_to_documents_via_file_library(self):
        captured = {}

        class FakeLibrary:
            def add_item(self, body):
                captured.update(body)
                return {"item": {"id": "it_abc",
                                 "filename": body["filename"],
                                 "path": "/lib/" + body["filename"]}}

        class FakeSidecar:
            def file_library(self):
                return FakeLibrary()

        store = self.make_store(sidecar=FakeSidecar())
        result = store.save_to_documents(
            "quotation", self.quote_doc["id"])
        self.assertEqual(result["source"], "file_library")
        self.assertEqual(result["document_id"], "it_abc")
        self.assertEqual(captured["kind"], "document")
        decoded = base64.b64decode(
            captured["content_base64"]).decode("utf-8")
        self.assertIn(self.quote_doc["number"], decoded)
        # The library id is recorded on the quotation.
        quote = store.get_quotation(self.quote_doc["id"])["quotation"]
        self.assertIn("it_abc", quote["document_ids"])


class DashboardTests(BillingCase):
    def test_dashboard(self):
        self.quote(status="accepted")                    # 200 USD
        self.quote(status="draft")                       # 200 USD
        self.quote(status="accepted", currency="QAR")    # 200 QAR
        paid = self.invoice()                            # 100
        self.store.add_payment(paid["id"], {"amount": 100})
        overdue = self.invoice(due_days=1)               # 100
        self.invoice(currency="QAR")                     # 100 QAR
        self.clock[0] = date(2027, 1, 10)
        self.store.create_catalog_item({"name": "Camera"})

        dash = self.store.dashboard()
        quotes = dash["quotations"]
        self.assertEqual(quotes["total"], 3)
        self.assertEqual(quotes["by_status"]["accepted"]["count"], 2)
        self.assertEqual(quotes["by_status"]["draft"]["count"], 1)
        self.assertEqual(quotes["accepted_by_currency"],
                         {"USD": 200.0, "QAR": 200.0})
        invoices = dash["invoices"]
        self.assertEqual(invoices["by_status"]["paid"]["count"], 1)
        self.assertEqual(invoices["by_status"]["overdue"]["count"], 1)
        self.assertEqual(invoices["by_status"]["unpaid"]["count"], 1)
        self.assertEqual(invoices["by_currency"]["USD"]["paid"], 100.0)
        self.assertEqual(
            invoices["by_currency"]["USD"]["overdue"], 100.0)
        self.assertEqual(
            invoices["by_currency"]["USD"]["outstanding"], 100.0)
        self.assertEqual(
            invoices["by_currency"]["QAR"]["unpaid"], 100.0)
        self.assertEqual(dash["catalog_items"], 1)
        self.assertEqual(overdue["number"], "INV-2026-0002")


class StorageTests(BillingCase):
    def test_files_under_office_billing(self):
        self.quote()
        self.invoice()
        self.store.create_catalog_item({"name": "Camera"})
        self.store.update_company({"phone": "+974 0000"})
        root = self.data_dir / "office" / "billing"
        for name in ("company.json", "quotations.json",
                     "invoices.json", "catalog.json", "counters.json"):
            self.assertTrue((root / name).is_file(), name)
        # No temp files left behind by atomic writes.
        self.assertEqual(list(root.glob("*.tmp")), [])


if __name__ == "__main__":
    unittest.main()
