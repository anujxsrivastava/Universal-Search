"""Text extraction for each supported file type. Never modifies the original file."""
from __future__ import annotations

import codecs
import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass

from PIL import Image, ImageOps, UnidentifiedImageError

MAX_TEXT_CHARS = 2_000_000       # cap on stored text per file
MAX_TEXT_FILE_BYTES = 20_000_000  # largest .txt/.md read
MAX_PDF_PAGES = 500
MAX_OCR_PAGES = 50               # scanned PDF pages OCR'd per file
MIN_PAGE_TEXT = 20               # fewer characters than this = page has no usable text layer
OCR_RENDER_SCALE = 3.0           # PDF render scale for OCR (72 dpi x 3)
MAX_OCR_SIDE = 4000              # larger images are scaled down before OCR

W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
S = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"


class Skipped(Exception):
    """File type we deliberately do not process (not an error)."""


class Unreadable(Skipped, ValueError):
    """The file is not valid for its type (a 27-byte fake PDF, a corrupt image, a protected Office file).
    Retrying cannot help, so it is reported as skipped with the reason, not as a failure."""


@dataclass
class Extraction:
    text: str
    method: str                  # text | docx | pdf-text | pdf-ocr | pdf-mixed | ocr
    engine: str | None = None
    pages: int | None = None
    note: str | None = None
    needs_ocr: bool = False      # OCR was required but no engine is installed


def _clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    return text[:MAX_TEXT_CHARS]


def read_text_file(path: str) -> str:
    with open(path, "rb") as f:
        data = f.read(MAX_TEXT_FILE_BYTES + 1)
    if len(data) > MAX_TEXT_FILE_BYTES:
        data = data[: max(data.rfind(b"\n", 0, MAX_TEXT_FILE_BYTES), 0) or MAX_TEXT_FILE_BYTES]
    if data.startswith(codecs.BOM_UTF8):
        return data[3:].decode("utf-8", "replace")
    if data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        return data.decode("cp1252", "replace")


def _open_zip(path: str) -> zipfile.ZipFile:
    try:
        return zipfile.ZipFile(path)
    except zipfile.BadZipFile:
        raise Unreadable("not a readable Office file (it may be password-protected, corrupt or a temporary file)") from None


def _read_xml(z: zipfile.ZipFile, name: str):
    info = z.getinfo(name)
    if info.file_size > 100_000_000:
        raise ValueError(f"{name} is unreasonably large")
    return ET.fromstring(z.read(info))


def _number_key(name: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", name)]  # slide2 before slide10


def extract_xlsx(path: str) -> str:
    """All cell text and numbers from every sheet, one row per line."""
    with _open_zip(path) as z:
        names = z.namelist()
        shared: list[str] = []
        if "xl/sharedStrings.xml" in names:
            for si in _read_xml(z, "xl/sharedStrings.xml").iter(S + "si"):
                shared.append("".join(t.text or "" for t in si.iter(S + "t")))
        sheets = sorted((n for n in names if re.fullmatch(r"xl/worksheets/sheet\d+\.xml", n)), key=_number_key)
        lines = []
        for name in sheets:
            for row in _read_xml(z, name).iter(S + "row"):
                cells = []
                for c in row.iter(S + "c"):
                    kind, v = c.get("t"), c.find(S + "v")
                    if kind == "s" and v is not None and (v.text or "").strip().isdigit():
                        i = int(v.text)
                        cells.append(shared[i] if i < len(shared) else "")
                    elif kind == "inlineStr":
                        cells.append("".join(t.text or "" for t in c.iter(S + "t")))
                    elif v is not None and v.text:
                        cells.append(v.text)
                line = "\t".join(x for x in cells if x)
                if line.strip():
                    lines.append(line)
    return "\n".join(lines)


def extract_pptx(path: str) -> str:
    """Text from every slide, followed by the speaker notes."""
    with _open_zip(path) as z:
        names = z.namelist()
        slides = sorted((n for n in names if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)), key=_number_key)
        notes = sorted((n for n in names if re.fullmatch(r"ppt/notesSlides/notesSlide\d+\.xml", n)), key=_number_key)
        lines = []
        for name in slides + notes:
            for p in _read_xml(z, name).iter(A + "p"):
                text = "".join(t.text or "" for t in p.iter(A + "t"))
                if text.strip():
                    lines.append(text)
    return "\n".join(lines)


_heic_ready: bool | None = None


def heic_supported() -> bool:
    """True when the optional pillow-heif package is installed (it teaches Pillow to open HEIC photos)."""
    global _heic_ready
    if _heic_ready is None:
        try:
            import pillow_heif

            pillow_heif.register_heif_opener()
            _heic_ready = True
        except Exception:
            _heic_ready = False
    return _heic_ready


