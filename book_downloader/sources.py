"""Public-domain book source clients (Project Gutenberg, Open Library, Google Books)."""

from __future__ import annotations

import datetime
import html
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import quote

import requests

from book_downloader.catalog import GUTENBERG_CATALOG, display_author, search_words

REQUEST_TIMEOUT = 20
RESULTS_PER_SOURCE = 20
CATALOG_WAIT_SECONDS = 20

# Cloudflare and similar CDNs sometimes stall requests carrying Python's
# default User-Agent instead of returning a clean error, so we send a
# normal browser-style UA on every request.
HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
    )
}

_THREAD_LOCAL = threading.local()


class _SessionProxy:
    """Thread-local requests.Session proxy so concurrent searches stay thread-safe."""

    def _get(self) -> requests.Session:
        sess = getattr(_THREAD_LOCAL, "session", None)
        if sess is None:
            sess = requests.Session()
            sess.headers.update(HEADERS)
            _THREAD_LOCAL.session = sess
        return sess

    def get(self, *args, **kwargs):
        return self._get().get(*args, **kwargs)

    @property
    def headers(self):
        return self._get().headers


SESSION = _SessionProxy()

GUTENDEX_FORMAT_MAP = [
    ("EPUB", "application/epub+zip"),
    ("MOBI", "application/x-mobipocket-ebook"),
    ("PDF", "application/pdf"),
    ("TXT", "text/plain"),
]

# Open Library values that explicitly indicate a non-downloadable / borrow-only item.
_OL_RESTRICTED_ACCESS = frozenset({"borrowable", "printdisabled", "no_ebook"})


def _format_rate_limit_log(source_name: str, resp) -> str:
    """Format a concise HTTP 429 log line without exposing full query URLs."""
    retry_after = ""
    headers = getattr(resp, "headers", None)
    if headers:
        raw_retry = headers.get("Retry-After")
        if raw_retry:
            retry_after = f" (Retry-After: {raw_retry})"
    return f"  [!] {source_name} rate limit reached (HTTP 429){retry_after}. Try again later."


