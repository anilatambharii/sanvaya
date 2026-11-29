"""The command line: ``up`` and ``check``."""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from sanvaya import __version__
from sanvaya._brand import DEFAULT_CONFIG_FILENAME, PRODUCT_NAME, SLUG
from sanvaya.config import ConfigError, Settings, load_settings
from sanvaya.gateway import base_url, build_server


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog=SLUG, description=f"{PRODUCT_NAME} command line.")
    parser.add_argument("--version", action="version", version=f"{SLUG} {__version__}")
    commands = parser.add_subparsers(dest="command", required=True)
    for name, help_text in (
        ("up", "start the server"),
        ("check", "validate the configuration and secrets without printing them"),
    ):
        command = commands.add_parser(name, help=help_text, description=help_text)
        command.add_argument(
            "--config",
            type=Path,
            default=Path(DEFAULT_CONFIG_FILENAME),
            help="path to the configuration file (default: %(default)s)",
        )
    return parser


def _out(line: str) -> None:
    sys.stdout.write(f"{line}\n")


def _err(line: str) -> None:
    sys.stderr.write(f"{line}\n")


def _report(settings: Settings) -> None:
    config = settings.config
    _out(f"listen:      {base_url(settings)} (tls: {config.server.tls.mode.value})")
    for name, provider in config.providers.items():
        key = "found" if name in settings.provider_keys else "none configured"
        _out(f"provider:    {name} ({provider.type.value}), key: {key}")
    for route in config.routes:
        _out(f"route:       {route.model}")
    _out(f"client keys: {len(settings.client_keys)}")
    _out("OK. Keys were not sent to any provider, so this does not show that they work.")


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        settings = load_settings(args.config, os.environ)
    except ConfigError as exc:
        for problem in exc.problems:
            _err(f"error: {problem}")
        return 1
    for warning in settings.warnings:
        _err(f"warning: {warning}")
    if args.command == "check":
        _report(settings)
        return 0
    _err(f"{PRODUCT_NAME} {__version__} (alpha) listening on {base_url(settings)}")
    server = build_server(settings)
    server.run()
    return 0 if server.started else 1
