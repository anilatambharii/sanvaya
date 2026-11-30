"""Hold a running server to its approval."""

import time
from collections.abc import Callable
from datetime import UTC, datetime

from sanvaya.exposure.approval import Approval
from sanvaya.exposure.errors import ExposureError
from sanvaya.exposure.store import ApprovalStore
from sanvaya.exposure.surface import Surface

RECHECK_SECONDS = 1.0


def utc_now() -> datetime:
    return datetime.now(UTC)


class ExposureGuard:
    """Created only while a valid approval exists; reports as soon as that stops being true.

    Expiry is also measured with a monotonic clock, so turning the system clock back does not
    keep a running server open. Once a problem is found it stays: only a restart clears it.
    """

    def __init__(
        self,
        store: ApprovalStore,
        surface: Surface,
        *,
        now: Callable[[], datetime] = utc_now,
        monotonic: Callable[[], float] = time.monotonic,
    ) -> None:
        self.store = store
        self.surface = surface
        self._now = now
        self._monotonic = monotonic
        self._problem: str | None = None
        verdict = store.check(surface, now())
        if verdict.approval is None or verdict.problem is not None:
            raise ExposureError(verdict.problem or "there is no approval")
        self._accept(verdict.approval)

    @property
    def approval(self) -> Approval:
        return self._approval

    def problem(self) -> str | None:
        """Return why the server must stop, or None. The file is re-read at most once a second."""
        if self._problem is None:
            tick = self._monotonic()
            if tick >= self._deadline:
                self._problem = "the approval expired"
            elif tick >= self._next_check:
                self._recheck()
        return self._problem

    def _recheck(self) -> None:
        verdict = self.store.check(self.surface, self._now())
        if verdict.approval is None or verdict.problem is not None:
            self._problem = verdict.problem or "there is no approval"
        elif verdict.approval.approval_id != self._approval.approval_id:
            self._accept(verdict.approval)  # the same settings were approved again
        else:
            self._next_check = self._monotonic() + RECHECK_SECONDS

    def _accept(self, approval: Approval) -> None:
        self._approval = approval
        remaining = (approval.expires_at - self._now()).total_seconds()
        self._deadline = self._monotonic() + remaining
        self._next_check = self._monotonic() + RECHECK_SECONDS
