"""``expose approve``, ``expose status`` and ``expose revoke``.

``approve`` asks its questions in a terminal. No flag, environment variable or configuration
setting answers them or skips them.
"""

import getpass
import re
import sys
from datetime import timedelta
from pathlib import Path

from sanvaya.audit import AuditChain
from sanvaya.cli.output import err, out
from sanvaya.config import ConfigError, Settings, load_config
from sanvaya.config.settings import store_paths
from sanvaya.exposure import (
    APPROVED,
    MAX_LIFETIME,
    MAX_STATEMENT_LENGTH,
    NOT_SAVED,
    REVOKED,
    Approval,
    ApprovalStore,
    ExposureError,
    Surface,
    listen_address,
    needs_approval,
    new_approval,
    record_in_chain,
    surface_of,
    utc_now,
)
from sanvaya.store import StoreError

LOCAL_ONLY = "This configuration only listens on this machine. No approval is needed."
_DURATION = re.compile(r"([1-9]\d{0,3})([hd])")


def os_user() -> str:
    try:
        return getpass.getuser()
    except (OSError, KeyError):  # no user name in the environment or the password database
        return "unknown"


def parse_lifetime(text: str) -> timedelta | None:
    """Read ``8h`` or ``30d``. Return None if it is not understood or is too long."""
    match = _DURATION.fullmatch(text.strip())
    if match is None:
        return None
    amount = int(match[1])
    lifetime = timedelta(hours=amount) if match[2] == "h" else timedelta(days=amount)
    return lifetime if lifetime <= MAX_LIFETIME else None


def describe_exposure(settings: Settings, store: ApprovalStore) -> str:
    """One line that says whether the server may run as configured."""
    if not needs_approval(settings):
        return "this machine only"
    verdict = store.check(surface_of(settings), utc_now())
    if verdict.approval is None or verdict.problem is not None:
        return f"NOT approved ({verdict.problem}); 'up' will refuse to start"
    approval = verdict.approval
    return (
        f"approved by {approval.approved_by} until {approval.expires_at.isoformat()} "
        f"(id {approval.approval_id})"
    )


def status(settings: Settings, store: ApprovalStore) -> int:
    """Exit with 0 if the server may start as configured, and with 1 if not."""
    if not needs_approval(settings):
        out(LOCAL_ONLY)
        return 0
    out(f"exposure: {describe_exposure(settings, store)}")
    return 0 if store.check(surface_of(settings), utc_now()).problem is None else 1


def revoke(store: ApprovalStore, config_path: Path) -> int:
    approval = store.current()
    if not store.revoke(os_user()):
        out("There was no approval to revoke.")
        return 0
    out("Revoked. A running server that used this approval stops within a few seconds.")
    _chain_revocation(config_path, approval)
    return 0


def _chain_revocation(config_path: Path, approval: Approval | None) -> None:
    """Done after revoking, which must work even when the configuration is broken."""
    try:
        paths = store_paths(load_config(config_path), config_path.resolve().parent)
        if paths is not None:
            record_in_chain(AuditChain(paths[1]), REVOKED, approval, by=os_user())
    except (ConfigError, StoreError) as exc:
        err(f"warning: the revocation is not in the audit chain ({type(exc).__name__})")


def approve(settings: Settings, store: ApprovalStore) -> int:
    if not needs_approval(settings):
        out(LOCAL_ONLY)
        return 0
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        err("error: a person must run this command in an interactive terminal")
        return 1
    surface = surface_of(settings)
    _show(surface)
    try:
        chain = None if settings.audit_path is None else AuditChain(settings.audit_path)
        return _ask_and_save(surface, store, chain)
    except (EOFError, KeyboardInterrupt):
        err("\nNot approved.")
        return 1


def plain(text: str) -> str:
    """Show a name from the configuration without letting its control characters act.

    A route name may hold any non-space character, including an escape that a terminal obeys. An
    approver must see what the file says, not what a terminal makes of it.
    """
    return "".join(ch if ch.isprintable() else f"\\x{ord(ch):02x}" for ch in text)


