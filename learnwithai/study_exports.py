"""Portable notes, diagrams and project exports built from saved topic records."""

import csv
import html
import io
import json
import re
import textwrap
import zipfile
from pathlib import PurePosixPath

from markdown_it import MarkdownIt

from .providers import Failure

MARKDOWN = MarkdownIt("commonmark", {"html": False}).enable("table").disable("image")


def safe_name(title):
    return re.sub(r"[^\w -]+", "", title).strip(" .")[:90] or "Study note"


def sources_for(topic):
    """Keep each source and excerpt addressable even when several turns cite it."""
    found = {}
    for turn in topic["history"]:
        for ref in turn["refs"]:
            if ref.get("kind") == "web":
                found.setdefault(("web", ref["web_id"]), ref)
            else:
                found.setdefault(("book", ref["book"], ref["page"], ref["text"]), ref)
    return list(found.values())


def source_label(ref):
    if ref.get("kind") == "web":
        return f"W{ref['web_id']} · {ref['title']}"
    return f"{ref['title']} · PDF p. {ref['page']}"


def citation_key(ref, order):
    return f"w{ref['web_id']}" if ref.get("kind") == "web" else f"b{order}"


def close_trailing_code_fence(answer):
    """A truncated answer should not swallow the following source links."""
    lines = answer.splitlines()
    tokens = MARKDOWN.parse(answer)
    if not tokens or tokens[-1].type != "fence":
        return answer
    fence = tokens[-1]
    first, end = fence.map
    last = lines[end - 1].strip()
    closing_pattern = re.escape(fence.markup[0]) + f"{{{len(fence.markup)},}}"
    if end - first > 1 and re.fullmatch(closing_pattern, last):
        return answer
    return answer.rstrip("\n") + "\n" + fence.markup + "\n"


def markdown_note(topic, base_url="http://127.0.0.1:8765"):
    parts = [
        f"# {topic['title']}",
        f"## Study goal\n\n{topic['goal']}",
        f"## Decisions\n\n{topic['decisions']}",
        f"## Open questions\n\n{topic['questions']}",
    ]
    refs = sources_for(topic)
    for turn in topic["history"]:
        answer = close_trailing_code_fence(turn["answer"])
        parts.append(f"## {turn['question']}\n\n{answer}")
        if turn["refs"]:
            parts.append(answer_sources(turn["refs"], refs))
    parts.append(source_appendix(refs, base_url))
    return "\n\n".join(parts) + "\n"


def answer_sources(answer_refs, refs):
    links = [
        f"- [{source_label(ref)}](#source-{citation_key(ref, refs.index(ref) + 1)})"
        for ref in answer_refs
        if ref in refs
    ]
    return "**Sources for this answer**\n\n" + "\n".join(links)


def source_appendix(refs, base_url):
    parts = ["## Source excerpts"]
    for i, ref in enumerate(refs, 1):
        escaped_label = html.escape(source_label(ref), quote=False)
        text = "\n".join("> " + line for line in ref["text"].splitlines())
        details = (
            f"Original URL <{ref['url']}> · Retrieved {ref['retrieved']} UTC"
            if ref.get("kind") == "web"
            else f"Open in LearnWithAI <{base_url}/api/page/{ref['book']}/{ref['page']}>"
        )
        parts.append(
            f'<a id="source-{citation_key(ref, i)}"></a>\n\n### {escaped_label}\n\n{details}\n\n{text}'
        )
    return "\n\n".join(parts)


def html_note(topic, base_url="http://127.0.0.1:8765"):
    return render_html(topic["title"], markdown_note(topic, base_url))


