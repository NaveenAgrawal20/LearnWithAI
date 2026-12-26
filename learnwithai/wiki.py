"""Reviewed Obsidian drafts with optimistic checks before canonical writes."""

import difflib
import hashlib
import os
import re
import tempfile
import threading
from contextlib import closing
from pathlib import Path

from . import library as lib
from . import study_exports as exports
from .config import settings
from .providers import Failure

VAULT = settings().paths.wiki_dir
apply_lock = threading.Lock()
FOLDERS = {
    "concept": "20_concepts/ml-ai",
    "book": "10_sources/books",
    "paper": "10_sources/papers",
    "docs": "10_sources/docs",
    "map": "40_maps",
}


def setup():
    with closing(lib.db()) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS wiki_drafts(
            id INTEGER PRIMARY KEY, topic INTEGER, target TEXT, base TEXT, original TEXT,
            proposed TEXT, inbox TEXT, applied INTEGER DEFAULT 0);
        """)


def vault_path(relative):
    if not VAULT.is_dir():
        raise Failure("Second Brain folder is unavailable.")
    root = VAULT.resolve()
    path = (root / relative).resolve()
    if not path.is_relative_to(root) or path.suffix.lower() != ".md":
        raise Failure("Wiki target must be a Markdown file inside Second Brain.")
    return path


def notes():
    """Read Markdown notes under the existing canonical areas and map folders."""
    for area in ("10_sources", "20_concepts", "30_projects", "40_maps"):
        for path in (VAULT / area).rglob("*.md"):
            if path.is_file() and path.resolve().is_relative_to(VAULT.resolve()):
                yield path


def link_index():
    nodes = []
    for path in sorted(notes()):
        body = path.read_text(encoding="utf-8-sig", errors="replace")
        links = [x.strip() for x in re.findall(r"\[\[([^\]|#]+)", body)]
        nodes.append(
            {
                "path": path.relative_to(VAULT).as_posix(),
                "name": path.stem,
                "links": links,
            }
        )
    for entry in nodes:
        aliases = {entry["name"].casefold(), entry["path"][:-3].casefold()}
        entry["backlinks"] = [
            row["path"]
            for row in nodes
            if any(link.casefold() in aliases for link in row["links"])
        ]
    return nodes


def snapshot(path):
    if not path.exists():
        return "", "missing"
    data = path.read_bytes()
    try:
        return data.decode("utf-8-sig"), hashlib.sha256(data).hexdigest()
    except UnicodeError as exc:
        raise Failure("The canonical note is not UTF-8 Markdown.") from exc


def proposed_note(topic, kind, title, related, artifact_text=None):
    related_text = "\n".join(
        "- [[" + x + "]]" for x in related if re.fullmatch(r"[\w./ -]+", x)
    )
    if artifact_text is not None:
        body = exports.close_trailing_code_fence(artifact_text)
        if related_text:
            body += "\n\n## Related\n\n" + related_text
        return f"# {title}\n\nTags: #{kind} #ml-ai\nStatus: draft\n\n{body}\n"
    refs = exports.sources_for(topic)
    bibliography = "\n".join(
        "- "
        + exports.source_label(ref)
        + (
            f" <{ref['url']}> · Retrieved {ref['retrieved']} UTC"
            if ref.get("kind") == "web"
            else ""
        )
        for ref in refs
    )
    if kind == "map":
        entries = [
            f"- [[{p.relative_to(VAULT).as_posix()[:-3]}]]"
            for p in sorted(notes())
            if p.relative_to(VAULT).parts[0] in ("20_concepts", "10_sources")
        ]
        return (
            f"# {title}\n\nTags: #ml-ai #map\nStatus: draft\n\n## Concepts and sources\n\n"
            + "\n".join(entries)
        )
    first_answer = topic["history"][0]["answer"] if topic["history"] else topic["goal"]
    if kind == "concept":
        header = f"# {title}\n\nTags: #concept #ml-ai\nStatus: draft\n\n## Definition\n\n{first_answer}\n"
    else:
        header = f"# {title}\n\nTags: #ml-ai #{kind}\nStatus: draft\n\n## Summary\n\n{topic['goal']}\n"
    return (
        header
        + f"\n## Sources\n\n{bibliography}\n\n## Key ideas and examples\n\n"
        + "\n\n".join(
            f"### {t['question']}\n\n{t['answer']}" for t in topic["history"][-5:]
        )
        + f"\n\n## Related\n\n{related_text}\n\n## Open questions\n\n{topic['questions']}\n"
    )


def create(topic, kind, title, related, *, artifact_text=None):
    title = exports.safe_name(title)
    target = f"{FOLDERS[kind]}/{title}.md"
    path = vault_path(target)
    original, version = snapshot(path)
    text = proposed_note(topic, kind, title, related, artifact_text)
    # A draft for an existing page starts with its original content and an addition.
    if original:
        _, _, addition = text.partition("\n")
        text = original.rstrip() + "\n\n## LearnWithAI study notes\n" + addition
    with closing(lib.db()) as db, db:
        key = db.execute(
            """
            INSERT INTO wiki_drafts(topic,target,base,original,proposed,inbox)
            VALUES(?,?,?,?,?,?)
        """,
            (topic["id"], target, version, original, text, ""),
        ).lastrowid
        inbox = f"00_inbox/{title} (LearnWithAI topic {topic['id']} draft {key}).md"
        inbox_path = vault_path(inbox)
        # Exclusive creation protects even a user-created file with the same name.
        with inbox_path.open("x", encoding="utf-8", newline="\n") as note:
            note.write(text)
        db.execute("UPDATE wiki_drafts SET inbox=? WHERE id=?", (inbox, key))
    return get(key)


def get(key):
    with closing(lib.db()) as db:
        row = db.execute("SELECT * FROM wiki_drafts WHERE id=?", (key,)).fetchone()
    if not row:
        raise Failure("Draft unavailable.")
    draft = dict(row)
    if draft["inbox"] and not draft["applied"]:
        inbox = vault_path(draft["inbox"])
        if inbox.is_file():
            draft["proposed"] = inbox.read_text(encoding="utf-8-sig")
    return draft


def diff(row, text):
    return "\n".join(
        difflib.unified_diff(
            row["original"].splitlines(),
            text.splitlines(),
            fromfile="Existing " + row["target"],
            tofile="Proposed " + row["target"],
            lineterm="",
        )
    )


def review(key, text):
    row = get(key)
    _, disk_version = snapshot(vault_path(row["target"]))
    return {
        "target": row["target"],
        "diff": diff(row, text),
        "conflict": disk_version != row["base"],
    }


def apply(key, text, reviewed_diff):
    with apply_lock:
        row = get(key)
        target = vault_path(row["target"])
        if row["applied"]:
            raise Failure("This draft was already applied.")
        if reviewed_diff != diff(row, text):
            raise Failure("Review the diff again before accepting these edits.")
        if snapshot(target)[1] != row["base"]:
            raise Failure(
                "The canonical note changed after drafting. Start a fresh draft and review it again."
            )
        target.parent.mkdir(parents=True, exist_ok=True)
        if row["base"] == "missing":
            with target.open("x", encoding="utf-8", newline="\n") as note:
                note.write(text)
        else:
            # Write the complete file first. Readers see either edition, never a half-written note.
            temporary = None
            try:
                with tempfile.NamedTemporaryFile(
                    mode="w",
                    encoding="utf-8",
                    newline="\n",
                    dir=target.parent,
                    delete=False,
                    suffix=".tmp",
                ) as note:
                    temporary = Path(note.name)
                    note.write(text)
                if snapshot(target)[1] != row["base"]:
                    raise Failure(
                        "Canonical note changed while applying. Review a fresh draft."
                    )
                os.replace(temporary, target)
            finally:
                if temporary:
                    temporary.unlink(missing_ok=True)
        with closing(lib.db()) as db, db:
            db.execute(
                "UPDATE wiki_drafts SET applied=1,proposed=? WHERE id=?", (text, key)
            )
    return {"target": row["target"]}
