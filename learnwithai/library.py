import re
import sqlite3
import threading
from contextlib import closing

import pymupdf

from .config import settings
from .providers import Failure

HOME = settings().paths.data_dir
ROOT = settings().paths.books_dir
pdf_lock = threading.Lock()


def db():
    c = sqlite3.connect(HOME / "study.sqlite", timeout=20)
    c.row_factory = sqlite3.Row
    return c


def setup():
    HOME.mkdir(exist_ok=True, parents=True)
    with closing(db()) as c:
        c.executescript("""
        PRAGMA journal_mode=WAL;
        CREATE TABLE IF NOT EXISTS books(id INTEGER PRIMARY KEY,path TEXT UNIQUE,title TEXT,
            stamp TEXT,pages INTEGER,empty INTEGER,status TEXT);
        CREATE VIRTUAL TABLE IF NOT EXISTS passages USING fts5(book UNINDEXED,page UNINDEXED,
            label UNINDEXED,content, tokenize='porter unicode61');
        CREATE TABLE IF NOT EXISTS topics(id INTEGER PRIMARY KEY,title TEXT,goal TEXT,decisions TEXT,
            questions TEXT,constraints_text TEXT,updated TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS turns(id INTEGER PRIMARY KEY,topic INTEGER,question TEXT,
            brief TEXT,answer TEXT,provider TEXT,requested TEXT,confirmed TEXT,refs TEXT,
            created TIMESTAMP DEFAULT CURRENT_TIMESTAMP);
        CREATE TABLE IF NOT EXISTS artifacts(id INTEGER PRIMARY KEY,topic INTEGER,name TEXT,
            content TEXT,turn_id INTEGER);
        CREATE TABLE IF NOT EXISTS prefs(name TEXT PRIMARY KEY,value TEXT);
        """)


def book_path(relative):
    path = (ROOT / relative).resolve()
    if (
        not path.is_relative_to(ROOT)
        or path.suffix.lower() != ".pdf"
        or not path.is_file()
    ):
        raise Failure("Choose a PDF under Documents/books.")
    return path


def stamp(path):
    stat = path.stat()
    return f"{stat.st_size}-{stat.st_mtime_ns}"


def edition_available(row):
    """A historical citation may be read only from the same indexed edition."""
    try:
        return stamp(book_path(row["path"])) == row["stamp"]
    except (Failure, OSError):
        return False


def current_path(row):
    if not edition_available(row):
        raise Failure(
            "Original PDF is missing or changed. Scan its folder to find a move or index the new edition."
        )
    return book_path(row["path"])


def index(relative, job):
    from .catalog import process

    return process(relative, job)


def render(key, page):
    with closing(db()) as c:
        row = c.execute("SELECT * FROM books WHERE id=?", (key,)).fetchone()
        if not row or not 1 <= page <= row["pages"]:
            raise Failure("Page unavailable.")
        path = current_path(row)
        with pdf_lock, pymupdf.open(path) as doc:
            p = doc[page - 1]
            scale = min(2.2, 2300 / max(p.rect.width, p.rect.height))
            image = p.get_pixmap(matrix=pymupdf.Matrix(scale, scale)).tobytes("png")
            label = p.get_label()
        current_path(row)
        return image, label


STOP = {
    "a",
    "an",
    "and",
    "how",
    "why",
    "to",
    "when",
    "what",
    "which",
    "in",
    "is",
    "does",
    "do",
    "are",
    "me",
    "by",
    "the",
    "of",
    "on",
    "from",
    "with",
    "for",
    "it",
    "this",
    "can",
    "i",
    "my",
    "that",
    "explain",
    "about",
    "as",
    "be",
    "its",
    "if",
}


def search(book, question, top_k=3, passage_length=900):
    with closing(db()) as conn:
        row = conn.execute("SELECT * FROM books WHERE id=?", (book,)).fetchone()
    if not row or not edition_available(row):
        return []
    terms = list(
        dict.fromkeys(t for t in re.findall(r"\w+", question.lower()) if t not in STOP)
    )[:24]
    if not terms:
        return []
    expr = " OR ".join('"' + t + '"' for t in terms)
    # Keep verbatim line breaks and indentation inside each excerpt.
    with closing(db()) as c:
        rows = c.execute(
            """SELECT title,book,page,label,content,bm25(passages) AS score
              FROM passages JOIN books ON books.id=passages.book
              WHERE passages MATCH ? AND book=? ORDER BY score LIMIT 24""",
            (expr, book),
        )
        matches = []
        for row in rows:
            body = row["content"]
            offsets = [
                m.start()
                for m in re.finditer(
                    r"\b(?:" + "|".join(terms) + r")\b", body, re.IGNORECASE
                )
            ]
            lead = min(260, passage_length // 3)
            candidates = [
                max(0, min(n - lead, len(body) - passage_length)) for n in offsets
            ] or [0]
            start = max(
                candidates,
                key=lambda n: len(
                    set(terms).intersection(
                        re.findall(r"\w+", body[n : n + passage_length].lower())
                    )
                ),
            )
            chunk = body[start : start + passage_length]
            hits = len(set(terms).intersection(re.findall(r"\w+", chunk.lower())))
            rank = hits - row["score"] * min(1, len(chunk) / 500)
            matches.append(
                (
                    rank,
                    {
                        "title": row["title"],
                        "book": book,
                        "page": row["page"],
                        "label": row["label"],
                        "text": chunk,
                    },
                )
            )
        best = [item for _, item in sorted(matches, key=lambda x: -x[0])[:top_k]]
        for item in best:
            item["text"] += carried_over(c, book, item["page"], item["text"])
        return best


def carried_over(c, book, page, text):
    """The rest of a sentence that the page break cut off, from the next page."""
    end = text.rstrip()
    if not end or end[-1] in ".!?:":
        return ""
    here = c.execute(
        "SELECT content FROM passages WHERE book=? AND page=?", (book, page)
    ).fetchone()
    if not here or not here["content"].rstrip().endswith(end[-80:]):
        return ""
    after = c.execute(
        "SELECT content FROM passages WHERE book=? AND page=?", (book, page + 1)
    ).fetchone()
    if not after:
        return ""
    head = after["content"][:500]
    stop = head.rfind(". ")
    head = head[: stop + 1] if stop > 0 else head
    return "\n(continues on PDF p. " + str(page + 1) + ")\n" + head
