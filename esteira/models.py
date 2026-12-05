"""Core data model for Esteira."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any


class Status(StrEnum):
    BACKLOG = "backlog"
    READY = "ready"
    BUILDING = "building"
    QA = "qa"
    REVIEW = "review"
    BLOCKED = "blocked"
    DONE = "done"


COLUMNS: tuple[Status, ...] = (
    Status.BACKLOG,
    Status.READY,
    Status.BUILDING,
    Status.QA,
    Status.REVIEW,
    Status.BLOCKED,
    Status.DONE,
)


@dataclass
class Task:
    id: str
    title: str
    description: str = ""
    acceptance: list[str] = field(default_factory=list)
    status: Status = Status.BACKLOG
    priority: int = 0
    depends_on: list[str] = field(default_factory=list)
    parent_id: str | None = None
    is_parent: bool = False
    planned: bool = False
    branch: str | None = None
    worktree: str | None = None
    attempts: int = 0
    max_attempts: int = 3
    questions: list[str] = field(default_factory=list)
    qa_output: str = ""
    review_notes: str = ""
    merge_sha: str | None = None
    created_at: str = ""
    updated_at: str = ""

    @property
    def short_title(self) -> str:
        return self.title if len(self.title) <= 60 else self.title[:57] + "..."


@dataclass
class AgentResult:
    exit_code: int
    stdout: str = ""
    stderr: str = ""
    timed_out: bool = False

    @property
    def ok(self) -> bool:
        return self.exit_code == 0 and not self.timed_out

    @property
    def output(self) -> str:
        return (self.stdout + ("\n" + self.stderr if self.stderr else "")).strip()


@dataclass
class Plan:
    """Planner outcome: split into subtasks, ask questions, or run as-is."""

    kind: str  # "single" | "plan" | "questions"
    subtasks: list[dict[str, Any]] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)


def dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)


def loads(raw: str | None, default: Any) -> Any:
    if not raw:
        return default
    try:
        return json.loads(raw)
    except (TypeError, ValueError):
        return default
