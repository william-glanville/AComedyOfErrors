"""Runtime configuration for the simulator.

Everything is resolved from environment variables with sensible defaults so the
application runs with no configuration at all.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

PACKAGE_DIR = Path(__file__).resolve().parent
REPO_ROOT = PACKAGE_DIR.parent
DEFAULT_CONTENT_DIR = REPO_ROOT / "dialogs"
STATIC_DIR = PACKAGE_DIR / "static"

COMPANION_SUFFIXES = (".playback.yaml", ".playback.yml", ".playback.json")


@dataclass(frozen=True)
class Settings:
    content_dir: Path = field(default_factory=lambda: _env_path("PROMPTSIM_CONTENT_DIR", DEFAULT_CONTENT_DIR))
    documents_subdir: str = field(default_factory=lambda: os.environ.get("PROMPTSIM_DOCUMENTS_SUBDIR", "documents"))
    host: str = field(default_factory=lambda: os.environ.get("PROMPTSIM_HOST", "127.0.0.1"))
    port: int = field(default_factory=lambda: int(os.environ.get("PROMPTSIM_PORT", "8000")))

    @property
    def documents_dir(self) -> Path:
        return self.content_dir / self.documents_subdir


def _env_path(name: str, default: Path) -> Path:
    raw = os.environ.get(name)
    return Path(raw).expanduser().resolve() if raw else default.resolve()


def get_settings() -> Settings:
    return Settings()
