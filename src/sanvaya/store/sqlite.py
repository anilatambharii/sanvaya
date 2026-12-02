"""The store in a SQLite file.

Each operation opens the file, runs one transaction and closes it. A writing transaction takes
the database's write lock before it reads, so a budget cannot be checked by two requests, or
two processes, at once.
"""

import os
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path

from sanvaya.config.spending import Period, ScopeKind
from sanvaya.store.base import (
    Decision,
    Hold,
    Limit,
    PassportRow,
    Spend,
    StoreError,
    period_start,
)
from sanvaya.store.migrate import load_migrations, pending

BUSY_SECONDS = 10.0

# What a scope's unfinished calls hold, by the period they started in.
_HELD = {
    ScopeKind.KEY: "SELECT COALESCE(SUM(amount_microusd), 0) FROM reservations WHERE key_name = ?",
    ScopeKind.TEAM: "SELECT COALESCE(SUM(amount_microusd), 0) FROM reservations WHERE team = ?",
    ScopeKind.ROUTE: "SELECT COALESCE(SUM(amount_microusd), 0) FROM reservations WHERE route = ?",
}
_PASSPORTS = (
    "SELECT run_id, revision, started_at, team, route, status, stop_reason, body FROM passports "
)
_PASSPORT_BY_RUN = _PASSPORTS + "WHERE run_id = ? ORDER BY revision DESC LIMIT 1"
_PASSPORT_REVISION = _PASSPORTS + "WHERE run_id = ? AND revision = ?"
_PASSPORTS_NEWEST = _PASSPORTS + "ORDER BY started_at DESC, run_id LIMIT ?"
_IN_PERIOD = {Period.DAY: " AND day = ?", Period.MONTH: " AND month = ?", Period.TOTAL: ""}


