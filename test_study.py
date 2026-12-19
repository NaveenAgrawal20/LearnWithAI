"""Small temporary databases and synthetic pages. No external CLI or network calls."""

import time

import pymupdf
import pytest
from fastapi.testclient import TestClient

from learnwithai import app, library, providers
from learnwithai.config import Config


@pytest.fixture()
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(library, "HOME", tmp_path / "data")
    monkeypatch.setattr(library, "ROOT", tmp_path / "books")
    library.ROOT.mkdir()
    config = Config(
        providers={name: {"enabled": True} for name in ("codex", "claude", "llama")}
    )
    # Provider integration tests replace the actual model calls with fixtures.
    monkeypatch.setattr(app, "settings", lambda: config)
    monkeypatch.setattr(providers, "provider_config", lambda: config)
    with TestClient(
        app.app, base_url="http://127.0.0.1", headers={"X-Study": "1"}
    ) as c:
        yield c


def wait(c, task):
    path = "/api/jobs/" + task.json()["id"]
    for _ in range(100):
        r = c.get(path).json()
        if r["state"] != "working":
            return r
        time.sleep(0.02)
    pytest.fail("job timed out")


def test_pdf_and_restart(client):
    c = client
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.new_page().insert_text(
            (40, 50),
            "Validation data is held out during training.\nCompare the errors to measure generalization.",
        )
        pdf.set_page_labels(
            [{"startpage": 1, "prefix": "", "style": "D", "firstpagenum": 1}]
        )
        pdf.save(library.ROOT / "study.pdf")
    result = wait(c, c.post("/api/index", json={"path": "study.pdf"}))["result"]
    assert result["empty"] == 1
    data = {"question": "How to measure generalization?", "book": result["id"]}
    ref = c.post("/api/search", json=data).json()[0]
    assert ref["page"] == 2 and ref["label"] == "1"
    assert c.get("/api/page/1/2").content.startswith(b"\x89PNG")
    c.post(
        "/api/topics",
        json={
            "title": "Study",
            "decisions": "Use a validation set",
            "questions": "How much?",
        },
    )
    data.update(provider="extract", brief=ref["text"], pages=[2])
    assert wait(c, c.post("/api/topics/1/ask", json=data))["state"] == "done"
    c.post(
        "/api/topics/1/artifacts",
        json={"name": "example.py", "content": "x = 1", "turn_id": 1},
    )
    library.setup()
    t = c.get("/api/topics/1").json()
    assert t["history"][0]["refs"] == [ref]
    assert t["artifacts"][0]["content"] == "x = 1"
    assert t["questions"] == "How much?"
    assert t["decisions"] == "Use a validation set"
    (library.ROOT / "study.pdf").write_bytes(b"changed")
    assert c.get("/api/page/1/2").status_code == 400


def test_scan_and_scope(client):
    with pymupdf.open() as pdf:
        pdf.new_page()
        pdf.save(library.ROOT / "scan.pdf")
    assert (
        wait(client, client.post("/api/index", json={"path": "scan.pdf"}))["result"][
            "status"
        ]
        == "Needs OCR"
    )
    assert client.get("/api/files?folder=..").status_code == 400
    assert (
        client.post(
            "/api/topics",
            json={"title": "x"},
            headers={"Origin": "https://example.com"},
        ).status_code
        == 403
    )
    assert client.get("/api/state", headers={"Host": "example.com"}).status_code == 400


def test_failed_and_manual_turns(client, monkeypatch):
    client.post("/api/topics", json={"title": "Review"})
    payload = {
        "provider": "manual",
        "brief": "Edited goal",
        "question": "Why?",
        "response": "Manual test",
    }
    path = "/api/topics/1/ask"
    assert wait(client, client.post(path, json=payload))["state"] == "done"

    def quota(*_):
        raise providers.Failure(providers.classify("429"))

    monkeypatch.setattr(app, "codex", quota)
    payload.update(provider="codex", settings={"effort": "high"})
    assert "Quota" in wait(client, client.post(path, json=payload))["message"]
    assert len(client.get("/api/topics/1").json()["history"]) == 1
    payload.update(settings={"temperature": 1})
    assert client.post(path, json=payload).status_code == 400


def test_profiles_and_billing(client, monkeypatch):
    profile = {
        "provider": "llama",
        "settings": {"model": "model-v1", "max_tokens": 100, "temperature": 0.2},
    }
    assert client.post("/api/profile/Test", json=profile).status_code == 200
    assert client.get("/api/state").json()["profiles"]["Test"] == profile
    monkeypatch.setenv("OPENAI_API_KEY", "dummy")
    monkeypatch.setattr(providers.shutil, "which", lambda _: "codex.exe")
    with pytest.raises(providers.Failure, match="Billing"):
        providers.codex_check()


