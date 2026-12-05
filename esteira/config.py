"""esteira.yaml loading, defaults and project initialisation."""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

DEFAULT_FILENAME = "esteira.yaml"


@dataclass
class AgentConfig:
    kind: str = "opencode"  # opencode | dsh | shell
    command: str | None = None
    timeout_seconds: float = 1800.0


@dataclass
class PlannerConfig:
    enabled: bool = True
    timeout_seconds: float = 300.0
    max_subtasks: int = 8
    command: str | None = None


@dataclass
class QAConfig:
    commands: list[list[str]] = field(default_factory=list)
    timeout_seconds: float = 900.0
    required: bool = False


@dataclass
class ReviewConfig:
    mode: str = "auto"  # auto | human
    timeout_seconds: float = 600.0
    max_rounds: int = 1
    command: str | None = None


@dataclass
class MergeConfig:
    strategy: str = "merge"  # merge | squash
    push: bool = False
    remote: str = "origin"


@dataclass
class NotifyConfig:
    desktop: bool = True
    webhook: str | None = None


@dataclass
class Config:
    path: Path
    repo: Path
    base_branch: str = "main"
    state_dir: Path = Path(".esteira")
    poll_seconds: float = 5.0
    max_parallel: int = 1
    max_attempts: int = 3
    agent: AgentConfig = field(default_factory=AgentConfig)
    planner: PlannerConfig = field(default_factory=PlannerConfig)
    qa: QAConfig = field(default_factory=QAConfig)
    review: ReviewConfig = field(default_factory=ReviewConfig)
    merge: MergeConfig = field(default_factory=MergeConfig)
    notify: NotifyConfig = field(default_factory=NotifyConfig)

    # ------------------------------------------------------------------ #
    @property
    def db_path(self) -> Path:
        return self.state_dir / "esteira.db"

    @property
    def worktree_dir(self) -> Path:
        return self.state_dir / "worktrees"

    @property
    def log_dir(self) -> Path:
        return self.state_dir / "logs"

    # ------------------------------------------------------------------ #
    @classmethod
    def load(cls, path: str | Path | None = None) -> Config:
        path = Path(path or DEFAULT_FILENAME).expanduser().resolve()
        if not path.is_file():
            raise FileNotFoundError(
                f"{path} not found — run `esteira init` in your project first"
            )
        raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        base = path.parent
        repo = Path(str(raw.get("repo", "."))).expanduser()
        if not repo.is_absolute():
            repo = (base / repo).resolve()
        state_dir = Path(str(raw.get("state_dir", ".esteira"))).expanduser()
        if not state_dir.is_absolute():
            state_dir = (base / state_dir).resolve()
        return cls(
            path=path,
            repo=repo,
            base_branch=str(raw.get("base_branch", "main")),
            state_dir=state_dir,
            poll_seconds=float(raw.get("poll_seconds", 5)),
            max_parallel=max(1, int(raw.get("max_parallel", 1))),
            max_attempts=max(1, int(raw.get("max_attempts", 3))),
            agent=_agent(raw.get("agent")),
            planner=_planner(raw.get("planner")),
            qa=_qa(raw.get("qa")),
            review=_review(raw.get("review")),
            merge=_merge(raw.get("merge")),
            notify=_notify(raw.get("notify")),
        )

    def ensure_dirs(self) -> None:
        for directory in (self.state_dir, self.worktree_dir, self.log_dir):
            directory.mkdir(parents=True, exist_ok=True)

    def save(self) -> None:
        self.path.write_text(self.to_yaml(), encoding="utf-8")

    def to_yaml(self) -> str:
        rel_repo = self.repo
        payload: dict[str, Any] = {
            "repo": str(rel_repo),
            "base_branch": self.base_branch,
            "state_dir": str(self.state_dir),
            "poll_seconds": self.poll_seconds,
            "max_parallel": self.max_parallel,
            "max_attempts": self.max_attempts,
            "agent": {
                "kind": self.agent.kind,
                "command": self.agent.command,
                "timeout_seconds": self.agent.timeout_seconds,
            },
            "planner": {
                "enabled": self.planner.enabled,
                "timeout_seconds": self.planner.timeout_seconds,
                "max_subtasks": self.planner.max_subtasks,
                "command": self.planner.command,
            },
            "qa": {
                "commands": self.qa.commands,
                "timeout_seconds": self.qa.timeout_seconds,
                "required": self.qa.required,
            },
            "review": {
                "mode": self.review.mode,
                "timeout_seconds": self.review.timeout_seconds,
                "max_rounds": self.review.max_rounds,
                "command": self.review.command,
            },
            "merge": {
                "strategy": self.merge.strategy,
                "push": self.merge.push,
                "remote": self.merge.remote,
            },
            "notify": {"desktop": self.notify.desktop, "webhook": self.notify.webhook},
        }
        return yaml.safe_dump(payload, sort_keys=False, allow_unicode=True)


