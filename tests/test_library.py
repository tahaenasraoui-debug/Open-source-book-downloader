import http.client
import json
import threading
import time
from datetime import date
from unittest.mock import MagicMock

import pytest

import book_downloader.library as lib_mod
import book_downloader.server as server_mod
import book_downloader.sources as src_mod
from book_downloader.catalog import GutenbergCatalog, display_author
from book_downloader.library import Library, book_key, matches_query, merge_results
from book_downloader.server import LibraryServer, is_cover_host

CATALOG = """Text#,Type,Issued,Title,Language,Authors,Subjects,LoCC,Bookshelves
5200,Text,2005-08-17,Metamorphosis,en,"Kafka, Franz, 1883-1924; Wyllie, David [Translator]",x,PT,
22367,Text,2007-08-21,Die Verwandlung,de,"Kafka, Franz, 1883-1924",x,PT,
38715,Text,2012-01-31,"A Singular
Metamorphosis",en,"Skiles, May Evelyn",x,PZ,
999,Sound,2003-01-01,Metamorphosis (audio),en,"Kafka, Franz, 1883-1924",x,PT,
"""


def result(source="Gutenberg", book_id="1", title="Emma", author="Jane Austen", **extra):
    return {
        "source": source,
        "id": book_id,
        "title": title,
        "author": author,
        "language": "EN",
        "year": "—",
        "info_url": "https://example.org",
        "cover": "",
        "formats": {"EPUB": f"https://example.org/{book_id}.epub"},
        **extra,
    }


def wait_for(library, job_id):
    for _ in range(200):
        job = library.job(job_id)
        if job["state"] != "running":
            return job
        time.sleep(0.01)
    raise AssertionError("download did not finish")


# -- Gutenberg catalogue -----------------------------------------------------
def test_catalog_search_ranks_exact_titles_and_skips_audio():
    catalog = GutenbergCatalog()
    catalog.load_csv(CATALOG)
    hits = catalog.search("the metamorphosis")
    assert [h["id"] for h in hits] == ["5200", "38715"]
    assert hits[0]["author"] == "Franz Kafka"
    assert hits[1]["title"] == "A Singular Metamorphosis"
    assert [h["id"] for h in catalog.search("kafka verwandlung")] == ["22367"]
    assert catalog.search("!!!") == []


def test_catalog_does_not_block_when_never_started(tmp_path):
    started = time.monotonic()
    assert GutenbergCatalog(tmp_path).wait(5) is False
    assert time.monotonic() - started < 1


@pytest.mark.parametrize(
    ("raw", "shown"),
    [
        ("Kafka, Franz, 1883-1924", "Franz Kafka"),
        ("Wells, H. G. (Herbert George), 1866-1946", "H. G. Wells"),
        ("Homer", "Homer"),
        ("", ""),
    ],
)
def test_display_author(raw, shown):
    assert display_author(raw) == shown


# -- New sources -------------------------------------------------------------
def test_us_copyright_cutoff_moves_each_year():
    assert src_mod.last_public_domain_year(date(2026, 12, 22)) == 1930
    assert src_mod.last_public_domain_year(date(2027, 1, 1)) == 1931


def test_internet_archive_search_is_limited_to_open_public_domain_scans(monkeypatch):
    resp = MagicMock()
    resp.json.return_value = {
        "response": {
            "docs": [
                {
                    "identifier": "emma00",
                    "title": "Emma",
                    "creator": ["Austen, Jane, 1775-1817"],
                    "year": 1896,
                    "language": "eng",
                    "format": ["Text PDF", "DjVuTXT", "JSON"],
                },
                {"identifier": "nofiles", "title": "Emma", "format": ["Metadata"]},
            ]
        }
    }
    get = MagicMock(return_value=resp)
    monkeypatch.setattr(src_mod.SESSION, "get", get)
    results = src_mod.search_internet_archive('emma" OR collection:x')
    query = get.call_args.kwargs["params"]["q"]
    assert "NOT access-restricted-item:true" in query
    assert f"TO {src_mod.last_public_domain_year()}-12-31]" in query
    assert 'title:"collection"' in query  # typed text can't add its own search rules
    assert [r["id"] for r in results] == ["emma00"]
    assert results[0]["author"] == "Jane Austen"
    assert set(results[0]["formats"]) == {"PDF", "TXT"}


