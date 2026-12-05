"""The orchestrator: promote, claim, build, test, review, merge.

    backlog -> ready -> building -> qa -> review -> done
                  ^         |        |       |
                  |         v        v       v
                  +------ blocked <---+-------+
"""

from __future__ import annotations

import asyncio
import logging
from dataclasses import replace
from pathlib import Path

from .agents import make_agent
from .config import Config, ensure_state_excluded
from .db import Database
from .models import Plan, Status, Task
from .notify import notify
from .planner import Planner
from .qa import run_qa
from .review import Reviewer
from .state import InvalidTransition
from .worktree import WorktreeError, WorktreeManager

logger = logging.getLogger("esteira.orchestrator")

BUILD_PROMPT = """\
You are the builder stage of an autonomous software pipeline.
Implement the task below in this repository. Work only here.

TASK {task_id}: {title}

DESCRIPTION:
{description}

ACCEPTANCE CRITERIA:
{acceptance}

PREVIOUS FEEDBACK (address it before finishing):
{feedback}

INSTRUCTIONS:
- Make the smallest correct change that satisfies the task.
- Run the project's tests and linters if they exist; fix what you broke.
- Do not commit: the pipeline commits and merges for you.
- If you cannot proceed without a human decision, exit with code 2.
- When done, exit with code 0.
"""


def build_prompt(task: Task) -> str:
    acceptance = "\n".join(f"- {item}" for item in task.acceptance) or "(none given)"
    feedback = task.review_notes.strip() or "(none)"
    if task.qa_output.strip():
        tail = task.qa_output.strip()[-4000:]
        feedback += "\n\nLast QA output:\n" + tail
    return BUILD_PROMPT.format(
        task_id=task.id,
        title=task.title,
        description=task.description or "(no description)",
        acceptance=acceptance,
        feedback=feedback,
    )


def deps_satisfied(db: Database, task: Task) -> bool:
    for dep_id in task.depends_on:
        dep = db.find(dep_id)
        if dep is None or dep.status is not Status.DONE:
            return False
    return True


def promote(db: Database) -> int:
    """Move backlog -> ready when dependencies are done; close finished parents."""
    moved = 0
    for task in db.list_tasks(Status.BACKLOG):
        if task.is_parent:
            continue
        if deps_satisfied(db, task):
            db.update(task.id, status=Status.READY)
            db.add_event(task.id, "promoted", "dependencies satisfied")
            moved += 1

    for parent in db.list_tasks():
        if not parent.is_parent or parent.status is Status.DONE:
            continue
        children = db.children(parent.id)
        if children and all(child.status is Status.DONE for child in children):
            db.update(parent.id, status=Status.DONE)
            db.add_event(parent.id, "completed", "all subtasks done")
            moved += 1
    return moved


