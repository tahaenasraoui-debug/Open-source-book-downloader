"""Rebuild book_downloader/web/classics.json, the ~200 real books shown on the shelves.

Needs Pillow (pip install pillow). Run from the repo root: python tools/build_classics.py
"""

from __future__ import annotations

import io
import json
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import requests
from PIL import Image

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from book_downloader.catalog import GUTENBERG_CATALOG, gutenberg_result  # noqa: E402
from book_downloader.library import book_key, short_title  # noqa: E402

COUNT = 200
OUTPUT = ROOT / "book_downloader" / "web" / "classics.json"
EXTRA = """
Emma Austen|Persuasion Austen|Sense and Sensibility Austen|Northanger Abbey Austen
Kidnapped Stevenson|Treasure Island Stevenson|The Time Machine Wells|The Invisible Man Wells
The War of the Worlds Wells|The Island of Doctor Moreau Wells|Walden Thoreau
Leaves of Grass Whitman|Silas Marner Eliot|Middlemarch Eliot|The Mill on the Floss Eliot
Adam Bede Eliot|Hard Times Dickens|Bleak House Dickens|Little Dorrit Dickens
David Copperfield Dickens|Oliver Twist Dickens|The Pickwick Papers Dickens
Tess of the d'Urbervilles Hardy|Jude the Obscure Hardy|Far from the Madding Crowd Hardy
The Return of the Native Hardy|The Mayor of Casterbridge Hardy|Lord Jim Conrad|Nostromo Conrad
The Secret Agent Conrad|Heart of Darkness Conrad|Kim Kipling|The Jungle Book Kipling
The Call of the Wild London|White Fang London|The Sea-Wolf London|Martin Eden London
The Portrait of a Lady James|The Turn of the Screw James|Daisy Miller James|Ethan Frome Wharton
The Age of Innocence Wharton|The House of Mirth Wharton|My Antonia Cather|O Pioneers Cather
Winesburg Ohio Anderson|The Red Badge of Courage Crane|The Awakening Chopin|Dubliners Joyce
Ulysses Joyce|A Portrait of the Artist Joyce|The Voyage Out Woolf|Jacob's Room Woolf
Howards End Forster|A Passage Forster|The Good Soldier Ford|Sons and Lovers Lawrence
Women in Love Lawrence|Candide Voltaire|Madame Bovary Flaubert|Germinal Zola|Nana Zola
The Three Musketeers Dumas|The Man in the Iron Mask Dumas|Notre-Dame Hugo
The Red and the Black Stendhal|Around the World in Eighty Days Verne|Twenty Thousand Leagues Verne
From the Earth to the Moon Verne|Fathers and Sons Turgenev|The Idiot Dostoyevsky
Notes from the Underground Dostoyevsky|Dead Souls Gogol|Resurrection Tolstoy|Siddhartha Hesse
The Trial Kafka|Faust Goethe|Don Quixote Cervantes|The Divine Comedy Dante|The Decameron Boccaccio
Gulliver's Travels Swift|Robinson Crusoe Defoe|Moll Flanders Defoe|Tristram Shandy Sterne
Tom Jones Fielding|Vanity Fair Thackeray|Barchester Towers Trollope|The Way We Live Now Trollope
The Moonstone Collins|The Woman in White Collins|Erewhon Butler|The Way of All Flesh Butler
Three Men in a Boat Jerome|Peter Pan Barrie|The Wind in the Willows Grahame
The Secret Garden Burnett|A Little Princess Burnett|Anne of Green Gables Montgomery
Black Beauty Sewell|Heidi Spyri|Pinocchio Collodi|The Prophet Gibran|The King in Yellow Chambers
Carmilla Le Fanu|The Great God Pan Machen|The Castle of Otranto Walpole|The Monk Lewis
Herland Gilman|The Souls of Black Folk Du Bois|Up from Slavery Washington
On the Origin of Species Darwin|The Voyage of the Beagle Darwin|Meditations Marcus Aurelius
The Art of War Sunzi|The Odyssey Homer|The Iliad Homer|The Aeneid Virgil|Metamorphoses Ovid
"""


def catalog_rows() -> dict[str, tuple]:
    GUTENBERG_CATALOG.start()
    if not GUTENBERG_CATALOG.wait(60):
        raise SystemExit("Could not load the Gutenberg catalogue.")
    return {row[0]: row for row in GUTENBERG_CATALOG._rows}


def cover_color(book_id: str) -> str | None:
    """The cover's most common strong colour, used for the spine."""
    resp = requests.get(gutenberg_result(book_id, "", "")["cover"], timeout=20)
    if not resp.ok:
        return None
    image = Image.open(io.BytesIO(resp.content)).convert("RGB").resize((48, 72))
    palette = image.quantize(8).convert("RGB").getcolors(48 * 72) or []

    def strength(item):
        count, (r, g, b) = item
        top, low = max(r, g, b), min(r, g, b)
        saturation = (top - low) / top if top else 0
        return count * (0.15 + saturation) * (0.3 if top < 40 or low > 225 else 1)

    return "#{:02x}{:02x}{:02x}".format(*max(palette, key=strength)[1])


def main() -> None:
    rows = catalog_rows()
    page = requests.get("https://www.gutenberg.org/browse/scores/top", timeout=30).text
    popular = list(dict.fromkeys(re.findall(r'/ebooks/(\d+)"', page)))
    wanted = [q.strip() for q in EXTRA.replace("\n", "|").split("|") if q.strip()]
    extra = [hits[0]["id"] for q in wanted if (hits := GUTENBERG_CATALOG.search(q, 1))]

    books: dict[str, dict] = {}
    for book_id in extra + popular:
        row = rows.get(book_id)
        if not row or row[3] != "en" or not row[2]:
            continue
        result = gutenberg_result(row[0], row[1], row[2])
        books.setdefault(
            book_key(result),
            {
                "key": book_key(result),
                "id": row[0],
                "title": short_title(row[1]),
                "author": row[2].split(",")[0],
            },
        )
    chosen = list(books.values())[: COUNT + 20]
    with ThreadPoolExecutor(6) as pool:
        for book, color in zip(chosen, pool.map(lambda b: cover_color(b["id"]), chosen)):
            book["color"] = color
    chosen = [b for b in chosen if b["color"]][:COUNT]
    lines = ",\n".join(json.dumps(b, ensure_ascii=False) for b in chosen)
    OUTPUT.write_text(f"[\n{lines}\n]\n", "utf-8")
    print(f"Wrote {len(chosen)} books to {OUTPUT}")


if __name__ == "__main__":
    main()