def test_archive_downloads_use_the_real_file_list(monkeypatch):
    monkeypatch.setattr(
        src_mod, "fetch_archive_org_formats", lambda _id: {"PDF": "https://archive.org/real.pdf"}
    )
    item = result("Internet Archive", formats={"PDF": "https://archive.org/guess.pdf", "TXT": "x"})
    assert src_mod.resolve_download_url(item, "PDF") == "https://archive.org/real.pdf"
    assert src_mod.resolve_download_url(item, "TXT") is None
    assert src_mod.resolve_download_url(result(), "EPUB") == "https://example.org/1.epub"


def test_standard_ebooks_skips_unpublished_books(monkeypatch):
    page = """
    <li typeof="schema:Book" about="/ebooks/franz-kafka/x" class="ribbon not-pd">
      <div class="placeholder-cover"></div><span property="schema:name">Soon</span></li>
    <li typeof="schema:Book" about="/ebooks/jane-austen/emma"><img src="/images/e.jpg"/>
      <span property="schema:name">Emma &amp; Co</span>
      <span property="schema:name">Jane Austen</span></li>"""
    monkeypatch.setattr(src_mod.SESSION, "get", MagicMock(return_value=MagicMock(text=page)))
    results = src_mod.search_standard_ebooks("emma")
    assert [(r["title"], r["author"]) for r in results] == [("Emma & Co", "Jane Austen")]
    assert results[0]["info_url"] == "https://standardebooks.org/ebooks/jane-austen/emma"
    assert results[0]["formats"] == {}


# -- Merging -----------------------------------------------------------------
def test_copies_of_one_work_merge_but_different_authors_stay_apart():
    kafka = result(title="Metamorphosis", author="Franz Kafka")
    same = result("Open Library", "ol1", "The Metamorphosis", "F. Kafka", year="1915")
    ovid = result("Open Library", "ol2", "Metamorphosis", "Ovid")
    books = merge_results([same, ovid, kafka], "metamorphosis")
    assert len(books) == 2
    assert [c["source"] for c in books[0]["copies"]] == ["Gutenberg", "Open Library"]
    assert books[0]["year"] == "1915"


def test_subtitles_do_not_split_a_book():
    long = result(title="Frankenstein; or, The modern Prometheus", author="Mary Shelley")
    short = result(title="Frankenstein", author="Mary Wollstonecraft Shelley")
    assert book_key(long) == book_key(short)


def test_matches_query_needs_every_word_in_title_or_author():
    assert matches_query(result(), "austen emma")
    assert not matches_query(result(), "emma bovary")


def test_search_reports_each_source_and_survives_failures(tmp_path, monkeypatch):
    def broken(_query, **_kwargs):
        raise RuntimeError("down")

    def busy(_query, on_rate_limit=None, **_kwargs):
        on_rate_limit()
        return []

    def works(_query, **_kwargs):
        return [result(), result(book_id="2", title="Dracula", author="Bram Stoker")]

    monkeypatch.setattr(lib_mod, "LIBRARY_SOURCES", {"A": broken, "B": busy, "Gutenberg": works})
    updates = list(Library(tmp_path).search("emma"))
    assert {u["source"]: u["problem"] for u in updates} == {
        "A": "failed",
        "B": "busy",
        "Gutenberg": "",
    }
    assert updates[-1]["pending"] == []
    assert [b["title"] for b in updates[-1]["books"]] == ["Emma"]
    assert [b["title"] for b in updates[-1]["related"]] == ["Dracula"]


