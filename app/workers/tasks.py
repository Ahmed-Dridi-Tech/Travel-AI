"""Fire-and-forget background tasks of the API process, with their references kept (an un-referenced asyncio task can be garbage
collected before it finishes)."""

import asyncio
import logging
from collections.abc import Coroutine
from typing import Any

logger = logging.getLogger(__name__)

# Switched off by the test suite: a task started inside a rolled-back test transaction would look for rows nobody committed.
AUTO_START = True

_tasks: set[asyncio.Task[Any]] = set()


def spawn(coro: Coroutine[Any, Any, Any]) -> "asyncio.Task[Any] | None":
    """Runs `coro` in the background, or (AUTO_START off) closes it without running it."""
    if not AUTO_START:
        coro.close()
        return None
    task = asyncio.get_running_loop().create_task(coro)
    _tasks.add(task)
    task.add_done_callback(_tasks.discard)
    return task
