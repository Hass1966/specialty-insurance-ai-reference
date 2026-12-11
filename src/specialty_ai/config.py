"""Paths and settings. Everything can be overridden with environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]


def _env_path(name: str, default: Path) -> Path:
    return Path(os.environ.get(name, str(default)))


@dataclass(frozen=True)
class Settings:
    data_dir: Path = field(default_factory=lambda: _env_path("SAI_DATA_DIR", REPO_ROOT / "data"))
    var_dir: Path = field(default_factory=lambda: _env_path("SAI_VAR_DIR", REPO_ROOT / "var"))
    llm_provider: str = field(default_factory=lambda: os.environ.get("SAI_LLM_PROVIDER", "extractive"))
    llm_model: str = field(default_factory=lambda: os.environ.get("SAI_LLM_MODEL", ""))
    retrieval_top_k: int = field(default_factory=lambda: int(os.environ.get("SAI_TOP_K", "4")))
    handler_timeout_s: float = field(default_factory=lambda: float(os.environ.get("SAI_HANDLER_TIMEOUT_S", "20")))

    @property
    def guidelines_dir(self) -> Path:
        return self.data_dir / "guidelines"

    @property
    def wordings_dir(self) -> Path:
        return self.data_dir / "wordings"

    @property
    def rules_file(self) -> Path:
        return self.guidelines_dir / "rules.json"

    @property
    def submissions_file(self) -> Path:
        return self.data_dir / "submissions" / "submissions.jsonl"

    def db(self, name: str) -> Path:
        self.var_dir.mkdir(parents=True, exist_ok=True)
        return self.var_dir / f"{name}.db"


def get_settings() -> Settings:
    return Settings()
