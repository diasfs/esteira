"""Command line entry point."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import fcntl
import logging
import signal
import sys
from pathlib import Path

from . import actions
from .config import DEFAULT_FILENAME, Config, init_project
from .db import Database
from .models import Status
from .orchestrator import Orchestrator, promote
from .state import InvalidTransition
from .worktree import WorktreeError

logger = logging.getLogger("esteira")


# ---------------------------------------------------------------------- #
# helpers
# ---------------------------------------------------------------------- #
def find_config(explicit: str | None) -> Path:
    if explicit:
        return Path(explicit).expanduser().resolve()
    current = Path.cwd().resolve()
    for directory in (current, *current.parents):
        candidate = directory / DEFAULT_FILENAME
        if candidate.is_file():
            return candidate
    raise SystemExit(
        f"{DEFAULT_FILENAME} not found — run `esteira init` in your project first"
    )


def load(args: argparse.Namespace) -> Config:
    return Config.load(find_config(getattr(args, "config", None)))


def setup_logging(verbose: bool, log_file: Path | None = None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stderr)]
    if log_file is not None:
        log_file.parent.mkdir(parents=True, exist_ok=True)
        handlers.append(logging.FileHandler(log_file, encoding="utf-8"))
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers,
        force=True,
    )


def _print_task(task) -> None:
    print(f"{task.id}  [{task.status.value:8}]  p{task.priority}  {task.title}")
    if task.depends_on:
        print(f"        deps: {', '.join(task.depends_on)}")
    if task.attempts:
        print(f"        attempts: {task.attempts}/{task.max_attempts}")
    if task.questions:
        for question in task.questions:
            print(f"        ? {question}")
    if task.review_notes:
        print(f"        notes: {task.review_notes}")


# ---------------------------------------------------------------------- #
# commands
# ---------------------------------------------------------------------- #
def cmd_init(args: argparse.Namespace) -> int:
    cfg = init_project(args.path)
    print(f"initialised {cfg.path}")
    print(f"repo:      {cfg.repo}")
    print(f"state dir: {cfg.state_dir}")
    print(f"QA:        {cfg.qa.commands or '(none detected — edit esteira.yaml)'}")
    return 0


def cmd_add(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    acceptance: list[str] = []
    for item in args.acceptance or []:
        acceptance.extend(line.strip(" -*\t") for line in item.splitlines() if line.strip())
    deps = [item.strip() for item in (args.depends or "").split(",") if item.strip()]
    task = db.add_task(
        args.title,
        description=args.description or "",
        acceptance=acceptance,
        depends_on=deps,
        priority=args.priority,
        max_attempts=args.max_attempts or cfg.max_attempts,
    )
    print(f"added {task.id}: {task.title}")
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    tasks = db.list_tasks()
    if not tasks:
        print("(empty backlog)")
        return 0
    for task in tasks:
        if not args.all and task.status is Status.DONE:
            continue
        _print_task(task)
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    task = db.get(args.task)
    _print_task(task)
    print()
    print(task.description or "(no description)")
    if task.acceptance:
        print("\nacceptance:")
        for item in task.acceptance:
            print(f"  - {item}")
    print("\nevents:")
    for event in db.events(task.id, limit=30):
        print(f"  {event['ts']}  {event['kind']:10}  {event['message']}")
    return 0


def cmd_answer(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    task = actions.answer(db, args.task, args.answers)
    print(f"{task.id} answered — back to ready")
    return 0


def cmd_approve(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    task = actions.approve(cfg, db, args.task)
    print(f"{task.id} merged as {task.merge_sha}")
    return 0


def cmd_reject(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    task = actions.reject(db, args.task, " ".join(args.reason))
    print(f"{task.id} -> {task.status.value}")
    return 0


def cmd_retry(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    task = actions.retry(db, args.task)
    print(f"{task.id} -> {task.status.value}")
    return 0


def cmd_review(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    orchestrator = Orchestrator(cfg, db)
    task = asyncio.run(orchestrator.review_pending(args.task))
    print(f"{task.id} -> {task.status.value}")
    if task.review_notes:
        print(task.review_notes)
    return 0 if task.status is Status.DONE else 1


def cmd_ready(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    task = actions.move(db, args.task, Status.READY)
    print(f"{task.id} -> {task.status.value}")
    return 0


def cmd_rm(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    actions.remove(cfg, db, args.task)
    print(f"removed {args.task}")
    return 0


def cmd_status(args: argparse.Namespace) -> int:
    cfg = load(args)
    db = Database(cfg.db_path)
    promote(db)
    counts = db.counts()
    print(f"repo:  {cfg.repo}")
    print(f"agent: {cfg.agent.kind}  qa: {len(cfg.qa.commands)} command(s)  "
          f"review: {cfg.review.mode}")
    for status in Status:
        print(f"  {status.value:8} {counts[status.value]}")
    ready = [task for task in db.list_tasks(Status.READY) if not task.is_parent]
    if ready:
        print("\nnext up:")
        for task in ready[:5]:
            print(f"  {task.id}  {task.title}")
    return 0


@contextlib.contextmanager
def daemon_lock(path: Path):
    """Hold an exclusive lock so two daemons never share one project."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = path.open("a+")
    try:
        try:
            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise SystemExit(
                f"another esteira daemon is already running for this project ({path})"
            ) from exc
        yield
    finally:
        handle.close()


