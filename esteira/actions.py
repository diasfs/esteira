"""Human-facing actions shared by the CLI and the web UI."""

from __future__ import annotations

import logging

from .config import Config
from .db import Database
from .models import Status, Task
from .notify import notify
from .state import InvalidTransition, transition
from .worktree import WorktreeManager

logger = logging.getLogger("esteira.actions")


def answer(db: Database, task_id: str, answers: list[str]) -> Task:
    """Attach human answers to a blocked task and put it back in the queue."""
    task = db.get(task_id)
    if task.status is not Status.BLOCKED:
        raise InvalidTransition(task.id, task.status, Status.READY)
    body = "\n\n".join(
        f"Q: {question}\nA: {text}"
        for question, text in zip(task.questions, answers + [""] * len(task.questions))
    )
    description = (task.description + "\n\nAnswers:\n" + body).strip()
    task = db.update(
        task.id,
        description=description,
        questions=[],
        attempts=0,
        status=Status.READY,
    )
    db.add_event(task.id, "answered", body[:2000])
    return task


def retry(db: Database, task_id: str) -> Task:
    task = db.get(task_id)
    task = transition(db, task, Status.READY, "manual retry")
    return db.update(task.id, attempts=0)


def approve(cfg: Config, db: Database, task_id: str) -> Task:
    task = db.get(task_id)
    if task.status is not Status.REVIEW:
        raise InvalidTransition(task.id, task.status, Status.DONE)
    wm = WorktreeManager(cfg)
    sha = wm.merge(task, f"esteira: merge {task.id} {task.title}")
    task = db.update(task.id, status=Status.DONE, merge_sha=sha, worktree=None)
    db.add_event(task.id, "merged", sha)
    notify(cfg.notify, f"{task.id} done", task.title, task.id)
    return task


def reject(db: Database, task_id: str, reason: str) -> Task:
    task = db.get(task_id)
    if task.status is not Status.REVIEW:
        raise InvalidTransition(task.id, task.status, Status.READY)
    task = db.update(task.id, review_notes=reason or "rejected by a human")
    if task.attempts >= task.max_attempts:
        task = db.update(task.id, status=Status.BLOCKED)
        db.add_event(task.id, "blocked", reason)
        return task
    task = db.update(task.id, status=Status.READY)
    db.add_event(task.id, "rejected", reason)
    return task


def move(db: Database, task_id: str, new_status: Status, reason: str = "manual") -> Task:
    task = db.get(task_id)
    task = transition(db, task, new_status, reason)
    if new_status is Status.READY:
        task = db.update(task.id, attempts=0)
    return task


def remove(cfg: Config, db: Database, task_id: str) -> None:
    task = db.get(task_id)
    if task.branch or task.worktree:
        try:
            WorktreeManager(cfg).remove(task)
        except Exception:
            logger.debug("could not remove worktree for %s", task_id, exc_info=True)
    db.delete(task_id)
