"""``/v1/chat/completions`` and ``/v1/embeddings``."""

import json
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from sanvaya.config.settings import ClientKey, Settings
from sanvaya.gateway.body import (
    RequestError,
    require_input,
    require_messages,
    require_model,
    wants_stream,
)
from sanvaya.gateway.errors import error_body
from sanvaya.providers import Provider, ProviderError, ToolStateStore, TurnMemory

if TYPE_CHECKING:
    from sanvaya.config.models import RouteConfig


@dataclass(frozen=True)
class Target:
    provider: Provider
    model: str
    memory: TurnMemory


class Inference:
    """Send a client's request to the provider behind the route it names."""

    def __init__(
        self, settings: Settings, providers: Mapping[str, Provider], tool_state: ToolStateStore
    ) -> None:
        self._routes: Mapping[str, RouteConfig] = {r.model: r for r in settings.config.routes}
        self._providers = providers
        self._tool_state = tool_state

    def target(self, body: dict[str, Any], key: ClientKey | None) -> Target:
        model = require_model(body)
        route = self._routes.get(model)
        # A route the key may not use looks the same as one that does not exist.
        if route is None or (
            key is not None and key.routes is not None and model not in key.routes
        ):
            raise RequestError(404, "No such model for this key.", code="model_not_found")
        # Fallback to further targets arrives with routing (milestone M3).
        first = route.targets[0]
        memory = TurnMemory(
            self._tool_state, None if key is None else key.team, first.provider, first.model
        )
        return Target(self._providers[first.provider], first.model, memory)

    async def chat(self, body: dict[str, Any], key: ClientKey | None) -> Response:
        require_messages(body)
        stream = wants_stream(body)
        target = self.target(body, key)
        if not stream:
            return JSONResponse(await target.provider.chat(body, target.model, target.memory))
        return await _stream(target.provider.chat_stream(body, target.model, target.memory))

    async def embeddings(self, body: dict[str, Any], key: ClientKey | None) -> Response:
        require_input(body)
        target = self.target(body, key)
        return JSONResponse(await target.provider.embeddings(body, target.model))


async def _stream(opened: AbstractAsyncContextManager[AsyncIterator[str]]) -> StreamingResponse:
    # Entered before the response starts, so a refusal is still an ordinary error response.
    events = await opened.__aenter__()
    closed = False

    async def close() -> None:
        nonlocal closed
        if not closed:
            closed = True
            await opened.__aexit__(None, None, None)

    async def relay() -> AsyncIterator[bytes]:
        try:
            async for data in events:
                yield _event(data)
        except ProviderError as exc:
            # Headers are already sent. An error event is how OpenAI clients learn of this,
            # and leaving out [DONE] keeps a cut-off answer from looking complete.
            yield _event(json.dumps(error_body(exc.message, exc.error_type, exc.code)))
        finally:
            await close()

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
        # Also closes the upstream connection if the body is never read.
        background=BackgroundTask(close),
    )


def _event(data: str) -> bytes:
    lines = "".join(f"data: {line}\n" for line in data.split("\n"))
    return f"{lines}\n".encode()
