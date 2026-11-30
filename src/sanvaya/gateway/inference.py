"""``/v1/chat/completions`` and ``/v1/embeddings``."""

import json
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse, Response, StreamingResponse
from starlette.background import BackgroundTask

from sanvaya.config.models import ProviderType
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
from sanvaya.routing import (
    Limits,
    OpenStream,
    Pinned,
    Pins,
    Router,
    StreamPins,
    Target,
    open_stream,
    pin_answer,
)

if TYPE_CHECKING:
    from sanvaya.config.models import RouteConfig

# Adapters for these keep model data between the steps of a tool conversation.
_KEEPS_TOOL_DATA = frozenset({ProviderType.ANTHROPIC, ProviderType.GEMINI})

Abandoned = Callable[[], Awaitable[bool]]


class Inference:
    """Send a client's request to the providers behind the route it names."""

    def __init__(
        self,
        settings: Settings,
        providers: Mapping[str, Provider],
        tool_state: ToolStateStore,
        router: Router,
    ) -> None:
        self._routes: Mapping[str, RouteConfig] = {r.model: r for r in settings.config.routes}
        self._types = {name: p.type for name, p in settings.config.providers.items()}
        self._providers = providers
        self._tool_state = tool_state
        self._router = router

    def _route(self, body: dict[str, Any], key: ClientKey | None) -> "RouteConfig":
        model = require_model(body)
        route = self._routes.get(model)
        # A route the key may not use looks the same as one that does not exist.
        if route is None or (
            key is not None and key.routes is not None and model not in key.routes
        ):
            raise RequestError(404, "No such model for this key.", code="model_not_found")
        return route

    def _targets(self, route: "RouteConfig", team: str | None) -> list[Target]:
        return [
            Target(
                provider_name=target.provider,
                provider=self._providers[target.provider],
                model=target.model,
                memory=TurnMemory(self._tool_state, team, target.provider, target.model),
            )
            for target in route.targets
        ]

    def _pinned_first(self, targets: list[Target], pinned: Pinned | None) -> list[Target]:
        """Send the next step of a tool conversation where the conversation is."""
        held = [t for t in targets if (t.provider_name, t.model) == pinned]
        if not held:
            return targets
        # Another provider would accept the conversation and answer as a different model,
        # without the data this one kept. So there is no fallback away from it.
        if self._types[held[0].provider_name] in _KEEPS_TOOL_DATA:
            return held
        return held + [t for t in targets if t is not held[0]]

    async def chat(
        self, body: dict[str, Any], key: ClientKey | None, abandoned: Abandoned
    ) -> Response:
        require_messages(body)
        stream = wants_stream(body)
        route = self._route(body, key)
        team = None if key is None else key.team
        targets = self._targets(route, team)
        pins = None
        if len(targets) > 1:
            pins = Pins(self._tool_state, team, route.model)
            targets = self._pinned_first(targets, pins.find(body["messages"]))
        if not stream:
            answer = await self._router.run(
                route.model,
                targets,
                _limits(route),
                lambda t: t.provider.chat(body, t.model, t.memory),
                abandoned,
            )
            if pins is not None:
                pin_answer(pins, _pin(answer.target), answer.value)
            return JSONResponse(answer.value)
        opened = await self._router.run(
            route.model,
            targets,
            _limits(route),
            lambda t: open_stream(t.provider.chat_stream(body, t.model, t.memory)),
            abandoned,
        )
        observer = None if pins is None else StreamPins(pins, _pin(opened.target))
        return _relayed(opened.value, observer)

    async def embeddings(
        self, body: dict[str, Any], key: ClientKey | None, abandoned: Abandoned
    ) -> Response:
        require_input(body)
        route = self._route(body, key)
        targets = self._targets(route, None if key is None else key.team)
        # Vectors from different models cannot be compared. Mixing them would spoil an
        # index without any error, so only the same model may stand in.
        same_model = [t for t in targets if t.model == targets[0].model]
        answer = await self._router.run(
            route.model,
            same_model,
            _limits(route),
            lambda t: t.provider.embeddings(body, t.model),
            abandoned,
        )
        return JSONResponse(answer.value)


def _limits(route: "RouteConfig") -> Limits:
    return Limits(route.retries, route.timeout_seconds, route.total_timeout_seconds)


def _pin(target: Target) -> Pinned:
    return target.provider_name, target.model


def _relayed(stream: OpenStream, observer: StreamPins | None) -> StreamingResponse:
    async def relay() -> AsyncIterator[bytes]:
        try:
            async for data in stream.events():
                if observer is not None:
                    observer.observe(data)
                yield _event(data)
        except ProviderError as exc:
            # Headers are already sent. An error event is how OpenAI clients learn of this,
            # and leaving out [DONE] keeps a cut-off answer from looking complete.
            yield _event(json.dumps(error_body(exc.message, exc.error_type, exc.code)))
        finally:
            await stream.close()

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache"},
        # Also closes the upstream connection if the body is never read.
        background=BackgroundTask(stream.close),
    )


def _event(data: str) -> bytes:
    lines = "".join(f"data: {line}\n" for line in data.split("\n"))
    return f"{lines}\n".encode()
