"""Opens the 3D library in its own desktop window, or in the browser if that isn't possible."""

from __future__ import annotations

import sys
import time
import webbrowser

from book_downloader.catalog import GUTENBERG_CATALOG
from book_downloader.library import Library
from book_downloader.server import LibraryServer

IDLE_LIMIT_SECONDS = 180


def _open_window(server: LibraryServer) -> bool:
    try:
        import webview
    except ImportError:
        return False

    window = webview.create_window(
        "Free Book Downloader", server.url, width=1280, height=820, min_size=(720, 560)
    )

    def choose_folder(current: str) -> str | None:
        chosen = window.create_file_dialog(webview.FileDialog.FOLDER, directory=current)
        return chosen[0] if chosen else None

    server.choose_folder = choose_folder
    try:
        webview.start(gui="qt" if sys.platform.startswith("linux") else None)
    except Exception as exc:
        print(f"Could not open a desktop window ({exc}).", file=sys.stderr)
        server.choose_folder = None
        return False
    return True


def run_library(use_browser: bool = False) -> int:
    GUTENBERG_CATALOG.start()
    server = LibraryServer(Library())
    server.start()
    if not use_browser and _open_window(server):
        return 0

    print(f"Opening the library in your browser: {server.url}\nPress Ctrl+C to stop.")
    webbrowser.open(server.url)
    try:
        while time.monotonic() - server.last_seen < IDLE_LIMIT_SECONDS:
            time.sleep(2)
    except KeyboardInterrupt:
        pass
    return 0
