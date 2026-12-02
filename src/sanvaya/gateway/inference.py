"""``/v1/chat/completions`` and ``/v1/embeddings``."""

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from fastapi.responses import JSONResponse, Response

from sanvaya._brand import SLUG
from sanvaya.budgets import CHAT, EMBEDDINGS, Call, Charge, Meter, read_usage
from sanvaya.cache import ExactCache, cache_key, finished_chat, has_embeddings
from sanvaya.config.models import ProviderType
from sanvaya.config.settings import ClientKey, Settings
from sanvaya.gateway.body import (
    require_input,
    require_messages,
    require_model,
    wants_stream,
)
from sanvaya.gateway.relay import (
    StreamCharge,
    asking_for_usage,
    finish_reasons_of,
    relayed,
)
from sanvaya.gateway.run import Run, Runs
from sanvaya.passport import Ending
from sanvaya.passport.content import digest
from sanvaya.providers import JsonObject, Provider, ProviderError, ToolStateStore, TurnMemory
from sanvaya.providers.anthropic import DEFAULT_MAX_TOKENS
from sanvaya.request_error import RequestError
from sanvaya.routing import (
    Attempt,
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
from sanvaya.store import Caller

if TYPE_CHECKING:
    from sanvaya.config.models import RouteConfig

CACHE_HEADER = f"x-{SLUG}-cache"
BUDGET_WARNING_HEADER = f"x-{SLUG}-budget-warning"
# Adapters for these keep model data between the steps of a tool conversation.
_KEEPS_TOOL_DATA = frozenset({ProviderType.ANTHROPIC, ProviderType.GEMINI})

Abandoned = Callable[[], Awaitable[bool]]


@dataclass(frozen=True)
class _Request:
    """One client request, on its way to a route's targets."""

    operation: str
    body: Mapping[str, Any]
    route: "RouteConfig"
    key: ClientKey | None

    @property
    def team(self) -> str | None:
        return None if self.key is None else self.key.team

    @property
    def caller(self) -> Caller:
        name = None if self.key is None else self.key.name
        return Caller(name, self.team, self.route.model)


class Inference:
    """Send a client's request to the providers behind the route it names."""

    def __init__(
        self,
        settings: Settings,
        providers: Mapping[str, Provider],
        tool_state: ToolStateStore,
        router: Router,
        *,
        meter: Meter | None,
        cache: ExactCache | None,
        runs: Runs,
    ) -> None:
        self._routes: Mapping[str, RouteConfig] = {r.model: r for r in settings.config.routes}
        self._configs = settings.config.providers
        self._providers = providers
        self._tool_state = tool_state
        self._router = router
        self._meter = meter
        self._cache = cache
        self._runs = runs

    def _request(self, operation: str, body: dict[str, Any], key: ClientKey | None) -> _Request:
        model = require_model(body)
        route = self._routes.get(model)
        # A route the key may not use looks the same as one that does not exist.
        if route is None or (
            key is not None and key.routes is not None and model not in key.routes
        ):
            raise RequestError(404, "No such model for this key.", code="model_not_found")
        return _Request(operation, body, route, key)

    def _targets(self, request: _Request) -> list[Target]:
        return [
            Target(
                provider_name=target.provider,
                provider=self._providers[target.provider],
                model=target.model,
                memory=TurnMemory(self._tool_state, request.team, target.provider, target.model),
            )
            for target in request.route.targets
        ]

    def _pinned_first(self, targets: list[Target], pinned: Pinned | None) -> list[Target]:
        """Send the next step of a tool conversation where the conversation is."""
        held = [t for t in targets if (t.provider_name, t.model) == pinned]
        if not held:
            return targets
        # Another provider would accept the conversation and answer as a different model,
        # without the data this one kept. So there is no fallback away from it.
        if self._configs[held[0].provider_name].type in _KEEPS_TOOL_DATA:
            return held
        return held + [t for t in targets if t is not held[0]]

    async def chat(
        self, body: dict[str, Any], key: ClientKey | None, abandoned: Abandoned
    ) -> Response:
        require_messages(body)
        stream = wants_stream(body)
        request = self._request(CHAT, body, key)
        targets = self._targets(request)
        pins = None
        if len(targets) > 1:
            pins = Pins(self._tool_state, request.team, request.route.model)
            targets = self._pinned_first(targets, pins.find(body["messages"]))

        async def answer(run: Run) -> Response:
            if stream:
                return await self._streamed(run, request, targets, pins, abandoned)
            return await self._whole(
                run,
                request,
                targets,
                pins,
                abandoned=abandoned,
                call=lambda t: t.provider.chat(body, t.model, t.memory),
            )

        return await self._followed(request, answer)

    async def embeddings(
        self, body: dict[str, Any], key: ClientKey | None, abandoned: Abandoned
    ) -> Response:
        require_input(body)
        request = self._request(EMBEDDINGS, body, key)
        targets = self._targets(request)
        # Vectors from different models cannot be compared. Mixing them would spoil an
        # index without any error, so only the same model may stand in.
        same_model = [t for t in targets if t.model == targets[0].model]

        async def answer(run: Run) -> Response:
            return await self._whole(
                run,
                request,
                same_model,
                None,
                abandoned=abandoned,
                call=lambda t: t.provider.embeddings(body, t.model),
            )

        return await self._followed(request, answer)

    async def _followed(
        self, request: _Request, answer: Callable[[Run], Awaitable[Response]]
    ) -> Response:
        """Trace and record a request. A stream goes on and ends its run itself."""
        run = await self._runs.begin(request.operation, request.body, request.route, request.caller)
        try:
            return await answer(run)
        except BaseException as error:
            if isinstance(error, ProviderError):
                error.headers.update(run.headers)
            await run.failed(error)
            raise

    async def _whole(
        self,
        run: Run,
        request: _Request,
        targets: list[Target],
        pins: Pins | None,
        *,
        abandoned: Abandoned,
        call: Callable[[Target], Awaitable[JsonObject]],
    ) -> Response:
        """Answer a request that is not streamed, from the cache if the route has one."""
        route = request.route
        headers = run.headers
        lookup = None
        if self._cache is not None and route.cache is not None:
            lookup = cache_key(request.operation, route.model, self._asked(route), request.body)
            hit = await self._cache.get(request.team, lookup)
            # A hit calls no provider, so it spends nothing and needs no room in a budget.
            if hit is not None:
                response = JSONResponse(hit, headers={**headers, CACHE_HEADER: "hit"})
                await run.end(_answered("cache_hit", hit))
                return response
            headers[CACHE_HEADER] = "miss"

        answer = await self._router.run(
            route.model,
            targets,
            _limits(route),
            lambda target: self._attempt(request, target, call, run.charged),
            abandoned,
            observe=run.attempt,
        )
        value, charge = answer.value
        if charge is not None:
            needs_output = request.operation == CHAT
            await charge.used(read_usage(value.get("usage"), needs_output=needs_output))
            headers.update(_warnings(charge))
        if pins is not None:
            pin_answer(pins, _pin(answer.target), value)
        if lookup is not None and self._cache is not None and route.cache is not None:
            first = route.targets[0]
            cacheable = finished_chat if request.operation == CHAT else has_embeddings
            # An answer from a fallback is not kept: it would go on being served after the
            # first target works again.
            if _pin(answer.target) == (first.provider, first.model) and cacheable(value):
                await self._cache.put(request.team, lookup, value, route.cache.ttl_seconds)
        # Built first: an answer that cannot be sent must not be recorded as completed.
        response = JSONResponse(value, headers=headers)
        await run.end(_answered("completed", value))
        return response

    async def _attempt(
        self,
        request: _Request,
        target: Target,
        call: Callable[[Target], Awaitable[JsonObject]],
        charged: Callable[[Charge], None],
    ) -> tuple[JsonObject, Charge | None]:
        """One try at one target, with budget held for it and settled or released after."""
        charge = await self._hold(request, target, request.body)
        if charge is not None:
            charged(charge)
        try:
            return await call(target), charge
        except BaseException as error:  # also when the attempt runs out of time
            if charge is not None:
                await charge.failed(error)
            raise

    async def agent_chat(
        self,
        route_name: str,
        body: dict[str, Any],
        key: ClientKey | None,
        *,
        observe: Callable[[Attempt], None],
        charged: Callable[[Charge], None],
    ) -> tuple[JsonObject, Charge | None]:
        """Ask a route for an answer on behalf of an agent run, with the same budgets and retries.

        No cache is used: an agent's questions repeat rarely, and a stored answer could
        stand in for a tool result that has since changed.
        """
        route = self._routes[route_name]
        request = _Request(CHAT, body, route, key)

        async def never() -> bool:
            return False  # an agent run goes on after the call that started it has ended

        answer = await self._router.run(
            route.model,
            self._targets(request),
            _limits(route),
            lambda target: self._attempt(
                request, target, lambda t: t.provider.chat(body, t.model, t.memory), charged
            ),
            never,
            observe=observe,
        )
        value, charge = answer.value
        if charge is not None:
            await charge.used(read_usage(value.get("usage"), needs_output=True))
        return value, charge

    async def _streamed(
        self,
        run: Run,
        request: _Request,
        targets: list[Target],
        pins: Pins | None,
        abandoned: Abandoned,
    ) -> Response:
        async def attempt(target: Target) -> tuple[OpenStream, StreamCharge | None]:
            body, client_wants_usage = request.body, True
            if self._meter is not None and self._configs[target.provider_name].stream_usage:
                body, client_wants_usage = asking_for_usage(body)
            # Held for what the client sent: what the gateway adds costs nothing.
            charge = await self._hold(request, target, request.body)
            if charge is not None:
                run.charged(charge)
            try:
                opened = await open_stream(
                    target.provider.chat_stream(body, target.model, target.memory)
                )
            except BaseException as error:
                if charge is not None:
                    await charge.failed(error)
                raise
            if charge is None:
                return opened, None
            return opened, StreamCharge(charge, hide_usage=not client_wants_usage)

        route = request.route
        answer = await self._router.run(
            route.model, targets, _limits(route), attempt, abandoned, observe=run.attempt
        )
        opened, charge = answer.value
        observer = None if pins is None else StreamPins(pins, _pin(answer.target))
        headers = run.headers
        if charge is not None:
            headers.update(_warnings(charge.charge))
        return relayed(opened, observer, charge, run, headers)

    async def _hold(
        self, request: _Request, target: Target, body: Mapping[str, Any]
    ) -> Charge | None:
        if self._meter is None:
            return None
        config = self._configs[target.provider_name]
        # The one adapter that sends an output limit of its own.
        default = None
        if config.type is ProviderType.ANTHROPIC:
            default = config.default_max_tokens or DEFAULT_MAX_TOKENS
        return await self._meter.open(
            Call(
                caller=request.caller,
                provider=target.provider_name,
                model=target.model,
                operation=request.operation,
                request=body,
                provider_output_default=default,
                longest_seconds=request.route.timeout_seconds,
            )
        )

    def _asked(self, route: "RouteConfig") -> dict[str, Any]:
        """The settings that decide what the first target is asked."""
        target = route.targets[0]
        config = self._configs[target.provider]
        return {
            "provider": target.provider,
            "model": target.model,
            "type": config.type.value,
            "base_url": config.base_url,
            "default_max_tokens": config.default_max_tokens,
        }


def _answered(reason: str, answer: JsonObject) -> Ending:
    sha256 = digest(answer)
    return Ending(
        reason,
        completed=True,
        finish_reasons=finish_reasons_of(answer),
        answer_sha256=None if sha256 == "not applicable" else sha256,
    )


def _warnings(charge: Charge) -> dict[str, str]:
    return {BUDGET_WARNING_HEADER: ",".join(charge.over)} if charge.over else {}


def _limits(route: "RouteConfig") -> Limits:
    return Limits(route.retries, route.timeout_seconds, route.total_timeout_seconds)


def _pin(target: Target) -> Pinned:
    return target.provider_name, target.model
