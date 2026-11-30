"""Read YAML files without ever echoing their contents in errors."""

from collections.abc import Hashable
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from sanvaya.config.errors import ConfigError
from sanvaya.config.models import Config


class _UniqueKeyLoader(yaml.SafeLoader):
    """A safe loader that refuses duplicate keys instead of silently keeping the last one."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Hashable, Any]:
        seen: set[Hashable] = set()
        for key_node, _ in node.value:
            if key_node.tag == "tag:yaml.org,2002:merge":
                continue
            key = self.construct_object(key_node, deep=deep)
            if not isinstance(key, Hashable) or key in seen:
                raise yaml.constructor.ConstructorError(None, None, None, key_node.start_mark)
            seen.add(key)
        return super().construct_mapping(node, deep=deep)


def read_yaml(path: Path, label: str) -> Any:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError([f"{label}: file not found: {path}"]) from None
    except (OSError, UnicodeDecodeError):
        raise ConfigError([f"{label}: cannot read as UTF-8 text: {path}"]) from None
    try:
        return yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - a SafeLoader subclass
    except yaml.MarkedYAMLError as exc:
        # The parser's own message quotes the file, which may hold a pasted secret.
        mark = exc.problem_mark
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        raise ConfigError([f"{label}: invalid YAML or duplicate key{where}"]) from None
    except yaml.YAMLError:
        raise ConfigError([f"{label}: invalid YAML"]) from None


def load_config(path: Path) -> Config:
    """Parse and validate a configuration file. Secrets are not read here."""
    data = read_yaml(path, "config")
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        raise ConfigError(
            [
                f"{'.'.join(str(part) for part in error['loc']) or 'config'}: "
                f"{error['msg'].removeprefix('Value error, ')}"
                for error in errors
            ]
        ) from None
