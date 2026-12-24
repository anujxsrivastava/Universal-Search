import asyncio
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import httpx
from app import main
from app.scanner import scan_folder, safe_indexed_path


class SecurityTests(unittest.TestCase):
    def test_cross_origin_and_csrf(self):
        async def run():
            with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {
                "UNIVERSAL_SEARCH_DB": str(Path(tmp) / "index.db")
            }):
                transport = httpx.ASGITransport(app=main.app)
                async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as c:
                    self.assertEqual((await c.get("/")).status_code, 200)
                    self.assertEqual((await c.get("/api/roots", headers={"Host": "evil.example"})).status_code, 403)
                    self.assertEqual((await c.post("/api/index/reset", headers={"Origin": "https://evil.example"})).status_code, 403)
                    self.assertEqual((await c.post("/api/index/reset")).status_code, 403)
                    self.assertEqual((await c.get("/api/roots", headers={"Sec-Fetch-Site": "cross-site"})).status_code, 403)
                    resp = await c.post("/api/settings/watch?enabled=true", headers={"X-Universal-Search": "1"})
                    self.assertEqual(resp.status_code, 200)
                    self.assertEqual(resp.headers["cache-control"], "no-store")
        asyncio.run(run())

    def test_links_do_not_escape_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "root"
            root.mkdir()
            outside = Path(tmp) / "private.txt"
            outside.write_text("outside")
            try:
                (root / "link.txt").symlink_to(outside)
            except OSError:
                self.skipTest("Symlink creation unavailable on this runner")
            self.assertFalse(scan_folder(root).files)
            self.assertFalse(safe_indexed_path(root / "link.txt"))
