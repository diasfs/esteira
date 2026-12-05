"""Best-effort notifications: desktop toast and an optional webhook."""

from __future__ import annotations

import json
import logging
import shutil
import subprocess
import urllib.request

from .config import NotifyConfig

logger = logging.getLogger("esteira.notify")


def _desktop(title: str, body: str) -> None:
    if not shutil.which("notify-send"):
        return
    try:
        subprocess.Popen(
            ["notify-send", "--app-name=Esteira", title, body],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except OSError:
        logger.debug("desktop notification failed", exc_info=True)


def _webhook(url: str, title: str, body: str, task_id: str | None) -> None:
    payload = json.dumps(
        {"title": title, "body": body, "task": task_id, "source": "esteira"}
    ).encode()
    request = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        urllib.request.urlopen(request, timeout=10).close()
    except Exception:  # notifications must never break the pipeline
        logger.debug("webhook notification failed", exc_info=True)


def notify(cfg: NotifyConfig, title: str, body: str, task_id: str | None = None) -> None:
    """Notify the human; failures are swallowed by design."""
    if cfg.desktop:
        _desktop(title, body)
    if cfg.webhook:
        _webhook(cfg.webhook, title, body, task_id)
