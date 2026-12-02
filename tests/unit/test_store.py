"""The SQLite store: holds, expiry, settling, periods and the cache."""

import sqlite3
import threading
import uuid
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import UTC, datetime
from pathlib import Path

import pytest

from sanvaya.config.spending import Period, ScopeKind
from sanvaya.store import Caller, Hold, Limit, Spend, SqliteStore, StoreError, period_start
from sanvaya.store.migrate import Migration, load_migrations, pending, statements_of


def at(day: int, hour: int = 12, month: int = 3) -> float:
    return datetime(2026, month, day, hour, tzinfo=UTC).timestamp()


NOW = at(10)
CALLER = Caller("app", "platform", "m")


def hold(amount: int, *, caller: Caller = CALLER, now: float = NOW, lasts: float = 60) -> Hold:
    return Hold(uuid.uuid4().hex, caller, amount, now, now + lasts)


def spend(of: Hold, amount: int | None) -> Spend:
    return Spend(of, "up", "model", "chat", 10, 0, 5, amount, estimated=False)


def limit(
    microusd: int,
    *,
    name: str = "b",
    kind: ScopeKind = ScopeKind.TEAM,
    value: str = "platform",
    period: Period = Period.DAY,
    hard: bool = True,
) -> Limit:
    return Limit(name, kind, value, period, microusd, hard)


@pytest.fixture
def path(tmp_path: Path) -> Path:
    return tmp_path / "data" / "sanvaya.db"


@pytest.fixture
def store(path: Path) -> SqliteStore:
    created = SqliteStore(path)
    created.open()
    return created


