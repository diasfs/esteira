"""Review stage: a second agent (or a human) inspects the diff before merge."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from pathlib import Path

from .agents import Agent
from .models import Task

_MAX_DIFF = 60_000

REVIEW_PROMPT = """\
You are the review stage of an autonomous software pipeline.
You are given the task and the full diff produced by the builder agent.
Do not use tools and do not read or modify files: everything you need is in
this message. Judge whether the diff correctly and completely implements the
task without obvious bugs, debug leftovers or unrelated changes.

Reply with JSON only, exactly one of:

{{"verdict": "approve", "notes": "short justification"}}
{{"verdict": "reject", "notes": "what must change", "issues": ["..."]}}

TASK {task_id}: {title}

DESCRIPTION:
{description}

ACCEPTANCE CRITERIA:
{acceptance}

DIFF:
{diff}
"""


@dataclass
class ReviewResult:
    approved: bool
    notes: str = ""
    issues: list[str] = field(default_factory=list)
    error: bool = False

    @property
    def summary(self) -> str:
        return ("approved" if self.approved else "rejected") + (
            f": {self.notes}" if self.notes else ""
        )


def build_prompt(task: Task, diff: str) -> str:
    acceptance = "\n".join(f"- {item}" for item in task.acceptance) or "(none given)"
    if len(diff) > _MAX_DIFF:
        diff = diff[:_MAX_DIFF] + "\n...[diff truncated]..."
    return REVIEW_PROMPT.format(
        task_id=task.id,
        title=task.title,
        description=task.description or "(no description)",
        acceptance=acceptance,
        diff=diff or "(empty diff)",
    )


def _candidates(text: str):
    try:
        yield json.loads(text.strip())
    except ValueError:
        pass
    for block in re.findall(r"```(?:json)?\s*(.*?)```", text, re.DOTALL):
        try:
            yield json.loads(block.strip())
        except ValueError:
            continue
    decoder = json.JSONDecoder()
    for index, char in enumerate(text):
        if char != "{":
            continue
        try:
            value, _ = decoder.raw_decode(text[index:])
        except ValueError:
            continue
        yield value


def parse_review(text: str) -> ReviewResult:
    data = None
    for candidate in _candidates(text):
        if isinstance(candidate, dict) and "verdict" in candidate:
            data = candidate
    if data is None:
        # An unparseable review is treated as a rejection: never merge blind.
        return ReviewResult(
            False, "reviewer produced no parseable verdict", error=True
        )
    verdict = str(data.get("verdict", "")).strip().lower()
    approved = verdict in {"approve", "approved", "pass", "lgtm"}
    issues = [str(i).strip() for i in data.get("issues") or [] if str(i).strip()]
    notes = str(data.get("notes", "")).strip()
    return ReviewResult(approved, notes, issues)


class Reviewer:
    def __init__(self, agent: Agent, *, timeout: float = 600.0) -> None:
        self.agent = agent
        self.timeout = timeout

    async def review(
        self, task: Task, diff: str, cwd: Path, env: dict[str, str] | None = None
    ) -> ReviewResult:
        result = await self.agent.run(build_prompt(task, diff), cwd, self.timeout, env)
        if not result.ok:
            return ReviewResult(
                False, f"reviewer failed: {result.output[-2000:]}", error=True
            )
        return parse_review(result.output)
