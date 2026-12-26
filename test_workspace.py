"""Regression tests for persistence and source handling at workflow boundaries."""

import io
import threading
import zipfile
from contextlib import closing
from types import SimpleNamespace
from xml.etree import ElementTree

import pymupdf
import pytest
from fastapi.testclient import TestClient

from learnwithai import app, catalog, research, study_exports, wiki
from learnwithai import library as lib
from learnwithai.providers import Failure


@pytest.fixture
def isolated(tmp_path, monkeypatch):
    monkeypatch.setattr(lib, "HOME", tmp_path / "data")
    monkeypatch.setattr(lib, "ROOT", tmp_path / "books")
    monkeypatch.setattr(wiki, "VAULT", tmp_path / "vault")
    lib.ROOT.mkdir()
    for folder in ("00_inbox", "20_concepts/ml-ai", "40_maps", "10_sources/docs"):
        (wiki.VAULT / folder).mkdir(parents=True)
    lib.setup()
    catalog.setup()
    research.setup()
    wiki.setup()
    return tmp_path


class TestJob:
    message = ""
    cancel = threading.Event()

    def check(self):
        pass


def test_reviewed_ai_artifacts_save_with_their_turn_and_sources(isolated, monkeypatch):
    # Manual import exercises the same conversion and persistence as model responses.
    monkeypatch.setattr(app, "submit", lambda _message, run: run(TestJob()))
    client = TestClient(app.app, base_url="http://127.0.0.1", headers={"X-Study": "1"})
    key = client.post("/api/topics", json={"title": "Grouped validation"}).json()["id"]
    topic = f"/api/topics/{key}"
    source = research.add(
        key,
        "Validation docs",
        "https://example.org/groups",
        "Keep each patient in one group.",
        "Manually pasted",
    )
    turn = {
        "provider": "manual",
        "question": "Use a patient example",
        "brief": f"Use a patient example. [W{source}] Keep each patient in one group.",
        "source_mode": "web",
        "web_ids": [source],
    }
    rejected = client.post(
        f"{topic}/ask", json=dict(turn, artifact_kind="diagram", response="Only prose")
    )
    assert rejected.status_code == 400
    assert "invalid diagram" in rejected.json()["detail"]
    assert client.get(topic).json()["history"] == []
    assert client.get(topic).json()["artifacts"] == []

    diagram = client.post(
        f"{topic}/ask",
        json=dict(
            turn,
            artifact_kind="mind-map",
            response='{"title":"Patient groups","branches":[{"label":"One patient","children":["Two visits <script>"]}]}',
        ),
    ).json()
    saved = client.get(topic).json()
    svg = saved["artifacts"][0]
    assert svg["id"] == diagram["artifact"]
    assert svg["turn_id"] == diagram["turn"]
    assert "Two visits &lt;script&gt;" in svg["content"]
    assert "W" + str(source) in svg["content"]
    root = ElementTree.fromstring(svg["content"])
    assert all(not element.tag.endswith("script") for element in root.iter())
    assert saved["history"][0]["refs"][0]["web_id"] == source

    client.post(
        f"{topic}/ask",
        json=dict(turn, artifact_kind="html", response="## Grouping\n\n[W1] <script>"),
    ).raise_for_status()
    note = client.get(topic).json()["artifacts"][0]
    assert note["name"].endswith(".html")
    assert f'id="source-w{source}"' in note["content"]
    assert "https://example.org/groups" in note["content"]
    assert "<script>" not in note["content"]

    generated = client.post(
        f"{topic}/ask",
        json=dict(
            turn, artifact_kind="wiki", response="## Example\n\nGroup the two visits."
        ),
    ).json()
    draft = client.post(
        f"{topic}/wiki",
        json={
            "kind": "concept",
            "title": "Patient groups",
            "artifact_id": generated["artifact"],
        },
    ).json()
    assert "Group the two visits." in draft["proposed"]
    assert (wiki.VAULT / draft["inbox"]).is_file()
    assert not (wiki.VAULT / draft["target"]).exists()


def make_pdf(path, text, pages=1):
    with pymupdf.open() as pdf:
        for n in range(pages):
            pdf.new_page().insert_text((72, 72), f"{text} {n + 1}")
        pdf.save(path)


