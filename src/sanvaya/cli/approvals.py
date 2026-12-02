"""``approvals list``, ``approvals show``, ``approvals approve`` and ``approvals reject``.

An agent run that reaches an action its policy sends to a person waits. Only a person at a
terminal can decide it. ``approve`` and ``reject`` ask their questions there, and no flag,
environment variable or setting answers them. There is no way to decide over HTTP, so a caller
of the run API, which is what the agent acts for, cannot approve its own action.

Sanvaya does not know who is typing. The name is whatever they enter, and the name of the
operating system user is recorded beside it.
"""

import json
import sys
from pathlib import Path

from keelgate.approvals import (
    ApprovalError,
    ApprovalQueue,
    ApprovalRequest,
    ApprovalTier,
    Approver,
    SqliteApprovalStore,
    sanitize_for_display,
)
from keelgate.audit import AuditLog, SqliteAuditStore
from keelgate.loop import ActionStatus, SqliteCheckpointStore

from sanvaya.cli.expose import os_user
from sanvaya.cli.output import err, out
from sanvaya.config import load_config
from sanvaya.config.base import NO_TEAM
from sanvaya.config.settings import agents_dir_of, store_paths
from sanvaya.harness.runtime import APPROVALS, CHECKPOINTS

NOTE_PREFIX = "decided at a terminal by operating system user"
# Keelgate takes an approver id of up to this many characters.
MAX_NAME_LENGTH = 128


def run(action: str, config_path: Path, *, team: str | None, approval_id: str = "") -> int:
    config = load_config(config_path)
    base = config_path.resolve().parent
    directory = agents_dir_of(config, base)
    paths = store_paths(config, base)
    tenant = team or (NO_TEAM if not config.client_keys else None)
    problem = _problem(directory, paths, tenant)
    if problem is not None or directory is None or paths is None or tenant is None:
        err(f"error: {problem}")
        return 1
    store = SqliteApprovalStore(directory / APPROVALS)
    audit = AuditLog(SqliteAuditStore(paths[1]))
    try:
        queue = ApprovalQueue(store=store, audit=audit)
        if action == "list":
            return _list(queue, tenant)
        request = queue.get(tenant, approval_id)
        if action == "show":
            return _show(request, _run_of(directory, tenant, approval_id))
        return _decide(queue, request, tenant, approve=action == "approve")
    except ApprovalError as exc:
        err(f"error: {exc.code}: {sanitize_for_display(str(exc))}")
        return 1
    finally:
        audit.close()
        store.close()


def _problem(
    directory: Path | None, paths: tuple[Path, Path] | None, tenant: str | None
) -> str | None:
    if directory is None or paths is None:
        return "there are no agents in the configuration, so nothing waits for approval"
    if tenant is None:
        return "this server has client keys, so say whose runs with --team"
    # Reading must not create empty files that look like a record of nothing.
    if not (directory / APPROVALS).is_file():
        return f"no agent run has asked for approval yet: {directory}"
    return None


def _list(queue: ApprovalQueue, tenant: str) -> int:
    pending = queue.list_pending(tenant)
    if not pending:
        out("Nothing is waiting for approval.")
    for request in pending:
        expires = request.expires_at.isoformat(timespec="seconds")
        out(
            f"{request.request_id}  {request.tier.value:<16} tool={_safe(request.tool_name)} "
            f"agent={_safe(request.agent_id)} expires {expires}"
        )
    return 0


def _show(request: ApprovalRequest, run_id: str | None) -> int:
    evidence = request.evidence
    out(f"approval:   {request.request_id} ({request.status.value}, needs {request.tier.value})")
    out(f"agent:      {_safe(request.agent_id)}" + ("" if run_id is None else f", run {run_id}"))
    out(f"tool:       {_safe(request.tool_name)}")
    out(f"expires:    {request.expires_at.isoformat(timespec='seconds')}")
    # What follows came from the model, or from the arguments it chose. It is shown as text.
    out(f"arguments:  {_safe(json.dumps(evidence.args, sort_keys=True))}")
    out(f"rationale:  {_safe(evidence.rationale) or '-'}")
    reasons = _safe("; ".join(evidence.policy_reasons)) or "-"
    out(f"policy:     {reasons} ({_safe(evidence.policy_version)})")
    if evidence.verifier_flags:
        out(f"verifier:   {_safe('; '.join(evidence.verifier_flags))}")
    return 0


def _decide(queue: ApprovalQueue, request: ApprovalRequest, tenant: str, *, approve: bool) -> int:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        err("error: a person must run this command in an interactive terminal")
        return 1
    _show(request, None)
    out("")
    verb = "approve" if approve else "reject"
    try:
        # Control characters are removed: the name is kept in the audit log and the Passport.
        name = sanitize_for_display(input("Your name: ")).strip()[:MAX_NAME_LENGTH]
        if input(f"To {verb}, type the approval id: ").strip() != request.request_id:
            err("Nothing was decided.")
            return 1
        code = None
        if approve and request.tier is ApprovalTier.EXPLICIT_SIGNOFF:
            out(f"This action needs a signoff. Its code is {request.signoff_code}.")
            code = input("Type the code to sign off: ").strip()
    except (EOFError, KeyboardInterrupt):
        err("\nNothing was decided.")
        return 1
    if not name:
        err("Nothing was decided: a name is required.")
        return 1
    # Cleared for any tier: the person at the terminal is the operator, and for a signoff
    # they must also type the code, so that approving is never a blind click.
    approver = Approver(approver_id=name, tenant_id=tenant, max_tier=ApprovalTier.EXPLICIT_SIGNOFF)
    note = f"{NOTE_PREFIX} {os_user()}"
    if approve:
        queue.approve(tenant, request.request_id, approver, signoff_code=code, note=note)
    else:
        queue.reject(tenant, request.request_id, approver, note=note)
    out("Approved. The run can be resumed." if approve else "Rejected. The action will not run.")
    return 0


def _run_of(directory: Path, tenant: str, approval_id: str) -> str | None:
    """The run that is waiting for this approval, if its checkpoints can be read."""
    path = directory / CHECKPOINTS
    if not path.is_file():
        return None
    checkpoints = SqliteCheckpointStore(path)
    try:
        for run_id in checkpoints.runs(tenant):
            state = checkpoints.load(tenant, run_id)
            if state is not None and any(
                action.approval_id == approval_id
                and action.status is ActionStatus.AWAITING_APPROVAL
                for action in state.actions
            ):
                return run_id
    finally:
        checkpoints.close()
    return None


def _safe(text: str) -> str:
    return sanitize_for_display(text)
