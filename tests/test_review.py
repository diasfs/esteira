from __future__ import annotations

from esteira.review import parse_review


def test_approve() -> None:
    result = parse_review('{"verdict": "approve", "notes": "looks good"}')
    assert result.approved
    assert result.notes == "looks good"


def test_reject_with_issues() -> None:
    result = parse_review(
        'Sure:\n```json\n{"verdict": "reject", "notes": "bug", "issues": ["a"]}\n```'
    )
    assert not result.approved
    assert result.issues == ["a"]


def test_garbage_never_approves() -> None:
    result = parse_review("the code is fine, trust me")
    assert not result.approved
    assert result.error
