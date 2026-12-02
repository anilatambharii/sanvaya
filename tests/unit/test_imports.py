"""Each part of the package can be imported first, so that no import depends on another's order."""

import subprocess
import sys
from pathlib import Path

import pytest

SOURCE = Path(__file__).parents[2] / "src" / "sanvaya"
PACKAGES = sorted(
    f"sanvaya.{path.name}"
    for path in SOURCE.iterdir()
    if path.is_dir() and (path / "__init__.py").is_file()
)
MODULES = sorted(
    f"sanvaya.{path.stem}"
    for path in SOURCE.glob("*.py")
    if path.stem not in ("__init__", "__main__")
)


@pytest.mark.parametrize("name", [*PACKAGES, *MODULES])
def test_it_can_be_imported_first(name: str) -> None:
    # A new interpreter, so that an earlier import cannot hide a circular one.
    done = subprocess.run(
        [sys.executable, "-I", "-c", f"import {name}"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0, done.stderr[-2000:]


def test_the_command_starts() -> None:
    done = subprocess.run(
        [sys.executable, "-I", "-m", "sanvaya", "--version"],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert done.returncode == 0 and done.stdout.startswith("sanvaya "), done.stderr[-2000:]
