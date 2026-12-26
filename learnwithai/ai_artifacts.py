"""Turn a reviewed model response into a downloadable study artifact."""

import json
import re
import textwrap
from typing import Annotated, Literal

from pydantic import BaseModel, Field, StringConstraints, ValidationError

from . import study_exports as exports
from .providers import Failure

ArtifactKind = Literal["mind-map", "diagram", "markdown", "html", "code", "wiki"]
Label = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=90)
]
Detail = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=160)
]


class Branch(BaseModel):
    label: Label
    children: list[Detail] = Field(default_factory=list, max_length=4)


class MindMap(BaseModel):
    title: Label
    branches: list[Branch] = Field(min_length=1, max_length=8)


class Step(BaseModel):
    label: Label
    detail: Detail


class ProcessDiagram(BaseModel):
    title: Label
    steps: list[Step] = Field(min_length=2, max_length=8)


DIAGRAM_SCHEMAS = {"mind-map": MindMap, "diagram": ProcessDiagram}


def parse_diagram(answer, schema):
    # Accept plain JSON and the fenced JSON that many chat interfaces return.
    # Never read paths, URLs, SVG or HTML out of a model response.
    fence = re.search(
        r"```(?:json)?\s*(\{.*?\})\s*```", answer, re.DOTALL | re.IGNORECASE
    )
    payload = fence.group(1) if fence else answer.strip()
    try:
        return schema.model_validate_json(payload)
    except ValidationError as error:
        raise Failure(
            "The model returned an incomplete or invalid diagram. Try fewer nodes, a higher output limit, or another model."
        ) from error


def draw_labels(title, groups, kind, refs):
    # Build each box from wrapped text so long labels get room rather than being clipped.
    box_width = 580
    boxes = []
    connections = []
    y = 24

    def add_box(x, lines, color):
        nonlocal y
        text = "\n".join(lines)
        height = 21 + 18 * sum(
            len(textwrap.wrap(line, width=int(box_width / 9))) or 1 for line in lines
        )
        top = y
        boxes.append(
            exports.box(x, top, box_width, height, text, color, max_lines=None)
        )
        y += height + 24
        return top, height

    title_top, title_height = add_box(28, [title], "#e3eee5")
    previous_bottom = title_top + title_height
    last_branch = None
    for label, details in groups:
        if kind == "mind-map":
            top, height = add_box(
                76, [label, *[f"• {item}" for item in details]], "#f7f4ea"
            )
            last_branch = top + height // 2
            connections.append(f'<path d="M 52 {last_branch} H 76"/>')
        else:
            top, height = add_box(28, [label, *details], "#f7f4ea")
            connections.append(
                f'<path d="M 318 {previous_bottom} V {top - 3} M 313 {top - 8} L 318 {top - 3} L 323 {top - 8}"/>'
            )
            previous_bottom = top + height

    if last_branch is not None:
        connections.append(
            f'<path d="M 52 {title_top + title_height} V {last_branch}"/>'
        )

    return exports.svg_document(
        684 if kind == "mind-map" else 636,
        y,
        title,
        '<g fill="none" stroke="#6a8f7b" stroke-width="2">'
        + "".join(connections)
        + "</g>"
        + "".join(boxes),
        json.dumps({"sources": [exports.source_label(ref) for ref in refs]}),
    )


def build(kind: ArtifactKind, title, answer, refs, base_url):
    """Return the filename, saved file and readable transcript for a single turn."""
    answer = answer.strip()
    if not answer:
        raise Failure(
            "The model returned an empty artifact. Retry or choose another model."
        )
    schema = DIAGRAM_SCHEMAS.get(kind)
    if schema:
        result = parse_diagram(answer, schema)
        if isinstance(result, MindMap):
            groups = [(item.label, item.children) for item in result.branches]
        else:
            groups = [(item.label, [item.detail]) for item in result.steps]
        # Store a readable version in conversation alongside the downloadable SVG.
        sections = [
            f"### {label}\n\n" + "\n".join(f"- {item}" for item in details)
            for label, details in groups
        ]
        transcript = f"## {result.title}\n\n" + "\n\n".join(sections)
        svg = draw_labels(result.title, groups, kind, refs)
        return f"{exports.safe_name(result.title)} - {kind}.svg", svg, transcript

    markdown = exports.close_trailing_code_fence(answer)
    if refs:
        # Use the same linked, quoted source appendix as quick study exports.
        markdown += "\n\n" + exports.answer_sources(refs, refs)
        markdown += "\n\n" + exports.source_appendix(refs, base_url)
    if kind == "html":
        return (
            f"{exports.safe_name(title)} - AI notes.html",
            exports.render_html(title, markdown),
            answer,
        )
    suffix = {"markdown": "AI notes", "code": "Code example", "wiki": "Wiki note"}[kind]
    return f"{exports.safe_name(title)} - {suffix}.md", markdown + "\n", answer
