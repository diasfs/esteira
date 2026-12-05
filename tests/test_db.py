from __future__ import annotations

from esteira.models import Status


def test_add_and_get(db) -> None:
    first = db.add_task("first", description="d", acceptance=["a"])
    second = db.add_task("second")
    assert first.id == "T-001"
    assert second.id == "T-002"
    loaded = db.get(first.id)
    assert loaded.title == "first"
    assert loaded.acceptance == ["a"]
    assert loaded.status is Status.BACKLOG
    assert loaded.planned is False
    assert db.update(first.id, planned=True).planned is True


def test_list_and_counts(db) -> None:
    db.add_task("one")
    task = db.add_task("two")
    db.update(task.id, status=Status.READY)
    assert [t.id for t in db.list_tasks(Status.READY)] == [task.id]
    counts = db.counts()
    assert counts["backlog"] == 1
    assert counts["ready"] == 1
    assert counts["done"] == 0


def test_claim_is_atomic(db) -> None:
    task = db.add_task("one")
    db.update(task.id, status=Status.READY)
    assert db.claim(task.id) is True
    assert db.claim(task.id) is False
    assert db.get(task.id).attempts == 1


def test_update_rejects_unknown_fields(db) -> None:
    task = db.add_task("one")
    try:
        db.update(task.id, nope=1)
    except ValueError as exc:
        assert "nope" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("expected ValueError")


def test_children(db) -> None:
    parent = db.add_task("parent")
    db.add_task("child", parent_id=parent.id)
    assert [t.title for t in db.children(parent.id)] == ["child"]


def test_recover_in_flight(db) -> None:
    for status in (Status.BUILDING, Status.QA):
        task = db.add_task(status.value)
        db.update(task.id, status=status)
    review = db.add_task("human review")
    db.update(review.id, status=Status.REVIEW)
    assert db.recover_in_flight() == 2
    assert len(db.list_tasks(Status.READY)) == 2
    assert db.get(review.id).status is Status.REVIEW


def test_events_are_ordered(db) -> None:
    task = db.add_task("one")
    db.add_event(task.id, "a")
    db.add_event(task.id, "b")
    assert [event["kind"] for event in db.events(task.id)] == ["created", "a", "b"]
