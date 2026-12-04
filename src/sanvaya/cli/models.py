"""``sanvaya models check``: do the models in the configuration still exist at their providers?"""

import asyncio
import os
from collections.abc import Iterable
from pathlib import Path

from sanvaya.cli.output import err, out
from sanvaya.config import load_settings
from sanvaya.providers.catalog import Listing, list_all, strip_prefix


def run(config_path: Path, *, show_all: bool = False) -> int:
    settings = load_settings(config_path, os.environ)
    for warning in settings.warnings:
        err(f"warning: {warning}")
    wanted: dict[str, list[tuple[str, str]]] = {name: [] for name in settings.config.providers}
    for route in settings.config.routes:
        for target in route.targets:
            wanted[target.provider].append((route.model, target.model))
    out("Asking each provider for its list of models. This sends the provider key to it, as a")
    out("request does. Nothing else is sent.")
    listings = asyncio.run(list_all(settings))
    return _report(settings.config.providers, wanted, listings, show_all=show_all)


def _report(
    names: Iterable[str],
    wanted: dict[str, list[tuple[str, str]]],
    listings: dict[str, Listing],
    *,
    show_all: bool,
) -> int:
    trouble = False
    for name in names:
        listing = listings[name]
        out("")
        if listing.offered is None:
            trouble = True
            out(f"{name}: could not list its models: {listing.problem}")
            continue
        out(f"{name}: {len(listing.offered)} models offered")
        for alias, model in wanted[name]:
            found = strip_prefix(model) in listing.offered
            trouble = trouble or not found
            note = "" if found else "  (not in the provider's list)"
            out(f"  {'ok     ' if found else 'MISSING'}  {alias} -> {model}{note}")
        if show_all:
            for model in sorted(listing.offered):
                out(f"    offered: {model}")
    out("")
    if trouble:
        out("Some models could not be confirmed. A name that is an alias may be missing from a")
        out("list that holds only dated names, and a short list may leave a model out.")
        return 1
    out("Every model in the configuration is in its provider's list.")
    return 0
