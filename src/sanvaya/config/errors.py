"""Configuration errors."""

from collections.abc import Sequence


class ConfigError(Exception):
    """The configuration cannot be used. Messages never contain secret values."""

    def __init__(self, problems: Sequence[str]) -> None:
        self.problems = tuple(problems)
        super().__init__("; ".join(self.problems))
