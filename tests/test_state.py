from __future__ import annotations

import pytest

from esteira.models import Status
from esteira.state import InvalidTransition, can_move, transition


def test_allowed_transitions() -> None:
    assert can_move(Status.BACKLOG, Status.READY)
    assert can_move(Status.READY, Status.BUILDING)
    assert can_move(Status.BUILDING, Status.QA)
    assert can_move(Status.QA, Status.REVIEW)
    assert can_move(Status.REVIEW, Status.DONE)
    assert can_move(Status.QA, Status.BUILDING)
    assert can_move(Status.BLOCKED, Status.READY)


def test_done_is_terminal() -> None:
    for status in Status:
        assert not can_move(Status.DONE, status)


def test_invalid_transition_raises(db) -> None:
    task = db.add_task("do it")
    db.update(task.id, status=Status.READY)
    task = db.get(task.id)
    with pytest.raises(InvalidTransition):
        transition(db, task, Status.DONE)


def test_transition_records_event(db) -> None:
    task = db.add_task("do it")
    task = db.update(task.id, status=Status.READY)
    task = transition(db, task, Status.BUILDING, "worker")
    assert task.status is Status.BUILDING
    assert any(event["kind"] == "transition" for event in db.events(task.id))
