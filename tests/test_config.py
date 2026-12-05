from __future__ import annotations

from pathlib import Path

from esteira.config import Config, detect_qa, init_project


def test_load_defaults(cfg) -> None:
    loaded = Config.load(cfg.path)
    assert loaded.repo == cfg.repo
    assert loaded.base_branch == "main"
    assert loaded.agent.kind == "opencode"
    assert loaded.review.mode == "auto"
    assert loaded.max_parallel == 1


def test_relative_repo_resolves_against_config(tmp_path: Path) -> None:
    (tmp_path / "esteira.yaml").write_text("repo: ./app\n", encoding="utf-8")
    loaded = Config.load(tmp_path / "esteira.yaml")
    assert loaded.repo == (tmp_path / "app").resolve()


def test_init_creates_config_and_excludes_state(repo: Path) -> None:
    cfg = init_project(repo)
    assert cfg.path.is_file()
    exclude = (repo / ".git" / "info" / "exclude").read_text(encoding="utf-8")
    assert ".esteira/" in exclude
    assert "__pycache__/" in exclude
    assert cfg.state_dir.is_dir()


def test_detect_qa_python(repo: Path) -> None:
    (repo / "pyproject.toml").write_text("[project]\nname='x'\n", encoding="utf-8")
    assert ["python", "-m", "pytest", "-q"] in detect_qa(repo)


def test_save_round_trips(cfg) -> None:
    cfg.max_parallel = 3
    cfg.planner.command = "planner --flag"
    cfg.review.command = "reviewer --flag"
    cfg.save()
    loaded = Config.load(cfg.path)
    assert loaded.max_parallel == 3
    assert loaded.planner.command == "planner --flag"
    assert loaded.review.command == "reviewer --flag"
