from __future__ import annotations

from pathlib import Path

from esteira import actions
from esteira.models import Status
from esteira.worktree import WorktreeManager


def test_answer_resumes_blocked_task(db) -> None:
    task = db.add_task("vague")
    db.update(task.id, status=Status.BLOCKED, questions=["Which DB?", "Auth?"])
    task = actions.answer(db, task.id, ["Postgres", "JWT"])
    assert task.status is Status.READY
    assert task.questions == []
    assert task.attempts == 0
    assert "Q: Which DB?" in task.description
    assert "A: Postgres" in task.description


def test_retry_resets_attempts(db) -> None:
    task = db.add_task("stuck")
    db.update(task.id, status=Status.BLOCKED, attempts=3)
    task = actions.retry(db, task.id)
    assert task.status is Status.READY
    assert task.attempts == 0


def test_move_to_ready(db) -> None:
    task = db.add_task("later")
    task = actions.move(db, task.id, Status.READY)
    assert task.status is Status.READY


def test_approve_merges_review(cfg, db, repo: Path) -> None:
    task = db.add_task("review me")
    wm = WorktreeManager(cfg)
    branch, path = wm.create(task)
    (path / "approved.txt").write_text("yes\n", encoding="utf-8")
    wm.commit(task, "work")
    db.update(task.id, status=Status.REVIEW, branch=branch, worktree=str(path))
    task = actions.approve(cfg, db, task.id)
    assert task.status is Status.DONE
    assert task.merge_sha
    assert (repo / "approved.txt").exists()


def test_reject_sends_back_for_changes(db) -> None:
    task = db.add_task("not good")
    db.update(task.id, status=Status.REVIEW, attempts=1, max_attempts=3)
    task = actions.reject(db, task.id, "missing tests")
    assert task.status is Status.READY
    assert task.review_notes == "missing tests"


def test_remove_deletes_task(cfg, db) -> None:
    task = db.add_task("bye")
    actions.remove(cfg, db, task.id)
    assert db.find(task.id) is None
