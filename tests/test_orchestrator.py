from __future__ import annotations

from pathlib import Path

from esteira.models import AgentResult, Plan, Status
from esteira.orchestrator import Orchestrator
from esteira.review import ReviewResult
from esteira.worktree import WorktreeManager


class FakeAgent:
    """Writes a unique file and reports success."""

    def __init__(self) -> None:
        self.calls = 0
        self.prompts: list[str] = []

    async def run(self, prompt: str, cwd: Path, timeout: float, env=None) -> AgentResult:
        self.calls += 1
        self.prompts.append(prompt)
        (Path(cwd) / f"feature-{self.calls}.txt").write_text("built\n", encoding="utf-8")
        return AgentResult(0, stdout="done")


class FakeReviewer:
    def __init__(self, approved: bool = True) -> None:
        self.approved = approved
        self.seen: list[str] = []

    async def review(self, task, diff, cwd, env=None) -> ReviewResult:
        self.seen.append(diff)
        return ReviewResult(self.approved, "ok" if self.approved else "not ok")


class FakePlanner:
    def __init__(self, plan: Plan) -> None:
        self.plan_result = plan
        self.calls = 0

    async def plan(self, task, cwd, env=None) -> Plan:
        self.calls += 1
        return self.plan_result


def make_orchestrator(cfg, db) -> Orchestrator:
    cfg.planner.enabled = False
    cfg.qa.commands = []
    orch = Orchestrator(cfg, db)
    orch.agent = FakeAgent()
    orch.reviewer = FakeReviewer(True)
    return orch


async def test_single_task_runs_to_done(cfg, db, repo: Path) -> None:
    orch = make_orchestrator(cfg, db)
    db.add_task("build the thing")
    assert await orch.run_once() == 1
    task = db.get("T-001")
    assert task.status is Status.DONE
    assert task.merge_sha
    assert (repo / "feature-1.txt").exists()


async def test_agent_failure_retries_then_blocks(cfg, db) -> None:
    cfg.planner.enabled = False
    cfg.qa.commands = []
    orch = Orchestrator(cfg, db)

    class Broken(FakeAgent):
        async def run(self, prompt, cwd, timeout, env=None):
            self.calls += 1
            return AgentResult(1, stderr="boom")

    orch.agent = Broken()
    db.add_task("never works", max_attempts=2)
    assert await orch.run_once() == 2
    task = db.get("T-001")
    assert task.status is Status.BLOCKED
    assert "agent failed" in task.review_notes


async def test_qa_failure_sends_back_to_ready(cfg, db) -> None:
    orch = make_orchestrator(cfg, db)
    cfg.qa.commands = [["false"]]
    task = db.add_task("qa fails", max_attempts=3)
    db.update(task.id, status=Status.READY)
    assert db.claim(task.id)
    await orch.process(db.get(task.id))
    task = db.get(task.id)
    assert task.status is Status.READY
    assert "QA failed" in task.review_notes


async def test_qa_failure_blocks_at_max_attempts(cfg, db) -> None:
    orch = make_orchestrator(cfg, db)
    cfg.qa.commands = [["false"]]
    task = db.add_task("qa fails", max_attempts=1)
    db.update(task.id, status=Status.READY)
    assert db.claim(task.id)
    await orch.process(db.get(task.id))
    assert db.get(task.id).status is Status.BLOCKED


async def test_review_rejection_retries(cfg, db) -> None:
    orch = make_orchestrator(cfg, db)
    orch.reviewer = FakeReviewer(False)
    task = db.add_task("review rejects", max_attempts=1)
    db.update(task.id, status=Status.READY)
    assert db.claim(task.id)
    await orch.process(db.get(task.id))
    assert db.get(task.id).status is Status.BLOCKED


async def test_planner_questions_block_task(cfg, db) -> None:
    cfg.planner.enabled = True
    cfg.qa.commands = []
    orch = Orchestrator(cfg, db)
    orch.agent = FakeAgent()
    orch.planner = FakePlanner(Plan(kind="questions", questions=["Which database?"]))
    db.add_task("vague task")
    assert await orch.run_once() == 1
    task = db.get("T-001")
    assert task.status is Status.BLOCKED
    assert task.questions == ["Which database?"]
    assert not Path(task.worktree or "/nonexistent").exists()


async def test_planner_splits_into_subtasks(cfg, db) -> None:
    cfg.planner.enabled = True
    cfg.qa.commands = []
    orch = Orchestrator(cfg, db)
    orch.agent = FakeAgent()
    orch.reviewer = FakeReviewer(True)
    orch.planner = FakePlanner(
        Plan(
            kind="plan",
            subtasks=[
                {"title": "schema", "description": "tables", "acceptance": ["migrates"], "depends_on": []},
                {"title": "api", "description": "endpoints", "acceptance": [], "depends_on": [0]},
            ],
        )
    )
    db.add_task("big feature", max_attempts=5)
    processed = await orch.run_once()
    assert processed == 3  # split + two subtasks
    assert orch.planner.calls == 1  # subtasks are never re-planned
    parent = db.get("T-001")
    assert parent.is_parent and parent.status is Status.DONE
    assert parent.planned
    first, second = db.children(parent.id)
    assert first.status is Status.DONE and second.status is Status.DONE
    assert second.depends_on == [first.id]
    assert first.max_attempts == second.max_attempts == 5