def _show(surface: Surface) -> None:
    out("You are about to allow this server to be reached beyond this machine.")
    out("")
    out(plain(f"  machine:     {surface.machine}"))
    out(f"  listens on:  {listen_address(surface.host, surface.port)}")
    out(f"  tls mode:    {surface.tls_mode}")
    if surface.certificate_sha256 is not None:
        out(f"  certificate: SHA-256 {surface.certificate_sha256}")
    for key in surface.client_keys:
        out(plain(f"  client key:  {key.name} (team {key.team}), routes: {', '.join(key.routes)}"))
        if key.agents:
            out(plain(f"               may run agents: {', '.join(key.agents)}"))
    for agent in surface.agents:
        verifier = (
            "" if agent.verifier_route is None else f", verifier route {agent.verifier_route}"
        )
        out(plain(f"  agent:       {agent.name}, route {agent.route}{verifier}"))
        out(plain(f"               may be granted: {', '.join(agent.capabilities)}"))
    out("")
    out("  This approval also covers the settings of every provider, route and agent, the")
    out("  request size limit, and the store, prices, budgets, Passport mode and telemetry,")
    out("  so a change to any of them needs a new approval:")
    out(f"    providers {surface.providers_sha256[:12]}, routes {surface.routes_sha256[:12]},")
    out(f"    limits {surface.server_limits_sha256[:12]}, other {surface.settings_sha256[:12]}")
    out("  It does not cover a key's secret value, the code that an agent's tools run, or the")
    out("  text of a policy file.")
    out("")
    _warn_about_mode(surface)
    out("Sanvaya cannot tell whether this address can be reached from the internet, and it")
    out("does not see firewalls, tunnels, port forwards or proxies. Check them yourself.")
    out("")


def _warn_about_mode(surface: Surface) -> None:
    if surface.tls_mode == "builtin":
        out("Warning: this server limits connections (in all and for each address), how long a")
        out("request takes to arrive and a client that stops reading. Many addresses together,")
        out("or a slow reader, can still tie up some of it (threat model, T12). Put limits in")
        out("front of it if others can reach it.")
        out("")
    elif surface.tls_mode == "proxy":
        out("Warning: in proxy mode Sanvaya speaks plain HTTP and trusts the proxy you run in")
        out("front of it to add HTTPS. This approval does not cover that proxy, and Sanvaya")
        out("cannot limit connections for each address behind it (threat model, T1, T2, T12).")
        out("")


def _ask_and_save(surface: Surface, store: ApprovalStore, chain: AuditChain | None) -> int:
    approved_by = input("Your name: ").strip()
    reason = input("Reason: ").strip()
    duration = input(f"Valid for (such as 8h or 30d, at most {MAX_LIFETIME.days}d): ")
    lifetime = parse_lifetime(duration)
    if not (approved_by and reason and lifetime):
        err("Not approved: a name, a reason and a valid duration are all required.")
        return 1
    expected = listen_address(surface.host, surface.port)
    if input(f"To approve, type the listen address ({expected}): ").strip() != expected:
        err("Not approved.")
        return 1
    approval = new_approval(
        surface,
        approved_by=approved_by[:MAX_STATEMENT_LENGTH],
        os_user=os_user(),
        reason=reason[:MAX_STATEMENT_LENGTH],
        now=utc_now(),
        lifetime=lifetime,
    )
    if not _save(approval, store, chain):
        return 1
    out(f"Approved until {approval.expires_at.isoformat()} (id {approval.approval_id}).")
    return 0


def _save(approval: Approval, store: ApprovalStore, chain: AuditChain | None) -> bool:
    if chain is not None:
        try:
            # First, as with the exposure log: what cannot be recorded is not granted.
            record_in_chain(chain, APPROVED, approval, by=approval.approved_by)
        except StoreError as exc:
            err(f"Not approved: the audit chain cannot be written: {exc}")
            return False
    try:
        store.save(approval)
    except ExposureError:
        if chain is not None:
            try:
                record_in_chain(chain, NOT_SAVED, approval, by=approval.approved_by)
            except StoreError as exc:
                err(f"warning: the audit chain shows an approval that was not saved: {exc}")
        raise
    return True
