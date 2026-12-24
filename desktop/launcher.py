"""Windows native window and per-user background mode (no service or admin rights)."""
import argparse
import ctypes
import os
import socket
import threading
import time
from pathlib import Path


def data_directory():
    return Path(os.environ.get("LOCALAPPDATA", str(Path.home()))) / "UniversalSearch"


def hotkey_loop(show, stop):
    """Register Ctrl+Alt+Space using Win32; no global keyboard hook."""
    from ctypes import wintypes
    user32 = ctypes.windll.user32
    if not user32.RegisterHotKey(None, 1, 0x0001 | 0x0002 | 0x4000, 0x20):
        return
    msg = wintypes.MSG()
    try:
        while not stop.wait(0.08):
            while user32.PeekMessageW(ctypes.byref(msg), None, 0, 0, 1):
                if msg.message == 0x0312:
                    show()
    finally:
        user32.UnregisterHotKey(None, 1)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--background", action="store_true", help="Keep indexing in the tray when the window closes")
    parser.add_argument("--low-resource", action="store_true", help="Throttle text indexing and limit ONNX threads")
    args = parser.parse_args()
    if os.name != "nt":
        raise SystemExit("The desktop launcher requires Windows. Use run.bat or uvicorn for the web prototype.")
    base = data_directory()
    base.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("UNIVERSAL_SEARCH_DB", str(base / "index.db"))
    if args.low_resource:
        os.environ["UNIVERSAL_SEARCH_LOW_RESOURCE"] = "1"
        os.environ.setdefault("CLIP_THREADS", "1")
        os.environ.setdefault("OMP_THREAD_LIMIT", "1")
    import webview
    import uvicorn
    import pystray
    from PIL import Image, ImageDraw
    from app import main as engine

    # Bind before starting the server to eliminate port-selection races.
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(engine.app, log_level="warning", access_log=False, log_config=None))
    server_thread = threading.Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
    server_thread.start()
    deadline = time.monotonic() + 15
    while not server.started and server_thread.is_alive() and time.monotonic() < deadline:
        time.sleep(0.05)
    if not server.started:
        raise RuntimeError("Could not start the local search engine")
    engine.worker.start()
    engine.semantic_worker.start()
    stop = threading.Event()
    leaving = threading.Event()
    window = None

    class Bridge:
        def choose_folder(self):
            result = window.create_file_dialog(webview.FOLDER_DIALOG)
            return result[0] if result else None

    window = webview.create_window("Universal Search", f"http://127.0.0.1:{port}/",
                                   js_api=Bridge(), width=1100, height=760, min_size=(720, 500))
    def show():
        window.show()
        window.restore()
    def exit_app(*_):
        leaving.set()
        stop.set()
        window.destroy()
    def on_closing():
        if args.background and not leaving.is_set():
            window.hide()
            return False
        stop.set()
        return True
    window.events.closing += on_closing
    image = Image.new("RGB", (64, 64), "#18324c")
    draw = ImageDraw.Draw(image)
    draw.ellipse((10, 10, 43, 43), outline="white", width=5)
    draw.line((39, 39, 55, 55), fill="white", width=5)
    tray = pystray.Icon("UniversalSearch", image, "Universal Search", menu=pystray.Menu(
        pystray.MenuItem("Open search", lambda *_: show(), default=True),
        pystray.MenuItem("Pause indexing", lambda *_: (engine.worker.pause(), engine.semantic_worker.pause())),
        pystray.MenuItem("Resume indexing", lambda *_: (engine.worker.start(), engine.semantic_worker.start())),
        pystray.MenuItem("Exit", exit_app)))
    tray_thread = threading.Thread(target=tray.run, daemon=True)
    tray_thread.start()
    shortcut = threading.Thread(target=hotkey_loop, args=(show, stop), daemon=True)
    shortcut.start()
    try:
        webview.start()
    finally:
        stop.set()
        tray.stop()
        server.should_exit = True
        server_thread.join(15)
        sock.close()


if __name__ == "__main__":
    main()
