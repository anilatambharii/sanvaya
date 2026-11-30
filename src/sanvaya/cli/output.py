"""Write lines for the person at the command line."""

import sys


def out(line: str) -> None:
    sys.stdout.write(f"{line}\n")


def err(line: str) -> None:
    sys.stderr.write(f"{line}\n")
