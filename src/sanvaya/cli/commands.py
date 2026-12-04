"""The command line: ``up``, ``check``, ``expose``, ``passport`` and the commands for agent runs."""

import argparse
import os
from collections.abc import Sequence
from pathlib import Path

from sanvaya import __version__
from sanvaya._brand import DEFAULT_CONFIG_FILENAME, PRODUCT_NAME, SLUG
from sanvaya.cli import approvals as agent_approvals
from sanvaya.cli import expose, models, passport
from sanvaya.cli import reconcile as agent_reconcile
from sanvaya.cli.output import err, out
from sanvaya.config import ConfigError, Settings, load_settings
from sanvaya.exposure import (
    SERVER_STARTED,
    ApprovalStore,
    ExposureError,
    record_in_chain,
)
from sanvaya.gateway import base_url, build_server
from sanvaya.harness import LoadError, load_agent
from sanvaya.store import StoreError

_EXPOSE_ACTIONS = (
    ("approve", "approve access from beyond this machine (asks you in a terminal)"),
    ("status", "show whether this configuration is approved"),
    ("revoke", "withdraw the approval"),
)


_MAX_LISTED = 10_000
_PASSPORT_ACTIONS = (
    ("list", "list the most recent Agent Passports"),
    ("show", "print one Agent Passport"),
    ("verify", "check one Agent Passport against the audit chain"),
    ("replay", "replay a finished agent run from its checkpoints"),
)
_APPROVAL_ACTIONS = (
    ("list", "list what is waiting for a person to decide"),
    ("show", "show one request and what the agent asked for"),
    ("approve", "approve a request (asks you in a terminal)"),
    ("reject", "reject a request (asks you in a terminal)"),
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=SLUG, description=f"{PRODUCT_NAME} command line.")
    parser.add_argument("--version", action="version", version=f"{SLUG} {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("up", "start the server"),
        ("check", "validate the configuration and secrets without printing them"),
    ):
        _add_config_option(commands.add_parser(name, help=help_text, description=help_text))
    help_text = "manage approval for access from beyond this machine"
    exposure = commands.add_parser("expose", help=help_text, description=help_text)
    actions = exposure.add_subparsers(dest="action", required=True)
    for name, help_text in _EXPOSE_ACTIONS:
        _add_config_option(actions.add_parser(name, help=help_text, description=help_text))
    _add_models_commands(commands)
    _add_passport_commands(commands)
    _add_approval_commands(commands)
    _add_reconcile_commands(commands)
    return parser


