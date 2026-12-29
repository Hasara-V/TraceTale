"""Checks that secrets and private files stay out of Git, and source folders stay in."""

import subprocess
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parent.parent


def is_ignored(path: str) -> bool:
    # git check-ignore exits 0 when the path is ignored, 1 when it is not.
    result = subprocess.run(
        ["git", "check-ignore", "-q", "--no-index", path],
        cwd=REPO,
        capture_output=True,
    )
    if result.returncode not in (0, 1):
        raise RuntimeError(result.stderr.decode())
    return result.returncode == 0


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "local/",
        "local/plan.pdf",
        "local/download_data.py",
        "data/",
        "data/olist/olist_orders_dataset.csv",
        ".venv/",
        "node_modules/",
        "app/node_modules/",
        "models/flights.lgb",
        "engine/.llm_cache/answer.json",
        "CLAUDE.md",  # local tool settings, kept on the PC only
    ],
)
def test_private_paths_are_ignored(path):
    assert is_ignored(path), f"{path} should be ignored"


@pytest.mark.parametrize(
    "path",
    [
        ".env.example",
        "engine/data/__init__.py",
        "engine/data/profile.py",
        "engine/llm/__init__.py",
        "engine/agents/models/supervisor.py",
        "app/src/lib/api.ts",
        "app/build/icon.ico",
        "tests/test_repo_safety.py",
        "README.md",
    ],
)
def test_source_paths_are_not_ignored(path):
    assert not is_ignored(path), f"{path} is source and must not be ignored"
