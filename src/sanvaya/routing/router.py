"""Try a route's targets in order, with retries and time limits.

Only failures that another attempt may fix are retried or passed to the next target:
timeouts, connection problems, 408, 429 and 5xx. Anything else is returned at once.
"""

import asyncio
import logging
import random
import time
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import dataclass
from typing import Generic, TypeVar

from sanvaya.providers import Provider, ProviderError, TurnMemory
from sanvaya.providers.errors import timed_out
from sanvaya.routing import backoff

logger = logging.getLogger(__name__)

T = TypeVar("T")


@dataclass(frozen=True)
class Target:
    provider_name: str
    provider: Provider
    model: str
    memory: TurnMemory


@dataclass(frozen=True)
class Limits:
    retries: int  # for each target, beyond its first attempt
    attempt_seconds: float
    total_seconds: float


@dataclass(frozen=True)
class Attempt:
    """One try at one target. It holds no prompt, answer or key."""

    route: str
    provider: str
    model: str
    number: int  # across the whole request, from 1
    outcome: str  # "ok", "cancelled" or the error's code
    status: int | None
    seconds: float
    called: bool  # False if the gateway refused before calling the provider


def log_attempt(attempt: Attempt) -> None:
    """Failures are warnings, so they show without further logging set-up."""
    level = logging.INFO if attempt.outcome == "ok" else logging.WARNING
    logger.log(
        level,
        "attempt %d route=%s provider=%s model=%s outcome=%s status=%s seconds=%.2f%s",
        attempt.number,
        attempt.route,
        attempt.provider,
        attempt.model,
        attempt.outcome,
        attempt.status,
        attempt.seconds,
        "" if attempt.called else " (not called)",
    )


@dataclass(frozen=True)
class Answer(Generic[T]):
    target: Target
    value: T


@dataclass(frozen=True)
class Router:
    sleep: Callable[[float], Awaitable[None]] = asyncio.sleep
    clock: Callable[[], float] = time.monotonic
    random: Callable[[], float] = random.random
    record: Callable[[Attempt], None] = log_attempt

    async def run(
        self,
        route: str,
        targets: Sequence[Target],
        limits: Limits,
        call: Callable[[Target], Awaitable[T]],
        abandoned: Callable[[], Awaitable[bool]],
        *,
        observe: Callable[[Attempt], None] | None = None,
    ) -> Answer[T]:
        """Return the first answer, or raise the error that ended the search.

        ``abandoned`` says that the client has gone, so no further attempt is worth paying
        for.
        """
        run = _Run(self, route, limits, self.clock() + limits.total_seconds, observe)
        last: ProviderError | None = None
        for position, target in enumerate(targets):
            for retry in range(limits.retries + 1):
                if last is not None and (run.remaining() <= 0 or await abandoned()):
                    raise last
                try:
                    return Answer(target, await run.attempt(target, call))
                except ProviderError as error:
                    if error.nothing_sent:
                        # The first target's refusal is about the request itself. A later
                        # target that cannot take it is passed over.
                        if position == 0:
                            raise
                        break
                    last = error
                    if not error.retryable:
                        raise
                    if retry == limits.retries or not await self._wait(run, retry, error):
                        break
        # A route has at least one target, and the first one raises or sets ``last``.
        raise last or ValueError("no target was tried")

    async def _wait(self, run: "_Run", retry: int, error: ProviderError) -> bool:
        """Wait before retrying the same target. ``False`` means do not retry it."""
        seconds = backoff.delay(retry, error.retry_after, self.random)
        if seconds is None or seconds >= run.remaining():
            return False
        await self.sleep(seconds)
        return True


@dataclass
class _Run:
    router: Router
    route: str
    limits: Limits
    deadline: float
    observe: Callable[[Attempt], None] | None
    attempts: int = 0

    def remaining(self) -> float:
        return self.deadline - self.router.clock()

    async def attempt(self, target: Target, call: Callable[[Target], Awaitable[T]]) -> T:
        self.attempts += 1
        started = self.router.clock()
        limit = max(0.0, min(self.limits.attempt_seconds, self.remaining()))
        try:
            try:
                # Unlike wait_for, this keeps the call, and any stream it opens, in this task.
                async with asyncio.timeout(limit):
                    value = await call(target)
            except TimeoutError:
                raise timed_out() from None
        except ProviderError as error:
            self._record(target, started, error.code, error.status, not error.nothing_sent)
            raise
        except asyncio.CancelledError:
            # The request ended while the provider was working, so the call may be billed.
            self._record(target, started, "cancelled", None, called=True)
            raise
        self._record(target, started, "ok", 200, called=True)
        return value

    def _record(
        self, target: Target, started: float, outcome: str, status: int | None, called: bool
    ) -> None:
        attempt = Attempt(
            route=self.route,
            provider=target.provider_name,
            model=target.model,
            number=self.attempts,
            outcome=outcome,
            status=status,
            seconds=self.router.clock() - started,
            called=called,
        )
        self.router.record(attempt)
        if self.observe is not None:
            self.observe(attempt)
