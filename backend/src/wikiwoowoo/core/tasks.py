"""Helpers for the background tasks of the API and the worker."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from typing import Any


async def stop_task(task: asyncio.Task[Any] | None, *, grace_seconds: float = 0.0) -> None:
    """Cancel a task and wait for its end; with a grace time it may finish by itself first."""
    if task is None:
        return
    if grace_seconds > 0:
        await asyncio.wait({task}, timeout=grace_seconds)
    task.cancel()
    with suppress(asyncio.CancelledError):
        await task


async def wait_for_event(event: asyncio.Event, seconds: float) -> None:
    """Sleep, but wake up early when the event is set."""
    with suppress(TimeoutError):
        await asyncio.wait_for(event.wait(), timeout=seconds)
