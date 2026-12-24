"""Local file scanner: discovers supported files and reads basic metadata."""
from __future__ import annotations

import os
import stat
from dataclasses import dataclass, field, asdict
from datetime import datetime
from pathlib import Path

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".gif", ".tiff", ".heic", ".heif"}
PDF_EXT = {".pdf"}
DOC_EXT = {".txt", ".md", ".docx", ".xlsx", ".pptx"}

SUPPORTED = IMAGE_EXT | PDF_EXT | DOC_EXT

# Folders that hold program files, not personal files. Indexing them wastes hours of OCR.
SKIP_DIRS = {
    "node_modules", "__pycache__", "site-packages", "venv", ".venv",
    "$recycle.bin", "system volume information",
}


def is_link_or_reparse(path):
    """Do not follow symlinks or Windows junctions/reparse points."""
    try:
        info = os.lstat(path)
        return stat.S_ISLNK(info.st_mode) or bool(
            getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400)
        )
    except OSError:
        return True


def safe_indexed_path(path):
    p = Path(path)
    return p.is_file() and not any(is_link_or_reparse(part) for part in (p, *p.parents))


def file_type(ext: str) -> str:
    ext = ext.lower()
    if ext in IMAGE_EXT:
        return "image"
    if ext in PDF_EXT:
        return "pdf"
    return "document"


def path_key(p: str | Path) -> str:
    """Canonical form used to compare paths (case-insensitive on Windows)."""
    return os.path.normcase(os.path.abspath(str(p)))


@dataclass
class FileInfo:
    path: str
    name: str
    ext: str
    type: str
    size: int
    mtime_ns: int
    modified: str  # ISO 8601

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class ScanResult:
    root: str
    files: list[FileInfo] = field(default_factory=list)
    # Folders the scan could not read. Files under them must NOT be treated as deleted.
    failed_dirs: list[str] = field(default_factory=list)


def split_exclude(exclude) -> tuple[set[str], tuple[str, ...]]:
    """Skip rules: a plain name (node_modules) matches any folder with that name; a path matches that folder."""
    names: set[str] = set()
    prefixes: list[str] = []
    for entry in exclude or ():
        entry = entry.strip()
        if not entry:
            continue
        if any(c in entry for c in "\\/:"):
            prefixes.append(path_key(entry).rstrip(os.sep) + os.sep)
        else:
            names.add(entry.lower())
    return names, tuple(prefixes)


def scan_folder(root: str | Path, exclude=()) -> ScanResult:
    """Recursively scan `root` and return supported files. Never modifies files.

    Skipped: hidden folders, virtual environments, program folders, folders in `exclude`,
    Office temporary files (~$...) and empty files (they hold nothing to index).
    """
    root = Path(root).expanduser().resolve()
    if not root.is_dir():
        raise NotADirectoryError(f"Not a folder: {root}")

    result = ScanResult(root=str(root))
    skip_names, skip_paths = split_exclude(exclude)
    if any(part.lower() in skip_names for part in root.parts) or (path_key(root) + os.sep).startswith(skip_paths):
        return result  # the scanned folder itself is covered by a skip rule

    def on_error(err: OSError) -> None:
        if err.filename:
            result.failed_dirs.append(str(err.filename))

    for dirpath, dirnames, filenames in os.walk(root, onerror=on_error):
        # a folder with pyvenv.cfg is a Python virtual environment: skip all of it
        if "pyvenv.cfg" in filenames:
            dirnames[:] = []
            continue
        # skip hidden folders and known program/junk folders
        dirnames[:] = [
            d for d in dirnames
            if not d.startswith(".")
            and d.lower() not in SKIP_DIRS
            and d.lower() not in skip_names
            and not is_link_or_reparse(Path(dirpath) / d)
            and not (path_key(os.path.join(dirpath, d)) + os.sep).startswith(skip_paths)
        ]
        for fname in filenames:
            ext = Path(fname).suffix.lower()
            if ext not in SUPPORTED or fname.startswith("~$"):
                continue
            full = Path(dirpath) / fname
            try:
                if is_link_or_reparse(full):
                    continue
                st = full.stat()
                if not stat.S_ISREG(st.st_mode):
                    continue
            except OSError:
                continue  # unreadable or deleted mid-scan
            if st.st_size == 0:
                continue  # an empty file has nothing to index
            result.files.append(
                FileInfo(
                    path=str(full),
                    name=fname,
                    ext=ext,
                    type=file_type(ext),
                    size=st.st_size,
                    mtime_ns=st.st_mtime_ns,
                    modified=datetime.fromtimestamp(st.st_mtime).isoformat(timespec="seconds"),
                )
            )
    result.files.sort(key=lambda f: f.modified, reverse=True)
    return result
