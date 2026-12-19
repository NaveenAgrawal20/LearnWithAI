"""Trace LearnWithAI's structure-based chunking on any text PDF.

Run with --help. The tutorial creates its own SQLite file and refuses to reuse
an existing file. It reads the app's local encoder model through retrieval.py.
"""

import argparse
import json
import sqlite3
from collections import defaultdict
from contextlib import closing
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import pymupdf

from learnwithai.providers import Failure
from learnwithai.retrieval import chunks_for, embed, page_layout

PARENT_BUDGET = 1200


@dataclass
class Child:
    page: int
    label: str
    start: int
    stop: int
    parent: int
    section: str
    body: str
    layout: list[dict]
    tokens: int


class TutorialJob:
    """Adapter for the production tokenizer and encoder helpers."""

    message = ""

    def check(self):
        # Python still handles Ctrl+C normally in this foreground process.
        pass


def read_children(doc, first, last, job):
    """Read page spans, split them, and trace each grouping decision."""
    headings = defaultdict(list)
    section = "Introduction"
    for _level, title, page_number in doc.get_toc():
        if 1 <= page_number < first:
            section = title
        elif first <= page_number <= last:
            headings[page_number].append(title)

    parent = 0
    parent_tokens = 0
    children = []
    for page_number in range(first, last + 1):
        page = doc[page_number - 1]
        body = page.get_text().strip()
        if sum(char.isalnum() for char in body) < 4:
            print(f"PDF p. {page_number} | skipped (insufficient text)")
            continue

        layout = page_layout(page, body)
        anchors = {0: section}
        for title in headings[page_number]:
            position = body.casefold().find(title.casefold())
            # Use page start when the bookmark title isn't in the extracted text.
            anchors[max(0, position)] = title
        print(f"PDF p. {page_number} | {len(body)} characters | anchors {anchors}")

        for begin, end in pairwise([*sorted(anchors), len(body)]):
            title = anchors[begin]
            section_changed = title != section
            section = title
            boundaries = [
                block["end"] - begin for block in layout if begin < block["end"] < end
            ]
            for start, stop, tokens in chunks_for(
                body[begin:end], begin, boundaries, "structure", job
            ):
                if not parent or section_changed:
                    reason = "first section" if not parent else "section changed"
                    parent += 1
                    parent_tokens = 0
                    section_changed = False
                    print(f"  Parent {parent} starts | {reason} | {section}")
                elif parent_tokens + tokens > PARENT_BUDGET:
                    print(
                        f"  Parent {parent} closes | "
                        f"{parent_tokens} + {tokens} > {PARENT_BUDGET}"
                    )
                    parent += 1
                    parent_tokens = 0
                    print(f"  Parent {parent} starts | same section | {section}")
                parent_tokens += tokens
                regions = [
                    block
                    for block in layout
                    if block["start"] < stop and block["end"] > start
                ]
                children.append(
                    Child(
                        page_number,
                        page.get_label(),
                        start,
                        stop,
                        parent,
                        section,
                        body[start:stop],
                        regions,
                        tokens,
                    )
                )
                print(
                    f"    Child {len(children):>3} | parent {parent:>2} | "
                    f"offsets [{start}, {stop}) | {tokens} tokens | "
                    f"parent total {parent_tokens}"
                )
    return children