class Orchestrator:
    def __init__(self, cfg: Config, db: Database | None = None) -> None:
        self.cfg = cfg
        cfg.ensure_dirs()
        ensure_state_excluded(cfg)
        self.db = db or Database(cfg.db_path)
        self.agent = make_agent(cfg.agent)
        plan_agent = (
            make_agent(replace(cfg.agent, command=cfg.planner.command))
            if cfg.planner.command
            else self.agent
        )
        review_agent = (
            make_agent(replace(cfg.agent, command=cfg.review.command))
            if cfg.review.command
            else self.agent
        )
        self.planner = Planner(
            plan_agent,
            max_subtasks=cfg.planner.max_subtasks,
            timeout=cfg.planner.timeout_seconds,
        )
        self.reviewer = Reviewer(review_agent, timeout=cfg.review.timeout_seconds)
        self.wm = WorktreeManager(cfg)
        self._repo_lock = asyncio.Lock()
        self._stop = asyncio.Event()

    # ------------------------------------------------------------------ #
    # queue
    # ------------------------------------------------------------------ #
    def next_ready(self) -> Task | None:
        for task in self.db.list_tasks(Status.READY):
            if task.is_parent:
                continue
            if deps_satisfied(self.db, task):
                return task
        return None

    def stop(self) -> None:
        self._stop.set()

    # ------------------------------------------------------------------ #
    # main loops
    # ------------------------------------------------------------------ #
    async def run_once(self) -> int:
        processed = 0
        seen: set[str] = set()
        while True:
            promote(self.db)
            task = self.next_ready()
            if task is None or task.id in seen:
                break
            if not self.db.claim(task.id):
                seen.add(task.id)
                continue
            await self.process(task)
            processed += 1
        return processed

    async def run_forever(self) -> None:
        self.wm.validate()
        self.db.recover_in_flight()
        workers = [asyncio.create_task(self._worker(i)) for i in range(self.cfg.max_parallel)]
        logger.info(
            "esteira daemon up: repo=%s workers=%d poll=%ss",
            self.cfg.repo,
            self.cfg.max_parallel,
            self.cfg.poll_seconds,
        )
        try:
            await self._stop.wait()
        finally:
            for worker in workers:
                worker.cancel()
            await asyncio.gather(*workers, return_exceptions=True)

    async def _worker(self, index: int) -> None:
        logger.debug("worker %d started", index)
        while not self._stop.is_set():
            promote(self.db)
            task = self.next_ready()
            if task is None or not self.db.claim(task.id):
                try:
                    await asyncio.wait_for(self._stop.wait(), timeout=self.cfg.poll_seconds)
                except TimeoutError:
                    pass
                continue
            try:
                await self.process(task)
            except Exception:
                logger.exception("task %s crashed", task.id)
                self._block(task, "internal error", "see daemon log")
            if self._stop.is_set():
                break

    # ------------------------------------------------------------------ #
    # the pipeline
    # ------------------------------------------------------------------ #
    async def process(self, task: Task) -> None:
        task = self.db.get(task.id)
        logger.info("processing %s: %s", task.id, task.title)
        self.db.add_event(task.id, "claimed", f"attempt {task.attempts}")

        try:
            async with self._repo_lock:
                branch, path = self.wm.create(task)
            task = self.db.update(task.id, branch=branch, worktree=str(path))
        except WorktreeError as exc:
            self._block(task, "worktree error", str(exc))
            return

        if (
            self.cfg.planner.enabled
            and task.attempts <= 1
            and task.parent_id is None
            and not task.planned
        ):
            plan = await self.planner.plan(task, path)
            if plan.kind == "questions":
                await self._ask(task, plan)
                return
            if plan.kind == "plan":
                await self._split(task, plan)
                return
            task = self.db.update(task.id, planned=True)

        result = await self.agent.run(build_prompt(task), path, self.cfg.agent.timeout_seconds)
        if result.timed_out:
            self._fail(task, "agent timed out", result.output)
            return
        if result.exit_code == 2:
            # Explicit "I need a human" from the agent: do not burn retries.
            self._block(task, "agent requested human input", result.output)
            return
        if result.exit_code not in (0, 3):
            self._fail(task, f"agent failed (exit {result.exit_code})", result.output)
            return

        try:
            async with self._repo_lock:
                sha = self.wm.commit(task, f"esteira: {task.id} {task.title}")
        except WorktreeError as exc:
            self._fail(task, "commit failed", str(exc))
            return

        if sha is None:
            if not self.wm.has_work(task):
                if result.exit_code == 3:
                    await self._drop_worktree(task)
                    self.db.update(
                        task.id,
                        status=Status.DONE,
                        review_notes="agent reported that no change was needed",
                        branch=None,
                        worktree=None,
                    )
                    self.db.add_event(task.id, "done", "no changes needed")
                    notify(self.cfg.notify, f"{task.id} done", task.title, task.id)
                    return
                self._fail(task, "agent produced no changes", result.output)
                return
            # The branch already carries a commit (a retry, or someone resumed
            # the task): validate that work instead of throwing it away.
            self.db.add_event(task.id, "reused", "no new changes; validating existing commit")

        task = self.db.update(task.id, status=Status.QA)
        self.db.add_event(task.id, "committed", sha or "existing")

        report = await run_qa(self.cfg.qa.commands, path, self.cfg.qa.timeout_seconds)
        task = self.db.update(task.id, qa_output=report.output)
        self.db.add_event(task.id, "qa", report.summary)
        if not report.ok:
            self._fail(task, f"QA failed: {report.failed_command}", report.output)
            return

        if self.cfg.review.mode == "human":
            self.db.update(task.id, status=Status.REVIEW, review_notes="awaiting human review")
            self.db.add_event(task.id, "review", "waiting for a human")
            notify(self.cfg.notify, f"{task.id} needs review", task.title, task.id)
            return

        diff = self.wm.diff(task)
        verdict = await self.reviewer.review(task, diff, path)
        if verdict.error:
            # Infrastructure problem, not a code problem: keep the commit and
            # ask a human instead of burning the task's retry budget.
            self.db.update(
                task.id,
                status=Status.REVIEW,
                review_notes=f"reviewer unavailable: {verdict.notes}",
            )
            self.db.add_event(task.id, "review", "reviewer unavailable; needs a human")
            notify(self.cfg.notify, f"{task.id} needs review", verdict.notes, task.id)
            return
        task = self.db.update(task.id, review_notes=verdict.summary)
        self.db.add_event(task.id, "review", verdict.summary)
        if not verdict.approved:
            self._fail(task, "review rejected: " + verdict.notes, "\n".join(verdict.issues))
            return

        try:
            async with self._repo_lock:
                merge_sha = self.wm.merge(task, f"esteira: merge {task.id} {task.title}")
        except WorktreeError as exc:
            self._block(task, "merge failed", str(exc))
            return

        self.db.update(task.id, status=Status.DONE, merge_sha=merge_sha, worktree=None)
        self.db.add_event(task.id, "merged", merge_sha)
        notify(self.cfg.notify, f"{task.id} done", task.title, task.id)

    # ------------------------------------------------------------------ #
    # outcomes
    # ------------------------------------------------------------------ #
    async def review_pending(self, task_id: str) -> Task:
        """Run the auto reviewer again on a task already parked in review.

        Useful when the reviewer failed for infrastructure reasons: the commit
        is kept, so only the review (and possibly the merge) needs to run.
        """
        task = self.db.get(task_id)
        if task.status is not Status.REVIEW:
            raise InvalidTransition(task.id, task.status, Status.REVIEW)
        cwd = Path(task.worktree) if task.worktree else self.cfg.repo
        if not cwd.is_dir():
            cwd = self.cfg.repo
        verdict = await self.reviewer.review(task, self.wm.diff(task), cwd)
        if verdict.error:
            self.db.update(task.id, review_notes=f"reviewer unavailable: {verdict.notes}")
            self.db.add_event(task.id, "review", "reviewer unavailable; still in review")
            return self.db.get(task.id)
        task = self.db.update(task.id, review_notes=verdict.summary)
        self.db.add_event(task.id, "review", verdict.summary)
        if not verdict.approved:
            self._fail(task, "review rejected: " + verdict.notes, "\n".join(verdict.issues))
            return self.db.get(task.id)
        try:
            async with self._repo_lock:
                merge_sha = self.wm.merge(task, f"esteira: merge {task.id} {task.title}")
        except WorktreeError as exc:
            self._block(task, "merge failed", str(exc))
            return self.db.get(task.id)
        task = self.db.update(task.id, status=Status.DONE, merge_sha=merge_sha, worktree=None)
        self.db.add_event(task.id, "merged", merge_sha)
        notify(self.cfg.notify, f"{task.id} done", task.title, task.id)
        return task

    def _fail(self, task: Task, reason: str, output: str = "") -> None:
        task = self.db.get(task.id)
        tail = output.strip()[-4000:]
        self.db.update(task.id, review_notes=reason, qa_output=tail or task.qa_output)
        if task.attempts >= task.max_attempts:
            self._block(task, reason, tail)
            return
        self.db.update(task.id, status=Status.READY)
        self.db.add_event(task.id, "retry", f"{reason} (attempt {task.attempts}/{task.max_attempts})")

    def _block(self, task: Task, reason: str, output: str = "") -> None:
        self.db.update(
            task.id,
            status=Status.BLOCKED,
            review_notes=reason,
            qa_output=(output or self.db.get(task.id).qa_output)[-4000:],
        )
        self.db.add_event(task.id, "blocked", reason)
        notify(self.cfg.notify, f"{task.id} blocked", reason, task.id)

    async def _ask(self, task: Task, plan: Plan) -> None:
        self.db.update(task.id, status=Status.BLOCKED, questions=plan.questions)
        self.db.add_event(task.id, "questions", f"{len(plan.questions)} question(s)")
        notify(self.cfg.notify, f"{task.id} needs input", plan.questions[0] if plan.questions else "", task.id)
        await self._drop_worktree(task)

    async def _split(self, task: Task, plan: Plan) -> None:
        created: list[Task] = []
        for spec in plan.subtasks:
            deps = [created[i].id for i in spec.get("depends_on", []) if i < len(created)]
            child = self.db.add_task(
                spec["title"],
                description=spec.get("description", ""),
                acceptance=spec.get("acceptance", []),
                depends_on=deps,
                parent_id=task.id,
                max_attempts=task.max_attempts,
            )
            created.append(child)
        self.db.update(task.id, is_parent=True, planned=True, status=Status.BACKLOG, questions=[])
        self.db.add_event(task.id, "split", ", ".join(child.id for child in created))
        notify(
            self.cfg.notify,
            f"{task.id} split into {len(created)}",
            task.title,
            task.id,
        )
        # No code was written yet: drop the throwaway worktree.
        await self._drop_worktree(task)

    async def _drop_worktree(self, task: Task) -> None:
        try:
            async with self._repo_lock:
                self.wm.remove(task)
        except WorktreeError:
            logger.debug("could not remove worktree for %s", task.id, exc_info=True)