def _agent(raw: Any) -> AgentConfig:
    raw = raw or {}
    return AgentConfig(
        kind=str(raw.get("kind", "opencode")),
        command=raw.get("command") or None,
        timeout_seconds=float(raw.get("timeout_seconds", 1800)),
    )


def _planner(raw: Any) -> PlannerConfig:
    raw = raw or {}
    return PlannerConfig(
        enabled=bool(raw.get("enabled", True)),
        timeout_seconds=float(raw.get("timeout_seconds", 300)),
        max_subtasks=max(1, int(raw.get("max_subtasks", 8))),
        command=raw.get("command") or None,
    )


def _qa(raw: Any) -> QAConfig:
    raw = raw or {}
    commands = [list(map(str, cmd)) for cmd in (raw.get("commands") or []) if cmd]
    return QAConfig(
        commands=commands,
        timeout_seconds=float(raw.get("timeout_seconds", 900)),
        required=bool(raw.get("required", False)),
    )


def _review(raw: Any) -> ReviewConfig:
    raw = raw or {}
    mode = str(raw.get("mode", "auto"))
    return ReviewConfig(
        mode=mode if mode in {"auto", "human"} else "auto",
        timeout_seconds=float(raw.get("timeout_seconds", 600)),
        max_rounds=max(1, int(raw.get("max_rounds", 1))),
        command=raw.get("command") or None,
    )


def _merge(raw: Any) -> MergeConfig:
    raw = raw or {}
    strategy = str(raw.get("strategy", "merge"))
    return MergeConfig(
        strategy=strategy if strategy in {"merge", "squash"} else "merge",
        push=bool(raw.get("push", False)),
        remote=str(raw.get("remote", "origin")),
    )


def _notify(raw: Any) -> NotifyConfig:
    raw = raw or {}
    return NotifyConfig(
        desktop=bool(raw.get("desktop", True)),
        webhook=raw.get("webhook") or None,
    )


def detect_qa(repo: Path) -> list[list[str]]:
    """Best-effort default QA commands for the repo's stack."""
    commands: list[list[str]] = []
    if (repo / "pyproject.toml").is_file() or (repo / "pytest.ini").is_file() or (repo / "tests").is_dir():
        commands.append(["python", "-m", "pytest", "-q"])
    if (repo / "package.json").is_file():
        commands.append(["npm", "test", "--silent"])
    if (repo / "Cargo.toml").is_file():
        commands.append(["cargo", "test", "-q"])
    if (repo / "go.mod").is_file():
        commands.append(["go", "test", "./..."])
    return commands


def init_project(repo: str | Path) -> Config:
    repo = Path(repo).expanduser().resolve()
    config_path = repo / DEFAULT_FILENAME
    if config_path.is_file():
        config = Config.load(config_path)
        config.ensure_dirs()
        ensure_state_excluded(config)
        return config
    config = Config(
        path=config_path,
        repo=repo,
        state_dir=repo / ".esteira",
        qa=QAConfig(commands=detect_qa(repo)),
    )
    config.ensure_dirs()
    ensure_state_excluded(config)
    config.save()
    return config


_EXCLUDE_PATTERNS = (
    "__pycache__/",
    "*.py[cod]",
    ".pytest_cache/",
    ".mypy_cache/",
    ".ruff_cache/",
    ".venv/",
    "node_modules/",
    ".DS_Store",
)


def ensure_state_excluded(cfg: Config) -> None:
    """Keep the state dir and common build junk out of commits.

    The patterns go to ``.git/info/exclude`` (local, never committed) so an
    agent that runs tests before the pipeline commits cannot add ``__pycache__``
    or a virtualenv to the task branch.
    """
    patterns: list[str] = []
    try:
        relative = cfg.state_dir.resolve().relative_to(cfg.repo.resolve())
        patterns.append(relative.as_posix().rstrip("/") + "/")
    except ValueError:
        pass  # state lives outside the repository
    patterns.extend(_EXCLUDE_PATTERNS)

    git_dir = cfg.repo / ".git"
    if not git_dir.is_dir():
        return
    exclude = git_dir / "info" / "exclude"
    exclude.parent.mkdir(parents=True, exist_ok=True)
    existing = exclude.read_text(encoding="utf-8") if exclude.is_file() else ""
    known = set(existing.splitlines())
    missing = [pattern for pattern in patterns if pattern not in known]
    if not missing:
        return
    with exclude.open("a", encoding="utf-8") as handle:
        if existing and not existing.endswith("\n"):
            handle.write("\n")
        for pattern in missing:
            handle.write(pattern + "\n")
