"""Where the engine finds its settings and keeps its files.

Development: the project's .env file, and caches inside the repo (git-ignored).
Installed app: %APPDATA%\\TraceTale\\.env, and caches in %LOCALAPPDATA%\\TraceTale.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path

from dotenv import dotenv_values

REPO_ROOT = Path(__file__).resolve().parent.parent


def is_installed() -> bool:
    # PyInstaller sets sys.frozen in the bundled engine.
    return bool(getattr(sys, "frozen", False))


def env_file() -> Path:
    if is_installed():
        return Path(os.environ.get("APPDATA", Path.home())) / "TraceTale" / ".env"
    return REPO_ROOT / ".env"


def env_file_hint() -> str:
    """Human description of where the key belongs, used in error messages."""
    if is_installed():
        return f"%APPDATA%\\TraceTale\\.env ({env_file()})"
    return f"the project .env file ({env_file()})"


def cache_dir() -> Path:
    if is_installed():
        base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "TraceTale"
        return base / "llm_cache"
    return REPO_ROOT / "engine" / ".llm_cache"


def session_dir() -> Path:
    """Session databases (copies of loaded tables). Deleted when the engine stops."""
    base = Path(os.environ.get("LOCALAPPDATA", Path.home())) / "TraceTale"
    return base / "sessions"


@dataclass(frozen=True)
class Settings:
    gemini_api_key: str
    gemini_model: str


def load_settings(path: Path | None = None) -> Settings:
    """Read the key and model name. Values are never logged or returned to the app window."""
    values = dotenv_values(path or env_file()) if (path or env_file()).exists() else {}
    key = (values.get("GEMINI_API_KEY") or os.environ.get("GEMINI_API_KEY") or "").strip()
    model = (values.get("GEMINI_MODEL") or os.environ.get("GEMINI_MODEL") or "").strip()
    return Settings(gemini_api_key=key, gemini_model=model)
