"""Local text retrieval, with atomic per-book indexes and page-anchored source spans."""

import bisect
import itertools
import json
import re
import time
from contextlib import closing
from functools import lru_cache

from . import library as lib
from .providers import Failure


def setup():
    with closing(lib.db()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS study_chunks(
          id INTEGER PRIMARY KEY,book INTEGER,variant TEXT,page INTEGER,label TEXT,
          start INTEGER,stop INTEGER,parent INTEGER,section TEXT,body TEXT,layout TEXT,vec BLOB);
        CREATE INDEX IF NOT EXISTS chunk_scope ON study_chunks(book,variant);
        CREATE VIRTUAL TABLE IF NOT EXISTS chunk_terms USING fts5(section,body,tokenize='porter unicode61');
        CREATE TABLE IF NOT EXISTS retrieval_builds(book INTEGER,variant TEXT,stamp TEXT,seconds REAL,
          chunks INTEGER,PRIMARY KEY(book,variant));
        """)


@lru_cache(maxsize=2)
def model(kind):
    try:
        import onnxruntime as ort
        from tokenizers import Tokenizer
    except ImportError as error:
        raise Failure(
            "Install LearnWithAI with its optional retrieval extra to build chunk indexes."
        ) from error
    path = lib.HOME / "models" / kind
    if not (path / "model_quantized.onnx").is_file():
        raise Failure(
            "Run Setup-Retrieval.ps1 or see the setup instructions to install local retrieval models."
        )
    tok = Tokenizer.from_file(str(path / "tokenizer.json"))
    opts = ort.SessionOptions()
    opts.intra_op_num_threads = 4
    opts.inter_op_num_threads = 1
    session = ort.InferenceSession(
        str(path / "model_quantized.onnx"), opts, providers=["CPUExecutionProvider"]
    )
    return tok, session


def infer(items, kind="encoder"):
    tok, session = model(kind)
    import numpy as np

    enc = tok.encode_batch(items)
    seqs = []
    for e in enc:
        ids = e.ids
        types = e.type_ids
        if len(ids) > 512:
            ids = ids[:511] + [ids[-1]]
            types = types[:511] + [types[-1]]
        seqs.append((ids, types))
    width = max(len(ids) for ids, _ in seqs)
    inputs = {
        i.name: np.zeros((len(items), width), dtype=np.int64)
        for i in session.get_inputs()
    }
    for j, (ids, types) in enumerate(seqs):
        n = len(ids)
        inputs["input_ids"][j, :n] = ids
        inputs["attention_mask"][j, :n] = 1
        inputs["token_type_ids"][j, :n] = types
    out = session.run(None, inputs)[0]
    if kind == "reranker":
        return out[:, 0]
    cls = out[:, 0, :]
    return cls / np.maximum(np.linalg.norm(cls, axis=1, keepdims=True), 1e-12)


def embed(items, job, stage):
    try:
        import numpy as np
    except ImportError as error:
        raise Failure(
            "Install LearnWithAI with its optional retrieval extra to build chunk indexes."
        ) from error
    # Length bucketing keeps short passages out of long padded batches.
    order = sorted(range(len(items)), key=lambda i: len(items[i]))
    matrix = np.empty((len(items), 384), np.float32)
    for n in range(0, len(order), 12):
        job.check()
        batch = order[n : n + 12]
        job.message = f"{stage} · {n + 1} of {len(order)}"
        matrix[batch] = infer([items[i] for i in batch])
    return matrix


def page_layout(page, body):
    """Map PDF text blocks to exact original offsets and PDF point rectangles."""
    result = []
    cursor = 0
    for block in page.get_text("dict", flags=0)["blocks"]:
        lines = block.get("lines", [])
        spans = [s for line in lines for s in line["spans"]]
        text = "\n".join(
            "".join(s["text"] for s in line["spans"]) for line in lines
        ).strip()
        pos = body.find(text, cursor) if text else -1
        if pos < 0:
            continue
        cursor = pos + len(text)
        kind = "paragraph"
        if any(s["flags"] & 8 or "mono" in s["font"].lower() for s in spans):
            kind = "code"
        elif re.match(r"(Figure|Table|Equation)\s+\d", text):
            kind = text.split()[0].lower()
        elif re.search(r"[∑∇∂∫√≈≤≥∈]|[\w)]\s*=\s*[\w(]", text):
            kind = "equation"
        result.append({"start": pos, "end": cursor, "box": block["bbox"], "kind": kind})
    return result


def chunks_for(body, base, boundaries, variant, job):
    # Token offsets address the original string, including indentation and line breaks.
    offsets = model("encoder")[0].encode(body, add_special_tokens=False).offsets
    if not offsets:
        return
    starts = [p[0] for p in offsets]
    bounds = set(boundaries)
    bounds.update(m.end() for m in re.finditer(r"(?<=[.!?])\s+(?=[A-Z])|\n\s*\n", body))
    breaks = sorted({bisect.bisect_left(starts, x) for x in bounds if x > 0})
    sim = {}
    if variant == "semantic" and len(starts) > 384:
        import numpy as np

        cuts = [0] + [i for i in breaks if 0 < i < len(starts)] + [len(starts)]
        # Compare meaning on either side of natural breaks, in short local windows.
        mids = cuts[1:-1]
        if mids:
            parts = [body[starts[max(0, i - 48)] : starts[i]] for i in mids] + [
                body[starts[i] : offsets[min(i + 48, len(starts)) - 1][1]] for i in mids
            ]
            v = embed(parts, job, "Evaluating semantic boundaries")
            sim = dict(zip(mids, np.sum(v[: len(mids)] * v[len(mids) :], axis=1)))
    first = 0
    while first < len(starts):
        last = len(starts)
        if last - first > 384:
            candidates = [i for i in breaks if first + 220 <= i <= first + 384]
            last = (
                min(candidates, key=lambda i: (sim.get(i, 1), abs(i - first - 320)))
                if candidates
                else first + 320
            )
        start = 0 if first == 0 else starts[first]
        end = len(body) if last == len(starts) else starts[last]
        yield base + start, base + end, last - first
        if last == len(starts):
            break
        first = last - 48


def build(book, variant, job):
    started = time.monotonic()
    with closing(lib.db()) as db:
        b = db.execute("select * from books where id=?", (book,)).fetchone()
        if not b:
            raise Failure("Index the PDF first.")
        path = lib.current_path(b)
        if lib.stamp(path) != b["stamp"]:
            raise Failure("Original PDF changed.")
        ready = db.execute(
            "select chunks from retrieval_builds where book=? and variant=? and stamp=?",
            (book, variant, b["stamp"]),
        ).fetchone()
        if ready:
            return {"chunks": ready[0], "cached": True}
        pages = {
            r["page"]: r
            for r in db.execute("select * from passages where book=?", (book,))
        }
    records = []
    parent = 0
    parent_size = 0
    section = "Introduction"
    with lib.pdf_lock, lib.pymupdf.open(path) as doc:
        toc = {}
        for level, title, p in doc.get_toc():
            toc.setdefault(p, []).append(title)
        for i, page in enumerate(doc, 1):
            job.check()
            job.message = f"Reading layout · PDF page {i}/{len(doc)}"
            if i not in pages:
                continue
            row = pages[i]
            body = row["content"]
            layout = page_layout(page, body)
            anchors = {0: section}
            for title in toc.get(i, []):
                pos = body.casefold().find(title.casefold())
                anchors[max(0, pos)] = title
            keys = sorted(anchors) + [len(body)]
            for begin, end in itertools.pairwise(keys):
                if anchors[begin] != section:
                    parent += 1
                    parent_size = 0
                section = anchors[begin]
                for a, z, tokens in chunks_for(
                    body[begin:end],
                    begin,
                    [r["end"] - begin for r in layout if begin < r["end"] < end],
                    variant,
                    job,
                ):
                    if parent_size + tokens > 1200:
                        parent += 1
                        parent_size = 0
                    parent_size += tokens
                    boxes = [r for r in layout if r["start"] < z and r["end"] > a]
                    records.append(
                        (
                            book,
                            variant,
                            i,
                            row["label"],
                            a,
                            z,
                            parent,
                            section,
                            body[a:z],
                            json.dumps(boxes),
                        )
                    )
    if not records:
        raise Failure("No searchable text. Select a PDF with a text layer.")
    vectors = embed([r[7] + "\n" + r[8] for r in records], job, "Embedding passages")
    elapsed = round(time.monotonic() - started, 2)
    if lib.stamp(path) != b["stamp"]:
        raise Failure("PDF changed during indexing.")
    with closing(lib.db()) as db, db:
        job.check()
        for record, vector in zip(records, vectors):
            idx = db.execute(
                "insert into study_chunks(book,variant,page,label,start,stop,parent,section,body,layout,vec) values(?,?,?,?,?,?,?,?,?,?,?)",
                (*record, vector.tobytes()),
            ).lastrowid
            db.execute(
                "insert into chunk_terms(rowid,section,body) values(?,?,?)",
                (idx, record[7], record[8]),
            )
        db.execute(
            "insert into retrieval_builds values(?,?,?,?,?)",
            (book, variant, b["stamp"], elapsed, len(records)),
        )
    return {"chunks": len(records), "seconds": elapsed}


def ref_from(row, start=None, end=None):
    a = row["start"] if start is None else start
    z = row["stop"] if end is None else end
    return {
        "title": row["title"],
        "book": row["book"],
        "page": row["page"],
        "label": row["label"],
        "chunk": row["id"],
        "variant": row["variant"],
        "section": row["section"],
        "parent": row["parent"],
        "start": a,
        "end": z,
        "text": row["body"][a - row["start"] : z - row["start"]],
        "regions": [
            b for b in json.loads(row["layout"]) if b["start"] < z and b["end"] > a
        ],
    }


SELECT_CHUNK = "select c.*,b.title from study_chunks c join books b on b.id=c.book "


def context(chunk):
    with closing(lib.db()) as db:
        source = db.execute(SELECT_CHUNK + "where c.id=?", (chunk,)).fetchone()
        if not source:
            raise Failure("Passage unavailable.")
        lib.current_path(
            db.execute("SELECT * FROM books WHERE id=?", (source["book"],)).fetchone()
        )
        rows = db.execute(
            SELECT_CHUNK
            + "where c.book=? and c.variant=? and c.parent=? order by c.page,c.start",
            (source["book"], source["variant"], source["parent"]),
        )
        out = []
        ends = {}
        for row in rows:
            start = max(row["start"], ends.get(row["page"], 0))
            if start < row["stop"]:
                out.append(ref_from(row, start))
            ends[row["page"]] = row["stop"]
        return out


def search(books, question, k, length, mode, variant):
    started = time.perf_counter()
    if not books:
        return []
    with closing(lib.db()) as conn:
        books = sorted(
            {
                book
                for book in books
                if (
                    row := conn.execute(
                        "SELECT * FROM books WHERE id=?", (book,)
                    ).fetchone()
                )
                and lib.edition_available(row)
            }
        )
    if not books:
        return []
    marks = ",".join("?" for _ in books)
    params = (*books, variant)
    scope = f"c.book in ({marks}) and c.variant=?"
    terms = list(
        dict.fromkeys(
            t for t in re.findall(r"\w+", question.lower()) if t not in lib.STOP
        )
    )[:24]
    traces = {}

    def record(ids, name):
        for rank, i in enumerate(ids, 1):
            traces.setdefault(int(i), {})[name] = rank

    with closing(lib.db()) as db:
        ready = db.execute(
            f"select book from retrieval_builds where book in ({marks}) and variant=?",
            params,
        )
        if len(ready.fetchall()) != len(books):
            raise Failure(
                "Build this chunk index for each selected book in Retrieval settings."
            )
        if mode != "semantic" and terms:
            expr = " OR ".join('"' + t + '"' for t in terms)
            rows = db.execute(
                "select c.id from chunk_terms join study_chunks c on chunk_terms.rowid=c.id where "
                + scope
                + " and chunk_terms match ? order by bm25(chunk_terms,1.6,1),c.id limit 20",
                (*params, expr),
            )
            record([r[0] for r in rows], "keyword_rank")
        if mode != "keyword":
            try:
                import numpy as np
            except ImportError as error:
                raise Failure(
                    "Install LearnWithAI with its optional retrieval extra for vector search."
                ) from error
            q = infer(
                ["Represent this sentence for searching relevant passages: " + question]
            )[0]
            rows = db.execute(
                "select c.id,c.vec from study_chunks c where "
                + scope
                + " order by c.id",
                params,
            ).fetchall()
            matrix = np.frombuffer(b"".join(r[1] for r in rows), np.float32).reshape(
                -1, 384
            )
            best = np.argsort(-(matrix @ q), kind="stable")[:20]
            record([rows[i][0] for i in best], "vector_rank")
        for info in traces.values():
            info["rrf"] = sum(1 / (60 + v) for v in info.values())
        ranked = sorted(traces, key=lambda i: -traces[i]["rrf"])
        if not ranked:
            return []
        rows = {
            r["id"]: r
            for r in db.execute(
                SELECT_CHUNK + "where c.id in (" + ",".join("?" for _ in ranked) + ")",
                ranked,
            )
        }
    if mode == "reranked":
        pool = ranked[: max(k, 12)]
        scores = []
        for n in range(0, len(pool), 6):
            scores.extend(
                infer(
                    [
                        (question, rows[i]["section"] + "\n" + rows[i]["body"])
                        for i in pool[n : n + 6]
                    ],
                    "reranker",
                )
            )
        for i, s in zip(pool, scores):
            traces[i]["reranker_logit"] = round(float(s), 4)
        ranked = sorted(pool, key=lambda i: -traces[i]["reranker_logit"])
    out = []
    for i in ranked:
        row = rows[i]
        text = row["body"]
        # Prefer the window covering the most distinct whole query terms.
        hits = (
            list(
                re.finditer(
                    r"\b(?:" + "|".join(map(re.escape, terms)) + r")\b",
                    text,
                    re.IGNORECASE,
                )
            )
            if terms
            else []
        )
        starts = {
            0,
            *[max(0, min(h.start() - length // 4, len(text) - length)) for h in hits],
        }
        start = max(
            sorted(starts),
            key=lambda x: len(
                {h[0].lower() for h in hits if x <= h.start() < x + length}
            ),
        )
        r = ref_from(
            row, row["start"] + start, row["start"] + min(start + length, len(text))
        )
        if any(
            s["book"] == r["book"]
            and s["page"] == r["page"]
            and min(s["end"], r["end"]) - max(s["start"], r["start"])
            > 0.5 * min(len(s["text"]), len(r["text"]))
            for s in out
        ):
            continue
        r["ranking"] = {
            **traces[i],
            "candidates": len(traces),
            "method": mode,
            "ms": round(1000 * (time.perf_counter() - started), 1),
        }
        out.append(r)
        if len(out) == k:
            break
    return out


def resolve(selections, books, brief):
    refs = []
    with closing(lib.db()) as db:
        for item in selections:
            row = db.execute(SELECT_CHUNK + "where c.id=?", (item.chunk,)).fetchone()
            if (
                not row
                or row["book"] not in books
                or not row["start"] <= item.start < item.end <= row["stop"]
            ):
                raise Failure("Source selection changed. Review the brief again.")
            lib.current_path(
                db.execute("SELECT * FROM books WHERE id=?", (row["book"],)).fetchone()
            )
            r = ref_from(row, item.start, item.end)
            if r["text"] not in brief:
                raise Failure("Selected text is missing from the reviewed brief.")
            refs.append(r)
    return refs


def inspect_layout(book, page_number):
    """Read a single original page. Keep visual regions alongside extracted table cells."""
    with closing(lib.db()) as db:
        b = db.execute("select * from books where id=?", (book,)).fetchone()
    if not b or not 1 <= page_number <= b["pages"]:
        raise Failure("Page unavailable.")
    path = lib.current_path(b)
    if lib.stamp(path) != b["stamp"]:
        raise Failure("Restore the indexed PDF edition.")
    with lib.pdf_lock, lib.pymupdf.open(path) as doc:
        p = doc[page_number - 1]
        body = p.get_text().strip()
        regions = [
            {"kind": r["kind"], "box": r["box"], "text": body[r["start"] : r["end"]]}
            for r in page_layout(p, body)
            if r["kind"] not in ("paragraph", "code")
        ]
        for item in p.get_image_info():
            regions.append({"kind": "image", "box": item["bbox"]})
        for table in p.find_tables().tables:
            regions.append(
                {
                    "kind": "table grid",
                    "box": list(table.bbox),
                    "cells": table.extract(),
                }
            )
        # Use normalized coordinates in displayed page orientation for browser crops.
        for r in regions:
            rect = lib.pymupdf.Rect(r["box"]) * p.rotation_matrix
            r["crop"] = [
                rect.x0 / p.rect.width,
                rect.y0 / p.rect.height,
                rect.x1 / p.rect.width,
                rect.y1 / p.rect.height,
            ]
        return regions
