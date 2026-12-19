"""Persistent PDF queue. A file becomes searchable only after its edition commits."""

import hashlib
import os
import threading
from contextlib import closing
from pathlib import Path

from . import library as lib
from .providers import Failure

# PDF operations share PyMuPDF's lock with the reader. Release it between batches.
BATCH_SIZE = 12
process_lock = threading.Lock()
stop = threading.Event()
wake = threading.Event()


def setup():
    with closing(lib.db()) as db, db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS catalog(
            path TEXT PRIMARY KEY, stamp TEXT, state TEXT, issue TEXT DEFAULT '',
            book INTEGER, digest TEXT, page INTEGER DEFAULT 0, total INTEGER DEFAULT 0);
        CREATE TABLE IF NOT EXISTS catalog_pages(
            path TEXT, page INTEGER, label TEXT, body TEXT, PRIMARY KEY(path,page));
        CREATE TABLE IF NOT EXISTS book_digests(book INTEGER PRIMARY KEY, digest TEXT);
        """)
        db.execute("UPDATE catalog SET state='pending' WHERE state='indexing'")
        db.execute("INSERT OR IGNORE INTO prefs VALUES('catalog_paused','1')")


def paused(db):
    return (
        db.execute("SELECT value FROM prefs WHERE name='catalog_paused'").fetchone()[0]
        == "1"
    )


def control(action):
    with closing(lib.db()) as db, db:
        db.execute(
            "UPDATE prefs SET value=? WHERE name='catalog_paused'",
            ("1" if action == "pause" else "0",),
        )
    wake.set()
    return status()


def status():
    with closing(lib.db()) as db:
        return {
            "paused": paused(db),
            "pilot_done": db.execute(
                "SELECT 1 FROM prefs WHERE name='catalog_sample_done'"
            ).fetchone()
            is not None,
            "files": [
                display_file(row)
                for row in db.execute("SELECT * FROM catalog ORDER BY path")
            ],
        }


def display_file(row):
    item = dict(row)
    try:
        if lib.stamp(Path(item["path"])) != item["stamp"]:
            item.update(
                state="pending", issue="PDF changed. Scan to queue its new edition."
            )
    except OSError:
        item.update(
            state="missing", issue="Original PDF unavailable. Scan to find a move."
        )
    return item


def digest(path, job):
    sha = hashlib.sha256()
    with path.open("rb") as pdf:
        while block := pdf.read(1024 * 1024):
            job.check()
            sha.update(block)
    return sha.hexdigest()


def scan(folder, full, limit, job):
    root = (lib.ROOT / folder).resolve()
    if not root.is_relative_to(lib.ROOT) or not root.is_dir():
        raise Failure("Choose a folder inside Documents/books.")
    if full:
        with closing(lib.db()) as db:
            if not db.execute(
                "SELECT 1 FROM prefs WHERE name='catalog_sample_done'"
            ).fetchone():
                raise Failure(
                    "Finish a small pilot batch before queuing a whole folder."
                )
    discovered = []
    for parent, dirs, files in os.walk(root):
        job.check()
        # Skip junctions and symlinks. The queue must stay inside the chosen folder.
        dirs[:] = sorted(
            d for d in dirs if (Path(parent) / d).resolve() == Path(parent) / d
        )
        for name in sorted(files):
            path = Path(parent) / name
            if path.suffix.lower() != ".pdf" or path.resolve() != path:
                continue
            try:
                discovered.append((str(path), lib.stamp(path)))
            except OSError:
                continue
            if not full and len(discovered) >= limit:
                break
        if not full and len(discovered) >= limit:
            break
    with closing(lib.db()) as db, db:
        for path, stamp in discovered:
            db.execute(
                """
                INSERT INTO catalog(path,stamp,state) VALUES(?,?,'pending')
                ON CONFLICT(path) DO UPDATE SET stamp=excluded.stamp,state='pending',issue=''
                WHERE catalog.stamp<>excluded.stamp OR catalog.state IN ('failed','missing')
            """,
                (path, stamp),
            )
        for row in db.execute("SELECT path FROM catalog").fetchall():
            path = Path(row["path"])
            if path.is_relative_to(root) and not path.is_file():
                db.execute(
                    "UPDATE catalog SET state='missing',issue='Original PDF is unavailable.' WHERE path=?",
                    (str(path),),
                )
    wake.set()
    return {"queued": len(discovered)}


class Interrupted(Exception):
    """The worker noticed a pause or shutdown between pages."""


class WorkerJob:
    message = ""

    def check(self):
        if stop.is_set():
            raise Interrupted
        with closing(lib.db()) as db:
            if paused(db):
                raise Interrupted


def process(relative, job, *, background=False):
    path = lib.book_path(relative)
    with process_lock:
        return index_pdf(path, job, background=background)


def index_pdf(path, job, *, background=False):
    path_string = str(path)
    stamp = lib.stamp(path)
    with closing(lib.db()) as db, db:
        db.execute(
            """
            INSERT INTO catalog(path,stamp,state) VALUES(?,?,'indexing')
            ON CONFLICT(path) DO UPDATE SET state='indexing',issue=''
        """,
            (path_string, stamp),
        )
    try:
        return index_edition(path, stamp, job, background)
    except Interrupted:
        set_state(path_string, "pending", "Paused at the last saved batch.")
        raise
    except Exception as error:
        # A manual job can be cancelled through the existing job API too.
        cancelled = getattr(job, "cancel", None)
        state = "pending" if cancelled is not None and cancelled.is_set() else "failed"
        set_state(path_string, state, str(error)[:300])
        raise


def set_state(path, state, issue):
    with closing(lib.db()) as db, db:
        db.execute(
            "UPDATE catalog SET state=?,issue=? WHERE path=?", (state, issue, path)
        )


def finish(db, path, book):
    row = db.execute("SELECT * FROM books WHERE id=?", (book,)).fetchone()
    state = "ocr-needed" if row["empty"] else "indexed"
    db.execute(
        "UPDATE catalog SET book=?,state=?,issue=?,page=?,total=? WHERE path=?",
        (book, state, row["status"], row["pages"], row["pages"], path),
    )
    db.execute("DELETE FROM catalog_pages WHERE path=?", (path,))
    db.execute("INSERT OR IGNORE INTO prefs VALUES('catalog_sample_done','1')")
    return dict(row)


def index_edition(path, stamp, job, background):
    path_string = str(path)
    fingerprint = digest(path, job)
    with closing(lib.db()) as db, db:
        existing = db.execute(
            "SELECT * FROM books WHERE path=?", (path_string,)
        ).fetchone()
        if existing and existing["stamp"] == stamp:
            saved = db.execute(
                "SELECT digest FROM book_digests WHERE book=?", (existing["id"],)
            ).fetchone()
            if not saved or saved[0] == fingerprint:
                db.execute(
                    "INSERT OR IGNORE INTO book_digests VALUES(?,?)",
                    (existing["id"], fingerprint),
                )
                db.execute(
                    "UPDATE catalog SET stamp=?,digest=? WHERE path=?",
                    (stamp, fingerprint, path_string),
                )
                return finish(db, path_string, existing["id"])
        # Only reattach an old ID when the bytes match and its original file is gone.
        candidates = db.execute(
            """
            SELECT books.* FROM books JOIN book_digests ON book_digests.book=books.id
            WHERE digest=? ORDER BY id
        """,
            (fingerprint,),
        ).fetchall()
        moved = next(
            (
                row
                for row in candidates
                if row["path"] != path_string and not lib.edition_available(row)
            ),
            None,
        )
        entry = db.execute(
            "SELECT * FROM catalog WHERE path=?", (path_string,)
        ).fetchone()
        checkpoint = entry["page"] if entry["digest"] == fingerprint else 0
        if not checkpoint:
            db.execute("DELETE FROM catalog_pages WHERE path=?", (path_string,))
        db.execute(
            "UPDATE catalog SET stamp=?,digest=?,page=? WHERE path=?",
            (stamp, fingerprint, checkpoint, path_string),
        )
    if moved:
        return publish(path, stamp, fingerprint, moved["id"], "", 0, job)

    with lib.pdf_lock, lib.pymupdf.open(path) as pdf:
        if pdf.needs_pass:
            raise Failure("Locked PDF. Unlock a copy before indexing.")
        title = pdf.metadata.get("title") or path.stem
        total = len(pdf)
    for first in range(checkpoint, total, BATCH_SIZE):
        job.check()
        if lib.stamp(path) != stamp:
            raise Failure("PDF changed during indexing. Scan again.")
        batch = []
        with lib.pdf_lock, lib.pymupdf.open(path) as pdf:
            for i in range(first, min(first + BATCH_SIZE, total)):
                page = pdf[i]
                body = page.get_text().strip()
                if sum(ch.isalnum() for ch in body) < 4:
                    body = ""
                batch.append((path_string, i + 1, page.get_label(), body))
        with closing(lib.db()) as db, db:
            db.executemany(
                "INSERT OR REPLACE INTO catalog_pages VALUES(?,?,?,?)", batch
            )
            db.execute(
                "UPDATE catalog SET page=?,total=? WHERE path=?",
                (batch[-1][1], total, path_string),
            )
        job.message = f"PDF page {batch[-1][1]} of {total}"
        if background:
            stop.wait(0.04)  # Give reader requests time to take the PDF lock.
    return publish(path, stamp, fingerprint, None, title, total, job)


def publish(path, stamp, fingerprint, moved_id, title, total, job):
    job.check()
    if lib.stamp(path) != stamp:
        raise Failure("PDF changed before publication. Scan again.")
    path_string = str(path)
    with closing(lib.db()) as db, db:
        # Keep old IDs and extracts for saved citations. The archived path cannot open.
        db.execute(
            "UPDATE books SET path='archived-edition:'||id WHERE path=?", (path_string,)
        )
        if moved_id:
            db.execute(
                "UPDATE books SET path=?,stamp=? WHERE id=?",
                (path_string, stamp, moved_id),
            )
            book = moved_id
        else:
            count = db.execute(
                "SELECT count(*) FROM catalog_pages WHERE path=? AND body<>''",
                (path_string,),
            ).fetchone()[0]
            empty = total - count
            label = "Needs OCR" if not count else "Indexed"
            if count and empty:
                label += f" · {empty} blank or image pages may need OCR"
            book = db.execute(
                "INSERT INTO books(path,title,stamp,pages,empty,status) VALUES(?,?,?,?,?,?)",
                (path_string, title, stamp, total, empty, label),
            ).lastrowid
            db.execute(
                """
                INSERT INTO passages(book,page,label,content)
                SELECT ?,page,label,body FROM catalog_pages WHERE path=? AND body<>''
            """,
                (book, path_string),
            )
            db.execute("INSERT INTO book_digests VALUES(?,?)", (book, fingerprint))
        return finish(db, path_string, book)


def worker():
    while not stop.is_set():
        with closing(lib.db()) as db:
            row = (
                None
                if paused(db)
                else db.execute(
                    "SELECT path FROM catalog WHERE state='pending' ORDER BY path LIMIT 1"
                ).fetchone()
            )
        if not row:
            wake.wait(1)
            wake.clear()
            continue
        try:
            process(row["path"], WorkerJob(), background=True)
        except Interrupted:
            continue
        except Exception as error:  # noqa: BLE001 - isolate failures to the current PDF.
            set_state(row["path"], "failed", str(error)[:300])
