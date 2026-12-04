"""Keep approvals in a directory outside any repository, and log what happens to them."""

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Self

from pydantic import ValidationError

from sanvaya._brand import SLUG
from sanvaya.config.files import is_inside_repository, is_writable_by_others, owned_by_someone_else
from sanvaya.exposure.approval import Approval
from sanvaya.exposure.errors import ExposureError
from sanvaya.exposure.surface import Surface

STATE_DIR_VARIABLE = f"{SLUG.upper()}_STATE_DIR"
LOG_FILENAME = "exposure.log"
REVOKED_FILENAME = "revoked.txt"
CLOCK_SKEW = timedelta(minutes=5)


@dataclass(frozen=True)
class Verdict:
    """The outcome of a check. ``problem`` is None only when ``approval`` can be relied on."""

    approval: Approval | None
    problem: str | None


def _problem_with(approval: Approval, surface: Surface, now: datetime) -> str | None:
    if approval.surface != surface:
        changed = ", ".join(surface.changes_from(approval.surface))
        return f"these changed since the approval: {changed}"
    if now >= approval.expires_at:
        return f"the approval expired at {approval.expires_at.isoformat()}"
    if approval.approved_at > now + CLOCK_SKEW:
        return "the approval is dated in the future; check the clock"
    return None


class ApprovalStore:
    """The approval for one configuration file.

    A copy of the configuration at another path needs its own approval, and an approval does
    not travel with the repository that holds the configuration.
    """

    def __init__(self, state_dir: Path, config_path: Path) -> None:
        self.config_path = config_path.resolve()
        digest = hashlib.sha256(str(self.config_path).encode()).hexdigest()[:16]
        self.path = state_dir / f"exposure-{digest}.json"
        self.log_path = state_dir / LOG_FILENAME
        self.revoked_path = state_dir / REVOKED_FILENAME

    @classmethod
    def from_environment(cls, env: Mapping[str, str], config_path: Path) -> Self:
        override = env.get(STATE_DIR_VARIABLE)
        state_dir = Path(override).expanduser() if override else Path.home() / f".{SLUG}"
        return cls(state_dir.resolve(), config_path)

    def current(self) -> Approval | None:
        """The approval on file, whether or not it still fits, or None if none can be read."""
        try:
            return self._read()
        except ExposureError:
            return None

    def check(self, surface: Surface, now: datetime) -> Verdict:
        try:
            approval = self._read()
        except ExposureError as exc:
            return Verdict(None, str(exc))
        return Verdict(approval, _problem_with(approval, surface, now))

    def _read(self) -> Approval:
        self._refuse_repository()
        try:
            if not self.path.is_file():
                raise ExposureError("there is no approval")
            if is_writable_by_others(self.path) or is_writable_by_others(self.path.parent):
                raise ExposureError("other users can change the approval file or its directory")
            if owned_by_someone_else(self.path) or owned_by_someone_else(self.path.parent):
                raise ExposureError("the approval file or its directory belongs to another user")
            approval = Approval.model_validate_json(self.path.read_bytes())
            if approval.approval_id in self._revoked_ids():
                raise ExposureError("this approval was revoked")
            return approval
        except (OSError, ValidationError) as exc:
            raise ExposureError(
                f"the approval file cannot be read or is not valid: {self.path}"
            ) from exc

    def _parse_for_revocation(self) -> Approval | None:
        try:
            return Approval.model_validate_json(self.path.read_bytes())
        except (OSError, ValidationError):
            return None

    def _revoked_ids(self) -> frozenset[str]:
        """Ids that were revoked. A copy of an approval file put back does not revive one."""
        try:
            return frozenset(self.revoked_path.read_text(encoding="utf-8").split())
        except FileNotFoundError:
            return frozenset()

    def save(self, approval: Approval) -> None:
        self._refuse_repository()
        try:
            self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Logged first: an approval that cannot be logged is not granted.
            self.record("approved", approval, by=approval.approved_by)
            handle, temporary = tempfile.mkstemp(dir=self.path.parent, suffix=".tmp")
            with os.fdopen(handle, "w", encoding="utf-8") as stream:
                stream.write(approval.model_dump_json(indent=2))
            Path(temporary).replace(self.path)
        except OSError as exc:
            raise ExposureError(f"the approval could not be saved: {exc}") from exc

    def revoke(self, by: str) -> bool:
        """Remove the approval. Return False if there was none."""
        if not self.path.is_file():
            return False
        try:
            # Read without the checks of `current`: an approval that others could change is
            # refused when read, but it must still be revoked by id.
            current = self._parse_for_revocation()
            # Removed before anything is written: failing to log must never keep an approval
            # alive.
            self.path.unlink()
            if current is not None:
                with self.revoked_path.open("a", encoding="utf-8") as stream:
                    stream.write(f"{current.approval_id}\n")
            self.record("revoked", None, by=by)
        except OSError as exc:
            raise ExposureError(f"revoking did not complete: {exc}") from exc
        return True

    def record(
        self, event: str, approval: Approval | None, *, by: str | None = None, detail: str = ""
    ) -> None:
        """Append one line to the local log. The log is not protected against editing."""
        entry = {
            "at": datetime.now(UTC).isoformat(),
            "event": event,
            "config": str(self.config_path),
            "approval_id": approval.approval_id if approval else None,
            "fingerprint": approval.fingerprint if approval else None,
            "by": by,
            "detail": detail,
        }
        with self.log_path.open("a", encoding="utf-8", newline="\n") as stream:
            stream.write(json.dumps(entry) + "\n")

    def _refuse_repository(self) -> None:
        # A committed approval would travel to every machine that clones the repository.
        if is_inside_repository(self.path):
            raise ExposureError(
                f"approvals must be kept outside any Git repository: {self.path.parent} "
                f"(set {STATE_DIR_VARIABLE} to another directory)"
            )
