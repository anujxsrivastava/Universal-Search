"""Folder scope, skip rules, Office files, automatic rescan, HEIC and OCR-language switches."""
import enum
import importlib.util
import os
import sys
import tempfile
import threading
import time
import types
import unittest
import zipfile
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from PIL import Image  # noqa: E402

from app import db, extractors, ocr, scanner  # noqa: E402
from app.autoscan import AutoScanner  # noqa: E402
from app.indexer import forget_excluded, sync_folder  # noqa: E402
from app.search import run_hybrid_search, run_search  # noqa: E402

HAVE_NUMPY = importlib.util.find_spec("numpy") is not None
HAVE_FASTAPI = importlib.util.find_spec("fastapi") is not None
if HAVE_NUMPY:
    import numpy  # noqa: F401  (import it before any test patches sys.modules, which would otherwise un-import it)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.base = Path(self.tmp.name)
        self.root = self.base / "files"
        self.root.mkdir()
        os.environ["UNIVERSAL_SEARCH_DB"] = str(self.base / "index.db")

    def write(self, rel, text="hello world", root=None):
        p = (root or self.root) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        return p

    def scan(self, folder=None, exclude=()):
        with db.connect() as conn:
            return sync_folder(conn, scanner.scan_folder(folder or self.root, exclude))

    def names(self, folder=None, q="", **kw):
        with db.connect() as conn:
            return sorted(r["name"] for r in run_search(conn, q, limit=100, folder=folder, **kw)["results"])


class SkipRuleTests(Base):
    def test_office_temp_files_and_empty_files_are_not_indexed(self):
        self.write("~$report.docx", "lock file")
        self.write("empty.pdf", "")
        self.write("real.txt", "content")
        self.assertEqual([f.name for f in scanner.scan_folder(self.root).files], ["real.txt"])

    def test_skip_by_folder_name_matches_any_depth_but_not_look_alikes(self):
        self.write("keep/a.txt")
        self.write("node_modules_not/b.txt")
        self.write("deep/er/Cache/c.txt")
        names = {f.name for f in scanner.scan_folder(self.root, ["cache", "node_modules"]).files}
        self.assertEqual(names, {"a.txt", "b.txt"})

    def test_skip_by_full_path_only_skips_that_folder(self):
        self.write("project/data/x.txt")
        self.write("project/src/y.txt")
        self.write("other/data/z.txt")
        names = {f.name for f in scanner.scan_folder(self.root, [str(self.root / "project" / "data")]).files}
        self.assertEqual(names, {"y.txt", "z.txt"})

    def test_new_skip_rule_removes_what_is_already_indexed(self):
        self.write("keep/a.txt")
        self.write("proj/media/b.txt")
        self.write("proj/media_old/c.txt")
        self.scan()
        with db.connect() as conn:
            self.assertEqual(forget_excluded(conn, "media"), 1)  # a folder named exactly "media"
        self.assertEqual(self.names(), ["a.txt", "c.txt"])
        with db.connect() as conn:
            self.assertEqual(forget_excluded(conn, str(self.root / "proj")), 1)
        self.assertEqual(self.names(), ["a.txt"])
        self.assertTrue((self.root / "proj" / "media_old" / "c.txt").exists())  # never touches the disk

    def test_a_rule_matching_the_scanned_folder_itself_excludes_it_consistently(self):
        self.write("a.txt")
        self.scan()
        with db.connect() as conn:
            forget_excluded(conn, "files")  # the scanned folder happens to be called "files"
        self.assertEqual(self.names(), [])
        self.assertEqual(self.scan(exclude=["files"])["count"], 0)  # a rescan does not bring it back
        self.assertEqual(self.names(), [])

    def test_rescan_with_the_rule_keeps_the_files_out(self):
        self.write("a.txt")
        self.write("skipme/b.txt")
        self.assertEqual(self.scan(exclude=["skipme"])["count"], 1)
        self.assertEqual(self.scan(exclude=["skipme"])["unchanged"], 1)

    def test_settings_roundtrip_and_defaults(self):
        with db.connect() as conn:
            self.assertEqual(db.get_setting(conn, "exclude", []), [])
            db.set_setting(conn, "exclude", ["node_modules", "D:\\x y"])
            db.set_setting(conn, "exclude", ["node_modules"])
            self.assertEqual(db.get_setting(conn, "exclude"), ["node_modules"])


