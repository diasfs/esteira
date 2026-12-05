"""QA stage: run the project's quality gates inside the worktree."""

from __future__ import annotations

import asyncio
import os
import signal
from dataclasses import dataclass
from pathlib import Path

_MAX_OUTPUT = 40_000


@dataclass
class QAReport:
    ok: bool
    output: str
    failed_command: str | None = None

    @property
    def summary(self) -> str:
        if self.ok:
            return "QA passed"
        return f"QA failed: {self.failed_command}"


def _trim(text: str) -> str:
    return text if len(text) <= _MAX_OUTPUT else "...[truncated]...\n" + text[-_MAX_OUTPUT:]


async def _run_one(argv: list[str], cwd: Path, timeout: float) -> tuple[int, str, bool]:
    try:
        proc = await asyncio.create_subprocess_exec(
            *argv,
            cwd=str(cwd),
            env=os.environ.copy(),
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.STDOUT,
            start_new_session=True,
        )
    except OSError as exc:
        return 127, str(exc), False
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), timeout=timeout)
        return proc.returncode or 0, out.decode(errors="replace"), False
    except TimeoutError:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            proc.kill()
        try:
            out, _ = await asyncio.wait_for(proc.communicate(), timeout=10)
        except TimeoutError:
            out = b""
        return -1, out.decode(errors="replace") + f"\n[timeout after {timeout:g}s]", True


async def run_qa(commands: list[list[str]], cwd: Path, timeout: float) -> QAReport:
    if not commands:
        return QAReport(ok=True, output="(no QA commands configured)")
    transcript: list[str] = []
    for argv in commands:
        label = " ".join(argv)
        code, output, timed_out = await _run_one(argv, cwd, timeout)
        transcript.append(f"$ {label}\n{output}".rstrip())
        if code != 0:
            suffix = " (timed out)" if timed_out else ""
            return QAReport(
                ok=False,
                output=_trim("\n\n".join(transcript)),
                failed_command=label + suffix,
            )
    return QAReport(ok=True, output=_trim("\n\n".join(transcript)))
