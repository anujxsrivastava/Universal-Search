import importlib.util
import tempfile
import threading
import time
import unittest
from pathlib import Path

from app.monitor import Monitor


class MonitoringTests(unittest.TestCase):
    @unittest.skipUnless(importlib.util.find_spec("watchdog"), "optional watchdog not installed")
    def test_supported_file_change_triggers_rescan(self):
        with tempfile.TemporaryDirectory() as tmp:
            called = threading.Event()
            monitor = Monitor(lambda: [tmp], called.set, lambda: True, debounce=0.1)
            self.assertTrue(monitor.start())
            try:
                # Repeat an actual supported file edit until the watcher is registered.
                path = Path(tmp) / "note.txt"
                deadline = time.monotonic() + 10
                while not called.wait(0.1) and time.monotonic() < deadline:
                    path.write_text(str(time.monotonic()), encoding="utf-8")
                self.assertTrue(called.is_set(), "No file change event triggered rescan")
            finally:
                monitor.stop()