async def test_human_review_mode_stops_at_review(cfg, db) -> None:
    orch = make_orchestrator(cfg, db)
    cfg.review.mode = "human"
    db.add_task("needs a human")
    assert await orch.run_once() == 1
    assert db.get("T-001").status is Status.REVIEW


async def test_agent_exit_2_blocks_without_retry(cfg, db) -> None:
    cfg.planner.enabled = False
    cfg.qa.commands = []
    orch = Orchestrator(cfg, db)

    class NeedsHuman(FakeAgent):
        async def run(self, prompt, cwd, timeout, env=None):
            return AgentResult(2, stdout="Which database should I use?")

    orch.agent = NeedsHuman()
    task = db.add_task("needs input", max_attempts=5)
    db.update(task.id, status=Status.READY)
    assert db.claim(task.id)
    await orch.process(db.get(task.id))
    task = db.get(task.id)
    assert task.status is Status.BLOCKED
    assert task.attempts == 1
    assert "human input" in task.review_notes


async def test_agent_exit_3_completes_without_commit(cfg, db) -> None:
    cfg.planner.enabled = False
    cfg.qa.commands = []
    orch = Orchestrator(cfg, db)

    class NoChange(FakeAgent):
        async def run(self, prompt, cwd, timeout, env=None):
            return AgentResult(3)

    orch.agent = NoChange()
    task = db.add_task("already fine")
    db.update(task.id, status=Status.READY)
    assert db.claim(task.id)
    await orch.process(db.get(task.id))
    task = db.get(task.id)
    assert task.status is Status.DONE
    assert task.merge_sha is None
    assert not Path(task.worktree or "/nonexistent").exists()


async def test_reviewer_failure_parks_in_review(cfg, db) -> None:
    orch = make_orchestrator(cfg, db)

    class BrokenReviewer:
        async def review(self, task, diff, cwd, env=None):
            return ReviewResult(False, "free usage limit reached", error=True)

    orch.reviewer = BrokenReviewer()
    task = db.add_task("review breaks", max_attempts=1)
    db.update(task.id, status=Status.READY)
    assert db.claim(task.id)
    await orch.process(db.get(task.id))
    task = db.get(task.id)
    assert task.status is Status.REVIEW
    assert task.attempts == 1
    assert "reviewer unavailable" in task.review_notes
    assert db.recover_in_flight() == 0


async def test_existing_commit_is_validated_when_agent_adds_nothing(cfg, db, repo: Path) -> None:
    cfg.planner.enabled = False
    cfg.qa.commands = []
    orch = Orchestrator(cfg, db)

    class NoChange(FakeAgent):
        async def run(self, prompt, cwd, timeout, env=None):
            return AgentResult(0, stdout="already done")

    orch.agent = NoChange()
    orch.reviewer = FakeReviewer(True)
    task = db.add_task("resumed task")
    db.update(task.id, status=Status.READY)
    wm = WorktreeManager(cfg)
    branch, path = wm.create(task)
    (path / "resumed.txt").write_text("previous work\n", encoding="utf-8")
    wm.commit(task, "previous work")
    db.update(task.id, branch=branch, worktree=str(path))
    assert db.claim(task.id)
    await orch.process(db.get(task.id))
    task = db.get(task.id)
    assert task.status is Status.DONE
    assert (repo / "resumed.txt").exists()


async def test_review_pending_merges_parked_task(cfg, db, repo: Path) -> None:
    orch = make_orchestrator(cfg, db)
    task = db.add_task("parked")
    wm = WorktreeManager(cfg)
    branch, path = wm.create(task)
    (path / "parked.txt").write_text("done\n", encoding="utf-8")
    wm.commit(task, "work")
    db.update(task.id, status=Status.REVIEW, branch=branch, worktree=str(path))
    task = await orch.review_pending(task.id)
    assert task.status is Status.DONE
    assert (repo / "parked.txt").exists()


async def test_review_pending_rejection_returns_to_ready(cfg, db) -> None:
    orch = make_orchestrator(cfg, db)
    orch.reviewer = FakeReviewer(False)
    task = db.add_task("parked", max_attempts=2)
    wm = WorktreeManager(cfg)
    branch, path = wm.create(task)
    (path / "change.txt").write_text("x\n", encoding="utf-8")
    wm.commit(task, "work")
    db.update(task.id, status=Status.REVIEW, branch=branch, worktree=str(path))
    task = await orch.review_pending(task.id)
    assert task.status is Status.READY
    assert "review rejected" in task.review_notes


async def test_review_pending_keeps_review_on_error(cfg, db) -> None:
    orch = make_orchestrator(cfg, db)

    class BrokenReviewer:
        async def review(self, task, diff, cwd, env=None):
            return ReviewResult(False, "quota", error=True)

    orch.reviewer = BrokenReviewer()
    task = db.add_task("parked")
    db.update(task.id, status=Status.REVIEW)
    task = await orch.review_pending(task.id)
    assert task.status is Status.REVIEW
    assert "reviewer unavailable" in task.review_notes