def cmd_run(args: argparse.Namespace) -> int:
    cfg = load(args)
    setup_logging(args.verbose, cfg.log_dir / "daemon.log")
    orchestrator = Orchestrator(cfg)

    async def main() -> int:
        if args.once:
            processed = await orchestrator.run_once()
            print(f"processed {processed} task(s)")
            return 0
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, orchestrator.stop)
            except NotImplementedError:  # pragma: no cover - non-unix
                pass
        await orchestrator.run_forever()
        return 0

    try:
        with daemon_lock(cfg.state_dir / "daemon.lock"):
            return asyncio.run(main())
    except KeyboardInterrupt:
        return 130


def cmd_web(args: argparse.Namespace) -> int:
    cfg = load(args)
    import uvicorn

    from .web import create_app

    setup_logging(args.verbose)
    app = create_app(cfg)
    print(f"esteira board: http://{args.host}:{args.port}")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    cfg = load(args)
    problems = 0
    if not (cfg.repo / ".git").exists():
        print(f"FAIL repo is not a git repository: {cfg.repo}")
        problems += 1
    else:
        print(f"ok   repo: {cfg.repo}")
    try:
        from .worktree import WorktreeManager

        WorktreeManager(cfg).validate()
        print(f"ok   base branch: {cfg.base_branch}")
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL base branch: {exc}")
        problems += 1
    from .agents import make_agent

    try:
        agent = make_agent(cfg.agent)
        import shutil

        binary = agent.argv("x")[0]
        if shutil.which(binary):
            print(f"ok   agent: {binary}")
        else:
            print(f"FAIL agent executable not found: {binary}")
            problems += 1
    except Exception as exc:  # noqa: BLE001
        print(f"FAIL agent: {exc}")
        problems += 1
    print(f"ok   QA commands: {cfg.qa.commands or '(none)'}")
    return 1 if problems else 0


# ---------------------------------------------------------------------- #
# parser
# ---------------------------------------------------------------------- #
def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="esteira",
        description="Local-first kanban orchestrator for CLI coding agents.",
    )
    parser.add_argument("-c", "--config", help=f"path to {DEFAULT_FILENAME}")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("init", help="create esteira.yaml in a git repository")
    p.add_argument("path", nargs="?", default=".")
    p.set_defaults(func=cmd_init)

    p = sub.add_parser("add", help="add a task to the backlog")
    p.add_argument("title")
    p.add_argument("-d", "--description", default="")
    p.add_argument("-a", "--acceptance", action="append", help="repeatable")
    p.add_argument("--depends", default="", help="comma-separated task ids")
    p.add_argument("-p", "--priority", type=int, default=0)
    p.add_argument("--max-attempts", type=int, default=None)
    p.set_defaults(func=cmd_add)

    p = sub.add_parser("list", help="list tasks")
    p.add_argument("-a", "--all", action="store_true", help="include done")
    p.set_defaults(func=cmd_list)

    p = sub.add_parser("show", help="show one task")
    p.add_argument("task")
    p.set_defaults(func=cmd_show)

    p = sub.add_parser("answer", help="answer a blocked task")
    p.add_argument("task")
    p.add_argument("answers", nargs="+")
    p.set_defaults(func=cmd_answer)

    p = sub.add_parser("approve", help="merge a task waiting in review")
    p.add_argument("task")
    p.set_defaults(func=cmd_approve)

    p = sub.add_parser("reject", help="send a reviewed task back for changes")
    p.add_argument("task")
    p.add_argument("reason", nargs="*")
    p.set_defaults(func=cmd_reject)

    p = sub.add_parser("retry", help="reset a blocked task and retry")
    p.add_argument("task")
    p.set_defaults(func=cmd_retry)

    p = sub.add_parser("review", help="re-run auto review on a task parked in review")
    p.add_argument("task")
    p.set_defaults(func=cmd_review)

    p = sub.add_parser("ready", help="move a backlog task to ready")
    p.add_argument("task")
    p.set_defaults(func=cmd_ready)

    p = sub.add_parser("rm", help="delete a task and its worktree")
    p.add_argument("task")
    p.set_defaults(func=cmd_rm)

    p = sub.add_parser("status", help="counts and next tasks")
    p.set_defaults(func=cmd_status)

    p = sub.add_parser("run", help="run the pipeline (daemon or one pass)")
    p.add_argument("--once", action="store_true", help="process the queue once and exit")
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_run)

    p = sub.add_parser("web", help="serve the kanban board")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8765)
    p.add_argument("-v", "--verbose", action="store_true")
    p.set_defaults(func=cmd_web)

    p = sub.add_parser("doctor", help="check repo, branch and agent setup")
    p.set_defaults(func=cmd_doctor)

    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args) or 0)
    except (KeyError, ValueError, FileNotFoundError, WorktreeError, InvalidTransition) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
