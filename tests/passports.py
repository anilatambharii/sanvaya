"""A gateway that writes Passports, with a way to read them back."""

import json
from pathlib import Path
from typing import Any

import httpx
from jsonschema import Draft202012Validator

from mocked_gateway import MockedGateway
from sanvaya.audit import AuditChain
from sanvaya.passport import problems
from sanvaya.passport.schema import SCHEMA_PATH
from sanvaya.store import PassportRow, SqliteStore
from support import WriteConfig

SCHEMA = json.loads((Path(__file__).parents[1] / SCHEMA_PATH).read_text("utf-8"))
VALIDATOR = Draft202012Validator(SCHEMA)


def route(name: str, *models: str, **settings: Any) -> dict[str, Any]:
    targets = [{"provider": "up", "model": model} for model in models or (f"{name}-upstream",)]
    return {"model": name, "targets": targets, "retries": 0, **settings}


def completion(text: str = "Hello", **fields: Any) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "m-upstream",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10},
        **fields,
    }


class Recording:
    def __init__(
        self,
        write_config: WriteConfig,
        tmp_path: Path,
        *,
        kind: str = "openai",
        **config: Any,
    ) -> None:
        self.path = tmp_path / "gateway.db"
        self.chain = AuditChain(tmp_path / "gateway.db.audit")
        config.setdefault("routes", [route("m"), route("m2")])
        self.gateway = MockedGateway(
            write_config, kind, store={"sqlite_path": str(self.path)}, **config
        )

    def rows(self) -> list[PassportRow]:
        return SqliteStore(self.path).passport_list(1000)

    def passport(self, response: httpx.Response | None = None) -> dict[str, Any]:
        """The Passport of a response, or the only one. It must fit the committed schema."""
        if response is None:
            (row,) = self.rows()
        else:
            found = SqliteStore(self.path).passport_get(response.headers["x-sanvaya-run-id"])
            assert found is not None
            row = found
        body: dict[str, Any] = json.loads(row.body)
        VALIDATOR.validate(body)
        assert (body["header"]["status"], body["stopped"]["reason"]) == (
            row.status,
            row.stop_reason,
        )
        return body

    def problems(self) -> list[str]:
        (row,) = self.rows()
        return problems(row, self.chain)
