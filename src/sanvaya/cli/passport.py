"""``passport list``, ``show``, ``verify`` and ``replay``.

These only read. They need the configuration file, to find the database, but no secrets.
``replay`` runs no model, tool or policy: it reads what an agent run recorded.
"""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from keelgate.loop import NotReplayableError, Recording, SqliteCheckpointStore, replay

from sanvaya._brand import SLUG
from sanvaya.audit import AuditChain
from sanvaya.cli.output import err, out
from sanvaya.config import load_config
from sanvaya.config.agents import NO_TEAM_AGENT_TENANT
from sanvaya.config.settings import agents_dir_of, store_paths
from sanvaya.harness.runtime import CHECKPOINTS
from sanvaya.passport import problems
from sanvaya.store import PassportRow, SqliteStore, StoreError


def run(
    action: str,
    config_path: Path,
    *,
    run_id: str = "",
    limit: int = 20,
    revision: int | None = None,
) -> int:
    config = load_config(config_path)
    paths = store_paths(config, config_path.resolve().parent)
    if paths is None:
        err("error: there is no 'store' in the configuration, so no Passports are written")
        return 1
    database, audit = paths
    # Reading must not create an empty file that looks like a record of nothing.
    if not database.is_file():
        err(f"error: there is no database yet: {database}")
        return 1
    try:
        store = SqliteStore(database)
        if action == "list":
            return _list(store, limit)
        row = store.passport_get(run_id, revision)
        if row is None:
            err(f"error: no Passport has the run id {run_id!r}" + _revision_note(revision))
            return 1
        agents = agents_dir_of(config, config_path.resolve().parent)
        return _one(action, row, audit, agents)
    except StoreError as exc:
        err(f"error: store: {exc} (has '{SLUG} up' been run since the last upgrade?)")
        return 1


def _one(action: str, row: PassportRow, audit: Path, agents: Path | None) -> int:
    if action == "replay":
        return _replay(row, agents)
    return _show(row) if action == "show" else _verify(row, audit)


def _revision_note(revision: int | None) -> str:
    return "" if revision is None else f" and revision {revision}"


def _replay(row: PassportRow, directory: Path | None) -> int:
    """Run the recorded plans, verdicts and tool results through a fresh loop."""
    path = None if directory is None else directory / CHECKPOINTS
    if path is None or not path.is_file():
        err("error: there are no checkpoints, so there is nothing to replay")
        return 1
    tenant = row.team or NO_TEAM_AGENT_TENANT
    checkpoints = SqliteCheckpointStore(path)
    try:
        report = asyncio.run(replay(Recording.from_store(checkpoints, tenant, run_id=row.run_id)))
    except NotReplayableError as exc:
        err(f"error: not replayable: {exc}")
        return 1
    finally:
        checkpoints.close()
    for divergence in (*report.divergences, *report.mismatched_calls):
        err(f"different: {divergence}")
    if not report.identical:
        return 1
    out("OK. The replay matches the run: the same plans, tool calls, results and answer.")
    out("It asked no model, ran no tool and checked no policy. It does not show that a model")
    out("would answer the same today, or that policy would decide the same.")
    return 0


def _show(row: PassportRow) -> int:
    # ASCII only, so that text from a request cannot send control codes to the terminal.
    out(json.dumps(json.loads(row.body), indent=2, ensure_ascii=True))
    return 0


def _verify(row: PassportRow, audit: Path) -> int:
    if not audit.is_file():
        err(f"error: there is no audit log: {audit}")
        return 1
    found = problems(row, AuditChain(audit))
    for problem in found:
        err(f"error: {problem}")
    if found:
        return 1
    out("OK. The record matches its entry in the audit chain, and the chain holds together.")
    out("This cannot show that nothing was removed from the end of the chain, or that nobody")
    out("who can write both files rebuilt them.")
    return 0


def _list(store: SqliteStore, limit: int) -> int:
    rows = store.passport_list(limit)
    if not rows:
        out("No Passports yet.")
    for row in rows:
        started = datetime.fromtimestamp(row.started_at, UTC).isoformat(timespec="seconds")
        out(
            f"{started}  {row.run_id}  r{row.revision} {row.status:<10} {row.stop_reason:<16} "
            f"team={row.team or '-'} route={row.route}"
        )
    return 0