class FolderScopeTests(Base):
    def setUp(self):
        super().setUp()
        self.write("a1.txt", "budget alpha")
        self.write("sub/a2.txt", "budget beta")
        self.other = self.base / "files2"  # a look-alike folder name
        self.write("b1.txt", "budget gamma", root=self.other)
        self.scan()
        self.scan(self.other)
        from app.worker import process_pending

        process_pending(engine=None)  # read the file contents so keyword search can see them

    def test_browse_and_keyword_results_are_limited_to_the_folder(self):
        self.assertEqual(self.names(), ["a1.txt", "a2.txt", "b1.txt"])
        self.assertEqual(self.names(folder=str(self.root)), ["a1.txt", "a2.txt"])
        self.assertEqual(self.names(folder=str(self.other)), ["b1.txt"])
        self.assertEqual(self.names(folder=str(self.root / "sub")), ["a2.txt"])
        self.assertEqual(self.names(q="budget", folder=str(self.root)), ["a1.txt", "a2.txt"])

    def test_total_counts_only_the_folder(self):
        with db.connect() as conn:
            self.assertEqual(run_search(conn, "", folder=str(self.root))["total"], 2)

    def test_scope_combines_with_other_filters(self):
        self.assertEqual(self.names(folder=str(self.root), type="image"), [])

    @unittest.skipUnless(HAVE_NUMPY, "numpy is not installed")
    def test_meaning_matches_are_limited_to_the_folder_too(self):
        Image.new("RGB", (20, 20), (255, 0, 0)).save(self.root / "red_in.png")
        Image.new("RGB", (20, 20), (255, 0, 0)).save(self.other / "red_out.png")
        self.scan()
        self.scan(self.other)
        with db.connect() as conn:
            ids = {r["name"]: r["id"] for r in conn.execute("SELECT id, name FROM files")}
            hits = [(ids["red_in.png"], 0.9), (ids["red_out.png"], 0.8)]
            res = run_hybrid_search(conn, "red", hits, "semantic", folder=str(self.root))
        self.assertEqual([r["name"] for r in res["results"]], ["red_in.png"])


class OfficeFileTests(Base):
    def make(self, name, files):
        p = self.root / name
        with zipfile.ZipFile(p, "w") as z:
            for n, data in files.items():
                z.writestr(n, data)
        return str(p)

    SHEET = 'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"'
    PML = ('xmlns:p="http://schemas.openxmlformats.org/presentationml/2006/main" '
           'xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"')

    def slide(self, *paragraphs):
        body = "".join(f"<a:p><a:r><a:t>{t}</a:t></a:r></a:p>" for t in paragraphs)
        return f"<p:sld {self.PML}><p:cSld><p:spTree><p:sp><p:txBody>{body}</p:txBody></p:sp></p:spTree></p:cSld></p:sld>"

    def test_xlsx_text_numbers_inline_strings_and_sheet_order(self):
        path = self.make("book.xlsx", {
            "xl/sharedStrings.xml": f"<sst {self.SHEET}><si><t>Salary</t></si><si><r><t>Rent </t></r><r><t>paid</t></r></si></sst>",
            "xl/worksheets/sheet2.xml": f'<worksheet {self.SHEET}><sheetData><row><c t="s"><v>0</v></c><c><v>45000</v></c></row></sheetData></worksheet>',
            "xl/worksheets/sheet10.xml": f'<worksheet {self.SHEET}><sheetData><row><c t="s"><v>1</v></c><c t="inlineStr"><is><t>note here</t></is></c></row></sheetData></worksheet>',
        })
        ex = extractors.extract(path, "document", ".xlsx", None)
        self.assertEqual((ex.text, ex.method), ("Salary\t45000\nRent paid\tnote here", "xlsx"))  # sheet2 before sheet10

    def test_pptx_slides_in_order_then_notes(self):
        path = self.make("deck.pptx", {
            "ppt/slides/slide10.xml": self.slide("Closing remarks"),
            "ppt/slides/slide2.xml": self.slide("Quarterly plan", "Hiring"),
            "ppt/notesSlides/notesSlide2.xml": self.slide("Say hello first"),
        })
        ex = extractors.extract(path, "document", ".pptx", None)
        self.assertEqual(ex.text, "Quarterly plan\nHiring\nClosing remarks\nSay hello first")

    def test_a_broken_or_protected_office_file_gets_a_clear_message(self):
        bad = self.write("locked.xlsx", "this is not a zip file")
        with self.assertRaisesRegex(ValueError, "password-protected"):
            extractors.extract(str(bad), "document", ".xlsx", None)

    def test_office_files_are_scanned_and_found_by_their_content(self):
        self.make("book.xlsx", {"xl/worksheets/sheet1.xml": f'<worksheet {self.SHEET}><sheetData><row><c t="inlineStr"><is><t>invoice 4471</t></is></c></row></sheetData></worksheet>'})
        self.scan()
        from app.worker import process_pending

        process_pending(engine=None)
        self.assertEqual(self.names(q="invoice 4471"), ["book.xlsx"])
        self.assertEqual(self.names(type="document"), ["book.xlsx"])


