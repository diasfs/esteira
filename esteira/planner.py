"""Planning stage: decompose a task or ask clarifying questions."""

from __future__ import annotations

import json
import re
from pathlib import Path

from .agents import Agent
from .models import Plan, Task

PLAN_PROMPT = """\
You are the planning stage of an autonomous software pipeline.
Do not use tools and do not read or modify files: everything you need is in
this message. Analyse the task and reply with JSON only.

Choose exactly one shape:

1) The task is ambiguous or missing information a human must provide:
{{"kind": "questions", "questions": ["...", "..."]}}

2) The task is clear but should be split into smaller, independently
   implementable subtasks (2 to {max_subtasks}):
{{"kind": "plan", "subtasks": [
  {{"title": "...", "description": "...", "acceptance": ["..."], "depends_on": [0]}}
]}}
"depends_on" holds 0-based indexes of earlier subtasks in this list.

3) The task is clear and should be implemented as one unit:
{{"kind": "single"}}

Rules: no prose, no code fences, no commentary. JSON only.
Ask questions only when you genuinely cannot proceed; prefer "single".

TASK {task_id}: {title}

DESCRIPTION:
{description}

ACCEPTANCE CRITERIA:
{acceptance}
"""


def build_prompt(task: Task, max_subtasks: int = 8) -> str:
    acceptance = "\n".join(f"- {item}" for item in task.acceptance) or "(none given)"
    return PLAN_PROMPT.format(
        max_subtasks=max_subtasks,
        task_id=task.id,
        title=task.title,
        description=task.description or "(no description)",
        acceptance=acceptance,
    )


def _candidates(text: str):
    stripped = text.strip()
    try:
        yield json.loads(stripped)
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


def parse_plan(text: str, max_subtasks: int = 8) -> Plan:
    data = None
    for candidate in _candidates(text):
        if isinstance(candidate, dict) and "kind" in candidate:
            data = candidate
    if data is None:
        return Plan(kind="single")

    kind = str(data.get("kind", "single")).lower()
    if kind == "questions":
        questions = [str(q).strip() for q in data.get("questions") or [] if str(q).strip()]
        if questions:
            return Plan(kind="questions", questions=questions[:10])
        return Plan(kind="single")

    if kind == "plan":
        subtasks = []
        for raw in (data.get("subtasks") or [])[:max_subtasks]:
            if not isinstance(raw, dict):
                continue
            title = str(raw.get("title", "")).strip()
            if not title:
                continue
            depends = []
            for dep in raw.get("depends_on") or []:
                try:
                    index = int(dep)
                except (TypeError, ValueError):
                    continue
                if 0 <= index < len(subtasks):
                    depends.append(index)
            subtasks.append(
                {
                    "title": title,
                    "description": str(raw.get("description", "")).strip(),
                    "acceptance": [str(a).strip() for a in raw.get("acceptance") or [] if str(a).strip()],
                    "depends_on": depends,
                }
            )
        if len(subtasks) >= 2:
            return Plan(kind="plan", subtasks=subtasks)
    return Plan(kind="single")


class Planner:
    def __init__(self, agent: Agent, *, max_subtasks: int = 8, timeout: float = 300.0) -> None:
        self.agent = agent
        self.max_subtasks = max_subtasks
        self.timeout = timeout

    async def plan(self, task: Task, cwd: Path, env: dict[str, str] | None = None) -> Plan:
        result = await self.agent.run(
            build_prompt(task, self.max_subtasks), cwd, self.timeout, env
        )
        if not result.ok:
            # Planning is best-effort: a broken planner must not stop the task.
            return Plan(kind="single")
        return parse_plan(result.output, self.max_subtasks)
