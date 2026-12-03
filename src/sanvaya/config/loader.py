"""Read YAML files without ever echoing their contents in errors."""

import difflib
import types
from collections.abc import Hashable, Sequence
from pathlib import Path
from typing import Any, Union, get_args

import yaml
from pydantic import BaseModel, ValidationError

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


def _models_in(annotation: Any) -> list[type[BaseModel]]:
    """Every model class named anywhere inside a type, such as ``list[Route] | None``."""
    if isinstance(annotation, type) and issubclass(annotation, BaseModel):
        return [annotation]
    origin = getattr(annotation, "__origin__", None)
    if origin is Union or isinstance(annotation, types.UnionType) or origin is not None:
        return [model for arg in get_args(annotation) for model in _models_in(arg)]
    return []


def _names_at(parent: Sequence[str | int]) -> list[str]:
    """The key names the configuration accepts where ``parent`` points."""
    current: list[type[BaseModel]] = [Config]
    for part in parent:
        if isinstance(part, int):
            continue
        found = [
            model
            for model_class in current
            if part in model_class.model_fields
            for model in _models_in(model_class.model_fields[part].annotation)
        ]
        if found:  # otherwise ``part`` is a name chosen by the user, such as a route name
            current = found
    return sorted({name for model in current for name in model.model_fields})


def _line_of(text: str, location: Sequence[str | int], *, key: bool) -> int | None:
    """The 1-based line of the value at ``location``, or of the key itself if ``key`` is set."""
    try:
        node = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError:
        return None
    reached: yaml.Node | None = node
    for index, part in enumerate(location):
        last = index == len(location) - 1
        if isinstance(reached, yaml.MappingNode):
            pair = next(
                ((k, v) for k, v in reached.value if getattr(k, "value", None) == part), None
            )
            if pair is None:
                break
            reached = pair[0] if (last and key) else pair[1]
        elif isinstance(reached, yaml.SequenceNode) and isinstance(part, int):
            if part >= len(reached.value):
                break
            reached = reached.value[part]
        else:
            break
    return None if reached is None else reached.start_mark.line + 1


def _describe(error: Any, text: str) -> str:
    """One problem, with its line and, for a misspelt key, the name that was probably meant."""
    location = list(error["loc"])
    message = error["msg"].removeprefix("Value error, ")
    notes = []
    extra = error["type"] == "extra_forbidden"
    if error["type"] == "missing":
        # The key is not in the file, so point at the section that lacks it, if there is one.
        line = _line_of(text, location[:-1], key=True) if len(location) > 1 else None
    else:
        line = _line_of(text, location, key=extra)
    if line is not None:
        notes.append(f"line {line}")
    if extra and location:
        close = difflib.get_close_matches(str(location[-1]), _names_at(location[:-1]), n=1)
        if close:
            notes.append(f"did you mean '{close[0]}'?")
    name = ".".join(str(part) for part in location) or "config"
    return f"{name}: {message}" + (f" ({'; '.join(notes)})" if notes else "")


def load_config(path: Path) -> Config:
    """Parse and validate a configuration file. Secrets are not read here."""
    data = read_yaml(path, "config")
    try:
        return Config.model_validate(data)
    except ValidationError as exc:
        errors = exc.errors(include_input=False, include_url=False, include_context=False)
        text = path.read_text(encoding="utf-8")
        # Only line numbers and the program's own field names are added, never a value.
        raise ConfigError([_describe(error, text) for error in errors]) from None
