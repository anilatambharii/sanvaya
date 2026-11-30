"""Generate the JSON Schema of the configuration file.

Run ``python -m sanvaya.config.schema`` from the repository root after changing the models.
The schema describes shape and types. Rules that span several fields are enforced only by
``sanvaya check``.
"""

import json
from pathlib import Path

from sanvaya._brand import PRODUCT_NAME
from sanvaya.config.models import Config

SCHEMA_PATH = Path("schemas") / "sanvaya_config.v0.json"


def render_schema() -> str:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        **Config.model_json_schema(),
        "title": f"{PRODUCT_NAME} configuration, version 0",
    }
    return json.dumps(schema, indent=2, sort_keys=True) + "\n"


if __name__ == "__main__":
    SCHEMA_PATH.parent.mkdir(exist_ok=True)
    SCHEMA_PATH.write_text(render_schema(), encoding="utf-8", newline="\n")
