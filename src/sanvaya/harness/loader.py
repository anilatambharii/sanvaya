"""Load the functions that an agent's settings name.

This runs code the operator wrote, with the permissions of this server. That is why the
settings file is part of the trusted base, and why nothing a caller sends ever reaches here.
"""

import hashlib
import importlib
import sys
import types
from collections.abc import Callable
from pathlib import Path
from typing import Any

from sanvaya.config.files import resolve_path


class LoadError(Exception):
    """An entry point could not be loaded. The message names it and says why, in short."""


def load_entry(spec: str, base_dir: Path) -> Callable[..., Any]:
    """Return the function that ``tools.py:build`` or ``package.module:build`` names.

    A path that ends in ``.py`` is read relative to the configuration file.
    """
    where, _, name = spec.rpartition(":")
    try:
        module = (
            _load_file(resolve_path(where, base_dir)) if where.endswith(".py") else _import(where)
        )
        entry = getattr(module, name)
    except LoadError:
        raise
    except Exception as exc:
        # The text of an error from operator code can be long. The kind is enough here.
        raise LoadError(f"{spec}: could not be loaded ({type(exc).__name__})") from exc
    if not callable(entry):
        raise LoadError(f"{spec}: is not a function")
    return entry  # type: ignore[no-any-return]


def _import(module: str) -> Any:
    return importlib.import_module(module)


def _load_file(path: Path) -> Any:
    if not path.is_file():
        raise LoadError(f"{path}: file not found")
    # A name from the path, so two files with the same name do not replace each other.
    name = f"sanvaya_agent_{hashlib.sha256(str(path).encode()).hexdigest()[:16]}"
    existing = sys.modules.get(name)
    if existing is not None:
        return existing
    module = types.ModuleType(name)
    module.__file__ = str(path)
    code = compile(path.read_text("utf-8"), str(path), "exec")
    # Registered first: Pydantic looks a model's module up by name to resolve its types.
    sys.modules[name] = module
    try:
        exec(code, module.__dict__)  # noqa: S102 - the operator's own code, as their settings say
    except BaseException:
        del sys.modules[name]
        raise
    return module
