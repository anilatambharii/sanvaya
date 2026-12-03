"""``passport list``, ``show``, ``verify`` and ``replay``.

These only read. They need the configuration file, to find the database, but no secrets.
``replay`` runs no model, tool or policy: it reads what an agent run recorded.
"""

import asyncio
import json
from datetime import UTC, datetime
from pathlib import Path

from keelgate.loop import (
    NotReplayableError,
    Recording,
    ReplayReport,
    SqliteCheckpointStore,
    replay,
)
from pydantic import ValidationError

from sanvaya._brand import SLUG
from sanvaya.audit import AuditChain
from sanvaya.cli.output import err, out
from sanvaya.config import load_config
from sanvaya.config.base import NO_TEAM
from sanvaya.config.settings import agents_dir_of, store_paths
from sanvaya.harness.runtime import CHECKPOINTS
from sanvaya.passport import problems
from sanvaya.passport.content import canonical, digest, sha256_of
from sanvaya.passport.models import Passport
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
        return _one(action, row, audit, agents, newest=revision is None)
    except StoreError as exc:
        err(f"error: store: {exc} (has '{SLUG} up' been run since the last upgrade?)")
        return 1


def _one(action: str, row: PassportRow, audit: Path, agents: Path | None, *, newest: bool) -> int:
    if action == "replay":
        return _replay(row, agents, newest=newest)
    return _show(row) if action == "show" else _verify(row, audit)


def _revision_note(revision: int | None) -> str:
    return "" if revision is None else f" and revision {revision}"


def _replay(row: PassportRow, directory: Path | None, *, newest: bool) -> int:
    """Run the recorded plans, verdicts and tool results through a fresh loop."""
    path = None if directory is None else directory / CHECKPOINTS
    if path is None or not path.is_file():
        err("error: there are no checkpoints, so there is nothing to replay")
        return 1
    tenant = row.team or NO_TEAM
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
    # The checkpoints are not sealed. A Passport of the newest revision records the hash of
    # every tool call's arguments and of the answer, so those can be compared.
    disagreements = _disagreements(row, report) if newest else []
    for disagreement in disagreements:
        err(f"different from the Passport: {disagreement}")
    if not report.identical or disagreements:
        return 1
    out("OK. The replay matches the run: the same plans, tool calls, results and answer.")
    if newest:
        out("The tool-call arguments and the answer also match the hashes in the Passport.")
    out("It asked no model, ran no tool and checked no policy. It does not show that a model")
    out("would answer the same today, or that policy would decide the same. The checkpoints")
    out("are not sealed: 'passport verify' does not cover them.")
    return 0


def _disagreements(row: PassportRow, report: ReplayReport) -> list[str]:
    """What the checkpoints hold that the Passport's recorded hashes do not match."""
    try:
        passport = Passport.model_validate_json(row.body)
    except (ValidationError, ValueError, RecursionError):
        return ["the Passport cannot be read, so the replay cannot be compared with it"]
    steps = report.original.steps
    arguments = {
        sha256_of(canonical(dict(action.arguments))) for step in steps for action in step.actions
    }
    found = [
        f"the arguments of the call to {decision.get('tool', '?')!r} are not those recorded"
        for decision in passport.replay.policy_decisions
        if isinstance(decision.get("args_sha256"), str) and decision["args_sha256"] not in arguments
    ]
    recorded = [output.sha256 for output in passport.replay.outputs if output.name == "answer"]
    answers = [step.final_answer for step in steps if step.final_answer is not None]
    if recorded and (not answers or digest(answers[-1]) != recorded[-1]):
        found.append("the final answer is not the one recorded")
    return found


def _show(row: PassportRow) -> int:
    # ASCII only, so that text from a request cannot send control codes to the terminal.
    try:
        out(json.dumps(json.loads(row.body), indent=2, ensure_ascii=True))
    except (ValueError, RecursionError):
        err("error: the stored record is not valid JSON that can be shown")
        return 1
    return 0


def _verify(row: PassportRow, audit: Path) -> int:
    if not audit.is_file():
        err(f"error: there is no audit log: {audit}")
        return 1
    try:
        found = problems(row, AuditChain(audit))
    except (ValueError, RecursionError):
        found = ["the stored record is not a valid version 0 Passport"]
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
