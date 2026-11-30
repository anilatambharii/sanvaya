"""Resolve secret references from the environment or a secrets file."""

from collections.abc import Mapping
from pathlib import Path

from pydantic import SecretStr

from sanvaya.config.errors import ConfigError
from sanvaya.config.loader import read_yaml
from sanvaya.config.models import SecretRef


def load_secrets_file(path: Path) -> dict[str, SecretStr]:
    """Read a YAML mapping of names to secret strings."""
    data = read_yaml(path, "secrets_file")
    if not isinstance(data, dict) or not all(
        isinstance(name, str) and isinstance(value, str) for name, value in data.items()
    ):
        raise ConfigError(["secrets_file: must be a mapping of names to text values"])
    return {name: SecretStr(value) for name, value in data.items()}


def resolve_secret(
    ref: SecretRef, env: Mapping[str, str], file_secrets: Mapping[str, SecretStr]
) -> SecretStr | None:
    """Return the secret, or None if it is missing or blank.

    Surrounding whitespace is refused rather than trimmed, so what is configured is what is used.
    """
    if ref.env is not None:
        raw = env.get(ref.env, "")
    else:
        found = file_secrets.get(ref.file_key or "")
        raw = found.get_secret_value() if found else ""
    if not raw or raw != raw.strip() or not raw.isascii() or not raw.isprintable():
        return None
    return SecretStr(raw)
