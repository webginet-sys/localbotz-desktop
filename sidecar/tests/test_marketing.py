"""Marketing Studio tests — DNA extraction fixture, guided/upload
DNA, campaign asset structure, PNG/SVG/HTML export, brand book,
photoshoot local enhancement, video helpers. Offline only.

Run:  python3 -m unittest sidecar.tests.test_marketing
"""

import base64
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import marketing  # noqa: E402
from marketing import (  # noqa: E402
    MarketingError, MarketingStore, dna_completeness,
    extract_colors, render_design_png, render_design_svg,
    scan_website_html,
)

HTML = """<!DOCTYPE html><html><head>
<title>Webginet Enterprise | Websites & IT</title>
<meta name="description" content="Websites that sell, IT that works">
<meta property="og:site_name" content="Webginet Enterprise">
<meta property="og:image" content="/hero.png">
<link rel="icon" href="/favicon.ico">
<link rel="stylesheet" href="/style.css">
<style>h1{font-family:'Poppins',sans-serif;color:#0B3C5D}</style>
</head><body>
<h1>We build websites that sell</h1>
<h2>Web Design</h2><h2>CCTV Systems</h2><h2>About Us</h2>
<p>Trusted IT partners for growing businesses since 2015.
Innovative digital solutions, friendly support.</p>
<img src="/team.jpg" alt="team">
</body></html>"""

CSS = """
body{font-family:'Inter',sans-serif;background:#FFFFFF;color:#16202A}
.btn{background:#1D70A2;border-color:#38A3A5}
.hero{background:rgb(11,60,93)} .accent{color:#F4A261}
a{color:#1D70A2} .btn:hover{background:#1D70A2}
"""


class MarketingTestCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = MarketingStore(
            Path(self.tmp.name), http=self.fake_http,
            chat_fn=lambda messages: (_ for _ in ()).throw(
                RuntimeError("offline")))

    @staticmethod
    def fake_http(url, data=None, headers=None):
        if url.endswith("/style.css"):
            return {"status": 200, "body": CSS}
        if "webginet.com" in url:
            return {"status": 200, "body": HTML}
        return {"status": 404, "body": ""}

    def dna(self):
        return self.store.scan_website("www.webginet.com")["dna"]


class TestDNA(MarketingTestCase):
    def test_scan_fixture_extraction(self):
        extracted = scan_website_html(
            HTML, CSS, "https://www.webginet.com")
        self.assertEqual(extracted["name"], "Webginet Enterprise")
        self.assertIn("Websites that sell", extracted["tagline"])
        self.assertIn("#1D70A2", extracted["colors"])
        self.assertIn("Poppins", extracted["fonts"])
        self.assertIn("Inter", extracted["fonts"])
        self.assertIn("Web Design", extracted["products"])
        self.assertNotIn("About Us", extracted["products"])
        self.assertTrue(extracted["images"][0].endswith("/hero.png"))
        self.assertTrue(extracted["logo_url"].endswith(
            "/favicon.ico"))
        self.assertTrue(extracted["tone"])

    def test_scan_website_saves_dna_with_completeness(self):
        dna = self.dna()
        self.assertEqual(dna["source"], "website-scan")
        self.assertGreaterEqual(dna["completeness"], 50)
        self.assertEqual(dna["completeness"],
                         dna_completeness(dna))
        edited = self.store.save_dna(
            {**dna, "audience": "SMEs", "values": ["trust"]})
        self.assertGreater(edited["completeness"],
                           dna["completeness"])

    def test_build_from_scratch_and_templates(self):
        result = self.store.build_from_scratch({
            "name": "Test Bakery", "palette": "clay",
            "aesthetic": "rustic", "values": ["craft"],
            "products": ["Sourdough"]})
        self.assertEqual(result["dna"]["colors"],
                         marketing.PALETTES["clay"])
        self.assertIn("ocean", result["choices"]["palettes"])
        samples = self.store.sample_templates()
        self.assertGreaterEqual(len(samples), 4)
        used = self.store.use_template(0)["dna"]
        self.assertEqual(used["source"], "template")

    def test_dna_from_uploads(self):
        png = render_design_png({
            "width": 120, "height": 120, "headline": "Hi",
            "bg": "#1D70A2", "accent": "#F4A261", "fg": "#FFFFFF"})
        result = self.store.dna_from_uploads({
            "name": "Upload Co",
            "document_text": "Friendly family bakery. We love "
                             "fresh bread and happy customers.",
            "photo_base64": base64.b64encode(png).decode()})
        dna = result["dna"]
        self.assertEqual(dna["source"], "upload")
        self.assertTrue(dna["description"])
        self.assertTrue(dna["colors"])

    def test_extract_colors(self):
        colors = extract_colors(
            ".a{color:#FF0000}.b{color:#FF0000}"
            ".c{background:rgb(0,128,255)}")
        self.assertEqual(colors[0], "#FF0000")
        self.assertIn("#0080FF", colors)


