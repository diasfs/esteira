"""SQLite persistence for Esteira.

One connection per process (daemon and web run as separate processes), WAL
mode so readers never block the daemon, and a process-local lock so the
orchestrator's asyncio tasks cannot interleave a claim.
"""

from __future__ import annotations

import sqlite3
import threading
from collections.abc import Iterable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .models import Status, Task, dumps, loads

SCHEMA = """
CREATE TABLE IF NOT EXISTS tasks (
    id            TEXT PRIMARY KEY,
    parent_id     TEXT,
    title         TEXT NOT NULL,
    description   TEXT NOT NULL DEFAULT '',
    acceptance    TEXT NOT NULL DEFAULT '[]',
    status        TEXT NOT NULL DEFAULT 'backlog',
    priority      INTEGER NOT NULL DEFAULT 0,
    depends_on    TEXT NOT NULL DEFAULT '[]',
    is_parent     INTEGER NOT NULL DEFAULT 0,
    planned       INTEGER NOT NULL DEFAULT 0,
    branch        TEXT,
    worktree      TEXT,
    attempts      INTEGER NOT NULL DEFAULT 0,
    max_attempts  INTEGER NOT NULL DEFAULT 3,
    questions     TEXT NOT NULL DEFAULT '[]',
    qa_output     TEXT NOT NULL DEFAULT '',
    review_notes  TEXT NOT NULL DEFAULT '',
    merge_sha     TEXT,
    created_at    TEXT NOT NULL,
    updated_at    TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS events (
    seq       INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id   TEXT,
    ts        TEXT NOT NULL,
    kind      TEXT NOT NULL,
    message   TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
CREATE INDEX IF NOT EXISTS idx_tasks_parent ON tasks(parent_id);
CREATE INDEX IF NOT EXISTS idx_events_task ON events(task_id, seq);
"""

_COLUMNS = {
    "parent_id", "title", "description", "acceptance", "status", "priority",
    "depends_on", "is_parent", "planned", "branch", "worktree", "attempts",
    "max_attempts", "questions", "qa_output", "review_notes", "merge_sha",
}
_JSON_COLUMNS = {"acceptance", "depends_on", "questions"}


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _row_to_task(row: sqlite3.Row) -> Task:
    return Task(
        id=row["id"],
        title=row["title"],
        description=row["description"],
        acceptance=loads(row["acceptance"], []),
        status=Status(row["status"]),
        priority=row["priority"],
        depends_on=loads(row["depends_on"], []),
        parent_id=row["parent_id"],
        is_parent=bool(row["is_parent"]),
        planned=bool(row["planned"]),
        branch=row["branch"],
        worktree=row["worktree"],
        attempts=row["attempts"],
        max_attempts=row["max_attempts"],
        questions=loads(row["questions"], []),
        qa_output=row["qa_output"],
        review_notes=row["review_notes"],
        merge_sha=row["merge_sha"],
        created_at=row["created_at"],
        updated_at=row["updated_at"],
    )