class AutoScanTests(unittest.TestCase):
    def test_runs_repeatedly_while_enabled(self):
        calls = []
        scanner_ = AutoScanner(run=lambda: calls.append(1), load=lambda: (True, 0.05), tick=0.01)
        scanner_.start()
        time.sleep(0.5)
        scanner_.stop()
        self.assertGreaterEqual(len(calls), 2)
        self.assertIsNotNone(scanner_.status()["last_run"])

    def test_does_nothing_while_disabled_and_follows_setting_changes(self):
        calls, state = [], {"on": False}
        scanner_ = AutoScanner(run=lambda: calls.append(1), load=lambda: (state["on"], 0.05), tick=0.01)
        scanner_.start()
        time.sleep(0.3)
        self.assertEqual(calls, [])
        state["on"] = True
        time.sleep(0.4)
        scanner_.stop()
        self.assertGreaterEqual(len(calls), 1)

    def test_a_failing_rescan_is_recorded_and_the_loop_keeps_going(self):
        n = []

        def run():
            n.append(1)
            raise RuntimeError("drive vanished")

        scanner_ = AutoScanner(run=run, load=lambda: (True, 0.05), tick=0.01)
        scanner_.start()
        time.sleep(0.5)
        scanner_.stop()
        self.assertGreaterEqual(len(n), 2)
        self.assertIn("drive vanished", scanner_.status()["last_error"])

    def test_stop_ends_the_thread(self):
        scanner_ = AutoScanner(run=lambda: None, load=lambda: (True, 999), tick=0.01)
        scanner_.start()
        scanner_.stop()
        scanner_._thread.join(2)
        self.assertFalse(scanner_._thread.is_alive())


class HeicAndOcrLanguageTests(unittest.TestCase):
    def test_heic_goes_down_the_normal_image_path_when_the_package_is_installed(self):
        class Engine:
            name = "fake"

            def read(self, img):
                return "text"

        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp) / "photo.heic"
            Image.new("RGB", (10, 10), "white").save(p, format="PNG")  # Pillow can open it without any HEIC package
            with mock.patch.object(extractors, "heic_supported", return_value=True):
                self.assertEqual(extractors.extract(str(p), "image", ".heic", Engine()).text, "text")
            with mock.patch.object(extractors, "heic_supported", return_value=False):
                with self.assertRaisesRegex(extractors.Skipped, "pip install pillow-heif"):
                    extractors.extract(str(p), "image", ".heic", Engine())

    def fake_rapidocr(self, fail_with_language=False):
        class LangRec(enum.Enum):
            CH = "ch"
            DEVANAGARI = "devanagari"

        class LangDet(enum.Enum):
            CH = "ch"
            MULTI = "multi"

        made = []

        class RapidOCR:
            def __init__(self, params=None):
                if params and fail_with_language:
                    raise RuntimeError("model for this language is not available")
                made.append(params)

            def __call__(self, arr):
                return types.SimpleNamespace(txts=("ok",))

        mod = types.ModuleType("rapidocr")
        mod.RapidOCR, mod.LangRec, mod.LangDet = RapidOCR, LangRec, LangDet
        return mod, made

    def start(self, mod, lang):
        env = {"OCR_RAPIDOCR_LANG": lang} if lang else {}
        with mock.patch.dict(sys.modules, {"rapidocr": mod, "rapidocr_onnxruntime": None}), \
                mock.patch.dict(os.environ, env):
            os.environ.pop("OCR_RAPIDOCR_LANG", None) if not lang else None
            return ocr._load_rapidocr()

    @unittest.skipUnless(HAVE_NUMPY, "numpy is not installed")
    def test_default_start_has_no_language_override(self):
        mod, made = self.fake_rapidocr()
        self.assertEqual(self.start(mod, "").name, "rapidocr")
        self.assertEqual(made, [None])

    @unittest.skipUnless(HAVE_NUMPY, "numpy is not installed")
    def test_hindi_setting_asks_for_the_devanagari_recogniser(self):
        mod, made = self.fake_rapidocr()
        self.assertEqual(self.start(mod, "devanagari").name, "rapidocr")
        self.assertEqual(made[0]["Rec.lang_type"], mod.LangRec.DEVANAGARI)
        self.assertEqual(made[0]["Det.lang_type"], mod.LangDet.MULTI)

    @unittest.skipUnless(HAVE_NUMPY, "numpy is not installed")
    def test_unavailable_language_falls_back_to_the_default_engine(self):
        mod, made = self.fake_rapidocr(fail_with_language=True)
        self.assertEqual(self.start(mod, "devanagari").name, "rapidocr")
        self.assertEqual(made, [None])
        mod2, made2 = self.fake_rapidocr()
        self.assertEqual(self.start(mod2, "klingon").name, "rapidocr")  # not a known language either
        self.assertEqual(made2, [None])


