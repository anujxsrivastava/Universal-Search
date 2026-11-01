"""Automatic rescanning: notices new, changed and deleted files without a button press."""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime

log = logging.getLogger("universal_search")


class AutoScanner:
    """Calls `run()` every so often on a background thread.

    `load()` returns (enabled, interval_seconds) and is read on every tick, so changing the
    setting takes effect without a restart. The first rescan happens one full interval
    after start-up, because the app already rescans when you press Scan.
    """

    def __init__(self, run, load, tick: float = 30.0) -> None:
        self._run, self._load, self._tick = run, load, tick
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.last_run: str | None = None
        self.last_error: str | None = None
        self.runs = 0

    def start(self) -> None:
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._loop, name="auto-rescan", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()

    def _loop(self) -> None:
        last = time.monotonic()
        while not self._stop.wait(self._tick):
            try:
                enabled, seconds = self._load()
            except Exception as e:
                self.last_error = f"{e.__class__.__name__}: {e}"
                continue
            if not enabled or time.monotonic() - last < seconds:
                continue
            last = time.monotonic()
            try:
                self._run()
                self.runs += 1
                self.last_run = datetime.now().isoformat(timespec="seconds")
                self.last_error = None
            except Exception as e:  # never let a failed rescan end the loop
                self.last_error = f"{e.__class__.__name__}: {e}"
                log.warning("Automatic rescan failed: %s", self.last_error)

    def status(self) -> dict:
        return {"last_run": self.last_run, "last_error": self.last_error}
