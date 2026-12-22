"""Local web server for the 3D library. It listens on this computer only."""

from __future__ import annotations

import hashlib
import json
import mimetypes
import os
import secrets
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

from book_downloader.downloader import open_folder
from book_downloader.library import Library
from book_downloader.sources import SESSION

WEB_ROOT = Path(__file__).resolve().parent / "web"
MAX_COVER_BYTES = 4 * 1024 * 1024
MAX_BODY_BYTES = 64 * 1024
_COVER_HOSTS = (
    "gutenberg.org",
    "archive.org",
    "openlibrary.org",
    "standardebooks.org",
    "books.google.com",
    "googleusercontent.com",
)
_CSP = (
    "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; "
    "object-src 'none'; base-uri 'none'; frame-ancestors 'none'"
)

mimetypes.add_type("text/javascript", ".js")
mimetypes.add_type("font/woff2", ".woff2")


def is_cover_host(url: str) -> bool:
    parts = urlparse(url)
    host = parts.hostname or ""
    trusted = any(host == h or host.endswith(f".{h}") for h in _COVER_HOSTS)
    return parts.scheme == "https" and trusted


def open_file(path: str) -> None:
    """Open a downloaded book in the reader the user has set for that file type."""
    if sys.platform == "win32":
        os.startfile(path)  # type: ignore[attr-defined]
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", path])


def simple_mode_command() -> list[str]:
    if getattr(sys, "frozen", False):
        return [sys.executable, "--simple"]
    script = Path(__file__).resolve().parent.parent / "book_downloader_gui.py"
    return [sys.executable, str(script), "--simple"]


class LibraryServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, library: Library, port: int = 0, token: str | None = None):
        super().__init__(("127.0.0.1", port), _Handler)
        self.library = library
        self.token = token or secrets.token_urlsafe(18)
        self.last_seen = time.monotonic()
        self.choose_folder = None  # set by the desktop window, which has a folder picker

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}/{self.token}/"

    def start(self) -> None:
        threading.Thread(target=self.serve_forever, daemon=True).start()

    def handle_error(self, request, client_address):
        if not isinstance(sys.exc_info()[1], ConnectionError):
            super().handle_error(request, client_address)


class _Handler(BaseHTTPRequestHandler):
    server: LibraryServer

    def log_message(self, *_args):
        pass

    # -- Routing -------------------------------------------------------------
    def _route(self) -> str | None:
        """Return the path after the secret token, or None if the request isn't from our page."""
        self.server.last_seen = time.monotonic()
        host = (self.headers.get("Host") or "").rsplit(":", 1)[0]
        prefix, _, rest = urlparse(self.path).path.lstrip("/").partition("/")
        if host not in ("127.0.0.1", "localhost") or not secrets.compare_digest(
            prefix.encode(), self.server.token.encode()
        ):
            self._json({"error": "Not found"}, 404)
            return None
        return rest

    def do_GET(self):
        route = self._route()
        if route is None:
            return
        query = {k: v[0] for k, v in parse_qs(urlparse(self.path).query).items()}
        library = self.server.library
        if route == "api/search":
            only = set(query["only"].split(",")) if query.get("only") else None
            self._search(query.get("q", "").strip()[:200], only)
        elif route == "api/cover":
            self._cover(query.get("ref", ""))
        elif route == "api/shelf":
            self._json({"books": library.shelf(), "folder": library.folder})
        elif route.startswith("api/jobs/") and route[9:].isdigit():
            job = library.job(int(route[9:]))
            self._json(job or {"error": "Not found"}, 200 if job else 404)
        elif route == "api/ping":
            self._json({"picker": self.server.choose_folder is not None})
        else:
            self._static(route or "index.html")

    def do_POST(self):
        route = self._route()
        if route is None:
            return
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_BODY_BYTES:
                raise ValueError("Request too large")
            body = json.loads(self.rfile.read(length) or b"{}")
            self._json(self._act(route, body))
        except (ValueError, KeyError, TypeError, OSError) as exc:
            message = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
            self._json({"error": str(message)}, 400)

    def _act(self, route: str, body: dict) -> dict:
        library = self.server.library
        if route == "api/download":
            return {"job": library.start_download(body["ref"], body["format"], body["book"])}
        if route == "api/cancel":
            library.cancel(int(body["job"]))
            return {}
        if route == "api/open":
            path = library.file_path(body["key"], int(body["index"]))
            if not path or not os.path.exists(path):
                raise ValueError("That file has been moved or deleted.")
            if body.get("folder"):
                open_folder(os.path.dirname(path))
            else:
                open_file(path)
            return {}
        if route == "api/folder":
            if body.get("choose") and self.server.choose_folder:
                chosen = self.server.choose_folder(library.folder)
                return {"folder": library.set_folder(chosen) if chosen else library.folder}
            return {"folder": library.set_folder(str(body["folder"]))}
        if route == "api/simple":
            subprocess.Popen(simple_mode_command())
            return {}
        raise ValueError("Unknown action")

    # -- Responses -----------------------------------------------------------
    def _send(self, data: bytes, content_type: str, status: int = 200, cache: str = "no-store"):
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", cache)
        self.send_header("Content-Security-Policy", _CSP)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, payload: dict, status: int = 200):
        self._send(json.dumps(payload).encode(), "application/json", status)

    def _static(self, route: str):
        path = (WEB_ROOT / route).resolve()
        if WEB_ROOT not in path.parents or not path.is_file():
            self._json({"error": "Not found"}, 404)
            return
        kind = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        self._send(path.read_bytes(), kind, cache="no-cache")

    def _search(self, query: str, only: set[str] | None):
        """Stream one JSON line per source, so books appear as soon as they are found."""
        self.send_response(200)
        self.send_header("Content-Type", "application/x-ndjson")
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not query:
            return
        for update in self.server.library.search(query, only):
            self.wfile.write(json.dumps(update).encode() + b"\n")
            self.wfile.flush()

    def _cover(self, ref: str):
        url = self.server.library.cover_url(ref)
        cached = self.server.library.data_dir / "covers" / hashlib.sha256(url.encode()).hexdigest()
        if url and cached.is_file():
            self._send(cached.read_bytes(), "image/jpeg", cache="max-age=86400")
            return
        data = self._fetch_cover(url) if is_cover_host(url) else None
        if data is None:
            self._json({"error": "No cover"}, 404)
            return
        cached.parent.mkdir(parents=True, exist_ok=True)
        part = cached.with_suffix(f".{threading.get_ident()}")
        part.write_bytes(data)
        os.replace(part, cached)
        self._send(data, "image/jpeg", cache="max-age=86400")

    @staticmethod
    def _fetch_cover(url: str) -> bytes | None:
        try:
            with SESSION.get(url, timeout=12, stream=True) as resp:
                kind = resp.headers.get("content-type", "")
                if not resp.ok or not is_cover_host(resp.url) or not kind.startswith("image/"):
                    return None
                data = b""
                for chunk in resp.iter_content(65536):
                    data += chunk
                    if len(data) > MAX_COVER_BYTES:
                        return None
                return data if len(data) > 200 else None
        except requests.exceptions.RequestException:
            return None