def test_index_pause_resume_move_replace_and_delete(isolated, monkeypatch):
    path = lib.ROOT / "pilot.pdf"
    make_pdf(path, "Original edition", 18)
    monkeypatch.setattr(catalog, "BATCH_SIZE", 2)

    class StopAfterTwoPages(TestJob):
        def check(self):
            if catalog.status()["files"][0]["page"] >= 2:
                raise catalog.Interrupted

    with pytest.raises(Failure, match="pilot"):
        catalog.scan("", True, 2, TestJob())
    catalog.scan("", False, 2, TestJob())
    with pytest.raises(catalog.Interrupted):
        catalog.process(path, StopAfterTwoPages())
    assert catalog.status()["files"][0]["page"] == 2
    with closing(lib.db()) as db:
        assert db.execute("SELECT count(*) FROM books").fetchone()[0] == 0
    first = catalog.process(path, TestJob())
    assert len(lib.search(first["id"], "original", 20)) == 18
    moved = lib.ROOT / "moved.pdf"
    path.rename(moved)
    assert catalog.process(moved, TestJob())["id"] == first["id"]
    assert lib.render(first["id"], 1)[0].startswith(b"\x89PNG")
    moved.unlink()
    make_pdf(moved, "Replaced edition")
    assert lib.search(first["id"], "original") == []
    with pytest.raises(Failure):
        lib.render(first["id"], 1)
    second = catalog.process(moved, TestJob())
    assert second["id"] != first["id"]
    assert lib.search(second["id"], "replaced")
    moved.unlink()
    assert catalog.status()["files"][-1]["state"] == "missing"


def test_public_source_and_standalone_note(isolated):
    with pytest.raises(Failure, match="private"):
        research.public_addresses("127.0.0.1")
    with pytest.raises(Failure):
        research.split_url("https://user@example.org/")
    source = research.add(
        1,
        "Official docs",
        "https://example.org/docs",
        "A documented example.",
        "URL excerpt",
    )
    with pytest.raises(Failure, match="missing"):
        research.resolve(1, [source], "Unrelated brief")
    refs = research.resolve(1, [source], f"[W{source}] A documented example.")
    topic = {
        "title": "Test <Title>",
        "goal": "Learn",
        "decisions": "",
        "questions": "",
        "history": [
            {
                "question": "Question",
                "answer": "Claim [W1]. <script>ignored</script>",
                "refs": refs,
            }
        ],
    }
    topic["history"].insert(
        0,
        {
            "question": "Book question",
            "answer": "Unfinished example\n\n" + chr(96) * 3 + "python\nprint(1)",
            "refs": [
                {"book": 1, "title": "Book", "page": 2, "text": "Saved book passage"}
            ],
        },
    )
    export = study_exports.html_note(topic)
    assert 'href="#source-b1"' in export and 'id="source-b1"' in export
    assert '<a id="source-w1"></a>' in export
    assert 'href="#source-w1"' in export and 'href="https://example.org/docs"' in export
    assert "<script>" not in export and "A documented example." in export


def test_wiki_diff_conflict_then_reviewed_apply(isolated):
    original = wiki.VAULT / "20_concepts/ml-ai/Validation.md"
    original.write_text("# Validation\n\nKeep [[Existing link]].\n", encoding="utf-8")
    topic = {"id": 1, "title": "Test", "goal": "Learn", "history": [], "questions": ""}
    draft = wiki.create(topic, "concept", "Validation", ["Existing link"])
    assert (wiki.VAULT / draft["inbox"]).is_file()
    assert "Keep [[Existing link]]." in draft["proposed"]
    review = wiki.review(draft["id"], draft["proposed"])
    with pytest.raises(Failure, match="Review"):
        wiki.apply(draft["id"], draft["proposed"], "")
    original.write_text(original.read_text() + "\nUser edit", encoding="utf-8")
    with pytest.raises(Failure, match="changed"):
        wiki.apply(draft["id"], draft["proposed"], review["diff"])
    assert "User edit" in original.read_text()
    draft = wiki.create(topic, "concept", "Validation", [])
    review = wiki.review(draft["id"], draft["proposed"])
    wiki.apply(draft["id"], draft["proposed"], review["diff"])
    assert "Keep [[Existing link]]." in original.read_text()
    assert "User edit" in original.read_text()


def test_project_paths_and_execution_record():
    files = [
        SimpleNamespace(path="main.py", content="print('example')"),
        SimpleNamespace(path="requirements.txt", content=""),
    ]
    blob = study_exports.project_zip(
        "Example", files, "Create venv", "No input", "example", "Run main.py"
    )
    with zipfile.ZipFile(io.BytesIO(blob)) as archive:
        assert set(archive.namelist()) == {
            "README.md",
            "EXECUTION.md",
            "main.py",
            "requirements.txt",
        }
        assert b"have not been executed" in archive.read("EXECUTION.md")
    for name in ("../escape", "C:/escape", "NUL.txt", "src//file", "src/.."):
        with pytest.raises(Failure):
            study_exports.project_zip(
                "Example",
                [SimpleNamespace(path=name, content="")],
                "setup",
                "in",
                "out",
                "validate",
            )


def test_chart_preserves_underlying_data():
    import xml.etree.ElementTree as xml

    sample = "label,value\nFirst,2\nSecond,3\n"
    svg = xml.fromstring(study_exports.chart(sample, illustrative=True))
    assert svg.find("{*}metadata").text == sample
    assert "Illustrative data" in "".join(svg.itertext())
    with pytest.raises(Failure):
        study_exports.chart("label,value\nFirst,nan", illustrative=False)
