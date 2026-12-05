from __future__ import annotations

from fastapi.testclient import TestClient

from esteira.models import Status
from esteira.web import create_app


def client_for(cfg, db) -> TestClient:
    return TestClient(create_app(cfg, db))


def test_board_loads(cfg, db) -> None:
    db.add_task("visible task")
    response = client_for(cfg, db).get("/")
    assert response.status_code == 200
    assert "Esteira" in response.text
    assert "visible task" in response.text


def test_create_task_from_form(cfg, db) -> None:
    client = client_for(cfg, db)
    response = client.post(
        "/tasks",
        data={
            "title": "hello",
            "description": "some detail",
            "acceptance": "- one\n- two",
            "depends_on": "",
            "priority": "2",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    task = db.get("T-001")
    assert task.title == "hello"
    assert task.acceptance == ["one", "two"]
    assert task.priority == 2


def test_task_page_and_diff(cfg, db) -> None:
    task = db.add_task("details", description="body text")
    client = client_for(cfg, db)
    page = client.get(f"/tasks/{task.id}")
    assert page.status_code == 200
    assert "body text" in page.text
    diff = client.get(f"/tasks/{task.id}/diff")
    assert diff.status_code == 200
    assert "no branch" in diff.text


def test_answer_endpoint(cfg, db) -> None:
    task = db.add_task("blocked")
    db.update(task.id, status=Status.BLOCKED, questions=["why?"])
    client = client_for(cfg, db)
    response = client.post(
        f"/tasks/{task.id}/answer", data={"answer": "because"}, follow_redirects=False
    )
    assert response.status_code == 303
    assert db.get(task.id).status is Status.READY


def test_unknown_task_404(cfg, db) -> None:
    assert client_for(cfg, db).get("/tasks/T-999").status_code == 404


def test_healthz(cfg, db) -> None:
    payload = client_for(cfg, db).get("/healthz").json()
    assert payload["ok"] is True
    assert payload["counts"]["backlog"] == 0