@unittest.skipUnless(HAVE_FASTAPI, "fastapi is not installed")
class ApiTests(Base):
    """Calls the real endpoint functions with every argument explicit, as FastAPI would."""

    def setUp(self):
        super().setUp()
        from app import main

        self.main = main
        # background workers must be finished before Windows can delete the temporary database
        self.addCleanup(main.semantic_worker.stop_and_wait, 20)
        self.addCleanup(main.worker.stop_and_wait, 20)
        self.write("a.txt", "alpha budget")
        self.other = self.base / "other"
        self.write("b.txt", "beta budget", root=self.other)
        self.main.api_scan(main.ScanRequest(folder=str(self.root)))
        self.main.api_scan(main.ScanRequest(folder=str(self.other)))
        self.main.worker.stop_and_wait(10)
        from app.worker import process_pending

        process_pending(engine=None)

    def search(self, q="", folder=None):
        return self.main.api_search(q=q, type=None, date_from=None, date_to=None, sort="relevance", limit=20,
                                    offset=0, status=None, mode="auto", folder=folder)

    def test_search_can_be_limited_to_one_folder(self):
        self.assertEqual({r["name"] for r in self.search()["results"]}, {"a.txt", "b.txt"})
        self.assertEqual([r["name"] for r in self.search(folder=str(self.root))["results"]], ["a.txt"])
        self.assertEqual([r["name"] for r in self.search("budget", folder=str(self.other))["results"]], ["b.txt"])

    def test_adding_a_skip_rule_removes_indexed_files_and_is_remembered(self):
        out = self.main.api_settings_exclude(self.main.ExcludeRequest(add="other"))
        self.assertEqual((out["exclude"], out["removed"]), (["other"], 1))
        self.assertEqual([r["name"] for r in self.search()["results"]], ["a.txt"])
        self.assertEqual(self.main.api_settings()["exclude"], ["other"])
        again = self.main.api_settings_exclude(self.main.ExcludeRequest(add="OTHER"))
        self.assertEqual(again["exclude"], ["other"])  # no duplicates, case-insensitive
        self.assertEqual(self.main.api_settings_exclude(self.main.ExcludeRequest(remove="other"))["exclude"], [])
        with self.assertRaises(self.main.HTTPException):
            self.main.api_settings_exclude(self.main.ExcludeRequest(add="   "))

    def test_rescan_uses_the_skip_rules(self):
        self.main.api_settings_exclude(self.main.ExcludeRequest(add="other"))
        self.write("new.txt", "fresh", root=self.other)
        self.main._rescan_all()
        self.assertEqual([r["name"] for r in self.search()["results"]], ["a.txt"])

    def test_autoscan_setting_is_validated_and_saved(self):
        self.assertTrue(self.main.api_settings()["autoscan"]["enabled"])  # on by default
        self.main.api_settings_autoscan(self.main.AutoScanRequest(enabled=False, minutes=30))
        auto = self.main.api_settings()["autoscan"]
        self.assertEqual((auto["enabled"], auto["minutes"]), (False, 30))
        self.assertEqual(self.main._autoscan_settings(), (False, 1800.0))
        with self.assertRaises(self.main.HTTPException):
            self.main.api_settings_autoscan(self.main.AutoScanRequest(enabled=True, minutes=0))

    def test_a_leftover_service_worker_from_another_app_removes_itself(self):
        r = self.main.sw_cleanup()
        body = r.body.decode() if isinstance(r.body, bytes) else r.body
        self.assertIn("registration.unregister()", body)
        self.assertIn("skipWaiting", body)
        self.assertEqual(r.media_type, "application/javascript")
        self.assertNotIn("fetch", body.replace("// Universal Search does not use", ""))  # never intercepts requests

    def test_status_polling_is_kept_out_of_the_log(self):
        import logging

        f = self.main._QuietStatusLogs()
        mk = lambda msg: logging.LogRecord("uvicorn.access", 20, "", 0, msg, (), None)
        self.assertFalse(f.filter(mk('127.0.0.1 - "GET /api/index/status HTTP/1.1" 200')))
        self.assertFalse(f.filter(mk('127.0.0.1 - "GET /api/semantic/status HTTP/1.1" 200')))
        self.assertTrue(f.filter(mk('127.0.0.1 - "GET /api/search?q=x HTTP/1.1" 200')))


if __name__ == "__main__":
    unittest.main()
