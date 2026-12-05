"""The local web UI: a kanban board over the same SQLite database."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi import FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from . import actions
from .config import Config
from .db import Database
from .models import COLUMNS, Status, Task
from .orchestrator import Orchestrator
from .state import InvalidTransition
from .worktree import WorktreeError, WorktreeManager

BASE = Path(__file__).parent
templates = Jinja2Templates(directory=str(BASE / "templates"))


def _task_context(cfg: Config, db: Database, task_id: str) -> dict[str, Any]:
    task = db.get(task_id)
    wm = WorktreeManager(cfg)
    diff = ""
    if task.branch or task.merge_sha:
        try:
            diff = wm.diff(task)
        except WorktreeError:
            diff = "(diff unavailable)"
    return {
        "task": task,
        "children": db.children(task.id),
        "parent": db.find(task.parent_id) if task.parent_id else None,
        "events": db.events(task.id, limit=200),
        "diff": diff,
        "columns": COLUMNS,
    }


def _task_or_404(db: Database, task_id: str) -> Task:
    task = db.find(task_id)
    if task is None:
        raise HTTPException(status_code=404, detail=f"unknown task {task_id}")
    return task


def create_app(cfg: Config, db: Database | None = None) -> FastAPI:
    cfg.ensure_dirs()
    db = db or Database(cfg.db_path)
    app = FastAPI(title="Esteira", docs_url=None, redoc_url=None)

    static_dir = BASE / "static"
    if static_dir.is_dir():
        app.mount("/static", StaticFiles(directory=str(static_dir)), name="static")

    # ------------------------------------------------------------------ #
    # pages
    # ------------------------------------------------------------------ #
    @app.get("/", response_class=HTMLResponse)
    def board(request: Request) -> HTMLResponse:
        tasks = db.list_tasks()
        grouped = {status: [] for status in COLUMNS}
        for task in tasks:
            grouped[task.status].append(task)
        grouped[Status.DONE] = grouped[Status.DONE][-30:]
        return templates.TemplateResponse(
            request,
            "board.html",
            {
                "cfg": cfg,
                "columns": COLUMNS,
                "grouped": grouped,
                "counts": db.counts(),
                "events": db.recent_events(limit=15),
            },
        )

    @app.get("/tasks/{task_id}", response_class=HTMLResponse)
    def task_page(request: Request, task_id: str) -> HTMLResponse:
        try:
            context = _task_context(cfg, db, task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        return templates.TemplateResponse(request, "task.html", {"cfg": cfg, **context})

    @app.get("/tasks/{task_id}/diff", response_class=PlainTextResponse)
    def task_diff(task_id: str) -> PlainTextResponse:
        try:
            task = db.get(task_id)
        except KeyError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc
        if not task.branch and not task.merge_sha:
            return PlainTextResponse("(no branch yet)")
        try:
            return PlainTextResponse(WorktreeManager(cfg).diff(task))
        except WorktreeError as exc:
            return PlainTextResponse(f"(diff unavailable: {exc})")

    @app.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"ok": True, "repo": str(cfg.repo), "counts": db.counts()}

    # ------------------------------------------------------------------ #
    # mutations
    # ------------------------------------------------------------------ #
    @app.post("/tasks")
    def create_task(
        title: str = Form(...),
        description: str = Form(""),
        acceptance: str = Form(""),
        depends_on: str = Form(""),
        priority: int = Form(0),
    ) -> RedirectResponse:
        acceptance_items = [line.strip(" -*\t") for line in acceptance.splitlines() if line.strip()]
        deps = [item.strip() for item in depends_on.split(",") if item.strip()]
        task = db.add_task(
            title.strip() or "Untitled",
            description=description.strip(),
            acceptance=acceptance_items,
            depends_on=deps,
            priority=priority,
        )
        return RedirectResponse(f"/tasks/{task.id}", status_code=303)

    @app.post("/tasks/{task_id}/answer")
    def answer_task(task_id: str, answer: str = Form(...)) -> RedirectResponse:
        task = _task_or_404(db, task_id)
        texts = [line.strip() for line in answer.splitlines() if line.strip()]
        if not texts:
            raise HTTPException(status_code=400, detail="empty answer")
        actions.answer(db, task.id, texts)
        return RedirectResponse(f"/tasks/{task.id}", status_code=303)

    @app.post("/tasks/{task_id}/approve")
    def approve_task(task_id: str) -> RedirectResponse:
        _task_or_404(db, task_id)
        try:
            actions.approve(cfg, db, task_id)
        except WorktreeError as exc:
            raise HTTPException(status_code=409, detail=f"merge failed: {exc}") from exc
        return RedirectResponse(f"/tasks/{task_id}", status_code=303)

    @app.post("/tasks/{task_id}/reject")
    def reject_task(task_id: str, reason: str = Form("")) -> RedirectResponse:
        _task_or_404(db, task_id)
        actions.reject(db, task_id, reason.strip())
        return RedirectResponse(f"/tasks/{task_id}", status_code=303)

    @app.post("/tasks/{task_id}/recheck")
    async def recheck_task(task_id: str) -> RedirectResponse:
        _task_or_404(db, task_id)
        try:
            await Orchestrator(cfg, db).review_pending(task_id)
        except WorktreeError as exc:
            raise HTTPException(status_code=409, detail=f"review failed: {exc}") from exc
        return RedirectResponse(f"/tasks/{task_id}", status_code=303)

    @app.post("/tasks/{task_id}/retry")
    def retry_task(task_id: str) -> RedirectResponse:
        _task_or_404(db, task_id)
        actions.retry(db, task_id)
        return RedirectResponse(f"/tasks/{task_id}", status_code=303)

    @app.post("/tasks/{task_id}/ready")
    def ready_task(task_id: str) -> RedirectResponse:
        _task_or_404(db, task_id)
        actions.move(db, task_id, Status.READY)
        return RedirectResponse(f"/tasks/{task_id}", status_code=303)

    @app.post("/tasks/{task_id}/delete")
    def delete_task(task_id: str) -> RedirectResponse:
        _task_or_404(db, task_id)
        actions.remove(cfg, db, task_id)
        return RedirectResponse("/", status_code=303)

    @app.exception_handler(InvalidTransition)
    def invalid_transition(_: Request, exc: InvalidTransition) -> HTMLResponse:
        return HTMLResponse(f"<h1>Invalid transition</h1><p>{exc}</p>", status_code=409)

    return app
