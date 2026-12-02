"""The hash-chained audit log, kept with Keelgate's ``AuditLog`` in its own SQLite file.

A chain shows that its records were not changed or reordered. It cannot show that the newest
records were deleted, and someone who can rewrite the whole file can build a new chain. Record
a chain's head somewhere this server cannot write to close the first gap.
"""

import os
import sqlite3
import threading
from collections.abc import Iterator, Mapping
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from keelgate.audit import AuditError, AuditLog, AuditRecord, SqliteAuditStore

from sanvaya.store import StoreError

# Chains are separate for each tenant. A team name starts with a letter or digit, so the
# server's own cannot be mistaken for a team, and no team may be called NO_TEAM.
SERVER_TENANT = "_server"


@dataclass(frozen=True)
class AuditEntry:
    tenant: str
    seq: int
    hash: str


class AuditChain:
    """Each operation opens the file and closes it again."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self._lock = threading.Lock()

    def append(self, tenant: str, event: str, actor: str, payload: Mapping[str, Any]) -> AuditEntry:
        with self._log() as log:
            record = log.append(
                tenant_id=tenant, event_type=event, actor=actor, payload=dict(payload)
            )
        return AuditEntry(record.tenant_id, record.seq, record.hash)

    def find(self, tenant: str, seq: int) -> AuditRecord | None:
        with self._log() as log:
            return next((r for r in log.records(tenant, after_seq=seq - 1) if r.seq == seq), None)

    def records(self, tenant: str) -> list[AuditRecord]:
        with self._log() as log:
            return list(log.records(tenant))

    def problem(self, tenant: str) -> str | None:
        """Return what is wrong with a tenant's chain, or None if it holds together."""
        with self._log() as log:
            result = log.verify_chain(tenant)
        return None if result.ok else f"record {result.bad_seq}: {result.error}"

    @contextmanager
    def _log(self) -> Iterator[AuditLog]:
        try:
            with self._lock:
                self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                # Created here so that only this user can read it, where that is supported.
                os.close(os.open(self.path, os.O_CREAT | os.O_RDWR, 0o600))
                _check_is_database(self.path)
                log = AuditLog(SqliteAuditStore(self.path))
                try:
                    yield log
                finally:
                    log.close()
        except (OSError, sqlite3.Error, AuditError, ValueError) as exc:
            # The error's text can quote stored values, so only its kind is passed on.
            raise StoreError(f"the audit log failed ({type(exc).__name__}): {self.path}") from exc


def _check_is_database(path: Path) -> None:
    """Fail here for a damaged file. Keelgate's store would leave its connection open."""
    with closing(sqlite3.connect(path)) as connection:
        connection.execute("PRAGMA schema_version")
