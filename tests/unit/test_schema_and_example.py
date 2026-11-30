"""The committed schema and example stay true to the code."""

import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from sanvaya._brand import SLUG
from sanvaya.config import load_config
from sanvaya.config.schema import SCHEMA_PATH, render_schema

ROOT = Path(__file__).parents[2]
EXAMPLE = ROOT / "examples" / f"{SLUG}.yaml"


def test_committed_schema_matches_the_models() -> None:
    committed = (ROOT / SCHEMA_PATH).read_text(encoding="utf-8")
    assert committed == render_schema(), "run: uv run python -m sanvaya.config.schema"


def test_example_is_valid() -> None:
    load_config(EXAMPLE)
    schema = json.loads(render_schema())
    Draft202012Validator.check_schema(schema)
    Draft202012Validator(schema).validate(yaml.safe_load(EXAMPLE.read_text(encoding="utf-8")))