class SqliteStore:
    def __init__(self, path: Path, *, busy_seconds: float = BUSY_SECONDS) -> None:
        self._path = path
        self._busy = busy_seconds

    def open(self) -> None:
        """Create the file if needed and bring its tables up to date."""
        try:
            self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            # Created here so that only this user can read it, where the system supports that.
            os.close(os.open(self._path, os.O_CREAT | os.O_RDWR, 0o600))
        except OSError as exc:
            raise StoreError(f"the database file cannot be created: {self._path}") from exc
        with self._connection() as connection:
            # Lets reads continue during a write. It stays set in the file.
            connection.execute("PRAGMA journal_mode=WAL")
        with self._transaction() as db:
            db.execute("CREATE TABLE IF NOT EXISTS schema_migrations (version INTEGER PRIMARY KEY)")
            applied = [row[0] for row in db.execute("SELECT version FROM schema_migrations")]
            for migration in pending(applied, load_migrations()):
                for statement in migration.statements:
                    db.execute(statement)
                db.execute("INSERT INTO schema_migrations VALUES (?)", (migration.version,))

    def reserve(self, hold: Hold, limits: Sequence[Limit]) -> Decision:
        with self._transaction() as db:
            db.execute("DELETE FROM reservations WHERE expires_at <= ?", (hold.created_at,))
            refused: list[str] = []
            over: list[str] = []
            for limit in limits:
                # A call that costs nothing cannot take a budget further past its limit.
                if hold.microusd == 0:
                    break
                used = _spent(db, limit.kind, limit.value, limit.period, hold.created_at)
                used += _held(db, limit, hold.created_at)
                if used + hold.microusd > limit.microusd:
                    (refused if limit.hard else over).append(limit.name)
            if refused:
                return Decision(refused_by=tuple(refused))
            caller = hold.caller
            db.execute(
                "INSERT INTO reservations VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    hold.id,
                    hold.expires_at,
                    period_start(Period.DAY, hold.created_at),
                    period_start(Period.MONTH, hold.created_at),
                    caller.key,
                    caller.team,
                    caller.route,
                    hold.microusd,
                ),
            )
            return Decision(over=tuple(over))

    def settle(self, spend: Spend) -> None:
        hold, caller = spend.hold, spend.hold.caller
        with self._transaction() as db:
            db.execute("DELETE FROM reservations WHERE id = ?", (hold.id,))
            added = db.execute(
                "INSERT INTO spend VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT (id) DO NOTHING",
                (
                    hold.id,
                    hold.created_at,
                    caller.key,
                    caller.team,
                    caller.route,
                    spend.provider,
                    spend.model,
                    spend.operation,
                    spend.input_tokens,
                    spend.cached_input_tokens,
                    spend.output_tokens,
                    spend.microusd,
                    "estimated" if spend.estimated else "provider",
                ),
            )
            if added.rowcount != 1 or not spend.microusd:
                return
            # Every scope and period is totalled, so that a budget added later still counts
            # what was spent before it.
            for kind in ScopeKind:
                value = caller.value(kind)
                if value is None:
                    continue
                for period in Period:
                    db.execute(
                        "INSERT INTO spend_totals VALUES (?, ?, ?, ?, ?) "
                        "ON CONFLICT (scope_kind, scope_value, period, period_start) "
                        "DO UPDATE SET spent_microusd = "
                        "spend_totals.spent_microusd + excluded.spent_microusd",
                        (
                            kind.value,
                            value,
                            period.value,
                            period_start(period, hold.created_at),
                            spend.microusd,
                        ),
                    )

    def release(self, hold_id: str) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM reservations WHERE id = ?", (hold_id,))

    def spent(self, kind: ScopeKind, value: str, period: Period, at: float) -> int:
        with self._connection() as db:
            return _spent(db, kind, value, period, at)

    def cache_get(self, team: str, key: str, now: float) -> str | None:
        with self._connection() as db:
            row = db.execute(
                "SELECT answer FROM cache WHERE team = ? AND cache_key = ? AND expires_at > ?",
                (team, key, now),
            ).fetchone()
        return None if row is None else str(row[0])

    def cache_put(self, team: str, key: str, value: str, now: float, expires_at: float) -> None:
        with self._transaction() as db:
            db.execute("DELETE FROM cache WHERE expires_at <= ?", (now,))
            db.execute(
                "INSERT INTO cache VALUES (?, ?, ?, ?) ON CONFLICT (team, cache_key) "
                "DO UPDATE SET answer = excluded.answer, expires_at = excluded.expires_at",
                (team, key, value, expires_at),
            )

    def passport_start(self, row: PassportRow) -> None:
        with self._transaction() as db:
            db.execute(
                "INSERT INTO passports VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    row.run_id,
                    row.revision,
                    row.started_at,
                    row.team,
                    row.route,
                    row.status,
                    row.stop_reason,
                    row.body,
                ),
            )

    def passport_finish(self, row: PassportRow) -> None:
        with self._transaction() as db:
            changed = db.execute(
                "UPDATE passports SET status = ?, stop_reason = ?, body = ? "
                "WHERE run_id = ? AND revision = ? AND status = 'incomplete'",
                (row.status, row.stop_reason, row.body, row.run_id, row.revision),
            )
            if changed.rowcount != 1:
                raise StoreError("there is no unfinished Passport to complete")

    def passport_get(self, run_id: str, revision: int | None = None) -> PassportRow | None:
        with self._connection() as db:
            if revision is None:
                row = db.execute(_PASSPORT_BY_RUN, (run_id,)).fetchone()
            else:
                row = db.execute(_PASSPORT_REVISION, (run_id, revision)).fetchone()
        return None if row is None else PassportRow(*row)

    def passport_list(self, limit: int) -> list[PassportRow]:
        with self._connection() as db:
            rows = db.execute(_PASSPORTS_NEWEST, (limit,)).fetchall()
        return [PassportRow(*row) for row in rows]

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """A connection that commits each statement by itself unless a transaction is open."""
        try:
            connection = sqlite3.connect(self._path, timeout=self._busy, isolation_level=None)
            try:
                yield connection
            finally:
                connection.close()
        except sqlite3.Error as exc:
            # The error's text can quote stored values, so only its kind is passed on.
            raise StoreError(f"the database failed ({type(exc).__name__}): {self._path}") from exc

    @contextmanager
    def _transaction(self) -> Iterator[sqlite3.Connection]:
        with self._connection() as db:
            db.execute("BEGIN IMMEDIATE")  # take the write lock before reading anything
            try:
                yield db
            except BaseException:
                db.execute("ROLLBACK")
                raise
            db.execute("COMMIT")


def _spent(db: sqlite3.Connection, kind: ScopeKind, value: str, period: Period, at: float) -> int:
    row = db.execute(
        "SELECT spent_microusd FROM spend_totals "
        "WHERE scope_kind = ? AND scope_value = ? AND period = ? AND period_start = ?",
        (kind.value, value, period.value, period_start(period, at)),
    ).fetchone()
    return 0 if row is None else int(row[0])


def _held(db: sqlite3.Connection, limit: Limit, at: float) -> int:
    values: tuple[str, ...] = (limit.value,)
    if limit.period is not Period.TOTAL:
        values += (period_start(limit.period, at),)
    row = db.execute(_HELD[limit.kind] + _IN_PERIOD[limit.period], values).fetchone()
    return int(row[0])
