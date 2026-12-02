"""Writes that must finish even when the request that made them is cancelled."""

import asyncio
from collections.abc import Coroutine
from typing import Any, TypeVar

T = TypeVar("T")


class Writes:
    def __init__(self) -> None:
        self._running: set[asyncio.Task[Any]] = set()

    def start(self, work: Coroutine[Any, Any, T]) -> "asyncio.Task[T]":
        """Start a task. It runs whether or not anything goes on waiting for it."""
        task = asyncio.create_task(work)
        self._running.add(task)  # the event loop alone does not keep a task alive
        task.add_done_callback(self._running.discard)
        return task

    async def drain(self) -> None:
        """Wait for writes still running, before shutting down."""
        if self._running:
            await asyncio.wait(set(self._running))
