"""OCR engines, loaded lazily. Order: RapidOCR (pip only), then Tesseract.

Set OCR_ENGINE=rapidocr or OCR_ENGINE=tesseract to force one.
Set TESSERACT_CMD to the tesseract.exe path if it is not on PATH.
Set OCR_LANG (default "eng") to change the Tesseract language.
"""
from __future__ import annotations

import io
import logging
import os
import shutil
import threading
import subprocess
from typing import Callable

log = logging.getLogger("universal_search")

WINDOWS_TESSERACT_PATHS = (
    r"C:\Program Files\Tesseract-OCR\tesseract.exe",
    r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
)

HINT = (
    "No OCR engine found. Images and scanned PDFs are waiting until you install one: "
    "run pip install -r requirements-ocr.txt, or install Tesseract OCR."
)


class Engine:
    def __init__(self, name: str, read: Callable):
        self.name = name
        self._read = read

    def read(self, img) -> str:
        """`img` is an RGB PIL image. Returns the recognised text."""
        return self._read(img) or ""


def _start_rapidocr(RapidOCR):
    """Start RapidOCR. OCR_RAPIDOCR_LANG (for example devanagari for Hindi) is optional and experimental:
    if that language cannot be loaded, the default (English/Chinese) engine is used instead."""
    lang = os.environ.get("OCR_RAPIDOCR_LANG", "").strip().lower()
    if lang:
        try:
            from rapidocr import LangDet, LangRec

            return RapidOCR(params={"Det.lang_type": LangDet.MULTI, "Rec.lang_type": LangRec(lang)})
        except Exception:
            log.warning("RapidOCR language %r could not be loaded; using the default languages", lang)
    return RapidOCR()


def _load_rapidocr() -> Engine | None:
    try:
        import numpy as np

        try:
            from rapidocr_onnxruntime import RapidOCR  # classic package

            engine = RapidOCR()

            def read(img):
                result, _ = engine(np.array(img))
                return "\n".join(item[1] for item in result) if result else ""

        except ImportError:
            from rapidocr import RapidOCR  # newer package

            engine = _start_rapidocr(RapidOCR)

            def read(img):
                out = engine(np.array(img))
                txts = getattr(out, "txts", None)
                return "\n".join(txts) if txts else ""

        return Engine("rapidocr", read)
    except ImportError:
        return None
    except Exception:
        log.exception("RapidOCR is installed but failed to start")
        return None


def _load_tesseract() -> Engine | None:
    cmd = os.environ.get("TESSERACT_CMD") or shutil.which("tesseract")
    if not cmd:
        cmd = next((p for p in WINDOWS_TESSERACT_PATHS if os.path.isfile(p)), None)
    if not cmd:
        return None
    lang = os.environ.get("OCR_LANG", "eng")
    try:
        result = subprocess.run([cmd, "--list-langs"], capture_output=True, text=True,
                                timeout=15, check=True)
        installed = set(result.stdout.splitlines())
        if not set(lang.split("+")).issubset(installed):
            log.warning("Tesseract language data missing for %s", lang)
            return None
    except (OSError, subprocess.SubprocessError):
        log.exception("Tesseract found but could not be run")
        return None

    def read(img):
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        result = subprocess.run([cmd, "stdin", "stdout", "-l", lang],
                                input=buf.getvalue(), capture_output=True, timeout=180)
        if result.returncode:
            raise RuntimeError(result.stderr.decode("utf-8", "replace")[:500])
        return result.stdout.decode("utf-8", "replace")

    return Engine("tesseract", read)


_LOADERS = {"rapidocr": _load_rapidocr, "tesseract": _load_tesseract}
_lock = threading.Lock()
_loaded = False
_engine: Engine | None = None


def get_engine() -> Engine | None:
    """Return the OCR engine, or None if none is installed. Loaded once."""
    global _loaded, _engine
    with _lock:
        if not _loaded:
            forced = os.environ.get("OCR_ENGINE", "").strip().lower()
            order = [forced] if forced in _LOADERS else list(_LOADERS)
            for name in order:
                _engine = _LOADERS[name]()
                if _engine:
                    break
            _loaded = True
        return _engine


def reset() -> None:
    """Forget the loaded engine (used by tests)."""
    global _loaded, _engine
    with _lock:
        _loaded, _engine = False, None


def status() -> dict:
    engine = get_engine()
    return {"available": engine is not None, "engine": engine.name if engine else None, "hint": None if engine else HINT}