# -- Downloads and My shelf --------------------------------------------------
def test_download_is_kept_on_the_shelf_after_a_restart(tmp_path, monkeypatch):
    def fake_download(_url, dest, _progress, cancel_event=None):
        with open(dest, "w") as f:
            f.write("book")
        return True, None

    monkeypatch.setattr(lib_mod, "download_file", fake_download)
    library = Library(tmp_path)
    library.set_folder(str(tmp_path / "books"))
    library.remember([result()])
    job = library.start_download("Gutenberg:1", "EPUB", {"key": "emma|austen", "title": "Emma"})
    assert wait_for(library, job)["state"] == "done"

    shelf = Library(tmp_path).shelf()
    assert [b["title"] for b in shelf] == ["Emma"]
    path = shelf[0]["files"][0]["path"]
    assert path.startswith(str(tmp_path / "books"))

    (tmp_path / "books" / shelf[0]["files"][0]["name"]).unlink()
    assert Library(tmp_path).shelf() == []  # deleted files leave the shelf


def test_download_reports_missing_format_and_unknown_books(tmp_path, monkeypatch):
    monkeypatch.setattr(lib_mod, "resolve_download_url", lambda *_: None)
    library = Library(tmp_path)
    library.remember([result()])
    job = wait_for(library, library.start_download("Gutenberg:1", "EPUB", {}))
    assert job["state"] == "failed"
    assert "no EPUB file" in job["error"]
    with pytest.raises(KeyError):
        library.start_download("Open Library:nope", "EPUB", {})


def test_damaged_shelf_file_is_ignored(tmp_path):
    (tmp_path / "shelf.json").write_text("{broken")
    assert Library(tmp_path).shelf() == []


# -- Local server ------------------------------------------------------------
@pytest.fixture
def server(tmp_path):
    srv = LibraryServer(Library(tmp_path), token="secret")
    srv.start()
    yield srv
    srv.shutdown()
    srv.server_close()


def request(server, path, host=None, body=None):
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    headers = {"Host": host} if host else {}
    conn.request("POST" if body is not None else "GET", path, body, headers)
    resp = conn.getresponse()
    data = resp.read()
    conn.close()
    return resp.status, data


def test_server_serves_the_page_only_with_the_token(server):
    assert request(server, "/secret/")[0] == 200
    assert request(server, "/secret/vendor/three.module.min.js")[0] == 200
    assert request(server, "/")[0] == 404
    assert request(server, "/wrong/api/shelf")[0] == 404
    assert request(server, "/secret/api/shelf", host="evil.example")[0] == 404
    assert request(server, "/secret/../server.py")[0] == 404
    assert request(server, "/secret/%2e%2e/server.py")[0] == 404


def test_server_rejects_bad_requests_with_a_message(server):
    status, data = request(server, "/secret/api/folder", body='{"folder": "relative"}')
    assert status == 400
    assert "full path" in json.loads(data)["error"]
    status, data = request(server, "/secret/api/open", body='{"key": "x", "index": 0}')
    assert status == 400
    assert "moved or deleted" in json.loads(data)["error"]
    assert request(server, "/secret/api/nothing", body="{}")[0] == 400


def test_server_streams_search_results(server, monkeypatch):
    release = threading.Event()

    def slow(_query, **_kwargs):
        release.wait(5)
        return []

    monkeypatch.setattr(
        lib_mod, "LIBRARY_SOURCES", {"Gutenberg": lambda _q, **_k: [result()], "Slow": slow}
    )
    conn = http.client.HTTPConnection("127.0.0.1", server.server_address[1], timeout=5)
    conn.request("GET", "/secret/api/search?q=emma")
    resp = conn.getresponse()
    first = json.loads(resp.readline())  # arrives while the slow source is still working
    assert first["source"] == "Gutenberg"
    assert first["pending"] == ["Slow"]
    release.set()
    assert json.loads(resp.readline())["pending"] == []
    conn.close()


def test_covers_come_only_from_known_libraries(server, monkeypatch):
    assert is_cover_host("https://covers.openlibrary.org/b/id/1-M.jpg")
    assert not is_cover_host("http://archive.org/x.jpg")
    assert not is_cover_host("https://archive.org.evil.example/x.jpg")
    get = MagicMock()
    monkeypatch.setattr(server_mod.SESSION, "get", get)
    server.library.remember([result(cover="http://127.0.0.1:1/private")])
    assert request(server, "/secret/api/cover?ref=Gutenberg:1")[0] == 404
    get.assert_not_called()
