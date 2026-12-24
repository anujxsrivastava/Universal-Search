"""Optional debounced filesystem watcher. Periodic rescan remains the fallback."""
import logging
import threading
from pathlib import Path

from .scanner import SUPPORTED

log = logging.getLogger("universal_search")


class Monitor:
    def __init__(self, roots, rescan, enabled, debounce=3):
        self.roots, self.rescan, self.enabled = roots, rescan, enabled
        self.debounce = debounce
        self.stop_event = threading.Event()
        self.changed = threading.Event()
        self.thread = None

    def start(self):
        try:
            from watchdog.observers import Observer
            from watchdog.events import FileSystemEventHandler
        except ImportError:
            return False
        monitor = self

        class Handler(FileSystemEventHandler):
            def on_any_event(self, event):
                if event.event_type not in ("created", "deleted", "modified", "moved"):
                    return
                if event.is_directory:
                    if event.event_type != "modified":
                        monitor.changed.set()
                    return
                paths = (event.src_path, getattr(event, "dest_path", ""))
                if any(Path(path).suffix.lower() in SUPPORTED for path in paths):
                    monitor.changed.set()

        def run():
            observer = Observer()
            observer.start()
            current = set()
            try:
                while not self.stop_event.wait(1):
                    try:
                        desired = set(self.roots()) if self.enabled() else set()
                        if desired != current:
                            observer.unschedule_all()
                            for root in desired:
                                try:
                                    observer.schedule(Handler(), root, recursive=True)
                                except OSError:
                                    log.warning("Unable to watch selected folder")
                            current = desired
                        if self.changed.is_set() and desired:
                            self.changed.clear()
                            if self.stop_event.wait(self.debounce):
                                break
                            self.rescan()
                    except Exception:
                        log.exception("Filesystem monitoring failed; periodic rescan remains available")
            finally:
                observer.stop()
                observer.join(5)

        self.thread = threading.Thread(target=run, name="file-monitor", daemon=True)
        self.thread.start()
        return True

    def stop(self):
        self.stop_event.set()
        if self.thread:
            self.thread.join(5)
