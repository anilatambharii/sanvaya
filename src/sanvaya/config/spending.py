"""Settings for stored data, prices, budgets and the cache."""

from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Self

from pydantic import Field, model_validator

from sanvaya.config.base import FilePath, ModelName, Name, StrictModel

_MAX_USD = Decimal(1_000_000_000)
Usd = Annotated[Decimal, Field(ge=0, le=_MAX_USD)]


class StoreConfig(StrictModel):
    """Where spend, cached answers and Agent Passports are kept."""

    sqlite_path: FilePath
    # The hash-chained audit log, a second file. Unset means '<sqlite_path>.audit'.
    audit_path: FilePath | None = None
    # A folder for what agent runs need to continue: checkpoints, approvals and the like.
    # Unset means '<sqlite_path>.agents'.
    agents_path: FilePath | None = None
    # A hold on a budget ends by itself after this long, so that a crash cannot keep it.
    reservation_ttl_seconds: Annotated[int, Field(ge=60, le=24 * 60 * 60)] = 60 * 60


class PriceConfig(StrictModel):
    """What one provider model costs. It is matched exactly, never by a part of the name."""

    provider: Name
    model: ModelName
    input_usd_per_million: Usd
    output_usd_per_million: Usd
    cached_input_usd_per_million: Usd | None = None  # unset means the input price
    # The answer size to hold budget for when a request sets no limit.
    max_output_tokens: Annotated[int, Field(ge=1, le=10_000_000)] | None = None


class Period(StrEnum):
    DAY = "day"
    MONTH = "month"
    TOTAL = "total"


class BudgetMode(StrEnum):
    HARD = "hard"
    SOFT = "soft"


class ScopeKind(StrEnum):
    KEY = "key"
    TEAM = "team"
    ROUTE = "route"


class BudgetConfig(StrictModel):
    """A spending limit for one client key, one team or one route."""

    name: Name
    key: Name | None = None
    team: Name | None = None
    route: ModelName | None = None
    period: Period
    limit_usd: Annotated[Decimal, Field(gt=0, le=_MAX_USD)]
    mode: BudgetMode = BudgetMode.HARD

    @model_validator(mode="after")
    def _one_scope(self) -> Self:
        if sum(value is not None for value in (self.key, self.team, self.route)) != 1:
            raise ValueError("set exactly one of 'key', 'team' or 'route'")
        return self

    @property
    def scope(self) -> tuple[ScopeKind, str]:
        if self.key is not None:
            return ScopeKind.KEY, self.key
        if self.team is not None:
            return ScopeKind.TEAM, self.team
        return ScopeKind.ROUTE, self.route or ""


class CacheConfig(StrictModel):
    """Answer a repeated request from the store instead of asking a provider again."""

    ttl_seconds: Annotated[int, Field(ge=1, le=30 * 24 * 60 * 60)]
