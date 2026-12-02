"""What is stored, and what a store must be able to do.

Money is a whole number of millionths of a US dollar. Times are seconds since 1970, and days
and months are counted in UTC.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Protocol

from sanvaya.config.spending import Period, ScopeKind


class StoreError(Exception):
    """The store could not do what was asked. The message holds no stored data."""


def period_start(period: Period, at: float) -> str:
    """Name the day or month that ``at`` falls in. A total has no start."""
    if period is Period.TOTAL:
        return ""
    when = datetime.fromtimestamp(at, UTC)
    return when.strftime("%Y-%m-%d" if period is Period.DAY else "%Y-%m")


@dataclass(frozen=True)
class Caller:
    """Who a request is spending for. Key and team are unset on a server without keys."""

    key: str | None
    team: str | None
    route: str

    def value(self, kind: ScopeKind) -> str | None:
        return {ScopeKind.KEY: self.key, ScopeKind.TEAM: self.team, ScopeKind.ROUTE: self.route}[
            kind
        ]


@dataclass(frozen=True)
class Limit:
    """One budget that applies to a request."""

    name: str
    kind: ScopeKind
    value: str
    period: Period
    microusd: int
    hard: bool


@dataclass(frozen=True)
class Hold:
    """Budget set aside for a provider call that has not finished."""

    id: str
    caller: Caller
    microusd: int
    created_at: float
    expires_at: float


@dataclass(frozen=True)
class Decision:
    refused_by: tuple[str, ...] = ()  # hard budgets without room; nothing was held
    over: tuple[str, ...] = ()  # soft budgets that this request takes past their limit


@dataclass(frozen=True)
class Spend:
    """What one provider call used. ``hold`` says who spent it and when it started."""

    hold: Hold
    provider: str
    model: str
    operation: str
    input_tokens: int
    cached_input_tokens: int
    output_tokens: int
    microusd: int | None  # unset if the model has no price
    estimated: bool  # True if the provider did not report what was used


@dataclass(frozen=True)
class PassportRow:
    """One revision of an Agent Passport. ``body`` is the whole Passport as JSON."""

    run_id: str
    revision: int
    started_at: float
    team: str | None
    route: str
    status: str
    stop_reason: str
    body: str


class Store(Protocol):
    """Every method is one transaction. They block, so call them off the event loop."""

    def reserve(self, hold: Hold, limits: Sequence[Limit]) -> Decision:
        """Hold budget, unless a hard limit has no room for it.

        Checking and holding happen together, so that requests arriving at the same time
        cannot each take the same room.
        """
        ...

    def settle(self, spend: Spend) -> None:
        """End a hold and record what was used. A second call for a hold changes nothing."""
        ...

    def release(self, hold_id: str) -> None:
        """End a hold for a call that cost nothing."""
        ...

    def spent(self, kind: ScopeKind, value: str, period: Period, at: float) -> int:
        """Return what has been recorded for a scope in the period that holds ``at``."""
        ...

    def cache_get(self, team: str, key: str, now: float) -> str | None: ...

    def cache_put(self, team: str, key: str, value: str, now: float, expires_at: float) -> None: ...

    def passport_start(self, row: PassportRow) -> None:
        """Add the record of a run that is starting."""
        ...

    def passport_finish(self, row: PassportRow) -> None:
        """Complete an unfinished record. A finished one is never changed."""
        ...

    def passport_get(self, run_id: str, revision: int | None = None) -> PassportRow | None:
        """Return a run's newest revision, or the one asked for."""
        ...

    def passport_list(self, limit: int) -> list[PassportRow]:
        """Return the most recently started records, newest first."""
        ...
