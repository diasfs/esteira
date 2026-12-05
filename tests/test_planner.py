from __future__ import annotations

from esteira.planner import parse_plan


def test_questions() -> None:
    plan = parse_plan('{"kind": "questions", "questions": ["Which DB?", "Auth?"]}')
    assert plan.kind == "questions"
    assert plan.questions == ["Which DB?", "Auth?"]


def test_plan_converts_indexes_to_subtasks() -> None:
    raw = """
    Here you go:
    ```json
    {"kind": "plan", "subtasks": [
      {"title": "schema", "description": "create tables", "acceptance": ["migrates"]},
      {"title": "api", "depends_on": [0]}
    ]}
    ```
    """
    plan = parse_plan(raw)
    assert plan.kind == "plan"
    assert [s["title"] for s in plan.subtasks] == ["schema", "api"]
    assert plan.subtasks[1]["depends_on"] == [0]


def test_single_when_not_json() -> None:
    assert parse_plan("I think you should just do it").kind == "single"


def test_single_when_only_one_subtask() -> None:
    raw = '{"kind": "plan", "subtasks": [{"title": "only"}]}'
    assert parse_plan(raw).kind == "single"


def test_drops_out_of_range_dependencies() -> None:
    raw = (
        '{"kind": "plan", "subtasks": ['
        '{"title": "a"}, {"title": "b", "depends_on": [5, 0]}]}'
    )
    plan = parse_plan(raw)
    assert plan.subtasks[1]["depends_on"] == [0]


def test_max_subtasks_is_respected() -> None:
    raw = '{"kind": "plan", "subtasks": [' + ",".join(
        f'{{"title": "t{i}"}}' for i in range(10)
    ) + "]}"
    plan = parse_plan(raw, max_subtasks=3)
    assert len(plan.subtasks) == 3
