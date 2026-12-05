"""Git worktree isolation and the merge back to the base branch."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

from .config import Config
from .models import Task


class WorktreeError(RuntimeError):
    pass


def _slug(text: str, limit: int = 40) -> str:
    slug = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")
    return (slug[:limit].rstrip("-") or "task")


def _git(cwd: Path, *args: str, check: bool = True) -> str:
    proc = subprocess.run(
        ["git", "-C", str(cwd), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if check and proc.returncode != 0:
        raise WorktreeError(
            f"git {' '.join(args)} failed in {cwd}: {proc.stderr.strip() or proc.stdout.strip()}"
        )
    return proc.stdout.strip()


class WorktreeManager:
    def __init__(self, cfg: Config) -> None:
        self.cfg = cfg
        self.repo = cfg.repo
        self.base = cfg.base_branch

    # ------------------------------------------------------------------ #
    def validate(self) -> None:
        if not (self.repo / ".git").exists() and not _git(self.repo, "rev-parse", "--git-dir", check=False):
            raise WorktreeError(f"{self.repo} is not a git repository")
        if not _git(self.repo, "rev-parse", "--verify", f"refs/heads/{self.base}", check=False):
            raise WorktreeError(f"base branch '{self.base}' does not exist in {self.repo}")

    def branch_name(self, task: Task) -> str:
        return task.branch or f"esteira/{task.id}-{_slug(task.title)}"

    def path_for(self, task: Task) -> Path:
        return self.cfg.worktree_dir / task.id

    def is_registered(self, path: Path) -> bool:
        return str(path) in _git(self.repo, "worktree", "list", "--porcelain")

    # ------------------------------------------------------------------ #
    def create(self, task: Task) -> tuple[str, Path]:
        """Create (or reuse) the task worktree; returns (branch, path)."""
        path = self.path_for(task)
        branch = self.branch_name(task)
        self.cfg.worktree_dir.mkdir(parents=True, exist_ok=True)

        if path.exists() and self.is_registered(path):
            return branch, path
        if path.exists():
            shutil.rmtree(path, ignore_errors=True)
            _git(self.repo, "worktree", "prune", check=False)

        if _git(self.repo, "rev-parse", "--verify", f"refs/heads/{branch}", check=False):
            _git(self.repo, "worktree", "add", str(path), branch)
        else:
            _git(self.repo, "worktree", "add", "-b", branch, str(path), self.base)
        return branch, path

    def _identity(self, cwd: Path) -> list[str]:
        """Fallback identity so merges work in repos without user.name/email."""
        if _git(cwd, "config", "user.email", check=False):
            return []
        return ["-c", "user.name=Esteira", "-c", "user.email=esteira@localhost"]

    def commit(self, task: Task, message: str) -> str | None:
        path = self.path_for(task)
        _git(path, "add", "-A")
        if not _git(path, "status", "--porcelain"):
            return None
        _git(path, *self._identity(path), "commit", "-m", message)
        return _git(path, "rev-parse", "--short", "HEAD")

    def diff(self, task: Task) -> str:
        branch = self.branch_name(task)
        if _git(self.repo, "rev-parse", "--verify", f"refs/heads/{branch}", check=False):
            return _git(self.repo, "diff", f"{self.base}...{branch}")
        if task.merge_sha:
            # The task branch is deleted after a merge; show what landed instead.
            return _git(self.repo, "show", "--format=medium", "--patch", task.merge_sha)
        return ""

    def has_work(self, task: Task) -> bool:
        """True when the task branch already has commits on top of the base."""
        branch = self.branch_name(task)
        if not _git(self.repo, "rev-parse", "--verify", f"refs/heads/{branch}", check=False):
            return False
        return bool(_git(self.repo, "rev-list", f"{self.base}..{branch}", check=False))

    def merge(self, task: Task, message: str) -> str:
        """Merge the task branch into the base branch; returns the merge sha."""
        # Only tracked changes can conflict with a merge; untracked files are
        # git's own problem (it refuses if the merge would overwrite one).
        if _git(self.repo, "status", "--porcelain", "--untracked-files=no"):
            raise WorktreeError(
                f"{self.repo} has uncommitted changes — commit or stash before merging"
            )
        current = _git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")
        if current != self.base:
            _git(self.repo, "checkout", self.base)
        branch = self.branch_name(task)
        identity = self._identity(self.repo)

        if self.cfg.merge.strategy == "squash":
            _git(self.repo, "merge", "--squash", branch)
            _git(self.repo, *identity, "commit", "-m", message)
        else:
            _git(self.repo, *identity, "merge", "--no-ff", "-m", message, branch)

        sha = _git(self.repo, "rev-parse", "--short", "HEAD")
        if self.cfg.merge.push:
            _git(self.repo, "push", self.cfg.merge.remote, self.base)
        self.remove(task)
        return sha

    def remove(self, task: Task) -> None:
        path = self.path_for(task)
        if self.is_registered(path):
            _git(self.repo, "worktree", "remove", "--force", str(path), check=False)
        _git(self.repo, "worktree", "prune", check=False)
        branch = self.branch_name(task)
        if _git(self.repo, "rev-parse", "--verify", f"refs/heads/{branch}", check=False):
            _git(self.repo, "branch", "-D", branch, check=False)
