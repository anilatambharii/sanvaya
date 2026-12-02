"""Build the Passport of a gateway request while the request is being handled.

A record marked incomplete is written before any work is done, and a request whose record
cannot be written is refused. So a crash leaves an incomplete record rather than none. When
the request ends the record is completed once, sealed into the audit chain, and never changed.
"""

import asyncio
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol, TypeVar

from sanvaya._brand import SLUG
from sanvaya.audit import AuditChain
from sanvaya.background import Writes
from sanvaya.budgets import EMBEDDINGS, Charge
from sanvaya.config.base import NO_TEAM
from sanvaya.config.models import Config, RouteConfig
from sanvaya.config.observability import PassportContent
from sanvaya.config.spending import BudgetConfig
from sanvaya.passport import content
from sanvaya.passport.models import (
    NA,
    Allowed,
    AuditReference,
    BudgetApplied,
    ExposureApproval,
    Header,
    Knew,
    Limits,
    ModelCall,
    NotApplicable,
    Passport,
    ProviderAttempt,
    Recorded,
    Replay,
    Status,
    Stopped,
    TargetAllowed,
    Tokens,
    UsageSource,
)
from sanvaya.passport.seal import SEALED_EVENT, sealed_digest, serialize
from sanvaya.providers import ProviderError
from sanvaya.redaction import Scrubber
from sanvaya.routing import Attempt
from sanvaya.store import Caller, PassportRow, Store, StoreError

logger = logging.getLogger(__name__)

NOT_REPLAYABLE = "a gateway request is not run by Keelgate's agent loop, so it cannot be replayed"
UNFINISHED = "unfinished"
MAX_FINISH_REASONS = 16
MAX_FINISH_REASON_LENGTH = 64

Exposure = Callable[[], ExposureApproval | NotApplicable]


class Sealable(Protocol):
    """A record that is being written: whose it is, and how it is stored."""

    caller: Caller

    def row(self, passport: Passport) -> PassportRow: ...


Started = TypeVar("Started", bound=Sealable)


def _no_exposure() -> NotApplicable:
    return NA


@dataclass(frozen=True)
class Opening:
    """A request that is about to be handled."""

    run_id: str
    operation: str
    request: Mapping[str, Any]
    caller: Caller
    route: RouteConfig
    budgets: tuple[BudgetConfig, ...]
    trace_id: str | None


@dataclass(frozen=True)
class Ending:
    """How a request ended."""

    reason: str
    completed: bool
    detail: str | None = None
    finish_reasons: tuple[str, ...] = ()
    answer_sha256: str | None = None


class Passports:
    def __init__(
        self,
        store: Store,
        chain: AuditChain,
        config: Config,
        scrubber: Scrubber,
        *,
        exposure: Exposure = _no_exposure,
        clock: Callable[[], float] = time.time,
    ) -> None:
        self.store = store
        self.chain = chain
        self.scrubber = scrubber
        self._providers = config.providers
        self.content = (
            PassportContent.REDACTED if config.passports is None else config.passports.content
        )
        self._exposure = exposure
        self.now = clock
        self._writes = Writes()

    async def open(self, opening: Opening) -> "Draft":
        """Write the starting record, or raise so that the request is refused."""
        return await self.begin(lambda exposure: self._start(opening, exposure))

    async def begin(self, start: Callable[[ExposureApproval | NotApplicable], Started]) -> Started:
        """Run ``start``, which writes a starting record, off the event loop.

        If it fails, the work it was for is refused. Cancelling this does not stop it: the
        record may still be written, and then it stays incomplete, which is true.
        """
        exposure = self._exposure()
        work = self._writes.start(asyncio.to_thread(start, exposure))
        try:
            return await asyncio.shield(work)
        except asyncio.CancelledError:
            # The record may still be written. It then stays incomplete, which is true.
            work.add_done_callback(_note_failure)
            raise
        except StoreError:
            logger.exception("a Passport could not be started, so a request was refused")
            raise ProviderError(
                503,
                "The record of this request cannot be written, so the request was not sent.",
                code="store_unavailable",
                nothing_sent=True,
            ) from None

    def _start(self, opening: Opening, exposure: ExposureApproval | NotApplicable) -> "Draft":
        started = self.now()
        key = "input" if opening.operation == EMBEDDINGS else "messages"
        draft = Draft(
            passports=self,
            started=started,
            caller=opening.caller,
            run_id=opening.run_id,
            allowed=self._allowed(opening, exposure),
            request=content.record("request", opening.request, self.content, self.scrubber),
            messages_sha256=str(content.digest(opening.request.get(key))),
            trace_id=opening.trace_id or NA,
        )
        self.store.passport_start(draft.row(draft.build(None, ended=None)))
        return draft

    def _allowed(self, opening: Opening, exposure: ExposureApproval | NotApplicable) -> Allowed:
        route = opening.route
        return Allowed(
            route=route.model,
            operation=opening.operation,
            targets=[
                TargetAllowed(
                    provider=target.provider,
                    provider_type=self._providers[target.provider].type.value,
                    model=target.model,
                )
                for target in route.targets
            ],
            limits=Limits(
                retries_per_target=route.retries,
                attempt_timeout_seconds=route.timeout_seconds,
                total_timeout_seconds=route.total_timeout_seconds,
                cache_ttl_seconds=NA if route.cache is None else route.cache.ttl_seconds,
            ),
            budgets=[
                BudgetApplied(
                    name=budget.name,
                    scope_kind=budget.scope[0].value,
                    scope_value=budget.scope[1],
                    period=budget.period.value,
                    limit_usd=str(budget.limit_usd),
                    mode=budget.mode.value,
                )
                for budget in opening.budgets
            ],
            grant=NA,
            tools=[],
            policy=[],
            execution_mode=NA,
            exposure=exposure,
            guardrails=[],
        )

    async def finish(self, draft: Sealable, passport: Passport) -> None:
        """Seal and save a finished record, even if the request is cancelled meanwhile."""
        await asyncio.shield(self._writes.start(asyncio.to_thread(self._seal, draft, passport)))

    def _seal(self, draft: Sealable, passport: Passport) -> None:
        header = passport.header
        try:
            entry = self.chain.append(
                draft.caller.team or NO_TEAM,
                SEALED_EVENT,
                SLUG,
                {
                    "run_id": header.run_id,
                    "revision": header.revision,
                    "sha256": sealed_digest(passport),
                },
            )
        except StoreError:
            # The answer has been given. The record is saved, and says it is not sealed.
            logger.exception("a Passport was not added to the audit chain: %s", header.run_id)
        else:
            reference = AuditReference(tenant=entry.tenant, seq=entry.seq, hash=entry.hash)
            passport = passport.model_copy(
                update={"header": header.model_copy(update={"audit": reference})}
            )
        try:
            self.store.passport_finish(draft.row(passport))
        except StoreError:
            logger.exception("a Passport was left incomplete: %s", header.run_id)

    async def drain(self) -> None:
        """Wait for records still being written, before shutting down."""
        await self._writes.drain()