class TestCampaigns(MarketingTestCase):
    def test_campaign_asset_structure_and_export(self):
        dna = self.dna()
        campaign = self.store.create_campaign({
            "dna_id": dna["id"],
            "goal": "Get more website enquiries this month"})
        self.assertFalse(campaign["ai_used"])  # offline fallback
        self.assertGreaterEqual(len(campaign["assets"]), 4)
        self.assertLessEqual(len(campaign["assets"]), 6)
        kinds = {a["kind"] for a in campaign["assets"]}
        self.assertIn("instagram_post", kinds)
        self.assertIn("youtube_thumbnail", kinds)
        for asset in campaign["assets"]:
            self.assertTrue(asset["headline"])
            self.assertTrue(asset["copy"])
            self.assertTrue(asset["hashtags"])
            self.assertTrue(asset["seo_keywords"])
            self.assertEqual(asset["design"]["width"],
                             asset["width"])
        first = campaign["assets"][0]
        png = self.store.asset_png(campaign["id"], first["id"])
        raw = base64.b64decode(png["png_base64"])
        self.assertTrue(raw.startswith(b"\x89PNG"))
        svg = self.store.asset_svg(campaign["id"], first["id"])
        self.assertIn("<svg", svg["svg"])
        edited = self.store.update_asset(
            campaign["id"], first["id"],
            {"headline": "New headline",
             "design": {"bg": "#112233"}})
        self.assertEqual(edited["design"]["bg"], "#112233")
        self.assertEqual(edited["design"]["headline"],
                         "New headline")

    def test_render_png_and_svg_direct(self):
        design = {"width": 320, "height": 320,
                  "headline": "Fresh coffee daily!",
                  "sub": "Slow mornings", "cta": "Visit us",
                  "brand": "Bloom & Bean", "bg": "#7F5539",
                  "accent": "#DDB892", "fg": "#FFFFFF",
                  "font": "Poppins"}
        self.assertTrue(render_design_png(design).startswith(
            b"\x89PNG"))
        self.assertIn("Bloom", render_design_svg(design))


class TestPhotoshootVideo(MarketingTestCase):
    def photo_b64(self):
        png = render_design_png({
            "width": 300, "height": 300, "headline": "Mug",
            "bg": "#EEEEEE", "accent": "#FF0000", "fg": "#111111"})
        return base64.b64encode(png).decode()

    def test_photoshoot_local_enhancement_honest_label(self):
        dna = self.dna()
        result = self.store.photoshoot({
            "dna_id": dna["id"], "photo_base64": self.photo_b64(),
            "style": "studio"})
        self.assertEqual(result["method"], "local-enhancement")
        self.assertIn("not AI", result["honest_label"])
        self.assertTrue(result["before"].startswith("data:image"))
        self.assertGreaterEqual(len(result["variations"]), 1)

    def test_photoshoot_ai_provider(self):
        class FakeSidecar:
            @staticmethod
            def get_secret(name):
                return "k" if name == "openai-image-api-key" else None

        png = render_design_png({
            "width": 64, "height": 64, "headline": "AI",
            "bg": "#000000", "accent": "#FFFFFF", "fg": "#FFFFFF"})
        store = MarketingStore(
            Path(self.tmp.name) / "ai", sidecar=FakeSidecar(),
            http=lambda url, data=None, headers=None: {
                "status": 200,
                "body": json.dumps({"data": [{
                    "b64_json": base64.b64encode(png).decode()}]})})
        result = store.photoshoot({
            "provider": "openai",
            "photo_base64": self.photo_b64()})
        self.assertEqual(result["method"], "ai:openai")
        self.assertEqual(len(result["variations"]), 2)

    def test_video_helpers_need_ffmpeg_or_work(self):
        dna = self.dna()
        if not self.store.ffmpeg:
            with self.assertRaises(MarketingError):
                self.store.looping_animation(
                    {"photo_base64": self.photo_b64()})
            return
        loop = self.store.looping_animation(
            {"photo_base64": self.photo_b64(), "seconds": 2})
        self.assertTrue(Path(loop["path"]).exists())
        promo = self.store.photos_to_video({
            "dna_id": dna["id"],
            "photos_base64": [self.photo_b64(), self.photo_b64()],
            "scenes": ["Websites that sell", "IT that works"],
            "seconds_per_scene": 2})
        self.assertEqual(promo["scenes"], 2)
        self.assertTrue(Path(promo["path"]).stat().st_size > 0)


class TestWebsiteBrandBook(MarketingTestCase):
    def test_website_and_brand_book_content(self):
        dna = self.dna()
        site = self.store.generate_website(dna["id"])
        self.assertIn(dna["name"], site["html"])
        self.assertIn("Web Design", site["html"])
        self.assertIn("<meta name=\"viewport\"", site["html"])
        book = self.store.generate_brand_book(dna["id"])
        self.assertIn("Brand Book", book["html"])
        for color in dna["colors"][:2]:
            self.assertIn(color, book["html"])
        self.assertIn("Typography", book["html"])
        # PDF either produced or honestly explained.
        self.assertTrue(book["pdf_base64"] or book["pdf_note"])


if __name__ == "__main__":
    unittest.main()
