"""A gateway in front of a scripted provider, for tests of the translating adapters."""

import asyncio
import inspect
import json
from collections.abc import Callable, Iterable
from typing import Any

import httpx

from sanvaya.config import load_settings
from sanvaya.gateway import create_app
from support import CLIENT_KEY, ENV, WriteConfig, client_key_entry

OTHER_CLIENT_KEY = "test-other-key-cccccccccccccccccccccccccccc"  # pragma: allowlist secret
QUESTION = {"role": "user", "content": "weather in Pune?"}
TOOL = {
    "type": "function",
    "function": {
        "name": "weather",
        "description": "Look up the weather",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


class MockedGateway:
    """One running application. Each provider call takes the next scripted answer."""

    def __init__(
        self,
        write_config: WriteConfig,
        kind: str,
        *,
        provider: dict[str, Any] | None = None,
        **config: Any,
    ) -> None:
        self.requests: list[httpx.Request] = []
        self.answers: list[httpx.Response] = []
        # What the provider does with a request. A test may replace it, also with a coroutine.
        self.respond: Callable[[httpx.Request], Any] = lambda _: self.answers.pop(0)
        keys = [
            client_key_entry(),
            {"name": "other", "team": "elsewhere", "secret": {"env": "OTHER_KEY"}},
        ]
        data = {
            "version": 0,
            "client_keys": keys,
            "providers": {
                "up": {"type": kind, "api_key": {"env": "OPENAI_API_KEY"}, **(provider or {})}
            },
            "routes": [
                {
                    "model": name,
                    "targets": [{"provider": "up", "model": f"{name}-upstream"}],
                    "retries": 0,  # one scripted answer for each request; see test_routing
                }
                for name in ("m", "m2")
            ],
            **config,
        }
        settings = load_settings(write_config(data), {**ENV, "OTHER_KEY": OTHER_CLIENT_KEY})
        self.app = create_app(settings, transport=lambda _: httpx.MockTransport(self._answer))

    async def _answer(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        result = self.respond(request)
        if inspect.isawaitable(result):
            result = await result
        response: httpx.Response = result
        return response

    def post(
        self, body: dict[str, Any], *, path: str = "/v1/chat/completions", key: str = CLIENT_KEY
    ) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
                headers = {"Authorization": f"Bearer {key}"}
                return await client.post(path, json=body, headers=headers)

        return asyncio.run(send())

    def chat(self, *messages: Any, **extra: Any) -> httpx.Response:
        return self.post({"model": "m", "messages": list(messages) or [QUESTION], **extra})

    def sent(self, index: int = -1) -> dict[str, Any]:
        body: dict[str, Any] = json.loads(self.requests[index].content)
        return body


def json_answer(body: Any) -> httpx.Response:
    return httpx.Response(200, json=body)


def sse_answer(events: Iterable[Any]) -> httpx.Response:
    content = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
    return httpx.Response(
        200, content=content.encode(), headers={"content-type": "text/event-stream"}
    )


def events_of(response: httpx.Response) -> list[Any]:
    assert response.status_code == 200, response.text
    data = [e.removeprefix("data: ") for e in response.text.strip().split("\n\n")]
    return [item if item == "[DONE]" else json.loads(item) for item in data]


def stream_failure(response: httpx.Response) -> dict[str, Any]:
    """The error of a failed stream: a response of its own, or an event after it started."""
    assert "[DONE]" not in response.text
    body = response.json() if response.status_code != 200 else events_of(response)[-1]
    error: dict[str, Any] = body["error"]
    return error


def error_of(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


def message_of(response: httpx.Response) -> dict[str, Any]:
    assert response.status_code == 200, response.text
    message: dict[str, Any] = response.json()["choices"][0]["message"]
    return message


def tool_result(call: dict[str, Any], content: Any = "31 C") -> dict[str, Any]:
    return {"role": "tool", "tool_call_id": call["id"], "content": content}
