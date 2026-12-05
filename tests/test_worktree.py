from __future__ import annotations

from pathlib import Path

import pytest

from esteira.config import ensure_state_excluded
from esteira.worktree import WorktreeError, WorktreeManager


def make_task(db, title="feature"):
    return db.add_task(title)


def test_create_commit_diff_merge(cfg, db, repo: Path) -> None:
    ensure_state_excluded(cfg)
    task = make_task(db)
    wm = WorktreeManager(cfg)
    _branch, path = wm.create(task)
    assert path.is_dir()
    assert (path / "README.md").read_text() == "hello\n"

    (path / "feature.txt").write_text("built\n", encoding="utf-8")
    sha = wm.commit(task, "add feature")
    assert sha
    assert "feature.txt" in wm.diff(task)

    merge_sha = wm.merge(task, "merge feature")
    assert merge_sha
    assert (repo / "feature.txt").read_text() == "built\n"
    assert not path.exists()
    assert not wm.is_registered(path)


def test_commit_without_changes_returns_none(cfg, db) -> None:
    task = make_task(db)
    wm = WorktreeManager(cfg)
    wm.create(task)
    assert wm.commit(task, "nothing") is None


def test_merge_refuses_dirty_repo(cfg, db, repo: Path) -> None:
    task = make_task(db)
    wm = WorktreeManager(cfg)
    wm.create(task)
    (wm.path_for(task) / "x.txt").write_text("x", encoding="utf-8")
    wm.commit(task, "x")
    (repo / "README.md").write_text("modified tracked file\n", encoding="utf-8")
    with pytest.raises(WorktreeError):
        wm.merge(task, "merge")


def test_create_is_idempotent(cfg, db) -> None:
    task = make_task(db)
    wm = WorktreeManager(cfg)
    assert wm.create(task) == wm.create(task)


def test_has_work_tracks_commits(cfg, db) -> None:
    task = make_task(db)
    wm = WorktreeManager(cfg)
    _branch, path = wm.create(task)
    assert wm.has_work(task) is False
    (path / "x.txt").write_text("x", encoding="utf-8")
    wm.commit(task, "x")
    assert wm.has_work(task) is True


def test_validate_rejects_missing_branch(cfg) -> None:
    cfg.base_branch = "nope"
    with pytest.raises(WorktreeError):
        WorktreeManager(cfg).validate()
