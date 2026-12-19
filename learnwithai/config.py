"""User-owned configuration. Installed package files remain read-only."""

import os
import tomllib
from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool

Enabled = StrictBool | Literal["auto"]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Paths(Section):
    data_dir: Path | None = None
    books_dir: Path | None = None
    wiki_dir: Path | None = None


class Codex(Section):
    enabled: Enabled = "auto"
    executable: str = ""


class Claude(Section):
    enabled: Enabled = "auto"
    executable: str = ""
    transport: Literal["auto", "native", "wsl"] = "auto"
    wsl_distro: str = ""


class LocalModel(Section):
    enabled: Enabled = "auto"
    exe: str | None = None
    gguf: str | None = None
    port: int | None = Field(None, ge=1024, le=65535)
    context: int | None = Field(None, ge=512, le=131072)


class Providers(Section):
    codex: Codex = Field(default_factory=Codex)
    claude: Claude = Field(default_factory=Claude)
    llama: LocalModel = Field(default_factory=LocalModel)


class Config(Section):
    paths: Paths = Field(default_factory=Paths)
    providers: Providers = Field(default_factory=Providers)
    default_provider: Literal["extract", "manual", "codex", "claude", "llama"] = (
        "extract"
    )


def default_data_dir():
    if os.name == "nt":
        return (
            Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local"))
            / "LearnWithAI"
        )
    return (
        Path(os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share"))
        / "learnwithai"
    )


def config_path():
    explicit = os.environ.get("LEARNWITHAI_CONFIG")
    return (
        Path(explicit).expanduser().resolve()
        if explicit
        else default_data_dir() / "config.toml"
    )


@lru_cache(maxsize=1)
def settings():
    path = config_path()
    if path.is_file():
        with path.open("rb") as config:
            result = Config.model_validate(tomllib.load(config))
    elif "LEARNWITHAI_CONFIG" in os.environ:
        raise ValueError(f"Config file does not exist: {path}")
    else:
        result = Config()

    def local_path(value, default):
        if value is None:
            return default.resolve()
        expanded = Path(os.path.expandvars(str(value))).expanduser()
        return (path.parent / expanded).resolve()

    result.paths.data_dir = local_path(result.paths.data_dir, default_data_dir())
    result.paths.books_dir = local_path(
        result.paths.books_dir, Path.home() / "Documents" / "books"
    )
    result.paths.wiki_dir = local_path(
        result.paths.wiki_dir, Path.home() / "Documents" / "second-brain"
    )
    return result
