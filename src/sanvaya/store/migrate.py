"""The numbered SQL files that build the database, and which of them are still to run."""

from collections.abc import Collection
from dataclasses import dataclass
from importlib import resources

from sanvaya.store.base import StoreError


@dataclass(frozen=True)
class Migration:
    version: int
    statements: tuple[str, ...]


def statements_of(script: str) -> tuple[str, ...]:
    """Split a script. A semicolon always ends a statement, so none may be inside one."""
    code = "\n".join(line for line in script.splitlines() if not line.lstrip().startswith("--"))
    return tuple(part.strip() for part in code.split(";") if part.strip())


def load_migrations() -> tuple[Migration, ...]:
    folder = resources.files("sanvaya.store") / "migrations"
    found = sorted(
        (
            Migration(int(file.name.partition("_")[0]), statements_of(file.read_text("utf-8")))
            for file in folder.iterdir()
            if file.name.endswith(".sql")
        ),
        key=lambda migration: migration.version,
    )
    return tuple(found)


def pending(applied: Collection[int], known: tuple[Migration, ...]) -> tuple[Migration, ...]:
    if set(applied) - {migration.version for migration in known}:
        # An older program would not understand what a newer one wrote.
        raise StoreError("the database was written by a newer version; upgrade to open it")
    return tuple(migration for migration in known if migration.version not in applied)