def test_cancelled_request(client, monkeypatch):
    def delayed(brief, settings, cancel):
        assert cancel.wait(5)
        return "discard", {}

    monkeypatch.setattr(app, "codex", delayed)
    client.post("/api/topics", json={"title": "Study"})
    task = client.post(
        "/api/topics/1/ask",
        json={"provider": "codex", "brief": "Test", "question": "Test"},
    )
    client.post("/api/jobs/" + task.json()["id"] + "/cancel", json={})
    assert wait(client, task)["message"] == "Cancelled"
    assert client.get("/api/topics/1").json()["history"] == []


def test_retrieval_settings_and_selected_pages(client):
    with pymupdf.open() as pdf:
        for i in range(25):
            pdf.new_page().insert_textbox(
                pymupdf.Rect(40, 40, 540, 700),
                f"Example number {i}. " + "A kernel measures similarity. " * 40,
            )
        pdf.save(library.ROOT / "kernel.pdf")
    book = wait(client, client.post("/api/index", json={"path": "kernel.pdf"}))[
        "result"
    ]
    client.post("/api/topics", json={"title": "Kernel notes"})
    query = {"question": "kernel", "book": book["id"]}
    defaults = client.post("/api/search", json=query).json()
    assert len(defaults) == 3 and len(defaults[0]["text"]) == 900
    query.update(top_k=20, passage_length=225)
    refs = client.post("/api/search", json=query).json()
    assert len(refs) == 20 and all(len(r["text"]) == 225 for r in refs)
    assert len(client.post("/api/search", json={**query, "top_k": 1}).json()) == 1

    chosen = [refs[1], refs[7]]
    data = dict(
        **query,
        provider="extract",
        pages=[r["page"] for r in chosen],
        brief="Edited context\n" + "\n\n".join(r["text"] for r in chosen),
    )
    path = "/api/topics/1/ask"
    assert wait(client, client.post(path, json=data))["state"] == "done"
    saved = client.get("/api/topics/1").json()["history"][0]
    assert saved["refs"] == chosen
    assert saved["answer"] == "\n\n".join(r["text"] for r in chosen)
    assert saved["brief"] == data["brief"]
    stale = {**data, "brief": "No attached text"}
    assert client.post(path, json=stale).status_code == 400
    assert len(client.get("/api/topics/1").json()["history"]) == 1


@pytest.mark.parametrize(
    "bad",
    [
        {"top_k": 0},
        {"top_k": 21},
        {"top_k": 1.5},
        {"passage_length": 99},
        {"passage_length": 4001},
    ],
)
def test_invalid_search_limits(client, bad):
    query = {"question": "kernel", **bad}
    assert client.post("/api/search", json=query).status_code == 422
    assert (
        client.post(
            "/api/topics/1/ask", json={**query, "provider": "manual", "brief": "x"}
        ).status_code
        == 422
    )


def test_multibook_chunk_context_and_citations(client, monkeypatch):
    import numpy as np

    from learnwithai import retrieval

    # A deterministic vector fixture isolates selection, scoping and citation persistence.
    for book in ("alpha", "beta"):
        with pymupdf.open() as doc:
            page = doc.new_page()
            page.insert_text((50, 60), f"{book} chapter\nA kernel measures similarity.")
            doc.save(library.ROOT / (book + ".pdf"))
        result = wait(client, client.post("/api/index", json={"path": book + ".pdf"}))
        assert result["state"] == "done"

    class Tokens:
        def encode(self, text, **kwargs):
            import re
            from types import SimpleNamespace

            return SimpleNamespace(
                offsets=[m.span() for m in re.finditer(r"\S+", text)]
            )

    monkeypatch.setattr(retrieval, "model", lambda name: (Tokens(), None))
    monkeypatch.setattr(
        retrieval,
        "infer",
        lambda items: np.ones((len(items), 384), np.float32) / 384**0.5,
    )
    for b in [1, 2]:
        assert (
            wait(client, client.post(f"/api/retrieval/{b}/build/structure", json={}))[
                "state"
            ]
            == "done"
        )
    q = {"question": "kernel", "book": 1, "additional_books": [2], "mode": "hybrid"}
    refs = client.post("/api/search", json=q).json()
    assert {r["book"] for r in refs} == {1, 2}
    assert len({r["chunk"] for r in refs}) == 2
    assert all(r["page"] == 1 and "vector_rank" in r["ranking"] for r in refs)
    sibling = client.get("/api/context/" + str(refs[0]["chunk"])).json()[0]
    assert sibling["text"] == refs[0]["text"]
    client.post("/api/topics", json={"title": "Mixed sources"})
    payload = {
        **q,
        "provider": "extract",
        "spans": [{k: r[k] for k in ("chunk", "start", "end")} for r in refs],
        "brief": "\n".join(r["text"] for r in refs),
    }
    assert (
        wait(client, client.post("/api/topics/1/ask", json=payload))["state"] == "done"
    )
    saved = client.get("/api/topics/1").json()["history"][0]["refs"]
    assert {r["book"] for r in saved} == {1, 2}
    assert (
        client.post(
            "/api/topics/1/ask", json={**payload, "additional_books": []}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/api/topics/1/ask", json={**payload, "brief": "Omitted"}
        ).status_code
        == 400
    )


