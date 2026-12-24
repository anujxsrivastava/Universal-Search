"""Real multilingual E5 evaluation against original synthetic documents."""
import json
import os
import socket
import tempfile
import threading
import zipfile
from pathlib import Path
from unittest.mock import patch

from app import db, document_semantic, e5, worker
from app.indexer import sync_folder
from app.scanner import scan_folder


def make_pdf(path, text):
    stream = f"BT /F1 18 Tf 30 700 Td ({text}) Tj ET".encode("ascii")
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>",
            b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, obj in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + obj + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    path.write_bytes(out)


def main():
    with patch.object(socket.socket, "connect", side_effect=RuntimeError("offline evaluation")), \
         patch.object(socket, "create_connection", side_effect=RuntimeError("offline evaluation")):
        encoder = e5.get_embedder()
        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"UNIVERSAL_SEARCH_DB": str(Path(tmp) / "index.db")}):
            root = Path(tmp) / "files"
            root.mkdir()
            make_pdf(root / "invoice.pdf", "Amount due to supplier for vehicle replacement parts")
            with zipfile.ZipFile(root / "trip.docx", "w") as z:
                z.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body><w:p><w:r><w:t>Jaipur train reservation ticket and journey details</w:t></w:r></w:p></w:body></w:document>')
            texts = {"exam.txt": "गणित की परीक्षा के लिए त्रिकोणमिति और बीजगणित का अभ्यास",
                     "meeting.txt": "The team discussed the next software release and deadlines",
                     "receipt.txt": "Grocery store purchase of vegetables and milk",
                     "medical.txt": "Routine dental cleaning appointment next Tuesday"}
            for name, text in texts.items():
                (root / name).write_text(text, encoding="utf-8")
            with db.connect() as conn:
                sync_folder(conn, scan_folder(root))
            assert worker.process_pending(engine=None)["done"] == 6
            document_semantic.embed_pending(threading.Event(), encoder)
            queries = [
                ("supplier payment bill", "invoice.pdf"),
                ("रेल यात्रा की बुकिंग", "trip.docx"),
                ("Math exam preparation", "exam.txt"),
                ("software team meeting notes", "meeting.txt"),
                ("दाँत की सफाई का समय", "medical.txt"),
                ("सब्जियों की खरीदारी", "receipt.txt"),
            ]
            results = []
            with db.connect() as conn:
                assert conn.execute("SELECT count(*) FROM document_vectors WHERE vectors IS NOT NULL").fetchone()[0] == 6
                for query, expected in queries:
                    hits = document_semantic.query_hits(conn, query, encoder)
                    matches = [dict(conn.execute("SELECT name FROM files WHERE id=?", (fid,)).fetchone(), score=score)
                               for fid, score in hits]
                    results.append({"query": query, "expected": expected, "matches": matches,
                                    "top1_correct": bool(matches and matches[0]["name"] == expected)})
            report = {"model": encoder.model_id, "queries": results,
                      "top1_correct": sum(r["top1_correct"] for r in results), "total": len(results)}
    print(json.dumps(report, ensure_ascii=False, indent=2))
    Path("document-results.json").write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
