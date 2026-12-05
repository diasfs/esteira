from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

from esteira.config import Config, ensure_state_excluded


def git(repo: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-C", str(repo), *args],
        capture_output=True,
        text=True,
        check=True,
    )
    return proc.stdout.strip()


@pytest.fixture
def repo(tmp_path: Path) -> Path:
    root = tmp_path / "repo"
    root.mkdir()
    subprocess.run(["git", "init", "-b", "main", str(root)], check=True, capture_output=True)
    (root / "README.md").write_text("hello\n", encoding="utf-8")
    git(root, "add", "-A")
    git(root, "-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", "init")
    return root


@pytest.fixture
def cfg(repo: Path) -> Config:
    config = Config(path=repo / "esteira.yaml", repo=repo, state_dir=repo / ".esteira")
    config.notify.desktop = False
    config.ensure_dirs()
    ensure_state_excluded(config)
    config.save()
    return config


@pytest.fixture
def db(cfg: Config):
    from esteira.db import Database

    return Database(cfg.db_path)