def _note_failure(work: "asyncio.Task[Any]") -> None:
    if not work.cancelled() and work.exception() is not None:
        logger.error("a Passport could not be started for a request that was cancelled")


@dataclass
class Draft:
    """What is known so far about one request."""

    passports: Passports
    started: float
    caller: Caller
    run_id: str
    allowed: Allowed
    request: Recorded
    messages_sha256: str
    trace_id: str
    attempts: list[Attempt] = field(default_factory=list)
    charges: list[Charge] = field(default_factory=list)
    closed: bool = False

    async def close(self, ending: Ending) -> None:
        """Complete the record. A second call does nothing."""
        if self.closed:
            return
        self.closed = True
        await self.passports.finish(self, self.build(ending, ended=self.passports.now()))

    def build(self, ending: Ending | None, *, ended: float | None) -> Passport:
        status: Status = "incomplete"
        if ending is not None:
            status = "completed" if ending.completed else "failed"
        return Passport(
            passport_version="0",
            header=Header(
                run_id=self.run_id,
                kind="request",
                team=self.caller.team or NA,
                key_name=self.caller.key or NA,
                agent=NA,
                parent_run_id=NA,
                started_at=iso(self.started),
                ended_at=NA if ended is None else iso(ended),
                status=status,
                revision=1,
                audit=NA,
            ),
            allowed=self.allowed,
            knew=Knew(
                as_of=NA,
                context_sources=[],
                memory=[],
                transformations=[],
                model_calls=[
                    ModelCall(
                        role="request",
                        attempt=a.number,
                        provider=a.provider,
                        model=a.model,
                        messages_sha256=self.messages_sha256,
                    )
                    for a in self.attempts
                    if a.called
                ],
            ),
            stopped=self._stopped(ending),
            replay=self._replay(ending),
        )

    def _stopped(self, ending: Ending | None) -> Stopped:
        spends = [charge.spend for charge in self.charges if charge.spend is not None]
        usage: UsageSource = NA
        if spends:
            usage = "estimated" if any(s.estimated for s in spends) else "provider"
        costs = [spend.microusd for spend in spends]
        scrub = self.passports.scrubber.text
        return Stopped(
            reason=UNFINISHED if ending is None else ending.reason,
            detail=NA if ending is None or ending.detail is None else ending.detail,
            # These come from the provider, so they are limited and redacted.
            finish_reasons=[
                scrub(reason[:MAX_FINISH_REASON_LENGTH])
                for reason in (() if ending is None else ending.finish_reasons)
            ][:MAX_FINISH_REASONS],
            attempts_made=sum(1 for a in self.attempts if a.called),
            iterations=NA,
            tokens=Tokens(
                input=sum(s.input_tokens for s in spends),
                cached_input=sum(s.cached_input_tokens for s in spends),
                output=sum(s.output_tokens for s in spends),
            ),
            cost_microusd=(
                "not priced" if None in costs else sum(c for c in costs if c is not None)
            ),
            usage_source=usage,
            planner=NA,
            verifier=NA,
            verifier_verdicts=[],
        )

    def _replay(self, ending: Ending | None) -> Replay:
        outputs = []
        if ending is not None and ending.answer_sha256 is not None:
            # The answer is not copied. Its hash can show whether a copy is the same one.
            outputs.append(
                Recorded(
                    name="answer",
                    sha256=ending.answer_sha256,
                    recording="hash_only",
                    content=content.NOT_RECORDED,
                    truncated=False,
                )
            )
        return Replay(
            replayable=False,
            reason=NOT_REPLAYABLE,
            trace_id=self.trace_id,
            inputs=[self.request],
            outputs=outputs,
            attempts=[
                ProviderAttempt(
                    number=a.number,
                    provider=a.provider,
                    model=a.model,
                    outcome=a.outcome,
                    status=NA if a.status is None else a.status,
                    seconds=round(max(a.seconds, 0.0), 3),
                    called=a.called,
                )
                for a in self.attempts
            ],
            policy_decisions=[],
            approvals=[],
            guardrail_results=[],
        )

    def row(self, passport: Passport) -> PassportRow:
        return PassportRow(
            run_id=passport.header.run_id,
            revision=passport.header.revision,
            started_at=self.started,
            team=self.caller.team,
            route=self.caller.route,
            status=passport.header.status,
            stop_reason=passport.stopped.reason,
            body=serialize(passport),
        )


def iso(at: float) -> str:
    return datetime.fromtimestamp(at, UTC).isoformat()
