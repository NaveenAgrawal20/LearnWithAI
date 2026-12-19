"""Config and optional-provider behavior, without running or authenticating a CLI."""

import pytest
from fastapi.testclient import TestClient

from learnwithai import app, library, providers
from learnwithai import config as configuration


@pytest.mark.parametrize("selected", [None, "codex", "claude", "llama"])
def test_application_with_only_selected_provider(tmp_path, monkeypatch, selected):
    cfg = configuration.Config(
        providers={
            name: {"enabled": name == selected} for name in ("codex", "claude", "llama")
        }
    )
    monkeypatch.setattr(app, "settings", lambda: cfg)
    monkeypatch.setattr(providers, "provider_config", lambda: cfg)
    monkeypatch.setattr(library, "HOME", tmp_path / "data")
    monkeypatch.setattr(library, "ROOT", tmp_path / "books")
    library.ROOT.mkdir()
    with TestClient(
        app.app, base_url="http://127.0.0.1", headers={"X-Study": "1"}
    ) as client:
        assert client.get("/").is_success
        assert client.get("/api/state").json()["providers"] == {
            name: name == selected for name in ("codex", "claude", "llama")
        }
        topic = client.post("/api/topics", json={"title": "Offline notes"}).json()["id"]
        for name in ("codex", "claude", "llama"):
            if name != selected:
                call = client.post(
                    f"/api/topics/{topic}/ask",
                    json={
                        "provider": name,
                        "question": "Example",
                        "brief": "Example",
                    },
                )
                assert call.status_code == 400
                assert "Provider unavailable" in call.json()["detail"]
        manual = client.post(
            f"/api/topics/{topic}/ask",
            json={
                "provider": "manual",
                "question": "Example",
                "brief": "Example",
                "response": "Pasted answer",
            },
        )
        assert manual.is_success


def test_config_resolves_relative_paths_beside_toml(tmp_path, monkeypatch):
    path = tmp_path / "example.toml"
    path.write_text(
        """
default_provider = "manual"

[paths]
data_dir = "./data"
books_dir = "./books"
wiki_dir = "./notes"

[providers.claude]
enabled = false
""",
        encoding="utf-8",
    )
    monkeypatch.setenv("LEARNWITHAI_CONFIG", str(path))
    configuration.settings.cache_clear()
    try:
        cfg = configuration.settings()
        assert cfg.paths.data_dir == tmp_path / "data"
        assert cfg.paths.books_dir == tmp_path / "books"
        assert cfg.paths.wiki_dir == tmp_path / "notes"
        assert cfg.default_provider == "manual"
        assert cfg.providers.claude.enabled is False
    finally:
        configuration.settings.cache_clear()
