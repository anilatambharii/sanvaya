"""A gateway running the refunds example agent, with a scripted model and a way to read back."""

import asyncio
import json
from pathlib import Path
from typing import Any

import httpx
import yaml
from jsonschema import Draft202012Validator
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from passports import SCHEMA
from sanvaya.audit import AuditChain
from sanvaya.config import load_settings
from sanvaya.gateway import create_app
from sanvaya.store import PassportRow, SqliteStore
from support import CLIENT_KEY, ENV, WriteConfig, client_key_entry

EXAMPLE = Path(__file__).parents[1] / "examples" / "agents" / "refunds"
OTHER_CLIENT_KEY = "test-other-key-cccccccccccccccccccccccccccc"  # pragma: allowlist secret
VALIDATOR = Draft202012Validator(SCHEMA)
GOAL = "Refund order A-1002 for what the customer is owed."


def tool_call(
    name: str, arguments: dict[str, Any], *, call_id: str = "call_1", text: str | None = None
) -> dict[str, Any]:
    """What a provider answers when the model asks for a tool. ``text`` is its explanation."""
    return {
        "id": "chatcmpl-tool",
        "model": "assistant-upstream",
        "choices": [
            {
                "index": 0,
                "message": {
                    "role": "assistant",
                    "content": text,
                    "tool_calls": [
                        {
                            "id": call_id,
                            "type": "function",
                            "function": {"name": name, "arguments": json.dumps(arguments)},
                        }
                    ],
                },
                "finish_reason": "tool_calls",
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 20},
    }


def say(text: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-say",
        "model": "assistant-upstream",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text},
                "finish_reason": "stop",
            }
        ],
        "usage": {"prompt_tokens": 50, "completion_tokens": 10},
    }


def lookup(order: str = "A-1002") -> dict[str, Any]:
    return tool_call("lookup_order", {"order_id": order}, call_id="call_lookup")


def refund(
    amount: float, *, refund_id: str = "r-1", order: str = "A-1002", text: str | None = None
) -> dict[str, Any]:
    arguments = {"order_id": order, "amount": amount, "refund_id": refund_id}
    return tool_call("issue_refund", arguments, call_id=f"call_{refund_id}", text=text)


def agent_config(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    """The shipped example configuration, with a scripted provider and a store in ``tmp_path``."""
    data: dict[str, Any] = yaml.safe_load((EXAMPLE / "sanvaya.yaml").read_text("utf-8"))
    data["providers"] = {"up": {"type": "openai", "api_key": {"env": "OPENAI_API_KEY"}}}
    data["routes"] = [
        {
            "model": "assistant",
            "targets": [{"provider": "up", "model": "assistant-upstream"}],
            "retries": 0,
        }
    ]
    data["store"] = {"sqlite_path": str(tmp_path / "agents.db")}
    agent = data["agents"][0]
    agent["tools"] = f"{EXAMPLE / 'tools.py'}:build_tools"
    agent["policy"]["pack"] = str(EXAMPLE / "policy")
    data["client_keys"] = [
        client_key_entry(agents=["refunds"]),
        {
            "name": "other",
            "team": "elsewhere",
            "secret": {"env": "OTHER_KEY"},
            "agents": ["refunds"],
        },
        {"name": "plain", "team": "platform", "secret": {"env": "PLAIN_KEY"}},
    ]
    data.update(changes)
    return data


class AgentGateway:
    """One application over the example agent. Each model call takes the next scripted answer."""

    def __init__(
        self,
        write_config: WriteConfig,
        tmp_path: Path,
        answers: list[Any],
        **config: Any,
    ) -> None:
        self.tmp_path = tmp_path
        self.answers = answers
        self.requests: list[dict[str, Any]] = []
        self.spans = InMemorySpanExporter()
        env = {**ENV, "OTHER_KEY": OTHER_CLIENT_KEY, "PLAIN_KEY": "test-plain-key-" + "d" * 30}
        self.config = agent_config(tmp_path, **config)
        self.settings = load_settings(write_config(self.config), env)
        self.app = create_app(
            self.settings,
            transport=lambda _: httpx.MockTransport(self._answer),
            span_exporter=self.spans,
        )
        self.closed = False
        # A test may set this, inside its event loop, to keep the model from answering.
        self.hold: asyncio.Event | None = None

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(json.loads(request.content))
        if self.hold is not None:
            await self.hold.wait()
        answer = self.answers.pop(0)
        return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    async def acall(
        self, method: str, path: str, body: Any = None, *, key: str | None = CLIENT_KEY
    ) -> httpx.Response:
        transport = httpx.ASGITransport(app=self.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
            headers = {} if key is None else {"Authorization": f"Bearer {key}"}
            return await client.request(method, path, json=body, headers=headers)

    def call(
        self, method: str, path: str, body: Any = None, *, key: str | None = CLIENT_KEY
    ) -> httpx.Response:
        return asyncio.run(self.acall(method, path, body, key=key))

    def start(self, goal: str = GOAL, **extra: Any) -> httpx.Response:
        key = extra.pop("key", CLIENT_KEY)
        return self.call(
            "POST", "/v1/agent-runs", {"agent": "refunds", "goal": goal, **extra}, key=key
        )

    def resume(self, run_id: str, *, key: str = CLIENT_KEY) -> httpx.Response:
        return self.call("POST", f"/v1/agent-runs/{run_id}/resume", {}, key=key)

    def get(self, run_id: str, *, key: str = CLIENT_KEY) -> httpx.Response:
        return self.call("GET", f"/v1/agent-runs/{run_id}", key=key)

    def close(self) -> None:
        """Run the shutdown of the application, which closes the files that runs continue from."""
        if self.closed:
            return
        self.closed = True

        async def shut_down() -> None:
            async with self.app.router.lifespan_context(self.app):
                pass

        asyncio.run(shut_down())

    # -------------------------------------------------------------------------- read back

    @property
    def database(self) -> Path:
        return self.tmp_path / "agents.db"

    @property
    def agents_dir(self) -> Path:
        return self.tmp_path / "agents.db.agents"

    @property
    def chain(self) -> AuditChain:
        return AuditChain(self.tmp_path / "agents.db.audit")

    def row(self, run_id: str, revision: int | None = None) -> PassportRow:
        found = SqliteStore(self.database).passport_get(run_id, revision)
        assert found is not None
        return found

    def passport(self, run_id: str, revision: int | None = None) -> dict[str, Any]:
        """A revision's Passport. It must fit the committed schema."""
        row = self.row(run_id, revision)
        body: dict[str, Any] = json.loads(row.body)
        VALIDATOR.validate(body)
        assert (body["header"]["status"], body["stopped"]["reason"]) == (
            row.status,
            row.stop_reason,
        )
        return body
