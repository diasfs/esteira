"""The pipeline state machine.

    backlog -> ready -> building -> qa -> review -> done
                  ^         |        |       |
                  |         v        v       v
                  +------ blocked <---+-------+
"""

from __future__ import annotations

from .db import Database
from .models import Status, Task

ALLOWED: dict[Status, set[Status]] = {
    Status.BACKLOG: {Status.READY, Status.DONE},
    Status.READY: {Status.BUILDING, Status.BACKLOG, Status.BLOCKED},
    Status.BUILDING: {Status.QA, Status.READY, Status.BLOCKED},
    Status.QA: {Status.REVIEW, Status.BUILDING, Status.BLOCKED},
    Status.REVIEW: {Status.DONE, Status.BUILDING, Status.BLOCKED},
    Status.BLOCKED: {Status.READY, Status.BACKLOG},
    Status.DONE: set(),
}


class InvalidTransition(RuntimeError):
    def __init__(self, task_id: str, old: Status, new: Status) -> None:
        super().__init__(f"{task_id}: cannot move {old} -> {new}")
        self.task_id = task_id
        self.old = old
        self.new = new


def can_move(old: Status, new: Status) -> bool:
    return new in ALLOWED[old]


def transition(db: Database, task: Task, new: Status, reason: str = "") -> Task:
    if not can_move(task.status, new):
        raise InvalidTransition(task.id, task.status, new)
    updated = db.update(task.id, status=new)
    db.add_event(task.id, "transition", f"{task.status} -> {new}" + (f": {reason}" if reason else ""))
    return updated
