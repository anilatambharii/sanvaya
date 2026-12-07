"""``reconcile list`` and ``reconcile settle``.

When a tool that changes something fails or times out, nobody knows whether the change happened.
Keelgate then stops the run with ``outcome_unknown`` and never retries the action by itself. A
person has to find out, in the system the tool talks to, and say so here.

Like an approval, this is decided only at a terminal. No flag, environment variable or setting
answers the questions, and there is no way to do it over HTTP. Sanvaya does not know who is typing:
the name is whatever they enter. Keelgate writes the decision to the audit chain as
``loop.reconciled``, with that name, and Sanvaya adds ``agent.action.settled`` with the name and
the operating system user. Nothing is run and no operator code is loaded. After it, the run can
be resumed.
"""

import asyncio
import sys
from pathlib import Path
from typing import Any

from keelgate.approvals import sanitize_for_display
from keelgate.audit import AuditLog, SqliteAuditStore
from keelgate.loop import (
    ActionStatus,
    Loop,
    LoopState,
    SqliteCheckpointStore,
    StaleCheckpointError,
)
from keelgate.policy import PolicyContext
from keelgate.tools import ToolRegistry

from sanvaya.cli.approvals import MAX_NAME_LENGTH
from sanvaya.cli.expose import os_user
from sanvaya.cli.output import err, out
from sanvaya.config import load_config
from sanvaya.config.base import NO_TEAM
from sanvaya.config.settings import agents_dir_of, store_paths
from sanvaya.harness.runtime import CHECKPOINTS

NOTE_PREFIX = "settled at a terminal by operating system user"
# Sanvaya's own record of a settlement: who typed it and as which operating system user.
SETTLED_ACTION = "agent.action.settled"


class _Unused:
    """Stands in for the parts of a loop that settling an action never touches."""

    def __getattr__(self, name: str) -> Any:
        raise AssertionError(f"reconciling does not use '{name}'")


def run(
    action: str, config_path: Path, *, team: str | None, run_id: str = "", action_id: str = ""
) -> int:
    config = load_config(config_path)
    base = config_path.resolve().parent
    directory = agents_dir_of(config, base)
    paths = store_paths(config, base)
    tenant = team or (NO_TEAM if not config.client_keys else None)
    problem = _problem(directory, paths, tenant)
    if problem is not None or directory is None or paths is None or tenant is None:
        err(f"error: {problem}")
        return 1
    checkpoints = SqliteCheckpointStore(directory / CHECKPOINTS)
    try:
        if action == "list":
            return _list(checkpoints, tenant)
        state = checkpoints.load(tenant, run_id)
        if state is None:
            err(f"error: no run {sanitize_for_display(run_id)} for this team")
            return 1
        return _settle(checkpoints, paths[1], state, action_id)
    finally:
        checkpoints.close()


def _problem(
    directory: Path | None, paths: tuple[Path, Path] | None, tenant: str | None
) -> str | None:
    if directory is None or paths is None:
        return "there are no agents in the configuration, so no run can be unsettled"
    if tenant is None:
        return "this server has client keys, so say whose runs with --team"
    # Reading must not create empty files that look like a record of nothing.
    if not (directory / CHECKPOINTS).is_file():
        return f"no agent run has started yet: {directory}"
    return None


def _unknown(state: LoopState) -> list[Any]:
    return [a for a in state.actions if a.status is ActionStatus.UNKNOWN]


def _list(checkpoints: SqliteCheckpointStore, tenant: str) -> int:
    found = False
    for run_id in checkpoints.runs(tenant):
        state = checkpoints.load(tenant, run_id)
        for action in [] if state is None else _unknown(state):
            found = True
            out(
                f"run {run_id}  action {action.action_id}  tool={_safe(action.tool)} "
                f"agent={_safe(state.agent_id) if state else '-'}"
            )
    if not found:
        out("No action is waiting for someone to say whether it happened.")
    return 0


def _settle(
    checkpoints: SqliteCheckpointStore, audit_path: Path, state: LoopState, action_id: str
) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        err("error: a person must run this command in an interactive terminal")
        return 1
    action = next((a for a in _unknown(state) if a.action_id == action_id), None)
    if action is None:
        err("error: that action is not waiting to be settled; see 'reconcile list'")
        return 1
    asked = _ask(state, action)
    if asked is None:
        return 1
    name, answer = asked
    executed = answer == "yes"
    audit = AuditLog(SqliteAuditStore(audit_path))
    try:
        loop = Loop(
            gateway=_Unused(),
            registry=ToolRegistry(),
            planner=_Unused(),
            checkpoints=checkpoints,
            grant_token="",
            policy_context=lambda moment: PolicyContext(as_of=moment, execution_mode="paper"),
            audit=audit,
        )
        try:
            asyncio.run(
                loop.reconcile(
                    state.tenant_id,
                    state.run_id,
                    action.action_id,
                    executed=executed,
                    by=name,
                    note=f"{NOTE_PREFIX} {os_user()}",
                )
            )
        except (StaleCheckpointError, ValueError):
            # The server resumed or changed the run while the questions were answered.
            err("Nothing was settled: the run changed meanwhile. Look again with 'reconcile list'.")
            return 1
        # Keelgate's own record has the typed name but not the operating system user.
        audit.append(
            tenant_id=state.tenant_id,
            event_type=SETTLED_ACTION,
            actor=name,
            payload={
                "run_id": state.run_id,
                "trace_id": state.trace_id,
                "action_id": action.action_id,
                "tool": action.tool,
                "executed": executed,
                "os_user": os_user(),
            },
        )
    finally:
        audit.close()
    out("Settled. The action will not be run again. The run can be resumed.")
    return 0


def _ask(state: LoopState, action: Any) -> tuple[str, str] | None:
    """Show the action and ask the person. None means that nothing was settled."""
    out(f"run:        {state.run_id} (agent {_safe(state.agent_id)})")
    out(f"action:     {action.action_id}, tool {_safe(action.tool)}")
    out(f"arguments:  {_safe(str(action.arguments))}")
    out("")
    out("Check the system that the tool changes. Do not guess.")
    try:
        # Control characters are removed: the name is kept in the audit log.
        name = sanitize_for_display(input("Your name: ")).strip()[:MAX_NAME_LENGTH]
        answer = input("Did the action happen? Type 'yes' or 'no': ").strip().lower()
        if answer not in ("yes", "no"):
            err("Nothing was settled: the answer must be 'yes' or 'no'.")
            return None
        said = "happened" if answer == "yes" else "did not happen"
        out(f"You said that the action {said}. This cannot be undone.")
        typed = input(f"To settle it, type the action id ({action.action_id}): ").strip()
    except (EOFError, KeyboardInterrupt):
        err("\nNothing was settled.")
        return None
    if typed != action.action_id:
        err("Nothing was settled.")
    elif not name:
        err("Nothing was settled: a name is required.")
    else:
        return name, answer
    return None


def _safe(text: str) -> str:
    return sanitize_for_display(text)
