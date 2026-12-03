"""Tie a finished Passport to the audit chain, and check that tie later.

The chain gets the hash of the Passport as it was before it knew where in the chain that hash
would be. Checking takes that one field out again and compares.
"""

import json
from datetime import UTC, datetime

from pydantic import ValidationError

from sanvaya.audit import AuditChain
from sanvaya.passport.content import canonical, sha256_of
from sanvaya.passport.models import NA, Passport
from sanvaya.store import PassportRow

SEALED_EVENT = "passport.sealed"


def serialize(passport: Passport) -> str:
    return canonical(passport.model_dump(mode="json"))


def sealed_digest(passport: Passport) -> str:
    unsealed = passport.model_copy(
        update={"header": passport.header.model_copy(update={"audit": NA})}
    )
    return sha256_of(serialize(unsealed))


def problems(row: PassportRow, chain: AuditChain) -> list[str]:
    """Return what is wrong with a stored Passport. An empty list means nothing was found."""
    try:
        passport = Passport.model_validate_json(row.body)
    except ValidationError:
        return ["the stored record is not a valid version 0 Passport"]
    header = passport.header
    found = []
    if (header.run_id, header.revision, header.status) != (row.run_id, row.revision, row.status):
        found.append("the record and the columns it is stored under disagree")
    # These columns are read by ``list`` and ``replay``, but they are not part of the sealed
    # body, so they must be checked against it.
    kept = (header.team, passport.allowed.route, header.started_at, passport.stopped.reason)
    stored = (
        NA if row.team is None else row.team,
        row.route,
        datetime.fromtimestamp(row.started_at, UTC).isoformat(),
        row.stop_reason,
    )
    if kept != stored:
        found.append(
            "the team, route, start time or stop reason in the columns differ from the record"
        )
    if header.status == "incomplete":
        return [*found, "the run did not finish, so the record was never sealed"]
    if header.audit == NA:
        return [*found, "the record is not in the audit chain"]
    entry = chain.find(header.audit.tenant, header.audit.seq)
    if entry is None or entry.hash != header.audit.hash or entry.event_type != SEALED_EVENT:
        return [*found, "the audit chain has no matching entry"]
    expected = {
        "run_id": header.run_id,
        "revision": header.revision,
        "sha256": sealed_digest(passport),
    }
    if json.loads(entry.payload_json) != expected:
        found.append("the record was changed after it was sealed")
    broken = chain.problem(header.audit.tenant)
    if broken is not None:
        found.append(f"the audit chain is broken at {broken}")
    return found
