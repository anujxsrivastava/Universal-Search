"""Integration fixtures generated from original text, not personal files."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from PIL import Image, ImageDraw, ImageFont

from app import db, extractors, ocr, search, worker
from app.indexer import sync_folder
from app.scanner import scan_folder
from test_extraction import make_text_pdf


def font(language):
    paths = {
        "eng": ["DejaVuSans.ttf", "arial.ttf", r"C:\Windows\Fonts\arial.ttf"],
        "hin": ["/usr/share/fonts/truetype/noto/NotoSansDevanagari-Regular.ttf",
                r"C:\Windows\Fonts\mangal.ttf", r"C:\Windows\Fonts\Nirmala.ttf"],
    }
    for path in paths[language]:
        try:
            return ImageFont.truetype(path, 54)
        except OSError:
            pass
    return None


def screenshot(text, face):
    img = Image.new("RGB", (1400, 400), "white")
    draw = ImageDraw.Draw(img)
    draw.text((40, 45), text, font=face, fill="black", spacing=18)
    return img


class RealFixtures(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "fixtures"
        self.root.mkdir()
        env = patch.dict(os.environ, {"UNIVERSAL_SEARCH_DB": str(Path(tmp.name) / "index.db")})
        env.start()
        self.addCleanup(env.stop)

    def test_short_pdf_preserves_text_without_ocr(self):
        path = self.root / "short.pdf"
        make_text_pdf(path, "E = mc2")
        ex = extractors.extract_pdf(str(path), None)
        self.assertIn("mc2", ex.text)
        self.assertTrue(ex.needs_ocr)

    def test_real_english_formula_screenshot_and_scanned_pdf_search(self):
        engine = ocr._load_tesseract()
        face = font("eng")
        if not engine or not face:
            self.skipTest("English Tesseract and Latin font required")
        img = screenshot("Trigonometry formula sheet\nsin x = opposite / hypotenuse\nPractice revision notes", face)
        img.save(self.root / "screenshot.png")
        img.save(self.root / "scan.pdf", "PDF", resolution=150)
        with db.connect() as conn:
            sync_folder(conn, scan_folder(self.root))
        self.assertEqual(worker.process_pending(engine=engine)["done"], 2)
        with db.connect() as conn:
            results = search.run_search(conn, "trigonometry ")
            self.assertEqual(results["total"], 2)
            for path in self.root.iterdir():
                row = db.find_file(conn, str(path))
                content = db.get_content(conn, row["id"], 10000)
                print(f"Real OCR {path.name}: {content['text']!r}")
                self.assertIn("sin", content["text"].lower())

    def test_real_hindi_and_mixed_screenshot(self):
        with patch.dict(os.environ, {"OCR_LANG": "hin+eng"}):
            engine = ocr._load_tesseract()
        face = font("hin")
        if not engine or not face:
            self.skipTest("Hindi and English Tesseract data and Devanagari font required")
        img = screenshot("गणित सूत्र\nपरीक्षा की तैयारी", face)
        ImageDraw.Draw(img).text((40, 250), "Math revision", font=font("eng"), fill="black")
        path = self.root / "mixed.png"
        img.save(path)
        ex = extractors.extract_image(str(path), engine)
        print(f"Real Hindi OCR: {ex.text!r}")
        self.assertIn("गणित", ex.text)
        self.assertIn("revision", ex.text.lower())

    def test_mixed_script_text_search(self):
        (self.root / "notes.txt").write_text("गणित सूत्र revision formula", encoding="utf-8")
        with db.connect() as conn:
            sync_folder(conn, scan_folder(self.root))
        worker.process_pending(engine=None)
        with db.connect() as conn:
            self.assertEqual(search.run_search(conn, "गणित revision ")["total"], 1)