def search_gutenberg(title, log_fn=None, cancel_event=None, **_kwargs):
    results = []
    if cancel_event and cancel_event.is_set():
        return results
    if GUTENBERG_CATALOG.wait(CATALOG_WAIT_SECONDS):
        return GUTENBERG_CATALOG.search(title, RESULTS_PER_SOURCE)
    # No local catalogue yet: fall back to the (often slow) Gutendex service.
    try:
        resp = SESSION.get(
            "https://gutendex.com/books",
            params={"search": title},
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
        data = payload.get("results") or [] if isinstance(payload, dict) else []
    except (requests.exceptions.RequestException, ValueError) as exc:
        if log_fn:
            log_fn(f"  [!] Gutenberg error for '{title}': {exc}")
        return results

    for book in data[:RESULTS_PER_SOURCE]:
        if cancel_event and cancel_event.is_set():
            break
        formats = {}
        raw_formats = book.get("formats", {})
        for label, mime in GUTENDEX_FORMAT_MAP:
            for fmt_mime, url in raw_formats.items():
                if fmt_mime.startswith(mime) and label not in formats:
                    formats[label] = url
                    break
        if not formats:
            continue
        authors = ", ".join(a["name"] for a in (book.get("authors") or []) if a.get("name")) or (
            "Unknown"
        )
        langs = ", ".join(str(lang).upper() for lang in (book.get("languages") or []) if lang)
        book_id = book.get("id")
        id_str = str(book_id) if book_id is not None else ""
        results.append(
            {
                "source": "Gutenberg",
                "id": id_str,
                "title": book.get("title", title),
                "author": authors,
                "language": langs or "—",
                "year": "—",
                "info_url": f"https://www.gutenberg.org/ebooks/{id_str}" if id_str else "",
                "cover": raw_formats.get("image/jpeg", ""),
                "formats": formats,
            }
        )
    return results


def fetch_archive_org_formats(ia_id, log_fn=None):
    """
    Look up an Internet Archive item's metadata. Returns {} if the item is
    access-restricted (borrow-only / DRM) - we never attempt to work around
    that. Otherwise returns a dict of label -> direct download URL.
    """
    encoded_id = quote(str(ia_id), safe="")
    try:
        resp = SESSION.get(
            f"https://archive.org/metadata/{encoded_id}",
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        meta = resp.json()
        if not isinstance(meta, dict):
            return {}
    except (requests.exceptions.RequestException, ValueError) as exc:
        if log_fn:
            log_fn(f"  [!] Internet Archive error for '{ia_id}': {exc}")
        return {}

    if (meta.get("metadata") or {}).get("access-restricted-item") in ("true", True):
        return {}  # borrow-only item; skip entirely

    formats = {}
    for f in meta.get("files") or []:
        fmt = (f.get("format") or "").upper()
        name = f.get("name", "")
        if not name:
            continue
        encoded_name = quote(name.lstrip("/"), safe="/")
        url = f"https://archive.org/download/{encoded_id}/{encoded_name}"
        if "EPUB" in fmt and "EPUB" not in formats:
            formats["EPUB"] = url
        elif fmt in ("TEXT PDF", "PDF") or ("PDF" in fmt and "PDF" not in formats):
            formats.setdefault("PDF", url)
        elif "DJVUTXT" in fmt.replace(" ", "") and "TXT" not in formats:
            formats["TXT"] = url
    return formats


def archive_cover(ia_id) -> str:
    """Thumbnail of a scan. Google's scans start with a legal notice, not a cover: skip those."""
    if str(ia_id).endswith("goog") or str(ia_id).startswith("bub_gb_"):
        return ""
    return f"https://archive.org/services/img/{quote(str(ia_id), safe='')}"


def _archive_search(query: str, fields: str, rows: int) -> list[dict]:
    resp = SESSION.get(
        "https://archive.org/advancedsearch.php",
        params={
            "q": query,
            "fl[]": fields,
            "sort[]": "downloads desc",
            "rows": rows,
            "output": "json",
        },
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    payload = resp.json()
    response = payload.get("response") if isinstance(payload, dict) else None
    return (response or {}).get("docs") or []


def _open_archive_items(ia_ids: list[str]) -> dict[str, dict[str, str]]:
    """Map each openly readable item in *ia_ids* to its formats, using a single request."""
    safe_ids = [i for i in ia_ids if re.fullmatch(r"[\w.\-]+", str(i))]
    if not safe_ids:
        return {}
    query = f"identifier:({' OR '.join(safe_ids)}) AND NOT access-restricted-item:true"
    try:
        docs = _archive_search(query, "identifier,format", len(safe_ids))
        return {d["identifier"]: _archive_formats(d["identifier"], d.get("format")) for d in docs}
    except (requests.exceptions.RequestException, ValueError, KeyError):
        return {}


def _archive_formats(ia_id: str, available) -> dict[str, str]:
    """Usual download addresses for an item. resolve_download_url() confirms them later."""
    names = set(_as_list(available))
    encoded = quote(ia_id, safe="")
    return {
        label: f"https://archive.org/download/{encoded}/{encoded}{suffix}"
        for label, wanted, suffix in _ARCHIVE_FORMATS
        if names.intersection(wanted)
    }


# Scans made by libraries. The Archive also hosts user uploads of books that are still in
# copyright, so results are limited to these collections and to expired US copyright.
_ARCHIVE_LIBRARIES = (
    "americana OR toronto OR europeanlibraries OR library_of_congress OR cdl OR "
    "bostonpubliclibrary OR cornell OR university_of_illinois_urbana-champaign"
)
_ARCHIVE_FORMATS = (
    ("EPUB", ("EPUB",), ".epub"),
    ("PDF", ("Text PDF", "Additional Text PDF"), ".pdf"),
    ("TXT", ("DjVuTXT",), "_djvu.txt"),
)


def last_public_domain_year(today: datetime.date | None = None) -> int:
    """US copyright on published works ends 95 years after the year of publication."""
    return (today or datetime.date.today()).year - 96


def _as_list(value) -> list:
    if value is None:
        return []
    return value if isinstance(value, list) else [value]


def search_internet_archive(title, log_fn=None, cancel_event=None, **_kwargs):
    """Search library scans held by the Internet Archive directly."""
    words = search_words(title)
    if not words or (cancel_event and cancel_event.is_set()):
        return []
    matching = " AND ".join(f'(title:"{w}" OR creator:"{w}")' for w in words)
    query = (
        f"{matching} AND mediatype:texts AND collection:({_ARCHIVE_LIBRARIES}) "
        f"AND NOT access-restricted-item:true "
        f"AND date:[1000-01-01 TO {last_public_domain_year()}-12-31]"
    )
    try:
        docs = _archive_search(
            query, "identifier,title,creator,year,language,format", RESULTS_PER_SOURCE
        )
    except (requests.exceptions.RequestException, ValueError) as exc:
        if log_fn:
            log_fn(f"  [!] Internet Archive error for '{title}': {exc}")
        return []

    results = []
    for doc in docs:
        ia_id = str(doc.get("identifier") or "")
        formats = _archive_formats(ia_id, doc.get("format"))
        if not ia_id or not formats:
            continue
        creators = _as_list(doc.get("creator"))
        results.append(
            {
                "source": "Internet Archive",
                "id": ia_id,
                "title": " ".join(str((_as_list(doc.get("title")) or [title])[0]).split()),
                "author": (display_author(creators[0]) if creators else "") or "Unknown",
                "language": ", ".join(str(x).upper() for x in _as_list(doc.get("language"))[:3])
                or "—",
                "year": str(doc.get("year") or "—"),
                "info_url": f"https://archive.org/details/{quote(ia_id, safe='')}",
                "cover": archive_cover(ia_id),
                "formats": formats,
            }
        )
    return results


def resolve_download_url(result: dict, label: str) -> str | None:
    """Return the final URL for a format, checking the Archive's real file list first."""
    url = (result.get("formats") or {}).get(label)
    if result.get("source") not in ("Internet Archive", "Open Library"):
        return url
    return fetch_archive_org_formats(result["id"]).get(label)


_SE_ITEM = re.compile(r'<li typeof="schema:Book" about="(/ebooks/[^"]+)"(.*?)</li>', re.S)
_SE_NAME = re.compile(r'property="schema:name">([^<]+)<')
_SE_IMAGE = re.compile(r'<img[^>]+src="([^"]+)"')


def search_standard_ebooks(title, log_fn=None, cancel_event=None, **_kwargs):
    """Search Standard Ebooks. Results link to the book's page, where the reader downloads it."""
    if cancel_event and cancel_event.is_set():
        return []
    try:
        resp = SESSION.get(
            "https://standardebooks.org/ebooks", params={"query": title}, timeout=REQUEST_TIMEOUT
        )
        resp.raise_for_status()
        page = resp.text
    except requests.exceptions.RequestException as exc:
        if log_fn:
            log_fn(f"  [!] Standard Ebooks error for '{title}': {exc}")
        return []
    results = []
    for path, body in _SE_ITEM.findall(page):
        names = [html.unescape(n).strip() for n in _SE_NAME.findall(body)]
        if "placeholder-cover" in body or "not-pd" in body or not names:
            continue  # announced, but not published or not yet public domain
        image = _SE_IMAGE.search(body)
        results.append(
            {
                "source": "Standard Ebooks",
                "id": path[len("/ebooks/") :],
                "title": names[0],
                "author": names[1] if len(names) > 1 else "Unknown",
                "language": "EN",
                "year": "—",
                "info_url": f"https://standardebooks.org{path}",
                "cover": f"https://standardebooks.org{image.group(1)}" if image else "",
                "formats": {},
            }
        )
    return results[:RESULTS_PER_SOURCE]


def search_openlibrary(title, log_fn=None, cancel_event=None, **_kwargs):
    results = []
    if cancel_event and cancel_event.is_set():
        return results
    try:
        resp = SESSION.get(
            "https://openlibrary.org/search.json",
            params={
                "q": f"{title} ebook_access:public",
                "limit": RESULTS_PER_SOURCE,
                "fields": (
                    "key,title,author_name,ia,ebook_access,first_publish_year,language,cover_i"
                ),
            },
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
        docs = payload.get("docs") or [] if isinstance(payload, dict) else []
    except (requests.exceptions.RequestException, ValueError) as exc:
        if log_fn:
            log_fn(f"  [!] Open Library error for '{title}': {exc}")
        return results

    candidates = []
    for doc in docs:
        ia_ids = doc.get("ia") or []
        if not ia_ids:
            continue
        if doc.get("ebook_access") in _OL_RESTRICTED_ACCESS:
            continue  # skip borrow-only / printdisabled before extra HTTP round-trips
        candidates.append((doc, ia_ids))

    if not candidates or (cancel_event and cancel_event.is_set()):
        return results

    open_items = _open_archive_items([i for _, ids in candidates for i in ids[:8]])
    found = []
    unchecked = []
    for doc, ids in candidates:
        ia_id = next((i for i in ids[:8] if open_items.get(i)), None)
        if ia_id:
            found.append((doc, ia_id, open_items[ia_id]))
        elif not open_items:
            unchecked.append((doc, ids[0]))  # the batch check failed; ask one by one

    if unchecked:
        with ThreadPoolExecutor(max_workers=min(8, len(unchecked))) as pool:
            formats_list = pool.map(
                lambda pair: fetch_archive_org_formats(pair[1], log_fn=log_fn), unchecked
            )
            found.extend((doc, i, fmts) for (doc, i), fmts in zip(unchecked, formats_list))

    if not (cancel_event and cancel_event.is_set()):
        for doc, ia_id, formats in found:
            if not formats:
                continue

            authors = ", ".join((doc.get("author_name") or [])[:3]) or "Unknown"
            cover_id = doc.get("cover_i")
            langs = ", ".join(str(lang).upper() for lang in (doc.get("language") or [])[:3] if lang)
            year = str(doc.get("first_publish_year") or "—")
            ol_key = str(doc.get("key") or "")
            info_url = (
                f"https://openlibrary.org{ol_key}"
                if ol_key.startswith("/")
                else f"https://archive.org/details/{quote(str(ia_id), safe='')}"
            )
            results.append(
                {
                    "source": "Open Library",
                    "id": str(ia_id),
                    "title": doc.get("title", title),
                    "author": authors,
                    "language": langs or "—",
                    "year": year,
                    "info_url": info_url,
                    "cover": (
                        f"https://covers.openlibrary.org/b/id/{cover_id}-M.jpg"
                        if cover_id
                        else archive_cover(ia_id)
                    ),
                    "formats": formats,
                }
            )
    return results


def search_google_books(title, log_fn=None, on_rate_limit=None, cancel_event=None, **_kwargs):
    results = []
    if cancel_event and cancel_event.is_set():
        return results
    try:
        resp = SESSION.get(
            "https://www.googleapis.com/books/v1/volumes",
            params={"q": title, "maxResults": RESULTS_PER_SOURCE, "filter": "free-ebooks"},
            timeout=REQUEST_TIMEOUT,
        )
        if resp.status_code == 429:
            if log_fn:
                log_fn(_format_rate_limit_log("Google Books", resp))
            if on_rate_limit:
                on_rate_limit()
            return results
        resp.raise_for_status()
        payload = resp.json()
        items = payload.get("items") or [] if isinstance(payload, dict) else []
    except requests.exceptions.HTTPError as exc:
        if exc.response is not None and exc.response.status_code == 429:
            if log_fn:
                log_fn(_format_rate_limit_log("Google Books", exc.response))
            if on_rate_limit:
                on_rate_limit()
            return results
        if log_fn:
            log_fn(f"  [!] Google Books error for '{title}': {exc}")
        return results
    except (requests.exceptions.RequestException, ValueError) as exc:
        if log_fn:
            log_fn(f"  [!] Google Books error for '{title}': {exc}")
        return results

    for item in items:
        if cancel_event and cancel_event.is_set():
            break
        info = item.get("volumeInfo", {})
        access = item.get("accessInfo", {})

        if not access.get("publicDomain"):
            continue

        formats = {}
        epub = access.get("epub", {})
        pdf = access.get("pdf", {})
        if epub.get("isAvailable") and epub.get("downloadLink"):
            formats["EPUB"] = epub["downloadLink"]
        if pdf.get("isAvailable") and pdf.get("downloadLink"):
            formats["PDF"] = pdf["downloadLink"]

        if not formats:
            continue

        authors = ", ".join(info.get("authors") or []) or "Unknown"
        pub_date = str(info.get("publishedDate") or "")
        year = pub_date[:4] if len(pub_date) >= 4 and pub_date[:4].isdigit() else "—"
        lang = str(info.get("language") or "").upper() or "—"
        results.append(
            {
                "source": "Google Books",
                "id": str(item.get("id") or ""),
                "title": info.get("title", title),
                "author": authors,
                "language": lang,
                "year": year,
                "info_url": str(info.get("infoLink") or ""),
                "cover": str((info.get("imageLinks") or {}).get("thumbnail") or "").replace(
                    "http://", "https://"
                ),
                "formats": formats,
            }
        )
    return results


SOURCES = [search_gutenberg, search_internet_archive, search_openlibrary, search_google_books]
SOURCE_NAMES = {
    "Gutenberg": search_gutenberg,
    "Internet Archive": search_internet_archive,
    "Open Library": search_openlibrary,
    "Google Books": search_google_books,
}


def search_all_sources(
    title,
    log_fn,
    on_rate_limit=None,
    skip_sources=None,
    enabled_sources=None,
    cancel_event=None,
):
    """Query enabled public-domain book sources concurrently for *title*."""
    active_sources = []
    for source_fn in SOURCES:
        name = getattr(source_fn, "__name__", "")
        if skip_sources and (source_fn in skip_sources or name in skip_sources):
            continue
        if enabled_sources is not None and source_fn not in enabled_sources and name not in (
            enabled_sources
        ):
            continue
        active_sources.append(source_fn)

    if not active_sources or (cancel_event and cancel_event.is_set()):
        return []

    def _invoke(fn):
        try:
            return fn(
                title,
                log_fn=log_fn,
                on_rate_limit=on_rate_limit,
                cancel_event=cancel_event,
            )
        except TypeError:
            # Support custom/monkeypatched test doubles with simpler signatures.
            if getattr(fn, "__name__", "") == "search_google_books":
                return fn(title, log_fn=log_fn, on_rate_limit=on_rate_limit)
            return fn(title, log_fn=log_fn)

    all_results = []
    with ThreadPoolExecutor(max_workers=len(active_sources)) as pool:
        futures = [pool.submit(_invoke, fn) for fn in active_sources]
        for source_fn, fut in zip(active_sources, futures):
            if cancel_event and cancel_event.is_set():
                break
            try:
                all_results.extend(fut.result())
            except Exception as exc:
                log_fn(f"  [!] {source_fn.__name__} unexpected error for '{title}': {exc}")
    return all_results
