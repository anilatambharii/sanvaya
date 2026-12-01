"""Follow one request from start to end, for its trace and its Agent Passport."""

import asyncio
import uuid
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from keelgate.telemetry.attributes import GEN_AI_USAGE_INPUT_TOKENS, GEN_AI_USAGE_OUTPUT_TOKENS

from sanvaya._brand import SLUG
from sanvaya.budgets import BudgetExceededError, Charge, Meter
from sanvaya.config.models import RouteConfig
from sanvaya.passport import Draft, Ending, Opening, Passports
from sanvaya.providers import ProviderError
from sanvaya.routing import Attempt
from sanvaya.store import Caller
from sanvaya.telemetry import RequestTrace, Tracing
from sanvaya.telemetry.tracing import AttributeValue

RUN_ID_HEADER = f"x-{SLUG}-run-id"


@dataclass
class Run:
    operation: str
    run_id: str
    trace: RequestTrace
    draft: Draft | None  # None without a store
    charges: list[Charge] = field(default_factory=list)
    ended: bool = False

    @property
    def headers(self) -> dict[str, str]:
        """The run id is only any use to a client if a Passport is kept under it."""
        return {} if self.draft is None else {RUN_ID_HEADER: self.run_id}

    def attempt(self, attempt: Attempt) -> None:
        self.trace.attempt(self.operation, attempt)
        if self.draft is not None:
            self.draft.attempts.append(attempt)

    def charged(self, charge: Charge) -> None:
        self.charges.append(charge)
        if self.draft is not None:
            self.draft.charges.append(charge)

    async def end(self, ending: Ending) -> None:
        """Close the trace and complete the Passport. A second call does nothing."""
        if self.ended:
            return
        self.ended = True
        self.trace.end(self._attributes(ending), error=None if ending.completed else ending.reason)
        # Last, because this is the part that is awaited.
        if self.draft is not None:
            await self.draft.close(ending)

    async def failed(self, error: BaseException) -> None:
        await self.end(ending_for(error))

    def _attributes(self, ending: Ending) -> dict[str, AttributeValue]:
        attributes: dict[str, AttributeValue] = {f"{SLUG}.stop_reason": ending.reason}
        if ending.detail is not None:
            attributes[f"{SLUG}.stop_detail"] = ending.detail
        spends = [charge.spend for charge in self.charges if charge.spend is not None]
        if spends:
            attributes[GEN_AI_USAGE_INPUT_TOKENS] = sum(s.input_tokens for s in spends)
            attributes[GEN_AI_USAGE_OUTPUT_TOKENS] = sum(s.output_tokens for s in spends)
            attributes[f"{SLUG}.usage_estimated"] = any(s.estimated for s in spends)
            costs = [spend.microusd for spend in spends]
            if None not in costs:
                attributes[f"{SLUG}.cost_microusd"] = sum(c for c in costs if c is not None)
        return attributes


def ending_for(error: BaseException) -> Ending:
    if isinstance(error, BudgetExceededError):
        return Ending("budget_exceeded", completed=False, detail=error.code)
    if isinstance(error, ProviderError):
        reason = "refused" if error.nothing_sent else "provider_error"
        return Ending(reason, completed=False, detail=error.code)
    if isinstance(error, asyncio.CancelledError):
        return Ending("cancelled", completed=False)
    # Only the kind of error is kept: its text could quote the request.
    return Ending("internal_error", completed=False, detail=type(error).__name__)


@dataclass(frozen=True)
class Runs:
    tracing: Tracing
    passports: Passports | None
    meter: Meter | None

    async def begin(
        self, operation: str, request: Mapping[str, Any], route: RouteConfig, caller: Caller
    ) -> Run:
        """Start following a request, or raise if its Passport cannot be started."""
        run_id = uuid.uuid4().hex
        attributes: dict[str, AttributeValue] = {f"{SLUG}.run_id": run_id}
        if caller.team is not None:
            attributes[f"{SLUG}.team"] = caller.team
        if caller.key is not None:
            attributes[f"{SLUG}.key_name"] = caller.key
        trace = self.tracing.request(operation, route.model, attributes)
        run = Run(operation, run_id, trace, None)
        if self.passports is not None:
            budgets = () if self.meter is None else tuple(self.meter.budgets_for(caller))
            opening = Opening(run_id, operation, request, caller, route, budgets, trace.trace_id)
            try:
                run.draft = await self.passports.open(opening)
            except BaseException as error:
                await run.failed(error)
                raise
        return run
