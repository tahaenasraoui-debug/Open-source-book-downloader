# Free Book Downloader

[![CI](https://github.com/tahaenasraoui-debug/Open-source-book-downloader/actions/workflows/ci.yml/badge.svg)](https://github.com/tahaenasraoui-debug/Open-source-book-downloader/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

A 3D library for finding and downloading books that are genuinely free. Type a
title or author, fly to every matching book, pick one, and choose where to
download it from.

![The library](docs/screenshot.png)

| Finding a book | Choosing a copy |
| --- | --- |
| ![Every book called Metamorphosis](docs/results.png) | ![An open book listing its sources](docs/book.png) |

## Where the books come from

- **Project Gutenberg**: searched on your computer, using Gutenberg's official
  catalogue. The app downloads it on first run (about 6 MB) and refreshes it
  every two weeks.
- **Internet Archive**: library scans only, published before the US copyright
  cutoff (95 years).
- **Open Library**: only items that are fully open access. Borrow-only
  (DRM-restricted) items are skipped; this tool never attempts to bypass
  lending restrictions.
- **Standard Ebooks**: links to the book's page, where you download it.
- **Google Books**: only items Google flags as public domain and provides a
  direct download link for. Google often limits searches from apps, and the app
  tells you when that happens.

"Free" is judged by US copyright rules. If you live elsewhere, check your own
country's rules.

Shadow libraries (Anna's Archive, Z-Library, LibGen, etc.) are not
supported and never will be, since they distribute copyrighted material
without a licence.

## Download

Grab the latest Windows executable from the
[Releases page](https://github.com/tahaenasraoui-debug/Open-source-book-downloader/releases/latest) (no Python required).

## Running from source

Requires Python 3.9+.

```bash
pip install -r requirements.txt
python3 book_downloader_gui.py
```

The library opens in its own window. If that isn't possible, it opens in your
web browser instead. You can also choose:

```bash
python3 book_downloader_gui.py --browser   # always use the web browser
python3 book_downloader_gui.py --simple    # plain table, no 3D
```

Simple mode uses `tkinter`. On some Linux distributions, `tkinter` isn't installed by default:

```bash
# Debian/Ubuntu
sudo apt install python3-tk

# Fedora
sudo dnf install python3-tkinter

# Arch/Manjaro
sudo pacman -S tk
```

## Usage

1. Start typing. Matching books on the shelves slide out while the others fade.
   Click one to open it.
2. Press `Enter` to search every library. All the matches line up in front of
   you, with copies of the same book combined.
3. Scroll, drag or use the arrow keys to look along the row, then click a book
   or press `Enter`.
4. Click a format to download it. Click again while it's downloading to cancel.
5. Finished books are kept in **My shelf**, where you can open them and change
   the folder they're saved in.

`Esc` closes a book, then returns to the library.

**Simple mode** searches several titles at once (separated by commas) and
downloads them in bulk.

## Building the .exe yourself

```bash
pip install pyinstaller
pyinstaller --onefile --windowed --name BookDownloader --add-data "book_downloader/web:book_downloader/web" book_downloader_gui.py
```

The executable will be in `dist/BookDownloader.exe`.

## Contributing

Contributions, bug reports, and feature suggestions are welcome. For larger changes or new features, please open an issue first to discuss the approach before writing code.

1. Fork the repository and create a branch from `main` (e.g., `git checkout -b fix/short-description` or `feat/short-description`).
2. Keep pull requests focused on a single change and follow the existing code style.
3. Run the local checks before opening a PR:

   ```bash
   ruff check .
   pytest
   ```

4. Open a Pull Request describing what changed and why (include a screenshot for UI changes, and link any related issue).

Only add or integrate legal public-domain and open-access sources (no shadow libraries or DRM bypass).

When reporting bugs, please include steps to reproduce, expected vs. actual behavior, and your environment details (OS and Python version).

## License

MIT - see [LICENSE](LICENSE).

The app includes [three.js](https://threejs.org) (MIT) and the
[Alegreya](https://github.com/huertatipografica/Alegreya) fonts (SIL Open Font
License). Their licences are next to the files in `book_downloader/web`.
