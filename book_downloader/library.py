"""The library behind the 3D view: merged search, downloads and My shelf."""

from __future__ import annotations

import contextlib
import itertools
import json
import os
import queue
import re
import threading
from pathlib import Path

from book_downloader.catalog import app_data_dir, fold, gutenberg_result, search_words
from book_downloader.downloader import (
    FORMAT_EXTENSIONS,
    build_dest_path,
    default_download_dir,
    download_file,
)
from book_downloader.sources import (
    resolve_download_url,
    search_google_books,
    search_gutenberg,
    search_internet_archive,
    search_openlibrary,
    search_standard_ebooks,
)

LIBRARY_SOURCES = {
    "Gutenberg": search_gutenberg,
    "Standard Ebooks": search_standard_ebooks,
    "Internet Archive": search_internet_archive,
    "Open Library": search_openlibrary,
    "Google Books": search_google_books,
}
_SOURCE_ORDER = {name: i for i, name in enumerate(LIBRARY_SOURCES)}
MAX_COPIES_PER_SOURCE = 3
_ARTICLE = re.compile(r"^(the|a|an) ")
_SUBTITLE = re.compile(r"\s*[:;(\[/]|,?\s+or,?\s+the\s|,\s+or\b", re.I)


def short_title(title: str) -> str:
    """The title without its subtitle: 'Frankenstein; or, The Modern…' -> 'Frankenstein'."""
    head = _SUBTITLE.split(str(title or ""), maxsplit=1)[0].strip(" .,")
    return head or str(title or "").strip()


def book_key(result: dict) -> str:
    """Copies of the same work share a key: short title plus the first author's surname."""
    title = _ARTICLE.sub("", fold(short_title(result.get("title"))))
    author = fold(str(result.get("author") or "").split(",")[0])
    surname = author.split()[-1] if author and author != "unknown" else ""
    return f"{title}|{surname}"


def matches_query(result: dict, query: str) -> bool:
    haystack = f" {fold(result.get('title'))} {fold(result.get('author'))}"
    return all(f" {word}" in haystack for word in search_words(query))


def _rank(book: dict, query: str) -> tuple:
    wanted = _ARTICLE.sub("", fold(query))
    title = _ARTICLE.sub("", fold(short_title(book["title"])))
    closeness = 0 if title == wanted else 1 if title.startswith(wanted) else 2
    sources = {c["source"] for c in book["copies"]}
    return (closeness, -len(sources), min(_SOURCE_ORDER.get(s, 9) for s in sources))


def merge_results(results: list[dict], query: str = "") -> list[dict]:
    """Combine copies of the same book and put the closest title matches first."""
    books: dict[str, dict] = {}
    for result in sorted(results, key=lambda r: _SOURCE_ORDER.get(r["source"], 9)):
        key = book_key(result)
        book = books.setdefault(
            key,
            {
                "key": key,
                "title": short_title(result["title"]),
                "fullTitle": result["title"],
                "author": result["author"],
                "year": "",
                "coverRef": "",
                "copies": [],
            },
        )
        same_source = [c for c in book["copies"] if c["source"] == result["source"]]
        if len(same_source) >= MAX_COPIES_PER_SOURCE:
            continue
        year = str(result.get("year") or "")
        if year.isdigit() and (not book["year"] or int(year) < int(book["year"])):
            book["year"] = year
        if result.get("cover"):
            book["coverRef"] = book["coverRef"] or f"{result['source']}:{result['id']}"
        book["copies"].append(
            {
                "ref": f"{result['source']}:{result['id']}",
                "source": result["source"],
                "title": result["title"],
                "year": year if year.isdigit() else "",
                "language": str(result.get("language") or "").replace("—", ""),
                "formats": list(result["formats"]),
                "page": result.get("info_url") or "",
            }
        )
    return sorted(books.values(), key=lambda b: _rank(b, query))