def rows(path: Path, query: str) -> list[tuple[object, ...]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(query).fetchall()


def fits(store: SqliteStore, amount: int, limits: Sequence[Limit], **changes: object) -> bool:
    return not store.reserve(hold(amount, **changes), limits).refused_by  # type: ignore[arg-type]


# Holding and settling


def test_holds_count_against_a_limit_until_released(store: SqliteStore) -> None:
    first = hold(60)
    assert not store.reserve(first, [limit(100)]).refused_by
    assert store.reserve(hold(50), [limit(100)]).refused_by == ("b",)
    assert fits(store, 40, [limit(100)])  # exactly the limit is allowed
    store.release(first.id)
    assert fits(store, 60, [limit(100)])


def test_settling_replaces_the_hold_with_what_was_used(store: SqliteStore, path: Path) -> None:
    first = hold(80)
    store.reserve(first, [limit(100)])
    store.settle(spend(first, 30))
    assert store.spent(ScopeKind.TEAM, "platform", Period.DAY, NOW) == 30
    assert rows(path, "SELECT * FROM reservations") == []
    assert fits(store, 70, [limit(100)])
    assert not fits(store, 1, [limit(100)])


def test_settling_twice_counts_once(store: SqliteStore, path: Path) -> None:
    first = hold(80)
    store.reserve(first, [])
    store.settle(spend(first, 30))
    store.settle(spend(first, 30))
    assert store.spent(ScopeKind.ROUTE, "m", Period.TOTAL, NOW) == 30
    assert len(rows(path, "SELECT * FROM spend")) == 1


def test_use_above_the_hold_is_recorded_and_closes_the_budget(store: SqliteStore) -> None:
    first = hold(10)
    store.reserve(first, [limit(100)])
    store.settle(spend(first, 250))  # the estimate was too low
    assert store.spent(ScopeKind.TEAM, "platform", Period.DAY, NOW) == 250
    assert not fits(store, 1, [limit(100)])


def test_an_expired_hold_stops_counting(store: SqliteStore) -> None:
    store.reserve(hold(100, lasts=60), [limit(100)])
    assert not fits(store, 1, [limit(100)], now=NOW + 59)
    assert fits(store, 100, [limit(100)], now=NOW + 60)


def test_a_call_that_outlives_its_hold_is_still_recorded(store: SqliteStore) -> None:
    slow = hold(100, lasts=60)
    store.reserve(slow, [limit(100)])
    assert fits(store, 100, [limit(100)], now=NOW + 120)
    store.settle(spend(slow, 40))
    assert store.spent(ScopeKind.TEAM, "platform", Period.DAY, NOW) == 40


def test_a_call_without_a_price_is_recorded_but_adds_nothing(
    store: SqliteStore, path: Path
) -> None:
    first = hold(0)
    store.reserve(first, [])
    store.settle(spend(first, None))
    assert rows(path, "SELECT cost_microusd, input_tokens, output_tokens FROM spend") == [
        (None, 10, 5)
    ]
    assert rows(path, "SELECT * FROM spend_totals") == []


def test_a_free_call_passes_a_budget_that_is_used_up(store: SqliteStore) -> None:
    first = hold(10)
    store.reserve(first, [])
    store.settle(spend(first, 500))
    decision = store.reserve(hold(0), [limit(100)])
    assert decision.refused_by == ()
    assert decision.over == ()


def test_every_hard_limit_must_have_room(store: SqliteStore, path: Path) -> None:
    limits = [limit(1000, name="roomy"), limit(10, name="tight", kind=ScopeKind.KEY, value="app")]
    assert store.reserve(hold(11), limits).refused_by == ("tight",)
    assert rows(path, "SELECT * FROM reservations") == []


def test_a_soft_limit_is_reported_and_does_not_refuse(store: SqliteStore, path: Path) -> None:
    decision = store.reserve(hold(11), [limit(10, name="soft", hard=False)])
    assert decision.over == ("soft",)
    assert decision.refused_by == ()
    assert len(rows(path, "SELECT * FROM reservations")) == 1


# Periods and scopes


def test_days_and_months_start_afresh_in_utc(store: SqliteStore) -> None:
    late = hold(100, now=at(31, hour=23))
    store.reserve(late, [])
    store.settle(spend(late, 100))
    day, month, total = (limit(100, period=period) for period in Period)
    next_morning = at(1, hour=0, month=4)
    assert fits(store, 100, [day], now=next_morning)
    assert fits(store, 100, [month], now=next_morning + 61)
    assert not fits(store, 1, [total], now=next_morning + 122)
    assert not fits(store, 1, [day], now=at(31, hour=23))
    assert not fits(store, 1, [month], now=at(2))


def test_a_hold_counts_in_the_period_it_started_in(store: SqliteStore) -> None:
    store.reserve(hold(100, now=at(10, hour=23), lasts=7200), [])
    assert not fits(store, 1, [limit(100, period=Period.DAY)], now=at(10, hour=23))
    assert not fits(store, 1, [limit(100, period=Period.TOTAL)], now=at(11, hour=0))
    assert fits(store, 100, [limit(100, period=Period.DAY)], now=at(11, hour=0))


def test_period_names() -> None:
    moment = at(5, hour=0)
    assert period_start(Period.DAY, moment) == "2026-03-05"
    assert period_start(Period.DAY, moment - 1) == "2026-03-04"
    assert period_start(Period.MONTH, moment) == "2026-03"
    assert period_start(Period.TOTAL, moment) == ""


def test_a_budget_added_later_counts_earlier_spending(store: SqliteStore) -> None:
    first = hold(0)
    store.reserve(first, [])
    store.settle(spend(first, 90))
    for kind, value in ((ScopeKind.KEY, "app"), (ScopeKind.TEAM, "platform")):
        assert not fits(store, 20, [limit(100, kind=kind, value=value, period=Period.MONTH)])
    assert not fits(store, 20, [limit(100, kind=ScopeKind.ROUTE, value="m")])


def test_scopes_do_not_share_spending_or_holds(store: SqliteStore) -> None:
    other = Caller("their-app", "elsewhere", "m2")
    mine = hold(100)
    store.reserve(mine, [])
    store.reserve(hold(100), [])
    store.settle(spend(mine, 100))
    for kind, value in (
        (ScopeKind.KEY, "their-app"),
        (ScopeKind.TEAM, "elsewhere"),
        (ScopeKind.ROUTE, "m2"),
    ):
        theirs = hold(100, caller=other)
        assert not store.reserve(theirs, [limit(100, kind=kind, value=value)]).refused_by
        store.release(theirs.id)
    store.release("unknown")  # releasing an unknown hold does nothing


def test_a_server_without_keys_totals_by_route_only(store: SqliteStore, path: Path) -> None:
    first = hold(5, caller=Caller(None, None, "m"))
    store.reserve(first, [])
    store.settle(spend(first, 5))
    assert {row[0] for row in rows(path, "SELECT scope_kind FROM spend_totals")} == {"route"}


# Requests at the same time


def _together(count: int, work: "object") -> list[object]:
    gate = threading.Barrier(count)

    def run(_: int) -> object:
        gate.wait()
        return work()  # type: ignore[operator]

    with ThreadPoolExecutor(count) as pool:
        return list(pool.map(run, range(count)))


def test_requests_at_the_same_time_cannot_hold_past_a_limit(store: SqliteStore, path: Path) -> None:
    # Each request has its own connection, so only the database keeps them apart.
    allowed = _together(40, lambda: fits(SqliteStore(path), 100, [limit(1000)]))
    assert allowed.count(True) == 10
    assert rows(path, "SELECT SUM(amount_microusd) FROM reservations") == [(1000,)]


def test_spending_stays_within_a_limit_while_calls_finish_and_start(
    store: SqliteStore, path: Path
) -> None:
    def several() -> int:
        done = 0
        own = SqliteStore(path)
        for _ in range(6):
            mine = hold(100)
            if not own.reserve(mine, [limit(1500)]).refused_by:
                own.settle(spend(mine, 100))
                done += 1
        return done

    finished = _together(12, several)
    assert sum(finished) == 15  # type: ignore[arg-type]
    assert store.spent(ScopeKind.TEAM, "platform", Period.DAY, NOW) == 1500


# The cache


def test_the_cache_is_separate_for_each_team(store: SqliteStore) -> None:
    store.cache_put("platform", "k", "ours", NOW, NOW + 60)
    assert store.cache_get("platform", "k", NOW) == "ours"
    assert store.cache_get("elsewhere", "k", NOW) is None
    assert store.cache_get("", "k", NOW) is None
    store.cache_put("elsewhere", "k", "theirs", NOW, NOW + 60)
    assert store.cache_get("platform", "k", NOW) == "ours"


def test_cached_answers_expire_and_are_then_removed(store: SqliteStore, path: Path) -> None:
    store.cache_put("platform", "old", "a", NOW, NOW + 60)
    assert store.cache_get("platform", "old", NOW + 59) == "a"
    assert store.cache_get("platform", "old", NOW + 60) is None
    store.cache_put("platform", "new", "b", NOW + 61, NOW + 120)
    assert rows(path, "SELECT cache_key FROM cache") == [("new",)]


def test_a_newer_answer_replaces_the_cached_one(store: SqliteStore) -> None:
    store.cache_put("platform", "k", "first", NOW, NOW + 10)
    store.cache_put("platform", "k", "second", NOW, NOW + 60)
    assert store.cache_get("platform", "k", NOW + 30) == "second"


# Files, tables and failures


def test_opening_again_keeps_what_is_stored(store: SqliteStore, path: Path) -> None:
    store.cache_put("platform", "k", "kept", NOW, NOW + 60)
    again = SqliteStore(path)
    again.open()
    assert again.cache_get("platform", "k", NOW) == "kept"
    assert rows(path, "SELECT version FROM schema_migrations") == [(1,), (2,)]


def test_a_database_from_a_newer_version_is_refused(store: SqliteStore, path: Path) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("INSERT INTO schema_migrations VALUES (99)")
    with pytest.raises(StoreError, match="newer version"):
        SqliteStore(path).open()


def test_a_migration_that_fails_changes_nothing(
    path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    broken = (Migration(1, ("CREATE TABLE half (id TEXT)", "this is not SQL")),)
    monkeypatch.setattr("sanvaya.store.sqlite.load_migrations", lambda: broken)
    with pytest.raises(StoreError, match="OperationalError"):
        SqliteStore(path).open()
    assert rows(path, "SELECT name FROM sqlite_master") == []


def test_migrations_are_numbered_in_order() -> None:
    versions = [migration.version for migration in load_migrations()]
    assert versions == list(range(1, len(versions) + 1))


def test_splitting_a_script() -> None:
    script = "-- note; with a semicolon\nCREATE TABLE a (x TEXT);\n\n  -- another\nDROP TABLE a;\n"
    assert statements_of(script) == ("CREATE TABLE a (x TEXT)", "DROP TABLE a")
    known = (Migration(1, ()), Migration(2, ()))
    assert pending([1], known) == (known[1],)


@pytest.mark.parametrize("content", [b"this is not a database" * 100, None])
def test_a_file_that_cannot_be_used_is_a_store_error(tmp_path: Path, content: bytes | None) -> None:
    target = tmp_path / "bad"
    if content is None:
        target.mkdir()
    else:
        target.write_bytes(content)
    with pytest.raises(StoreError):
        SqliteStore(target).open()


def test_a_locked_database_is_a_store_error(store: SqliteStore, path: Path) -> None:
    with closing(sqlite3.connect(path, isolation_level=None)) as other:
        other.execute("BEGIN IMMEDIATE")
        with pytest.raises(StoreError):
            SqliteStore(path, busy_seconds=0.05).reserve(hold(1), [])
        other.execute("ROLLBACK")
