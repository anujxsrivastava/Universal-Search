"""Coarse guardrail, not a hardware-independent performance SLA."""
import os
import unittest
from unittest.mock import patch

from tools.benchmark import benchmark


class PerformanceTests(unittest.TestCase):
    def test_1000_text_files(self):
        with patch.dict(os.environ):
            result = benchmark(1000)
        self.assertLess(result["scan_seconds"] + result["extraction_seconds"], 60)
        self.assertLess(result["search_p95_ms"], 1000)
