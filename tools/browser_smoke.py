"""Run a real desktop-browser end-to-end smoke test against a temporary index."""
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
from pathlib import Path

from playwright.sync_api import sync_playwright


def main():
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp) / "fixtures"
        root.mkdir()
        for name in ("study.txt", "copy.txt"):
            (root / name).write_text("trigonometry formula revision", encoding="utf-8")
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        url = f"http://127.0.0.1:{port}"
        env = dict(os.environ, UNIVERSAL_SEARCH_DB=str(Path(tmp) / "index.db"))
        server = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                                   "--host", "127.0.0.1", "--port", str(port)], env=env)
        try:
            for _ in range(100):
                try:
                    with urllib.request.urlopen(url, timeout=1):
                        break
                except OSError:
                    time.sleep(0.1)
            else:
                raise RuntimeError("Local app did not start")
            with sync_playwright() as pw:
                browser = pw.chromium.launch(executable_path=os.environ.get("CHROMIUM_PATH") or None,
                                             args=["--no-sandbox"])
                page = browser.new_page()
                errors = []
                page.on("pageerror", lambda error: errors.append(str(error)))
                page.goto(url)
                page.locator("#manage").evaluate("(el) => el.open = true")
                page.locator("#folder").fill(str(root))
                page.locator("#scanBtn").click()
                page.wait_for_function("document.querySelector('#results').textContent.includes('study.txt')",
                                       timeout=20000)
                page.locator("#q").fill("trigonometry")
                page.wait_for_function("document.querySelector('#resultInfo').textContent.includes('2 results')",
                                       timeout=20000)
                page.locator("#q").fill("trignometry")
                page.wait_for_function("document.querySelector('#resultInfo').textContent.includes('Showing matches for')",
                                       timeout=20000)
                page.locator("#duplicateScan").click()
                page.wait_for_function("document.querySelector('#duplicateResults').textContent.includes('1 duplicate group')",
                                       timeout=20000)
                assert not errors, errors
                browser.close()
            print("Browser smoke: folder selection, indexing, search, correction, duplicates passed")
        finally:
            server.terminate()
            server.wait(timeout=20)


if __name__ == "__main__":
    main()
