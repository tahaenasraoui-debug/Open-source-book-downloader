"""Local copy of Project Gutenberg's official catalogue, searched on this computer."""

from __future__ import annotations

import contextlib
import csv
import gzip
import io
import os
import re
import sys
import threading
import time
import unicodedata
from pathlib import Path

import requests

CATALOG_URL = "https://www.gutenberg.org/cache/epub/feeds/pg_catalog.csv.gz"
MAX_AGE_SECONDS = 14 * 24 * 3600
_ROLE = re.compile(r"\[[^\]]*\]")


def app_data_dir() -> Path:
    """Per-user folder for the catalogue, cover cache and My shelf."""
    if sys.platform == "win32":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share")
    return base / "free-book-downloader"


def fold(text: str) -> str:
    """Lowercase, strip accents and punctuation, and collapse whitespace."""
    decomposed = unicodedata.normalize("NFKD", str(text or ""))
    plain = "".join(c for c in decomposed if not unicodedata.combining(c)).lower()
    plain = plain.replace("'", "").replace("\u2019", "")
    return " ".join(re.sub(r"[^\w]+", " ", plain).split())


def search_words(query: str) -> list[str]:
    """The words a book must contain. 'The' and 'a' don't count, unless there is nothing else."""
    words = fold(query).split()
    return [w for w in words if w not in ("the", "a", "an")] or words


def display_author(raw: str) -> str:
    """Turn 'Kafka, Franz, 1883-1924' into 'Franz Kafka'."""
    parts = [p.strip() for p in _ROLE.sub("", str(raw or "")).split(",")]
    parts = [p for p in parts if p and not re.search(r"\d", p)]
    if not parts:
        return ""
    if len(parts) == 1:
        return parts[0]
    given = re.sub(r"\s*\(.*?\)", "", parts[1]).strip()
    rest = f", {', '.join(parts[2:])}" if len(parts) > 2 else ""
    return f"{given} {parts[0]}{rest}".strip()


def catalog_authors(raw: str) -> str:
    """Names of the actual authors in a catalogue row, leaving out translators and the like."""
    people = [p.strip() for p in str(raw or "").split(";") if p.strip()]
    authors = [p for p in people if not _ROLE.search(p)] or people[:1]
    return ", ".join(name for name in map(display_author, authors[:3]) if name)


def gutenberg_result(book_id, title: str, author: str, language: str = "") -> dict:
    """Build a search result for a Gutenberg book from its catalogue number."""
    base = f"https://www.gutenberg.org/ebooks/{book_id}"
    return {
        "source": "Gutenberg",
        "id": str(book_id),
        "title": title,
        "author": author or "Unknown",
        "language": language.upper() or "—",
        "year": "—",
        "info_url": base,
        "cover": f"https://www.gutenberg.org/cache/epub/{book_id}/pg{book_id}.cover.medium.jpg",
        "formats": {
            "EPUB": f"{base}.epub3.images",
            "MOBI": f"{base}.kf8.images",
            "TXT": f"{base}.txt.utf-8",
        },
    }


class GutenbergCatalog:
    """Downloads the catalogue once, refreshes it every two weeks, and searches it in memory."""

    def __init__(self, folder: Path | None = None):
        self._folder = folder
        self._rows: list[tuple[str, str, str, str, str, str]] = []
        self._ready = threading.Event()
        self._start_lock = threading.Lock()
        self._started = False

    @property
    def path(self) -> Path:
        return (self._folder or app_data_dir()) / "pg_catalog.csv.gz"

    @property
    def loaded(self) -> bool:
        return bool(self._rows)

    def start(self) -> None:
        """Load (and if needed download) the catalogue in the background."""
        with self._start_lock:
            if self._started:
                return
            self._started = True
        threading.Thread(target=self._prepare, daemon=True).start()

    def wait(self, timeout: float) -> bool:
        """Wait for a started load. Returns False at once if loading was never started."""
        if self._started:
            self._ready.wait(timeout)
        return self.loaded

    def _prepare(self) -> None:
        try:
            age = None
            with contextlib.suppress(OSError):
                age = time.time() - self.path.stat().st_mtime
            if age is not None:
                self._load_file()
                if self.loaded:
                    self._ready.set()
            if age is None or age > MAX_AGE_SECONDS or not self.loaded:
                with contextlib.suppress(requests.exceptions.RequestException, OSError):
                    self._download()
                    self._load_file()
        finally:
            self._ready.set()
            if not self.loaded:
                self._started = False  # allow another try on the next search

    def _download(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        part = self.path.with_suffix(".part")
        with requests.get(CATALOG_URL, timeout=20, stream=True) as resp:
            resp.raise_for_status()
            with open(part, "wb") as f:
                for chunk in resp.iter_content(65536):
                    f.write(chunk)
        os.replace(part, self.path)

    def _load_file(self) -> None:
        with contextlib.suppress(OSError, EOFError, csv.Error, UnicodeDecodeError, KeyError):
            self.load_csv(gzip.decompress(self.path.read_bytes()).decode("utf-8"))

    def load_csv(self, text: str) -> None:
        rows = []
        for row in csv.DictReader(io.StringIO(text, newline="")):
            if row["Type"] != "Text":
                continue
            title = " ".join((row["Title"] or "").split())
            author = catalog_authors(row["Authors"])
            folded = fold(title)
            haystack = f" {folded} {fold(row['Authors'])}"
            rows.append((row["Text#"], title, author, row["Language"] or "", folded, haystack))
        self._rows = rows

    def search(self, query: str, limit: int = 20) -> list[dict]:
        wanted = fold(query)
        words = [f" {w}" for w in search_words(query)]
        if not words:
            return []
        bare = re.sub(r"^(the|a|an) ", "", wanted)
        hits = []
        for row in self._rows:
            if all(w in row[5] for w in words):
                title = re.sub(r"^(the|a|an) ", "", row[4])
                rank = (
                    0 if title == bare
                    else 1 if title.startswith(f"{bare} ")
                    else 2 if bare in title
                    else 3
                )
                hits.append((rank, row[3] != "en", int(row[0]), row))
        hits.sort(key=lambda h: h[:3])
        return [gutenberg_result(r[0], r[1], r[2], r[3]) for *_, r in hits[:limit]]


GUTENBERG_CATALOG = GutenbergCatalog()
