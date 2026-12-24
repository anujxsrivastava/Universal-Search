"""Reproducible synthetic text-file benchmark. Never scans existing user folders."""
import argparse
import json
import os
import platform
import statistics
import tempfile
import time
from pathlib import Path

from app import db, search, worker
from app.indexer import sync_folder
from app.scanner import scan_folder


def benchmark(n):
    with tempfile.TemporaryDirectory(prefix="universal-bench-") as tmp:
        root = Path(tmp) / "fixtures"
        root.mkdir()
        os.environ["UNIVERSAL_SEARCH_DB"] = str(Path(tmp) / "index.db")
        for i in range(n):
            directory = root / str(i // 1000)
            directory.mkdir(exist_ok=True)
            (directory / f"note_{i}.txt").write_text(
                f"Personal study notes topic{i % 100} reference unique{i}", encoding="utf-8"
            )
        try:
            import psutil
            proc = psutil.Process()
            rss_before = proc.memory_info().rss
        except ImportError:
            proc = None
        cpu = time.process_time()
        start = time.perf_counter()
        with db.connect() as conn:
            synced = sync_folder(conn, scan_folder(root))
        scan = time.perf_counter() - start
        start = time.perf_counter()
        counts = worker.process_pending(engine=None)
        extraction = time.perf_counter() - start
        latency = []
        with db.connect() as conn:
            for i in range(100):
                start = time.perf_counter()
                result = search.run_search(conn, f"unique{i} ")
                latency.append((time.perf_counter() - start) * 1000)
                assert result["total"] == 1, result
            assert synced["count"] == n and counts["done"] == n
            start = time.perf_counter()
            rescan = sync_folder(conn, scan_folder(root))
            rescan_seconds = time.perf_counter() - start
            assert rescan["unchanged"] == n
        return {"files": n, "scan_seconds": round(scan, 3),
                "extraction_seconds": round(extraction, 3),
                "rescan_seconds": round(rescan_seconds, 3),
                "cpu_seconds": round(time.process_time() - cpu, 3),
                "search_p50_ms": round(statistics.median(latency), 3),
                "search_p95_ms": round(sorted(latency)[94], 3),
                "rss_before_mb": round(rss_before / 2**20, 2) if proc else None,
                "rss_after_mb": round(proc.memory_info().rss / 2**20, 2) if proc else None}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--sizes", nargs="+", type=int, default=[1000, 10000, 50000])
    args = parser.parse_args()
    print(json.dumps({"platform": platform.platform(), "python": platform.python_version()}), flush=True)
    for size in args.sizes:
        print(json.dumps(benchmark(size)), flush=True)
