"""Hold budget before each provider call and record what it used afterwards.

Every attempt is metered on its own, because a retry or a fallback can be billed too. A call
whose cost is unknown, such as one that timed out, is charged everything that was held.
"""

import asyncio
import logging
import time
import uuid
from collections.abc import Callable, Coroutine, Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, TypeVar

from sanvaya.budgets.pricing import (
    Usage,
    cost_microusd,
    estimate_input_tokens,
    output_limit,
)
from sanvaya.config.models import Config
from sanvaya.config.spending import BudgetMode, PriceConfig
from sanvaya.providers import ProviderError
from sanvaya.store import Caller, Decision, Hold, Limit, Spend, Store, StoreError

logger = logging.getLogger(__name__)

T = TypeVar("T")

CHAT = "chat"
EMBEDDINGS = "embeddings"


class BudgetExceededError(ProviderError):
    def __init__(self, budgets: Sequence[str]) -> None:
        named = ", ".join(f"'{name}'" for name in budgets)
        super().__init__(
            429,
            f"A spending limit does not have room for this request (budget {named}).",
            code="budget_exceeded",
            error_type="insufficient_quota",
            nothing_sent=True,
            # Asking again at once cannot help. The OpenAI SDKs honour this header.
            headers={"x-should-retry": "false"},
        )


def _store_unavailable() -> ProviderError:
    return ProviderError(
        503,
        "The spending limits cannot be checked, so the request was not sent.",
        code="store_unavailable",
        nothing_sent=True,
    )


@dataclass(frozen=True)
class Call:
    """One attempt that is about to be made."""

    caller: Caller
    provider: str
    model: str
    operation: str
    request: Mapping[str, Any]
    provider_output_default: int | None
    longest_seconds: float  # how long the attempt may take


class Meter:
    def __init__(
        self,
        store: Store,
        config: Config,
        *,
        clock: Callable[[], float] = time.time,
    ) -> None:
        if config.store is None:
            raise ValueError("a meter needs the 'store' settings")
        self._store = store
        self._ttl = config.store.reservation_ttl_seconds
        self._prices = {(price.provider, price.model): price for price in config.prices}
        self._budgets = config.budgets
        self._clock = clock
        self._writes: set[asyncio.Task[Any]] = set()

    async def open(self, call: Call) -> "Charge":
        """Hold budget for a call, or raise ``BudgetExceededError``."""
        price = self._prices.get((call.provider, call.model))
        input_tokens = estimate_input_tokens(call.request)
        output_tokens = (
            0
            if call.operation == EMBEDDINGS
            else output_limit(call.request, price, call.provider_output_default)
        )
        estimate = Usage(input_tokens, 0, output_tokens)
        now = self._clock()
        hold = Hold(
            id=uuid.uuid4().hex,
            caller=call.caller,
            microusd=0 if price is None else cost_microusd(price, estimate),
            created_at=now,
            expires_at=now + max(self._ttl, call.longest_seconds + 60),
        )
        limits = self._limits(call.caller)
        decision = await self._reserve(hold, limits)
        if decision.refused_by:
            raise BudgetExceededError(decision.refused_by)
        if decision.over:
            logger.warning(
                "soft budget passed route=%s budgets=%s", call.caller.route, ",".join(decision.over)
            )
        return Charge(self, hold, call, price, estimate, decision.over)

    def _limits(self, caller: Caller) -> list[Limit]:
        limits = []
        for budget in self._budgets:
            kind, value = budget.scope
            if caller.value(kind) == value:
                micro = int(budget.limit_usd * 1_000_000)
                hard = budget.mode is BudgetMode.HARD
                limits.append(Limit(budget.name, kind, value, budget.period, micro, hard))
        return limits

    async def _reserve(self, hold: Hold, limits: list[Limit]) -> Decision:
        task = self._start(asyncio.to_thread(self._store.reserve, hold, limits))
        try:
            return await asyncio.shield(task)
        except asyncio.CancelledError:
            # The hold may still be made, so wait for that and then take it back.
            await asyncio.wait([task])
            task.exception()  # a failed hold is logged by the release below
            await self.write(self._store.release, hold.id)
            raise
        except StoreError:
            if any(limit.hard for limit in limits):
                logger.exception("budgets cannot be checked, so a request was refused")
                raise _store_unavailable() from None
            logger.exception("the store failed, so spending may not be recorded")
            return Decision()

    async def write(self, operation: Callable[..., None], *args: Any) -> None:
        """Run a store write to its end, even if the request is cancelled meanwhile.

        A failure is logged and not raised: the provider has answered by now, and the client
        should get that answer.
        """
        await asyncio.shield(self._start(self._logged(operation, *args)))

    async def _logged(self, operation: Callable[..., None], *args: Any) -> None:
        try:
            await asyncio.to_thread(operation, *args)
        except StoreError:
            # The values hold names, counts and amounts only: no prompt, answer or key.
            logger.exception("a spend record was not saved: %s", args)

    def _start(self, work: Coroutine[Any, Any, T]) -> "asyncio.Task[T]":
        task = asyncio.create_task(work)
        self._writes.add(task)  # the event loop alone does not keep a task alive
        task.add_done_callback(self._writes.discard)
        return task

    async def drain(self) -> None:
        """Wait for writes still running, before shutting down."""
        if self._writes:
            await asyncio.wait(set(self._writes))

    @property
    def store(self) -> Store:
        return self._store


@dataclass
class Charge:
    """The budget held for one attempt. Ending it a second time does nothing."""

    meter: Meter
    hold: Hold
    call: Call
    price: PriceConfig | None
    estimate: Usage
    over: tuple[str, ...]  # soft budgets that were passed
    done: bool = field(default=False)

    async def used(self, usage: Usage | None) -> None:
        """Record what the provider reported, or the estimate if it reported nothing."""
        if self.done:
            return
        self.done = True
        counted = self.estimate if usage is None else usage
        spend = Spend(
            hold=self.hold,
            provider=self.call.provider,
            model=self.call.model,
            operation=self.call.operation,
            input_tokens=counted.input_tokens,
            cached_input_tokens=counted.cached_input_tokens,
            output_tokens=counted.output_tokens,
            microusd=None if self.price is None else cost_microusd(self.price, counted),
            estimated=usage is None,
        )
        await self.meter.write(self.meter.store.settle, spend)

    async def failed(self, error: BaseException) -> None:
        """Release the hold if the failure cannot have cost anything, or else charge it."""
        if isinstance(error, ProviderError) and not error.may_have_cost:
            if not self.done:
                self.done = True
                await self.meter.write(self.meter.store.release, self.hold.id)
        else:
            await self.used(None)