class Library:
    """Keeps found books, running downloads and the saved shelf. Safe to use across threads."""

    def __init__(self, data_dir: Path | None = None):
        self.data_dir = data_dir or app_data_dir()
        self._lock = threading.RLock()
        self._found: dict[str, dict] = {}
        self._jobs: dict[int, dict] = {}
        self._cancels: dict[int, threading.Event] = {}
        self._job_ids = itertools.count(1)
        saved = self._read_state()
        self._shelf: list[dict] = saved.get("shelf") or []
        self._folder: str = saved.get("folder") or default_download_dir()

    # -- Saved state ---------------------------------------------------------
    @property
    def _state_path(self) -> Path:
        return self.data_dir / "shelf.json"

    def _read_state(self) -> dict:
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(self._state_path.read_text("utf-8"))
            if isinstance(data, dict):
                return data
        return {}

    def _save_state(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        part = self._state_path.with_suffix(".part")
        state = {"folder": self._folder, "shelf": self._shelf}
        part.write_text(json.dumps(state, ensure_ascii=False, indent=1), "utf-8")
        os.replace(part, self._state_path)

    # -- Search --------------------------------------------------------------
    def remember(self, results: list[dict]) -> None:
        with self._lock:
            for r in results:
                self._found[f"{r['source']}:{r['id']}"] = r

    def cover_url(self, ref: str) -> str:
        result = self._result(ref)
        return (result or {}).get("cover") or ""

    def _result(self, ref: str) -> dict | None:
        with self._lock:
            found = self._found.get(ref)
        source, _, book_id = ref.partition(":")
        if found is None and source == "Gutenberg" and book_id.isdigit():
            return gutenberg_result(book_id, "", "")  # a book from the bundled classics
        return found

    def search(self, query: str, only: set[str] | None = None):
        """Yield one update per source as it answers, each with the full merged list so far."""
        sources = {n: f for n, f in LIBRARY_SOURCES.items() if only is None or n in only}
        answers: queue.Queue = queue.Queue()

        def ask(name, search_fn):
            problems = []
            limited = []
            try:
                found = search_fn(
                    query, log_fn=problems.append, on_rate_limit=lambda: limited.append(True)
                )
            except Exception as exc:
                found = []
                problems.append(str(exc))
            problem = "busy" if limited else "failed" if problems and not found else ""
            answers.put((name, found, problem))

        for name, search_fn in sources.items():
            threading.Thread(target=ask, args=(name, search_fn), daemon=True).start()

        matching: list[dict] = []
        related: list[dict] = []
        pending = list(sources)
        while pending:
            name, found, problem = answers.get()
            pending.remove(name)
            self.remember(found)
            for r in found:
                (matching if matches_query(r, query) else related).append(r)
            yield {
                "source": name,
                "problem": problem,
                "pending": list(pending),
                "books": merge_results(matching, query),
                "related": merge_results(related, query)[:12],
            }

    # -- Downloads -----------------------------------------------------------
    @property
    def folder(self) -> str:
        return self._folder

    def set_folder(self, folder: str) -> str:
        path = Path(folder).expanduser()
        if not path.is_absolute():
            raise ValueError("Enter the full path to a folder.")
        path.mkdir(parents=True, exist_ok=True)
        with self._lock:
            self._folder = str(path)
            self._save_state()
        return self._folder

    def start_download(self, ref: str, label: str, book: dict) -> int:
        """Start saving one format of a found book. Only addresses we looked up are fetched."""
        result = self._result(ref)
        if not result or label not in result["formats"]:
            raise KeyError("That copy is no longer available. Search for it again.")
        result = {
            **result,
            "title": result["title"] or str(book.get("title") or ""),
            "author": result["author"]
            if result["author"] != "Unknown"
            else str(book.get("author") or ""),
        }
        job_id = next(self._job_ids)
        cancel = threading.Event()
        with self._lock:
            self._jobs[job_id] = {"state": "running", "done": 0, "total": 0}
            self._cancels[job_id] = cancel
        threading.Thread(
            target=self._run_download, args=(job_id, ref, result, label, book, cancel), daemon=True
        ).start()
        return job_id

    def job(self, job_id: int) -> dict | None:
        with self._lock:
            job = self._jobs.get(job_id)
            return dict(job) if job else None

    def cancel(self, job_id: int) -> None:
        with self._lock:
            cancel = self._cancels.get(job_id)
        if cancel:
            cancel.set()

    def _update_job(self, job_id: int, **changes) -> None:
        with self._lock:
            self._jobs[job_id].update(changes)

    def _run_download(self, job_id, ref, result, label, book, cancel) -> None:
        try:
            url = resolve_download_url(result, label)
            if not url:
                self._update_job(
                    job_id, state="failed", error=f"{result['source']} has no {label} file here."
                )
                return
            os.makedirs(self._folder, exist_ok=True)
            dest = build_dest_path(result, FORMAT_EXTENSIONS.get(label, "bin"), self._folder)
            ok, error = download_file(
                url,
                dest,
                lambda done, total: self._update_job(job_id, done=done, total=total),
                cancel_event=cancel,
            )
            if cancel.is_set():
                self._update_job(job_id, state="cancelled")
            elif ok:
                self._add_to_shelf(ref, result, label, book, dest)
                self._update_job(job_id, state="done")
            else:
                self._update_job(job_id, state="failed", error=error)
        except Exception as exc:
            self._update_job(job_id, state="failed", error=str(exc))

    # -- My shelf ------------------------------------------------------------
    def _add_to_shelf(self, ref, result, label, book, path) -> None:
        with self._lock:
            key = str(book.get("key") or book_key(result))
            entry = next((e for e in self._shelf if e["key"] == key), None)
            if entry is None:
                entry = {
                    "key": key,
                    "title": str(book.get("title") or result["title"]),
                    "author": str(book.get("author") or result["author"]),
                    "year": str(book.get("year") or ""),
                    "ref": ref,
                    "cover": result.get("cover") or "",
                    "files": [],
                }
                self._shelf.insert(0, entry)
            entry["files"].append({"format": label, "source": result["source"], "path": path})
            self._save_state()

    def shelf(self) -> list[dict]:
        """Everything downloaded that is still on disk."""
        with self._lock:
            books = []
            for entry in self._shelf:
                files = [
                    {**f, "index": i, "name": os.path.basename(f["path"])}
                    for i, f in enumerate(entry["files"])
                    if os.path.exists(f["path"])
                ]
                if files:
                    self._found.setdefault(
                        entry["ref"], {"cover": entry["cover"], "formats": {}, "title": ""}
                    )
                    books.append({**entry, "files": files})
            return books

    def file_path(self, key: str, index: int) -> str | None:
        with self._lock:
            entry = next((e for e in self._shelf if e["key"] == key), None)
            if entry and 0 <= index < len(entry["files"]):
                return entry["files"][index]["path"]
        return None
