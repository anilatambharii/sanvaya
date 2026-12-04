"""Locate files that hold secrets, and keep them out of repositories."""

import os
import stat
from pathlib import Path


def resolve_path(value: str, base_dir: Path) -> Path:
    """Expand ``~`` and resolve a configured path relative to the configuration file."""
    path = Path(value).expanduser()
    return (path if path.is_absolute() else base_dir / path).resolve()


def is_inside_repository(path: Path) -> bool:
    """Return True if any parent directory is the root of a Git working tree."""
    return any((parent / ".git").exists() for parent in path.parents)


def is_readable_by_others(path: Path) -> bool:
    """Return True if group or other users can read the file. Not checked on Windows."""
    if os.name == "nt":
        return False
    return bool(path.stat().st_mode & (stat.S_IRGRP | stat.S_IROTH))


def owned_by_someone_else(path: Path) -> bool:
    """Return True if the file belongs to another user. Not checked on Windows."""
    getuid = getattr(os, "getuid", None)
    if getuid is None:  # Windows
        return False
    return bool(path.stat().st_uid != getuid())


def is_writable_by_others(path: Path) -> bool:
    """Return True if group or other users can change the file. Not checked on Windows."""
    if os.name == "nt":
        return False
    return bool(path.stat().st_mode & (stat.S_IWGRP | stat.S_IWOTH))
