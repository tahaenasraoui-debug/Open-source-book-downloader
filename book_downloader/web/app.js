// Search, downloads and My shelf. The 3D scene lives in scene.js.
import { LibraryScene } from "./scene.js";

const $ = (id) => document.getElementById(id);
const el = (tag, props = {}, ...children) => {
  const node = Object.assign(document.createElement(tag), props);
  node.append(...children);
  return node;
};
const MOST_BOOKS = 48;
const HOME_HINT = "Press Enter to search every library. Drag to look around, scroll to climb.";

let scene = null;
let classics = [];
let view = "home"; // home, results or shelf
let shown = []; // books on the arc, in order
let settled = false; // true once the reader starts choosing, so books stop changing places
let searching = null; // AbortController of the running search
let lastQuery = "";
let current = null; // the open book
let returnFocus = null;
let shelf = { books: [], folder: "" };
const jobs = new Map(); // "ref|format" -> { state, done, total, error, job }
const labels = new Map();

async function api(path, body) {
  const response = await fetch(`api/${path}`, body && { method: "POST", body: JSON.stringify(body) });
  const data = await response.json();
  if (!response.ok) throw new Error(data.error || "Something went wrong.");
  return data;
}

const fold = (text) =>
  text.normalize("NFKD").replace(/[\u0300-\u036f'’]/g, "").toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();

function say(text, ...extra) {
  $("status").replaceChildren(text, ...extra);
}

const listNames = (names) => new Intl.ListFormat("en", { type: "conjunction" }).format(names);

// -- Views --------------------------------------------------------------------
function setView(next) {
  view = next;
  document.body.dataset.view = next;
  $("back").hidden = next === "home";
  $("shelf-button").hidden = next === "shelf";
  $("folder-bar").hidden = next !== "shelf";
  $("message").hidden = true;
  $("tip").hidden = true;
}

function goHome() {
  searching?.abort();
  setView("home");
  show([]);
  scene.goHome();
  $("query").value = "";
  suggest();
  $("query").focus();
}

function message(title, text = "", action = null, high = false) {
  const box = $("message");
  box.replaceChildren(el("h2", { textContent: title }));
  if (text) box.append(el("p", { textContent: text }));
  if (action) box.append(el("button", { type: "button", textContent: action[0], onclick: action[1] }));
  box.classList.toggle("high", high);
  box.hidden = false;
  if (!high) scene?.thickenMist();
}

// -- Typing -------------------------------------------------------------------
function suggest() {
  const typed = fold($("query").value).split(" ").filter(Boolean);
  const telling = typed.filter((w) => !["the", "a", "an"].includes(w));
  const words = telling.length ? telling : typed;
  if (view !== "home") return;
  if (!words.length) {
    scene.highlight([]);
    say(HOME_HINT);
    return;
  }
  const query = words.join(" ");
  const matches = scene.classics
    .filter((c) => words.every((w) => c.words.includes(` ${w}`)))
    .sort((a, b) => b.words.startsWith(` ${query}`) - a.words.startsWith(` ${query}`));
  scene.highlight(matches);
  if (!matches.length) say("Not on these shelves. Press Enter to search every library.");
  else if (matches.length === 1) say(`${matches[0].book.title} is on the shelf. Click it, or press Enter to see every copy.`);
  else say(`${matches.length} books on these shelves match. Press Enter to see every copy.`);
}

// -- Searching ----------------------------------------------------------------
async function streamSearch(query, only, signal, onUpdate) {
  const params = new URLSearchParams({ q: query });
  if (only) params.set("only", only.join(","));
  const response = await fetch(`api/search?${params}`, { signal });
  const reader = response.body.pipeThrough(new TextDecoderStream()).getReader();
  let rest = "";
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return;
    const lines = (rest + value).split("\n");
    rest = lines.pop();
    for (const line of lines) onUpdate(JSON.parse(line));
  }
}

const withCover = (book) => ({
  ...book,
  coverRef: book.coverRef || book.ref,
});

function mergeBooks(old, fresh) {
  const byKey = new Map(old.map((b) => [b.key, b]));
  for (const b of fresh) {
    const known = byKey.get(b.key);
    if (!known) byKey.set(b.key, b);
    else {
      const refs = new Set(known.copies.map((c) => c.ref));
      known.copies.push(...b.copies.filter((c) => !refs.has(c.ref)));
    }
  }
  return [...byKey.values()];
}

async function search(query, only = null) {
  searching?.abort();
  const mine = (searching = new AbortController());
  const base = only ? shown : [];
  lastQuery = query;
  if (!only) {
    setView("results");
    show([]);
    scene.highlight([]);
    scene.showArc("results");
    settled = false;
  }
  const problems = [];
  let update = null;
  say(`Looking for “${query}”…`);
  try {
    await streamSearch(query, only, mine.signal, (u) => {
      update = u;
      if (u.problem) problems.push(u);
      const books = only ? mergeBooks(base, u.books) : u.books;
      if (books.length) {
        $("message").hidden = true;
        show(books);
      }
      const count = books.length ? `${books.length} ${books.length === 1 ? "book" : "books"} so far. ` : "";
      if (u.pending.length) say(`${count}Still checking ${listNames(u.pending)}.`);
      if (current) refreshOpenBook();
    });
  } catch (error) {
    if (mine.signal.aborted) return;
    message("The search stopped", "The app didn't answer. Try again, or restart it.", ["Search again", () => search(query)]);
    return;
  }
  if (mine !== searching || !update) return;
  finishSearch(query, update, problems);
}

function finishSearch(query, update, problems) {
  const names = problems.map((p) => p.source);
  const retry = names.length
    ? el("button", { type: "button", textContent: "Try again", onclick: () => search(query, names) })
    : "";
  const busy = problems.length && problems.every((p) => p.problem === "busy");
  const trouble = names.length
    ? ` ${listNames(names)} ${busy ? "is limiting searches right now" : "didn't answer"}.`
    : "";
  if (shown.length) {
    const total = shown.length === 1 ? "1 book found." : `${shown.length} books found.`;
    say(total + (scene.span > 0 ? " Scroll to see them all." : "") + trouble, retry);
    return;
  }
  say(trouble.trim(), retry);
  const allFailed = names.length >= 5;
  if (allFailed) {
    message("No library answered", "Check your internet connection, then try again.", ["Try again", () => search(query)]);
  } else if (update.related.length) {
    message(`No free copy of “${query}” found. These are close:`, "", null, true);
    show(update.related);
  } else {
    message(`No free copy found for “${query}”`, "Check the spelling, or try just the author's surname.");
  }
}

// -- Books on the arc ---------------------------------------------------------
function show(books) {
  let list = books.slice(0, MOST_BOOKS).map(withCover);
  if (!books.length) settled = false;
  if (settled) {
    // The reader is choosing: leave books where they are and add new ones at the end.
    const fresh = new Map(list.map((b) => [b.key, b]));
    const kept = shown.map((b) => fresh.get(b.key) || b);
    const known = new Set(kept.map((b) => b.key));
    list = [...kept, ...list.filter((b) => !known.has(b.key))].slice(0, MOST_BOOKS);
  }
  // Keep each book's first cover, so pictures don't swap under the reader.
  const covers = new Map(shown.map((b) => [b.key, b.coverRef]));
  for (const b of list) b.coverRef = covers.get(b.key) || b.coverRef;
  shown = list;

  const keys = new Set(list.map((b) => b.key));
  for (const [key, node] of labels) {
    if (!keys.has(key)) {
      node.remove();
      labels.delete(key);
    }
  }
  list.forEach((book, i) => {
    let node = labels.get(book.key);
    if (!node) {
      node = el("button", { type: "button", className: "label" });
      node.addEventListener("click", () => openBook(shown.find((b) => b.key === book.key), node));
      node.addEventListener("pointerenter", () => (settled = true));
      node.addEventListener("focus", () => {
        settled = true;
        scene.lookAt(book.key);
      });
      labels.set(book.key, node);
    }
    const author = [book.author === "Unknown" ? "Author unknown" : book.author, book.year].filter(Boolean).join(", ");
    node.replaceChildren(
      el("span", { className: "text" },
        el("span", { className: "t", textContent: book.title }),
        el("span", { className: "a", textContent: author })),
    );
    if ($("labels").children[i] !== node) $("labels").insertBefore(node, $("labels").children[i] || null);
  });
  if (list.length) scene.arrange(list);
}

function moveFocus(event) {
  const steps = { ArrowRight: scene.rows, ArrowLeft: -scene.rows, ArrowDown: 1, ArrowUp: -1 };
  const step = steps[event.key];
  if (!step || !shown.length || current) return;
  const active = shown.findIndex((b) => labels.get(b.key) === document.activeElement);
  if (active < 0) {
    if (event.key !== "ArrowDown") return;
    labels.get(shown[0].key).focus();
  } else {
    const inColumn = Math.abs(step) === 1 && scene.rows === 2;
    const next = active + step;
    if (event.key === "ArrowUp" && (scene.rows === 1 || active % 2 === 0)) $("query").focus();
    else if (inColumn && Math.floor(next / 2) !== Math.floor(active / 2)) return;
    else labels.get(shown[next]?.key)?.focus();
  }
  event.preventDefault();
}

function placeLabels(still) {
  for (const [key, node] of labels) {
    const r = scene.bookRect(key);
    const visible = r && !r.behind && r.x > -r.width * 1.5 && r.x < innerWidth + r.width * 0.5;
    node.style.visibility = visible || document.activeElement === node ? "" : "hidden";
    if (!visible) {
      // Books out of view stay reachable with Tab; the camera then turns to them.
      node.style.visibility = "";
      node.style.transform = "translate(-9999px, 0)";
      continue;
    }
    node.style.width = `${r.width}px`;
    node.style.height = `${r.height}px`;
    node.style.transform = `translate(${r.x.toFixed(1)}px, ${r.y.toFixed(1)}px)`;
    node.style.opacity = r.settled || still ? 1 : 0;
  }
}

// -- The open book ------------------------------------------------------------
function openBook(book, from, classic = null) {
  current = book;
  returnFocus = from;
  document.body.classList.add("reading");
  $("tip").hidden = true;
  $("book").classList.remove("shown");
  $("book").hidden = false;
  fillBook();
  scene.read(book.key, classic);
}

function closeBook() {
  if (!current) return;
  current = null;
  $("book").hidden = true;
  document.body.classList.remove("reading");
  scene.closeBook();
  (returnFocus?.isConnected ? returnFocus : $("query")).focus({ preventScroll: true });
}

function refreshOpenBook() {
  const fresh = shown.find((b) => b.key === current.key);
  if (fresh && fresh.copies && fresh.copies.length !== current.copies?.length) {
    current = fresh;
    fillBook();
  }
}

function fillBook() {
  const title = $("book-title");
  title.textContent = current.title;
  title.classList.toggle("long", current.title.length > 45);
  $("book-author").textContent = current.author === "Unknown" ? "Author unknown" : current.author;
  $("book-year").textContent = current.year ? `Earliest edition here: ${current.year}` : "";
  fillFiles();
  const copies = current.copies || [];
  $("book-heading").textContent = copies.length ? "Download from" : "Find other copies";
  $("book-copies").replaceChildren(...(copies.length ? copies.map(copyRow) : [findOtherCopies()]));
  $("book-note").textContent = current.note || "";
}

function fillFiles() {
  const entry = shelf.books.find((b) => b.key === current.key);
  const box = $("book-files");
  box.replaceChildren();
  if (!entry) return;
  box.append(el("p", { textContent: "On your shelf" }));
  for (const file of entry.files) {
    const act = (folder) => () =>
      api("open", { key: entry.key, index: file.index, folder }).catch((e) => ($("book-note").textContent = e.message));
    box.append(
      el("div", {},
        el("button", { type: "button", textContent: `Open ${file.format}`, onclick: act(false) }),
        el("button", { type: "button", textContent: "Show in folder", onclick: act(true) })),
    );
  }
}

const languages = new Intl.DisplayNames("en", { type: "language" });
function languageName(codes) {
  const name = (code) => {
    try {
      const found = languages.of(code.trim().toLowerCase());
      return found[0].toUpperCase() + found.slice(1);
    } catch {
      return code; // some libraries write the name out already
    }
  };
  return codes ? codes.split(",").map(name).join(", ") : "";
}

function copyRow(copy) {
  const twins = current.copies.filter((c) => c.source === copy.source && !c.year).length;
  const number = !copy.year && twins > 1 ? `no. ${copy.ref.split(":")[1]}` : "";
  const details = [copy.year || number, languageName(copy.language)].filter(Boolean).join(", ");
  const row = el("li", {}, el("span", { className: "source", textContent: copy.source }));
  if (details) row.append(" ", el("span", { className: "detail", textContent: details }));
  const buttons = el("div", { className: "formats" });
  if (!copy.formats.length) {
    buttons.append(el("a", {
      className: "visit", href: copy.page, target: "_blank", rel: "noreferrer", textContent: "Open download page",
    }));
  }
  for (const format of copy.formats) buttons.append(formatButton(copy, format));
  row.append(buttons);
  const failed = copy.formats.map((f) => jobs.get(`${copy.ref}|${f}`)).find((j) => j?.state === "failed");
  if (failed) row.append(el("p", { className: "problem", textContent: `Download failed: ${failed.error}` }));
  return row;
}

function formatButton(copy, format) {
  const id = `${copy.ref}|${format}`;
  const button = el("button", { type: "button", className: "get" });
  button.dataset.id = id;
  button.addEventListener("click", () => {
    const job = jobs.get(id);
    if (job?.state === "running") api("cancel", { job: job.job });
    else download(copy, format, id);
  });
  paintButton(button, format, copy.source);
  return button;
}

function paintButton(button, format, source) {
  const job = jobs.get(button.dataset.id);
  const part = job?.total ? job.done / job.total : 0;
  const running = job?.state === "running";
  button.style.setProperty("--done", running ? Math.max(part, 0.04) : 0);
  button.classList.toggle("saved", job?.state === "done");
  button.textContent = running
    ? job.total ? `${Math.floor(part * 100)}%` : job.done ? `${(job.done / 1e6).toFixed(1)} MB` : "Starting"
    : job?.state === "done" ? `${format} saved` : format;
  button.setAttribute("aria-label", running
    ? `Cancel ${format} download from ${source}`
    : job?.state === "done" ? `${format} saved. Download it again` : `Download ${format} from ${source}`);
}

async function download(copy, format, id) {
  const book = current;
  const { key, title, author, year } = book;
  const job = { state: "running", done: 0, total: 0 };
  jobs.set(id, job);
  if (current === book) fillBook();
  const repaint = () => {
    const button = [...document.querySelectorAll(".get")].find((b) => b.dataset.id === id);
    if (button) paintButton(button, format, copy.source);
  };
  // fillBook() replaced the button that was clicked, so put the keyboard focus back on it.
  [...document.querySelectorAll(".get")].find((b) => b.dataset.id === id)?.focus();
  try {
    job.job = (await api("download", { ref: copy.ref, format, book: { key, title, author, year } })).job;
    while (job.state === "running") {
      await new Promise((r) => setTimeout(r, 200));
      Object.assign(job, await api(`jobs/${job.job}`));
      repaint();
    }
  } catch (error) {
    Object.assign(job, { state: "failed", error: error.message });
  }
  if (job.state === "done") {
    await loadShelf();
    if (current?.key === key) {
      flyToShelf();
      $("book-note").textContent = "";
    }
  }
  if (job.state === "cancelled") jobs.delete(id);
  if (current?.key === key) {
    const hadFocus = document.activeElement?.dataset?.id === id;
    fillBook();
    if (hadFocus) [...document.querySelectorAll(".get")].find((b) => b.dataset.id === id)?.focus();
  }
}

// A small copy of the cover flies to the My shelf button.
function flyToShelf() {
  const from = $("book").getBoundingClientRect();
  const button = $("shelf-button").getBoundingClientRect();
  const picture = scene.reading?.picture;
  if (!picture || !button.width || matchMedia("(prefers-reduced-motion: reduce)").matches) return;
  const copy = el("canvas", { className: "flying", width: picture.width, height: picture.height });
  copy.getContext("2d").drawImage(picture, 0, 0);
  copy.style.width = "165px";
  document.body.append(copy);
  const x = from.left + from.width / 4 - 82;
  const y = from.top + from.height / 2 - 120;
  const endX = button.left + button.width / 2 - 82;
  const endY = button.top + button.height / 2 - 120;
  copy.animate(
    [
      { transform: `translate(${x}px, ${y}px) scale(.6)`, opacity: 0 },
      { transform: `translate(${x}px, ${y - 24}px) scale(1)`, opacity: 1, offset: 0.25 },
      { transform: `translate(${endX}px, ${endY}px) scale(.12)`, opacity: 1 },
    ],
    { duration: 900, easing: "cubic-bezier(.5, 0, .2, 1)" },
  ).finished.finally(() => copy.remove());
}

// Clicking a classic opens it at once with Gutenberg's copy, then adds what the others have.
async function openClassic(item) {
  const { book } = item;
  const own = {
    ref: `Gutenberg:${book.id}`, source: "Gutenberg", year: "", language: "EN",
    formats: ["EPUB", "MOBI", "TXT"], page: "",
  };
  const opened = { ...book, year: "", copies: [own], note: "Checking other libraries…" };
  openBook(opened, $("query"), item);
  const surname = book.author.split(" ").pop();
  try {
    await streamSearch(`${book.title} ${surname}`, null, undefined, (u) => {
      const match = u.books.find((b) => b.key === book.key);
      if (match) {
        const others = match.copies.filter((c) => c.ref !== own.ref);
        opened.copies = [own, ...others].sort((a, b) => (b.source === "Gutenberg") - (a.source === "Gutenberg"));
        opened.year = match.year;
      }
      opened.note = u.pending.length ? `Still checking ${listNames(u.pending)}.` : "";
      if (current === opened) fillBookKeepingFocus();
    });
  } catch {
    opened.note = "Couldn't check the other libraries.";
    if (current === opened) fillBookKeepingFocus();
  }
}

function fillBookKeepingFocus() {
  const id = document.activeElement?.dataset?.id;
  fillBook();
  if (id) [...document.querySelectorAll(".get")].find((b) => b.dataset.id === id)?.focus();
}

// -- My shelf -----------------------------------------------------------------
async function loadShelf() {
  shelf = await api("shelf");
  $("shelf-count").textContent = shelf.books.length || "";
  $("folder").value = shelf.folder;
}

async function openShelf() {
  searching?.abort();
  await loadShelf();
  setView("shelf");
  settled = false;
  show([]);
  scene.highlight([]);
  scene.showArc("shelf");
  $("query").value = "";
  if (!shelf.books.length) {
    say("");
    message("Your shelf is empty", "Books you download are kept here, ready to open.");
    return;
  }
  say(shelf.books.length === 1 ? "1 book on your shelf." : `${shelf.books.length} books on your shelf.`);
  show(shelf.books.map((b) => ({ ...b, coverRef: b.ref, copies: [], note: "" })));
}

function findOtherCopies() {
  const button = el("button", {
    type: "button", className: "get", textContent: "Search",
    onclick: () => {
      const query = current.title;
      closeBook();
      $("query").value = query;
      search(query);
    },
  });
  return el("li", {}, el("span", { textContent: "See every library that has this book." }), el("div", { className: "formats" }, button));
}

// -- Start --------------------------------------------------------------------
function frame(still) {
  placeLabels(still);
  if (!current || !scene.reading) return;
  const r = scene.pageRect();
  const page = $("book");
  page.classList.toggle("single", scene.reading.single);
  page.style.width = `${r.width}px`;
  page.style.height = `${r.height}px`;
  page.style.transform = `translate(${r.x}px, ${r.y}px)`;
  if (scene.reading.open.value > 0.93 && !page.classList.contains("shown")) {
    page.classList.add("shown");
    $("book-title").focus({ preventScroll: true });
  }
}

function hoverClassic(item, event) {
  const tip = $("tip");
  tip.hidden = !item;
  if (!item) return;
  tip.replaceChildren(el("b", { textContent: item.book.title }), item.book.author);
  const x = Math.min(event.clientX + 16, innerWidth - 290);
  tip.style.transform = `translate(${x}px, ${Math.min(event.clientY + 18, innerHeight - 80)}px)`;
}

async function start() {
  const [list] = await Promise.all([
    fetch("classics.json").then((r) => r.json()),
    document.fonts.load("700 40px Alegreya"),
    document.fonts.load("500 20px 'Alegreya Sans'"),
  ]);
  classics = list.map((b) => ({ ...b, coverRef: `Gutenberg:${b.id}` }));
  try {
    scene = new LibraryScene($("scene"), {
      onFrame: frame,
      onHoverClassic: hoverClassic,
      onPickClassic: openClassic,
      onExplore: () => (settled = true),
      onOutside: closeBook,
    });
  } catch {
    message("This computer can't show the 3D library", "Simple mode has the same books in a plain list.",
      ["Open simple mode", () => api("simple", {})]);
    return;
  }
  scene.build(classics);
  for (const c of scene.classics) c.words = ` ${fold(c.book.title)} ${fold(c.book.author)}`;

  $("search").addEventListener("submit", (e) => {
    e.preventDefault();
    const query = $("query").value.trim();
    if (query) search(query);
  });
  $("query").addEventListener("input", suggest);
  $("back").addEventListener("click", goHome);
  $("shelf-button").addEventListener("click", openShelf);
  $("book-close").addEventListener("click", closeBook);
  $("simple").addEventListener("click", () =>
    api("simple", {}).then(() => say("Simple mode is opening in its own window."), (e) => say(e.message)));
  $("folder-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      $("folder").value = (await api("folder", { folder: $("folder").value.trim() })).folder;
      say("Folder saved. New downloads go there.");
    } catch (error) {
      say(error.message);
    }
  });
  $("folder-choose").addEventListener("click", async () => {
    $("folder").value = (await api("folder", { choose: true })).folder;
  });
  addEventListener("keydown", (e) => {
    if (e.key === "Escape") {
      if (current) closeBook();
      else if (view !== "home") goHome();
      else if ($("query").value) {
        $("query").value = "";
        suggest();
      }
    } else if (e.key === "Tab" && current) keepFocusInBook(e);
    else moveFocus(e);
  });
  const ping = async () => {
    const { picker } = await api("ping");
    $("folder-choose").hidden = !picker;
    $("folder-save").hidden = picker;
  };
  ping();
  setInterval(() => ping().catch(() => {}), 45000);
  loadShelf();
  suggest();
  $("query").focus();
}

function keepFocusInBook(event) {
  const items = [...$("book").querySelectorAll("button, a")];
  const first = items[0];
  const last = items[items.length - 1];
  const active = document.activeElement;
  if (event.shiftKey && (active === first || active === $("book-title"))) {
    last.focus();
    event.preventDefault();
  } else if (!event.shiftKey && active === last) {
    first.focus();
    event.preventDefault();
  }
}

start();