def extract_docx(path: str) -> str:
    with _open_zip(path) as z:
        root = _read_xml(z, "word/document.xml")
    lines = []
    for p in root.iter(W + "p"):
        buf = []
        for el in p.iter():
            if el.tag == W + "t" and el.text:
                buf.append(el.text)
            elif el.tag == W + "tab":
                buf.append("\t")
            elif el.tag in (W + "br", W + "cr"):
                buf.append("\n")
        line = "".join(buf)
        if line.strip():
            lines.append(line)
    return "\n".join(lines)


def _prepare_image(img: Image.Image) -> Image.Image:
    img = ImageOps.exif_transpose(img)
    if img.mode in ("RGBA", "LA") or (img.mode == "P" and "transparency" in img.info):
        rgba = img.convert("RGBA")
        background = Image.new("RGB", rgba.size, "white")
        background.paste(rgba, mask=rgba.split()[3])
        img = background
    elif img.mode != "RGB":
        img = img.convert("RGB")
    if max(img.size) > MAX_OCR_SIDE:
        img.thumbnail((MAX_OCR_SIDE, MAX_OCR_SIDE))
    return img


def extract_image(path: str, engine) -> Extraction:
    if engine is None:
        return Extraction("", "ocr", needs_ocr=True)
    try:
        opened = Image.open(path)
    except UnidentifiedImageError:
        raise Unreadable("not a readable image (empty, corrupt or not really an image)") from None
    with opened as img:
        text = engine.read(_prepare_image(img))
    return Extraction(_clean(text), "ocr", engine=engine.name)


def extract_pdf(path: str, engine) -> Extraction:
    try:
        import pypdfium2 as pdfium
    except ImportError as e:
        raise RuntimeError(
            "pypdfium2 is not installed. Run: pip install -r requirements.txt (inside the .venv)"
        ) from e

    try:
        pdf = pdfium.PdfDocument(path)
    except pdfium.PdfiumError as e:
        raise Unreadable(f"PDF could not be opened (corrupt, fake or password-protected): {e}") from None
    try:
        total = len(pdf)
        parts: list[str] = []
        text_pages = ocr_pages = missing_pages = 0
        note = None
        for i in range(min(total, MAX_PDF_PAGES)):
            page = pdf[i]
            try:
                textpage = page.get_textpage()
                try:
                    txt = textpage.get_text_range() or ""
                finally:
                    textpage.close()
                if len(txt.strip()) >= MIN_PAGE_TEXT:
                    parts.append(txt)
                    text_pages += 1
                elif engine is None:
                    if txt.strip():
                        parts.append(txt)
                        text_pages += 1
                    missing_pages += 1
                elif ocr_pages >= MAX_OCR_PAGES:
                    note = f"OCR limited to the first {MAX_OCR_PAGES} scanned pages"
                else:
                    img = page.render(scale=OCR_RENDER_SCALE).to_pil()
                    recognised = engine.read(_prepare_image(img))
                    parts.append(recognised if recognised.strip() else txt)
                    ocr_pages += 1
            finally:
                page.close()
        if total > MAX_PDF_PAGES:
            note = f"Only the first {MAX_PDF_PAGES} of {total} pages were read"
        needs_ocr = engine is None and missing_pages > 0
        if engine is None and missing_pages > 0 and text_pages > 0:
            note = f"{missing_pages} page(s) have no text layer; install an OCR engine to read them"
        method = "pdf-text" if ocr_pages == 0 else ("pdf-ocr" if text_pages == 0 else "pdf-mixed")
        return Extraction(
            _clean("\n\n".join(parts)), method,
            engine=engine.name if ocr_pages else None, pages=total, note=note, needs_ocr=needs_ocr,
        )
    finally:
        pdf.close()


def extract(path: str, ftype: str, ext: str, engine) -> Extraction:
    """Dispatch on file type. `engine` is an ocr.Engine or None."""
    ext = ext.lower()
    if ext in (".txt", ".md"):
        return Extraction(_clean(read_text_file(path)), "text")
    if ext == ".docx":
        return Extraction(_clean(extract_docx(path)), "docx")
    if ext == ".xlsx":
        return Extraction(_clean(extract_xlsx(path)), "xlsx")
    if ext == ".pptx":
        return Extraction(_clean(extract_pptx(path)), "pptx")
    if ext == ".pdf":
        return extract_pdf(path, engine)
    if ftype == "image":
        if ext in (".heic", ".heif") and not heic_supported():
            raise Skipped("HEIC images need an extra package: pip install pillow-heif")
        return extract_image(path, engine)
    raise Skipped("unsupported file type")