def render_html(title, markdown):
    # Only our own generated anchor tags can be reinstated after HTML-disabled parsing.
    rendered = MARKDOWN.render(markdown)
    rendered = re.sub(
        r"&lt;a id=&quot;(source-[wb]\d+)&quot;&gt;&lt;/a&gt;",
        r'<a id="\1"></a>',
        rendered,
    )
    rendered = re.sub(
        r'&lt;a id="(source-[wb]\d+)"&gt;&lt;/a&gt;', r'<a id="\1"></a>', rendered
    )
    title = html.escape(title)
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; base-uri 'none'; form-action 'none'">
<title>{title}</title><style>
body{{max-width:820px;margin:3rem auto;padding:0 1.25rem;font:17px/1.65 system-ui;color:#172842}}
h1,h2,h3{{line-height:1.2}} h2{{margin-top:2rem}} a{{color:#2355a0;overflow-wrap:anywhere}}
pre,blockquote{{margin:1rem 0;padding:1rem;background:#f2f6fc;border-radius:8px;overflow:auto}}
a[id]{{scroll-margin:1rem}} :target+*{{background:#fff3c0}}
td,th{{border:1px solid #ccd6e4;padding:.4rem}} table{{border-collapse:collapse}}
</style><main>{rendered}</main></html>"""


def box(x, y, width, height, text, fill="#eef4ff", *, max_lines=3):
    wrap_at = max(12, int(width / 9))
    if max_lines is None:
        lines = [
            line for part in text.splitlines() for line in textwrap.wrap(part, wrap_at)
        ]
    else:
        lines = textwrap.wrap(text, wrap_at)[:max_lines]
    lines = lines or [""]
    label = "".join(
        f'<tspan x="{x + 14}" y="{y + 23 + i * 18}">{html.escape(line)}</tspan>'
        for i, line in enumerate(lines)
    )
    return (
        f'<rect x="{x}" y="{y}" width="{width}" height="{height}" rx="12" fill="{fill}" stroke="#9ab3da"/>'
        f'<text font-family="system-ui,sans-serif" font-size="14" fill="#183354">{label}</text>'
    )


def svg_document(width, height, title, content, metadata=""):
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" role="img" viewBox="0 0 {width} {height}">'
        f"<title>{html.escape(title)}</title><metadata>{html.escape(metadata)}</metadata>"
        f'<rect width="{width}" height="{height}" fill="white"/>{content}</svg>'
    )


def diagram(topic, kind):
    turns = topic["history"][-5:]
    entries = [t["question"] for t in turns] or [
        topic["goal"] or "Define the study goal"
    ]
    refs = sources_for(topic)
    if kind == "mind-map":
        height = max(210, 95 * len(entries) + 28)
        center = height // 2 - 40
        shapes = []
        for i, label in enumerate(entries):
            y = 20 + 95 * i
            shapes.append(
                f'<path d="M 315 {center + 40} L 398 {y + 40}" stroke="#7896be" fill="none"/>'
            )
            shapes.append(box(398, y, 440, 78, label))
        shapes.append(box(22, center, 293, 80, topic["title"], "#dce9ff"))
        return svg_document(
            860,
            height,
            topic["title"] + " study mind map",
            "".join(shapes),
            json.dumps(
                {"questions": entries, "sources": [source_label(r) for r in refs]}
            ),
        )
    rows = []
    for i, t in enumerate(turns):
        answer = re.sub(r"\s+", " ", t["answer"]).strip()
        evidence = (
            ", ".join(source_label(r) for r in t["refs"][:2]) or "No source attached"
        )
        rows.append(
            (
                t["question"],
                evidence,
                textwrap.shorten(answer, width=112, placeholder=" …"),
            )
        )
    if not rows:
        rows.append((entries[0], "Collect evidence", "Record a conclusion"))
    shapes = []
    for i, row in enumerate(rows):
        y = 18 + 99 * i
        for pos, label in enumerate(row):
            x = 15 + pos * 305
            if pos:
                shapes.append(
                    f'<path d="M {x - 33} {y + 40} h 29 l -6 -5 m 6 5 l -6 5" fill="none" stroke="#7896be"/>'
                )
            shapes.append(
                box(
                    x,
                    y,
                    270,
                    80,
                    ["Question · ", "Evidence · ", "Answer · "][pos] + label,
                )
            )
    return svg_document(
        910,
        99 * len(rows) + 18,
        topic["title"] + " study evidence flow",
        "".join(shapes),
        json.dumps({"rows": rows}),
    )


def chart(csv_text, illustrative):
    try:
        reader = csv.DictReader(io.StringIO(csv_text))
        if reader.fieldnames != ["label", "value"]:
            raise ValueError
        records = [(row["label"], float(row["value"])) for row in reader]
        if not 1 <= len(records) <= 30 or any(
            not label or not 0 <= value <= 1e12 for label, value in records
        ):
            raise ValueError
    except (ValueError, TypeError, csv.Error) as exc:
        raise Failure(
            "Use label,value CSV with 1–30 rows and non-negative finite values."
        ) from exc
    max_value = max(1, max(value for _, value in records))
    title = "Illustrative data" if illustrative else "User-supplied data"
    shapes = [
        f'<text x="16" y="26" font-family="system-ui" font-size="16">{title}</text>'
    ]
    for index, (label, value) in enumerate(records):
        y = 46 + index * 27
        shapes.append(
            f'<text x="16" y="{y + 13}" font-family="system-ui" font-size="13">{html.escape(label[:25])}</text>'
        )
        shapes.append(
            f'<rect x="185" y="{y}" width="{360 * value / max_value}" height="18" fill="#4c73ba"/>'
        )
        shapes.append(f'<text x="555" y="{y + 13}" font-size="13">{value:g}</text>')
    return svg_document(640, 55 + 27 * len(records), title, "".join(shapes), csv_text)


def project_zip(title, files, setup, inputs, outputs, validation):
    """Treat project paths and commands as export data. This function runs no commands."""
    names = set()
    manifest = []
    output = io.BytesIO()
    with zipfile.ZipFile(output, "w", zipfile.ZIP_DEFLATED) as archive:
        for file in files:
            name, content = file.path, file.content
            path = PurePosixPath(name)
            parts = name.split("/")
            if path.is_absolute() or any(
                not p
                or p in (".", "..")
                or p.endswith((".", " "))
                or re.search(r'[\\:<>"|?*\x00-\x1f]', p)
                or re.match(r"(?i)^(con|prn|aux|nul|com[1-9]|lpt[1-9])(?:\.|$)", p)
                for p in parts
            ):
                raise Failure("Use safe relative project paths such as src/example.py.")
            key = str(path).casefold()
            if key in names or key in ("readme.md", "execution.md"):
                raise Failure(
                    "Duplicate project path or a reserved README.md / EXECUTION.md."
                )
            if any(key.startswith(n + "/") or n.startswith(key + "/") for n in names):
                raise Failure("A project path cannot be both a file and a folder.")
            names.add(key)
            archive.writestr(str(path), content)
            manifest.append(str(path))
        archive.writestr(
            "README.md",
            f"# {title}\n\n## Setup\n\n{setup}\n\n## Inputs\n\n{inputs}\n\n## Outputs\n\n{outputs}\n\n## Validation\n\n{validation}\n\n## Files\n\n"
            + "\n".join(f"- {path}" for path in manifest),
        )
        archive.writestr(
            "EXECUTION.md",
            "# Execution record\n\nLearnWithAI checked paths and packaged these files on Windows. Generated code and setup commands have not been executed.\n",
        )
    return output.getvalue()
