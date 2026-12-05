"""Agent adapters: run any CLI coding agent non-interactively."""

from __future__ import annotations

import asyncio
import os
import shlex
import shutil
import signal
from abc import ABC, abstractmethod
from pathlib import Path

from .config import AgentConfig
from .models import AgentResult

_MAX_OUTPUT = 200_000  # keep the tail; agents can be chatty


def _split_command(command: str) -> list[str]:
    """Split a configured command and expand ``~`` and ``$VARS`` per token."""
    return [
        os.path.expandvars(os.path.expanduser(part)) for part in shlex.split(command)
    ]


def _trim(text: bytes | str) -> str:
    if isinstance(text, bytes):
        text = text.decode(errors="replace")
    return text if len(text) <= _MAX_OUTPUT else "...[truncated]...\n" + text[-_MAX_OUTPUT:]


class Agent(ABC):
    name = "agent"

    @abstractmethod
    def argv(self, prompt: str) -> list[str]:
        """The command line used to run one prompt."""

    def stdin(self, prompt: str) -> str | None:
        return None

    async def run(
        self,
        prompt: str,
        cwd: Path,
        timeout: float,
        env: dict[str, str] | None = None,
    ) -> AgentResult:
        argv = self.argv(prompt)
        if not shutil.which(argv[0]):
            return AgentResult(127, stderr=f"agent executable not found: {argv[0]}")
        full_env = {**os.environ, "ESTEIRA_PROMPT": prompt, **(env or {})}
        stdin_text = self.stdin(prompt)
        try:
            proc = await asyncio.create_subprocess_exec(
                *argv,
                cwd=str(cwd),
                env=full_env,
                stdin=asyncio.subprocess.PIPE if stdin_text is not None else asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                start_new_session=True,
            )
        except OSError as exc:
            return AgentResult(127, stderr=str(exc))

        timed_out = False
        try:
            out, err = await asyncio.wait_for(
                proc.communicate(stdin_text.encode() if stdin_text is not None else None),
                timeout=timeout,
            )
        except TimeoutError:
            timed_out = True
            _kill_group(proc)
            try:
                out, err = await asyncio.wait_for(proc.communicate(), timeout=30)
            except TimeoutError:
                out, err = b"", b""
        return AgentResult(
            exit_code=proc.returncode if proc.returncode is not None else -1,
            stdout=_trim(out),
            stderr=_trim(err),
            timed_out=timed_out,
        )


def _kill_group(proc: asyncio.subprocess.Process) -> None:
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError, AttributeError):
        proc.kill()


class OpenCodeAgent(Agent):
    name = "opencode"

    def __init__(self, command: str | None = None) -> None:
        self.base = _split_command(command) if command else ["opencode", "run"]

    def argv(self, prompt: str) -> list[str]:
        return [*self.base, prompt]


class DshAgent(Agent):
    name = "dsh"

    def __init__(self, command: str | None = None) -> None:
        self.base = _split_command(command) if command else ["dsh", "headless"]

    def argv(self, prompt: str) -> list[str]:
        return [*self.base, prompt]


class ShellAgent(Agent):
    """Prompt goes to stdin and $ESTEIRA_PROMPT; argv comes from config."""

    name = "shell"

    def __init__(self, command: str) -> None:
        self.argv_template = _split_command(command)

    def argv(self, prompt: str) -> list[str]:
        return [part.replace("{prompt}", prompt) for part in self.argv_template]

    def stdin(self, prompt: str) -> str | None:
        return prompt


def make_agent(cfg: AgentConfig) -> Agent:
    kind = cfg.kind.lower()
    if kind == "opencode":
        return OpenCodeAgent(cfg.command)
    if kind == "dsh":
        return DshAgent(cfg.command)
    if kind == "shell":
        if not cfg.command:
            raise ValueError("agent.kind=shell requires agent.command")
        return ShellAgent(cfg.command)
    raise ValueError(f"unknown agent.kind: {cfg.kind!r} (use opencode, dsh or shell)")