def write_index(output, source, title, first, last, children, vectors):
    """Commit original spans and vectors together with their FTS5 rows."""
    with output.open("xb"):
        pass
    with closing(sqlite3.connect(output)) as db, db:
        db.execute("BEGIN")
        # Same chunk fields as LearnWithAI, plus a token count for the tutorial.
        db.execute("""
            CREATE TABLE study_chunks(
                id INTEGER PRIMARY KEY, book INTEGER, variant TEXT, page INTEGER,
                label TEXT, start INTEGER, stop INTEGER, parent INTEGER, section TEXT,
                body TEXT, layout TEXT, vec BLOB, tokens INTEGER
            )
        """)
        db.execute("""
            CREATE VIRTUAL TABLE chunk_terms USING
                fts5(section, body, tokenize='porter unicode61')
        """)
        db.execute("""
            CREATE TABLE books(
                id INTEGER PRIMARY KEY, path TEXT, title TEXT,
                first_page INTEGER, last_page INTEGER
            )
        """)
        db.execute(
            "INSERT INTO books VALUES (1, ?, ?, ?, ?)",
            (str(source), title, first, last),
        )

        for child, vector in zip(children, vectors, strict=True):
            cursor = db.execute(
                """
                INSERT INTO study_chunks
                    (book, variant, page, label, start, stop, parent, section,
                     body, layout, vec, tokens)
                VALUES (1, 'structure', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    child.page,
                    child.label,
                    child.start,
                    child.stop,
                    child.parent,
                    child.section,
                    child.body,
                    json.dumps(child.layout),
                    vector.tobytes(),
                    child.tokens,
                ),
            )
            db.execute(
                "INSERT INTO chunk_terms (rowid, section, body) VALUES (?, ?, ?)",
                (cursor.lastrowid, child.section, child.body),
            )


def show_parents(db, parent):
    """Inspect the persisted groups. For one group, also show its rebuilt text."""
    for row in db.execute("""
        SELECT parent, section, COUNT(*), MIN(page), MAX(page), SUM(tokens)
        FROM study_chunks
        GROUP BY parent, section
        ORDER BY parent
    """):
        number, title, count, first, last, tokens = row
        print(
            f"  Parent {number} | PDF pp. {first}-{last} | {count} children | {tokens} tokens | {title}"
        )

    if parent is None:
        return
    rows = db.execute(
        """
        SELECT id, page, start, stop, body FROM study_chunks
        WHERE parent = ? ORDER BY page, start
    """,
        (parent,),
    ).fetchall()
    if not rows:
        raise ValueError(f"Parent {parent} does not exist.")
    previous_end = {}
    for child_id, page, start, stop, body in rows:
        # Adjacent children on a page can cover the same characters.
        begin = max(start, previous_end.get(page, 0))
        if begin < stop:
            print(f"\nPDF p. {page} | child {child_id} | offsets [{begin}, {stop})")
            print(body[begin - start :])
        previous_end[page] = max(stop, previous_end.get(page, 0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    build = commands.add_parser("build", help="read a PDF and create a tutorial index")
    build.add_argument("pdf", type=Path)
    build.add_argument(
        "--start", type=int, default=1, help="first PDF page, counted from 1"
    )
    build.add_argument(
        "--pages", type=int, default=10, help="maximum pages to read (default 10)"
    )
    build.add_argument("--output", type=Path, required=True, help="new SQLite file")
    inspect = commands.add_parser("inspect", help="read the stored parent groups")
    inspect.add_argument("database", type=Path)
    inspect.add_argument(
        "--parent", type=int, help="show expanded text for this parent"
    )
    args = parser.parse_args()

    try:
        if args.command == "inspect":
            uri = args.database.resolve().as_uri() + "?mode=ro"
            with closing(sqlite3.connect(uri, uri=True)) as db:
                show_parents(db, args.parent)
            return

        source, output = args.pdf.resolve(), args.output.resolve()
        if output.exists():
            raise ValueError(f"Choose a new output file. Already exists: {output}")
        if output.suffix.lower() not in (".sqlite", ".sqlite3", ".db"):
            raise ValueError("Give the output a .sqlite, .sqlite3, or .db extension.")
        if args.start < 1 or args.pages < 1:
            raise ValueError("--start and --pages must be positive.")

        job = TutorialJob()
        with pymupdf.open(source) as doc:
            if not doc.is_pdf or doc.needs_pass:
                raise ValueError("Choose an unlocked PDF.")
            if args.start > len(doc):
                raise ValueError(
                    f"First page is past the end of this {len(doc)}-page PDF."
                )
            last = min(len(doc), args.start + args.pages - 1)
            title = doc.metadata.get("title") or source.stem
            print(f"Reading PDF pages {args.start}-{last}")
            children = read_children(doc, args.start, last, job)

        if not children:
            raise ValueError(
                "These pages have insufficient searchable text. Try a page range with a text layer."
            )

        print(f"Embedding {len(children)} children with the local BGE model")
        vectors = embed(
            [child.section + "\n" + child.body for child in children], job, "Embedding"
        )
        output.parent.mkdir(parents=True, exist_ok=True)
        write_index(output, source, title, args.start, last, children, vectors)
        print(f"Saved {len(children)} children to {output}")
        with closing(sqlite3.connect(output)) as db:
            show_parents(db, None)
    except (Failure, OSError, RuntimeError, ValueError, sqlite3.Error) as exc:
        parser.exit(1, f"{exc}\n")


if __name__ == "__main__":
    main()
