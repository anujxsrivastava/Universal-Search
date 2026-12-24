"""Exact duplicate detection, never deletes or modifies originals."""
import hashlib
import os
from collections import defaultdict
from .scanner import safe_indexed_path


def file_hash(path, expected_mtime):
    if not safe_indexed_path(path):
        return None
    stat = os.stat(path)
    if stat.st_mtime_ns != expected_mtime:
        return None
    with open(path, "rb") as source:
        digest = hashlib.file_digest(source, "sha256").hexdigest()
    after = os.stat(path)
    if (stat.st_mtime_ns, stat.st_size, stat.st_ino) != (after.st_mtime_ns, after.st_size, after.st_ino):
        return None
    return digest


def backfill(conn, stop=None):
    """Hash only files with size peers. Recheck file version before saving."""
    rows = conn.execute("""SELECT id,path,mtime_ns FROM files WHERE sha256 IS NULL AND
        size IN (SELECT size FROM files GROUP BY size HAVING count(*) > 1)""").fetchall()
    for row in rows:
        if stop and stop.is_set():
            break
        try:
            digest = file_hash(row["path"], row["mtime_ns"])
        except OSError:
            continue
        if digest:
            with conn:
                conn.execute("UPDATE files SET sha256=? WHERE id=? AND path=? AND mtime_ns=?",
                             (digest, row["id"], row["path"], row["mtime_ns"]))


def groups(conn):
    out = defaultdict(list)
    for row in conn.execute("""SELECT sha256, name, path, size FROM files WHERE sha256 IN
        (SELECT sha256 FROM files WHERE sha256 IS NOT NULL GROUP BY sha256 HAVING count(*) > 1)
        ORDER BY sha256,path"""):
        if os.path.isfile(row["path"]):
            out[row["sha256"]].append(dict(row))
    return [{"sha256": digest, "files": files} for digest, files in out.items() if len(files) > 1]
