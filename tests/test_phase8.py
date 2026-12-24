import os
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
from app import db, duplicates, document_semantic, search, worker
from app.indexer import sync_folder
from app.scanner import scan_folder


class Encoder:
    model_id = "test-text-encoder"
    def embed_text(self, text):
        return np.array([1, 0] if "physics" in text or "motion" in text else [0, 1], dtype=np.float32)


class SearchImprovements(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name) / "files"
        self.root.mkdir()
        env = patch.dict(os.environ, {"UNIVERSAL_SEARCH_DB": str(Path(tmp.name) / "index.db")})
        env.start()
        self.addCleanup(env.stop)
        (self.root / "first.txt").write_text("physics acceleration and motion", encoding="utf-8")
        (self.root / "second.txt").write_text("physics acceleration and motion", encoding="utf-8")
        (self.root / "third.txt").write_text("vegetable recipes", encoding="utf-8")
        self.index()

    def index(self):
        with db.connect() as conn:
            sync_folder(conn, scan_folder(self.root))
        worker.process_pending(engine=None)

    def test_duplicate_invalidation_and_delete(self):
        with db.connect() as conn:
            duplicates.backfill(conn)
            self.assertEqual(len(duplicates.groups(conn)[0]["files"]), 2)
        (self.root / "second.txt").write_text("different")
        self.index()
        with db.connect() as conn:
            duplicates.backfill(conn)
            self.assertEqual(duplicates.groups(conn), [])

    def test_typo_fallback_keeps_filters(self):
        with db.connect() as conn:
            result = search.fuzzy_search(conn, "physcis", type="document")
            self.assertEqual(result["total"], 2)
            self.assertEqual(result["corrected_query"], "physics")
            self.assertEqual(search.fuzzy_search(conn, "physcis", type="pdf")["total"], 0)

    def test_natural_language_and_bilingual_fallback(self):
        (self.root / "formula.txt").write_text("math formula revision", encoding="utf-8")
        self.index()
        with db.connect() as conn:
            self.assertEqual(search.natural_fallback(conn, "find documents about physics")["total"], 2)
            self.assertEqual(search.natural_fallback(conn, "गणित formula")["total"], 1)

    def test_document_embeddings_and_invalidation_with_test_encoder(self):
        encoder = Encoder()
        document_semantic.embed_pending(threading.Event(), encoder)
        with db.connect() as conn:
            hits = document_semantic.query_hits(conn, "motion", encoder)
            self.assertEqual(len(hits), 2)
            fid = db.find_file(conn, str(self.root / "second.txt"))["id"]
        (self.root / "second.txt").write_text("vegetable recipes")
        self.index()
        with db.connect() as conn:
            self.assertNotIn(fid, dict(document_semantic.query_hits(conn, "motion", encoder)))
