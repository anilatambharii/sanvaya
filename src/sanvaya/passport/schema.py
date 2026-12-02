"""Generate the JSON Schema of the Agent Passport.

Run ``python -m sanvaya.passport.schema`` from the repository root after changing the models.
"""

import json
from pathlib import Path

from sanvaya._brand import PRODUCT_NAME
from sanvaya.passport.models import Passport

SCHEMA_PATH = Path("schemas") / "agent_passport.v0.json"


def render_schema() -> str:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **Passport.model_json_schema(),
        "title": f"{PRODUCT_NAME} Agent Passport, version 0",
    }
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SCHEMA_PATH.parent.mkdir(exist_ok=True)
    SCHEMA_PATH.write_text(render_schema(), encoding="utf-8", newline="\n")