def test_codex_sol_display_name_validates_and_saves(client, monkeypatch):
    settings = {"provider": "codex", "settings": {"model": "GPT-6.2 Sol"}}
    valid = client.post("/api/settings/validate", json=settings)
    assert valid.json() == {"model": "gpt-6.2-sol"}
    assert client.post("/api/profile/Sol", json=settings).is_success
    saved = client.get("/api/state").json()["profiles"]["Sol"]
    assert saved["settings"]["model"] == "gpt-6.2-sol"

    def check_cli(brief, options, cancelled):
        assert options["model"] == "gpt-6.2-sol"
        return "SOL_OK", {"model": options["model"]}

    monkeypatch.setattr(app, "codex", check_cli)
    client.post("/api/topics", json={"title": "Sol"})
    request = {**settings, "question": "Model check", "brief": "Reply with SOL_OK."}
    completed = wait(client, client.post("/api/topics/1/ask", json=request))
    assert completed["state"] == "done"
    turn = client.get("/api/topics/1").json()["history"][0]
    assert turn["confirmed"]["model"] == "gpt-6.2-sol"

    settings["settings"]["model"] = "Unknown display name"
    invalid = client.post("/api/settings/validate", json=settings)
    assert invalid.status_code == 400
    assert "gpt-6.2-sol" in invalid.json()["detail"]


def test_cli_catalog_refresh_returns_new_models_and_custom_ids(client, monkeypatch):
    rounds = iter(
        [
            [{"id": "gpt-6.2-sol", "label": "Sol", "default": False}],
            [{"id": "gpt-future", "label": "Future", "default": True}],
        ]
    )
    monkeypatch.setattr(app.model_catalog, "codex_models", lambda: next(rounds))
    assert client.get("/api/models/codex").json()["models"][0]["id"] == "gpt-6.2-sol"
    assert client.get("/api/models/codex").json()["models"][0]["id"] == "gpt-future"

    def catalog_unavailable():
        raise providers.Failure("Sign in to Claude Code.")

    monkeypatch.setattr(app.model_catalog, "claude_models", catalog_unavailable)
    assert client.get("/api/models/claude").status_code == 400
    for model in ("claude-fable-5[1m]", "claude-future-1", "sonnet"):
        payload = {"provider": "claude", "settings": {"model": model}}
        assert client.post("/api/settings/validate", json=payload).json() == {
            "model": model
        }


def test_codex_catalog_pagination_and_visible_fields():
    import io
    import json
    from types import SimpleNamespace

    from learnwithai.model_catalog import list_codex_models

    responses = [
        {"id": 1, "result": {}},
        {"method": "account/updated", "params": {"email": "private@example.invalid"}},
        {
            "id": 2,
            "result": {
                "data": [
                    {"id": "internal-hidden", "hidden": True},
                    {"id": "alias", "model": "codex-visible", "displayName": "First"},
                ],
                "nextCursor": "page-two",
            },
        },
        {
            "id": 3,
            "result": {
                "data": [
                    {"model": "codex-next", "displayName": "Next", "isDefault": True}
                ],
                "nextCursor": None,
            },
        },
    ]
    stdout = io.BytesIO(b"".join(json.dumps(row).encode() + b"\n" for row in responses))
    stdin = io.BytesIO()
    models = list_codex_models(SimpleNamespace(stdin=stdin, stdout=stdout))
    assert models == [
        {"id": "codex-visible", "label": "First", "default": False},
        {"id": "codex-next", "label": "Next", "default": True},
    ]
    sent = [json.loads(line) for line in stdin.getvalue().splitlines()]
    assert [row["method"] for row in sent] == [
        "initialize",
        "initialized",
        "model/list",
        "model/list",
    ]
    assert sent[-1]["params"]["cursor"] == "page-two"
