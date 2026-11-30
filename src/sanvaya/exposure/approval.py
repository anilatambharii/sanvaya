"""The record of one approval."""

import uuid
from datetime import datetime, timedelta
from typing import Annotated, Literal, Self

from pydantic import AwareDatetime, Field, StringConstraints, model_validator

from sanvaya.config.models import StrictModel
from sanvaya.exposure.surface import Surface

MAX_LIFETIME = timedelta(days=90)
MAX_STATEMENT_LENGTH = 500

Statement = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=MAX_STATEMENT_LENGTH),
]


class Approval(StrictModel):
    version: Literal[0] = 0
    approval_id: Annotated[str, Field(pattern=r"^[0-9a-f]{32}$")]
    # Signed approvals are planned. They will be a second method with their own evidence.
    method: Literal["interactive"] = "interactive"
    surface: Surface
    fingerprint: str
    approved_by: Statement
    os_user: str
    reason: Statement
    approved_at: AwareDatetime
    expires_at: AwareDatetime

    @model_validator(mode="after")
    def _consistent(self) -> Self:
        if self.fingerprint != self.surface.fingerprint:
            raise ValueError("the fingerprint does not match the approved settings")
        if not timedelta(0) < self.expires_at - self.approved_at <= MAX_LIFETIME:
            raise ValueError(f"an approval lasts at most {MAX_LIFETIME.days} days")
        return self


def new_approval(
    surface: Surface,
    *,
    approved_by: str,
    os_user: str,
    reason: str,
    now: datetime,
    lifetime: timedelta,
) -> Approval:
    return Approval(
        approval_id=uuid.uuid4().hex,
        surface=surface,
        fingerprint=surface.fingerprint,
        approved_by=approved_by,
        os_user=os_user,
        reason=reason,
        approved_at=now,
        expires_at=now + lifetime,
    )