class Database:
    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self.conn = sqlite3.connect(self.path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.execute("PRAGMA busy_timeout=5000")
        self.conn.execute("PRAGMA foreign_keys=ON")
        with self._lock:
            self.conn.executescript(SCHEMA)
            columns = {row["name"] for row in self.conn.execute("PRAGMA table_info(tasks)")}
            if "planned" not in columns:
                self.conn.execute(
                    "ALTER TABLE tasks ADD COLUMN planned INTEGER NOT NULL DEFAULT 0"
                )
            self.conn.commit()

    # ------------------------------------------------------------------ #
    # tasks
    # ------------------------------------------------------------------ #
    def add_task(
        self,
        title: str,
        *,
        description: str = "",
        acceptance: Iterable[str] = (),
        depends_on: Iterable[str] = (),
        parent_id: str | None = None,
        max_attempts: int = 3,
        priority: int = 0,
        status: Status = Status.BACKLOG,
    ) -> Task:
        with self._lock:
            row = self.conn.execute(
                "SELECT COALESCE(MAX(CAST(substr(id, 3) AS INTEGER)), 0) AS n FROM tasks"
            ).fetchone()
            task_id = f"T-{row['n'] + 1:03d}"
            now = utcnow()
            self.conn.execute(
                "INSERT INTO tasks (id, parent_id, title, description, acceptance, status,"
                " priority, depends_on, max_attempts, created_at, updated_at)"
                " VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (
                    task_id, parent_id, title, description, dumps(list(acceptance)),
                    str(status), priority, dumps(list(depends_on)), max_attempts, now, now,
                ),
            )
            self.conn.commit()
        self.add_event(task_id, "created", title)
        return self.get(task_id)

    def get(self, task_id: str) -> Task:
        with self._lock:
            row = self.conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
        if row is None:
            raise KeyError(f"unknown task {task_id}")
        return _row_to_task(row)

    def find(self, task_id: str) -> Task | None:
        try:
            return self.get(task_id)
        except KeyError:
            return None

    def list_tasks(
        self, status: Status | None = None, *, include_done: bool = True
    ) -> list[Task]:
        sql = "SELECT * FROM tasks"
        clauses: list[str] = []
        params: list[Any] = []
        if status is not None:
            clauses.append("status=?")
            params.append(str(status))
        elif not include_done:
            clauses.append("status<>?")
            params.append(str(Status.DONE))
        if clauses:
            sql += " WHERE " + " AND ".join(clauses)
        sql += " ORDER BY priority DESC, id ASC"
        with self._lock:
            rows = self.conn.execute(sql, params).fetchall()
        return [_row_to_task(r) for r in rows]

    def children(self, parent_id: str) -> list[Task]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM tasks WHERE parent_id=? ORDER BY id", (parent_id,)
            ).fetchall()
        return [_row_to_task(r) for r in rows]

    def update(self, task_id: str, **fields: Any) -> Task:
        unknown = set(fields) - _COLUMNS
        if unknown:
            raise ValueError(f"unknown task fields: {sorted(unknown)}")
        fields["updated_at"] = utcnow()
        values: list[Any] = []
        assignments: list[str] = []
        for key, value in fields.items():
            if key in _JSON_COLUMNS:
                value = dumps(value)
            elif key in {"is_parent", "planned"}:
                value = int(bool(value))
            elif key == "status":
                value = str(value)
            assignments.append(f"{key}=?")
            values.append(value)
        values.append(task_id)
        with self._lock:
            self.conn.execute(
                f"UPDATE tasks SET {', '.join(assignments)} WHERE id=?", values
            )
            self.conn.commit()
        return self.get(task_id)

    def claim(self, task_id: str) -> bool:
        """Move ready -> building atomically; False if another worker won."""
        with self._lock:
            cur = self.conn.execute(
                "UPDATE tasks SET status=?, attempts=attempts+1, updated_at=?"
                " WHERE id=? AND status=?",
                (str(Status.BUILDING), utcnow(), task_id, str(Status.READY)),
            )
            self.conn.commit()
            return cur.rowcount == 1

    def delete(self, task_id: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM tasks WHERE id=?", (task_id,))
            self.conn.execute("DELETE FROM events WHERE task_id=?", (task_id,))
            self.conn.commit()

    def counts(self) -> dict[str, int]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT status, COUNT(*) AS n FROM tasks GROUP BY status"
            ).fetchall()
        counts = {str(s): 0 for s in Status}
        for row in rows:
            counts[row["status"]] = row["n"]
        return counts

    # ------------------------------------------------------------------ #
    # events
    # ------------------------------------------------------------------ #
    def add_event(self, task_id: str | None, kind: str, message: str = "") -> None:
        with self._lock:
            self.conn.execute(
                "INSERT INTO events (task_id, ts, kind, message) VALUES (?,?,?,?)",
                (task_id, utcnow(), kind, message),
            )
            self.conn.commit()

    def events(self, task_id: str, limit: int = 200) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM events WHERE task_id=? ORDER BY seq DESC LIMIT ?",
                (task_id, limit),
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    def recent_events(self, limit: int = 100) -> list[dict[str, Any]]:
        with self._lock:
            rows = self.conn.execute(
                "SELECT * FROM events ORDER BY seq DESC LIMIT ?", (limit,)
            ).fetchall()
        return [dict(r) for r in reversed(rows)]

    # ------------------------------------------------------------------ #
    # recovery
    # ------------------------------------------------------------------ #
    def recover_in_flight(self) -> int:
        """Return tasks left mid-build by a crash to the ready queue.

        ``review`` is a stable parking state (human review, or a reviewer that
        could not run), so it is never reset automatically.
        """
        with self._lock:
            rows = self.conn.execute(
                "SELECT id FROM tasks WHERE status IN (?,?)",
                (str(Status.BUILDING), str(Status.QA)),
            ).fetchall()
            for row in rows:
                self.conn.execute(
                    "UPDATE tasks SET status=?, updated_at=? WHERE id=?",
                    (str(Status.READY), utcnow(), row["id"]),
                )
                self.conn.execute(
                    "INSERT INTO events (task_id, ts, kind, message) VALUES (?,?,?,?)",
                    (row["id"], utcnow(), "recovered", "reset to ready after restart"),
                )
            self.conn.commit()
        return len(rows)