def _add_approval_commands(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    help_text = "decide what agent runs are waiting for"
    command = commands.add_parser("approvals", help=help_text, description=help_text)
    actions = command.add_subparsers(dest="action", required=True)
    for name, help_text in _APPROVAL_ACTIONS:
        action = actions.add_parser(name, help=help_text, description=help_text)
        _add_config_option(action)
        action.add_argument(
            "--team", help="whose runs, if the server has client keys (default: no team)"
        )
        if name != "list":
            action.add_argument("approval_id", help="the approval id, from 'approvals list'")


def _add_reconcile_commands(
    commands: "argparse._SubParsersAction[argparse.ArgumentParser]",
) -> None:
    help_text = "say whether an action of a run happened, when that is not known"
    command = commands.add_parser("reconcile", help=help_text, description=help_text)
    actions = command.add_subparsers(dest="action", required=True)
    for name, help_text in (
        ("list", "list the actions that wait to be settled"),
        ("settle", "say whether one action happened (at a terminal, by a person)"),
    ):
        action = actions.add_parser(name, help=help_text, description=help_text)
        _add_config_option(action)
        action.add_argument(
            "--team", help="whose runs, if the server has client keys (default: no team)"
        )
        if name == "settle":
            action.add_argument("run_id", help="the run id")
            action.add_argument("action_id", help="the action id, from 'reconcile list'")


def _add_models_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    help_text = "check the models in the configuration against what each provider offers"
    command = commands.add_parser("models", help=help_text, description=help_text)
    actions = command.add_subparsers(dest="action", required=True)
    action = actions.add_parser(
        "check",
        help="ask each provider for its models (sends the provider key to it)",
        description="Ask each provider which models it offers, and say which configured "
        "models are not among them. This contacts the providers; 'check' does not.",
    )
    _add_config_option(action)
    action.add_argument("--all", action="store_true", help="also list every model offered")


def _add_passport_commands(commands: "argparse._SubParsersAction[argparse.ArgumentParser]") -> None:
    help_text = "read Agent Passports"
    command = commands.add_parser("passport", help=help_text, description=help_text)
    actions = command.add_subparsers(dest="action", required=True)
    for name, help_text in _PASSPORT_ACTIONS:
        action = actions.add_parser(name, help=help_text, description=help_text)
        _add_config_option(action)
        if name == "list":
            action.add_argument(
                "--limit",
                type=_positive,
                default=20,
                help="how many to list (default: %(default)s)",
            )
        else:
            action.add_argument("run_id", help="the run id, from 'passport list'")
        if name in ("show", "verify"):
            action.add_argument(
                "--revision",
                type=_positive,
                help="which revision of a resumed run (default: the newest)",
            )


def _positive(text: str) -> int:
    if not text.isdigit() or not 0 < int(text) <= _MAX_LISTED:
        raise argparse.ArgumentTypeError(f"must be a number from 1 to {_MAX_LISTED}")
    return int(text)


def _add_config_option(command: argparse.ArgumentParser) -> None:
    command.add_argument(
        "--config",
        type=Path,
        default=Path(DEFAULT_CONFIG_FILENAME),
        help="path to the configuration file (default: %(default)s)",
    )


def _report(settings: Settings, approvals: ApprovalStore) -> None:
    config = settings.config
    out(f"listen:      {base_url(settings)} (tls: {config.server.tls.mode.value})")
    out(f"exposure:    {expose.describe_exposure(settings, approvals)}")
    for name, provider in config.providers.items():
        key = "found" if name in settings.provider_keys else "none configured"
        out(f"provider:    {name} ({provider.type.value}), key: {key}")
    for route in config.routes:
        targets = " then ".join(f"{t.provider}/{t.model}" for t in route.targets)
        cache = "" if route.cache is None else f", cache: {route.cache.ttl_seconds}s"
        out(f"route:       {route.model} -> {targets} (retries: {route.retries}{cache})")
    for agent in config.agents:
        # Loading the agent runs the code that its settings name.
        parts = load_agent(agent, settings.base_dir)
        tools = ", ".join(f"{t.name} ({t.side_effect})" for t in parts.tools_allowed())
        out(f"agent:       {agent.name} -> route {agent.route}, tools: {tools}")
        policy = parts.policy_used()[0]
        out(f"             policy {policy.engine} {policy.version[:19]}, paper and simulation only")
    if settings.store_path is not None:
        out(f"store:       sqlite {settings.store_path} (not opened by this check)")
        out(f"audit log:   {settings.audit_path}")
    if settings.store_path is None:
        out("passports:   off (they need a store)")
    else:
        kept = "redacted" if config.passports is None else config.passports.content.value
        out(f"passports:   one for each request, content: {kept}")
    if config.telemetry is None:
        out("traces:      off (nothing is sent)")
    else:
        out(f"traces:      sent to {config.telemetry.traces_url}")
    for budget in config.budgets:
        kind, value = budget.scope
        out(
            f"budget:      {budget.name}: {budget.mode.value} limit {budget.limit_usd} USD "
            f"per {budget.period.value} for {kind.value} {value}"
        )
    out(f"client keys: {len(settings.client_keys)}")
    out("OK. Keys were not sent to any provider, so this does not show that they work.")


def _up(settings: Settings, approvals: ApprovalStore) -> int:
    try:
        server = build_server(settings, approvals)
        if server.exposure is not None:
            approvals.record("server_started", server.exposure.approval)
            if server.chain is not None:
                record_in_chain(server.chain, SERVER_STARTED, server.exposure.approval)
    except (ExposureError, OSError) as exc:
        err(f"error: not approved to be reached beyond this machine: {exc}")
        err(f"A person can approve it with: {SLUG} expose approve --config <your file>")
        return 1
    except StoreError as exc:
        err(f"error: store: {exc}")
        return 1
    except LoadError as exc:
        err(f"error: agents: {exc}")
        return 1
    err(f"{PRODUCT_NAME} {__version__} (alpha) listening on {base_url(settings)}")
    try:
        server.run()
    except KeyboardInterrupt:
        # Uvicorn finishes its own shutdown, then re-raises the interrupt. A person who
        # pressed Ctrl+C asked for this, so it is not an error and needs no traceback.
        err(f"{PRODUCT_NAME} stopped.")
        return 0
    if server.stop_reason is not None:
        err(f"error: stopped: {server.stop_reason}")
        return 1
    return 0 if server.started else 1


def _run(args: argparse.Namespace) -> int:
    approvals = ApprovalStore.from_environment(os.environ, args.config)
    if args.command == "expose" and args.action == "revoke":
        # Works even when the configuration is broken.
        return expose.revoke(approvals, args.config)
    if args.command == "passport":
        return passport.run(
            args.action,
            args.config,
            run_id=getattr(args, "run_id", ""),
            limit=getattr(args, "limit", 20),
            revision=getattr(args, "revision", None),
        )
    handled = _agent_command(args)
    if handled is not None:
        return handled
    settings = load_settings(args.config, os.environ)
    for warning in settings.warnings:
        err(f"warning: {warning}")
    if args.command == "check":
        _report(settings, approvals)
        return 0
    if args.command == "expose":
        action = expose.approve if args.action == "approve" else expose.status
        return action(settings, approvals)
    return _up(settings, approvals)


def _agent_command(args: argparse.Namespace) -> int | None:
    """Run a command that works on the files of agent runs, or return None if it is not one."""
    if args.command == "models":
        return models.run(args.config, show_all=args.all)
    if args.command == "reconcile":
        return agent_reconcile.run(
            args.action,
            args.config,
            team=args.team,
            run_id=getattr(args, "run_id", ""),
            action_id=getattr(args, "action_id", ""),
        )
    if args.command == "approvals":
        return agent_approvals.run(
            args.action,
            args.config,
            team=args.team,
            approval_id=getattr(args, "approval_id", ""),
        )
    return None


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        return _run(args)
    except ConfigError as exc:
        for problem in exc.problems:
            err(f"error: {problem}")
    except ExposureError as exc:
        err(f"error: {exc}")
    except LoadError as exc:
        err(f"error: agents: {exc}")
    return 1
