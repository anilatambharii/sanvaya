"""The HTTP application."""

import asyncio
import re
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Request, Response
from fastapi.responses import JSONResponse
from opentelemetry.sdk.trace.export import SpanExporter
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from sanvaya import __version__
from sanvaya._brand import PRODUCT_NAME, SLUG
from sanvaya.audit import SERVER_TENANT, AuditChain
from sanvaya.budgets import Meter
from sanvaya.cache import ExactCache
from sanvaya.config.settings import ClientKey, Settings
from sanvaya.exposure import ExposureError, ExposureGuard, needs_approval, surface_of
from sanvaya.gateway import guards
from sanvaya.gateway.auth import authenticate
from sanvaya.gateway.body import read_json_object
from sanvaya.gateway.errors import AuthenticationError, error_response
from sanvaya.gateway.inference import Inference
from sanvaya.gateway.keylimit import KeyLimit
from sanvaya.gateway.run import Runs
from sanvaya.harness import AgentRuns
from sanvaya.passport import NA, ExposureApproval, Passports
from sanvaya.passport.models import NotApplicable
from sanvaya.providers import ProviderError, ToolStateStore, TransportFactory, build_providers
from sanvaya.redaction import Scrubber
from sanvaya.request_error import RequestError
from sanvaya.routing import Router
from sanvaya.store import SqliteStore
from sanvaya.telemetry import Tracing

_RUN_ID = re.compile(r"[0-9a-f]{32}")
_START_FIELDS = frozenset({"agent", "goal", "as_of"})


class Health(BaseModel):
    status: Literal["ok"] = "ok"


class ModelInfo(BaseModel):
    id: str
    object: Literal["model"] = "model"
    created: int = 0  # required by the OpenAI shape; a route has no creation time
    owned_by: str = SLUG


class ModelList(BaseModel):
    object: Literal["list"] = "list"
    data: list[ModelInfo]


def _approval_of(exposure: ExposureGuard | None) -> ExposureApproval | NotApplicable:
    if exposure is None:
        return NA
    approval = exposure.approval
    return ExposureApproval(
        approval_id=approval.approval_id,
        method=approval.method,
        approved_by=approval.approved_by,
        approved_at=approval.approved_at.isoformat(),
        expires_at=approval.expires_at.isoformat(),
    )


def create_app(  # noqa: PLR0915
    settings: Settings,
    exposure: ExposureGuard | None = None,
    *,
    transport: TransportFactory | None = None,
    router: Router | None = None,
    span_exporter: SpanExporter | None = None,
) -> FastAPI:
    """Build the application. Settings that reach beyond this machine need an ``exposure`` guard.

    ``transport`` lets a test answer for a provider without a network, ``router`` lets it
    control waiting and time, and ``span_exporter`` lets it collect spans.
    """
    if needs_approval(settings) and (exposure is None or exposure.surface != surface_of(settings)):
        raise ExposureError("these settings reach beyond this machine and are not approved")
    scrubber = Scrubber(settings.known_secrets)
    meter = cache = passports = None
    if settings.store_path is not None and settings.audit_path is not None:
        store = SqliteStore(settings.store_path)
        store.open()
        chain = AuditChain(settings.audit_path)
        chain.records(SERVER_TENANT)  # fails now, not at the first request, if unusable
        meter = Meter(store, settings.config)
        cache = ExactCache(store, holds_key=scrubber.holds_key)
        passports = Passports(
            store, chain, settings.config, scrubber, exposure=lambda: _approval_of(exposure)
        )
    providers = build_providers(settings, transport)
    tracing = Tracing.from_settings(settings, scrubber, exporter=span_exporter)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        if agents is not None:
            await agents.drain()  # runs that were not stopped by their caller going away
        if meter is not None:
            await meter.drain()  # spend records still being written
        if passports is not None:
            await passports.drain()
        for provider in providers.values():
            await provider.aclose()
        await asyncio.to_thread(tracing.shutdown)  # sends the spans still waiting
        if agents is not None:
            agents.close()

    # The interactive docs and OpenAPI routes would be unauthenticated, so they are off.
    app = FastAPI(
        title=PRODUCT_NAME,
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        redirect_slashes=False,  # a redirect would be built from the Host header, unchecked
        lifespan=lifespan,
    )
    held = settings.config.server.tool_state
    tool_state = ToolStateStore(
        ttl_seconds=held.ttl_seconds, max_bytes_per_team=held.max_bytes_per_team
    )
    inference = Inference(
        settings,
        providers,
        tool_state,
        router or Router(),
        meter=meter,
        cache=cache,
        runs=Runs(tracing, passports, meter),
    )
    limit = settings.config.server.max_request_bytes
    agents = None
    if settings.config.agents and meter is not None and passports is not None:
        agents = AgentRuns.from_settings(
            settings,
            inference=inference,
            passports=passports,
            tracing=tracing,
            scrubber=scrubber,
            meter=meter,
            exposure=lambda: _approval_of(exposure),
        )

    # The one added last runs first.
    app.add_middleware(KeyLimit, keys=settings.client_keys)
    if exposure is not None:
        app.add_middleware(guards.Refuse, check=guards.without_approval(exposure))
    if not settings.client_keys:
        app.add_middleware(guards.Refuse, check=guards.web_pages)

    def caller(authorization: Annotated[str | None, Header()] = None) -> ClientKey | None:
        return authenticate(authorization, settings.client_keys)

    _add_error_handlers(app)

    @app.get("/healthz")
    async def healthz() -> Health:
        return Health()

    @app.get("/v1/models")
    async def list_models(key: Annotated[ClientKey | None, Depends(caller)]) -> ModelList:
        allowed = None if key is None else key.routes
        return ModelList(
            data=[
                ModelInfo(id=route.model)
                for route in settings.config.routes
                if allowed is None or route.model in allowed
            ]
        )

    # The key is checked before the body is read.
    @app.post("/v1/chat/completions")
    async def chat_completions(
        request: Request, key: Annotated[ClientKey | None, Depends(caller)]
    ) -> Response:
        body = await read_json_object(request, limit)
        return await inference.chat(body, key, request.is_disconnected)

    @app.post("/v1/embeddings")
    async def embeddings(
        request: Request, key: Annotated[ClientKey | None, Depends(caller)]
    ) -> Response:
        body = await read_json_object(request, limit)
        return await inference.embeddings(body, key, request.is_disconnected)

    if agents is not None:
        _add_agent_routes(app, agents, caller, limit)
    return app


def _add_error_handlers(app: FastAPI) -> None:
    @app.exception_handler(AuthenticationError)
    async def on_authentication_error(_: Request, __: AuthenticationError) -> Response:
        return error_response(
            401,
            "Missing or invalid API key.",
            error_type="invalid_request_error",
            code="invalid_api_key",
            headers={"WWW-Authenticate": "Bearer"},
        )

    @app.exception_handler(RequestError)
    async def on_request_error(_: Request, exc: RequestError) -> Response:
        return error_response(
            exc.status, exc.message, error_type="invalid_request_error", code=exc.code
        )

    @app.exception_handler(ProviderError)
    async def on_provider_error(_: Request, exc: ProviderError) -> Response:
        headers = dict(exc.headers)
        if exc.retry_after is not None:
            headers["Retry-After"] = exc.retry_after
        return error_response(
            exc.status, exc.message, error_type=exc.error_type, code=exc.code, headers=headers
        )

    @app.exception_handler(HTTPException)
    async def on_http_error(_: Request, exc: HTTPException) -> Response:
        return error_response(
            exc.status_code,
            str(exc.detail),
            error_type="invalid_request_error",
            code="not_found" if exc.status_code == 404 else "http_error",  # noqa: PLR2004
            headers=dict(exc.headers) if exc.headers else None,
        )


def _add_agent_routes(
    app: FastAPI,
    agents: AgentRuns,
    caller: Callable[..., ClientKey | None],
    limit: int,
) -> None:
    """The run API. There is no route that approves anything: a person does that in a terminal."""

    def run_id_of(value: str) -> str:
        if not _RUN_ID.fullmatch(value):
            raise RequestError(404, "No such run for this key.", code="run_not_found")
        return value

    @app.post("/v1/agent-runs")
    async def start_run(
        request: Request, key: Annotated[ClientKey | None, Depends(caller)]
    ) -> JSONResponse:
        body = await read_json_object(request, limit)
        if set(body) - _START_FIELDS or not isinstance(body.get("agent"), str):
            raise RequestError(
                400,
                "The body needs 'agent' and 'goal', and may have 'as_of'. Nothing else is read.",
                code="invalid_request",
            )
        view = await agents.start(body["agent"], body.get("goal"), body.get("as_of"), key)
        return JSONResponse(view.to_json())

    @app.get("/v1/agent-runs/{run_id}")
    async def get_run(
        run_id: str, key: Annotated[ClientKey | None, Depends(caller)]
    ) -> JSONResponse:
        return JSONResponse((await agents.view(run_id_of(run_id), key)).to_json())

    @app.post("/v1/agent-runs/{run_id}/resume")
    async def resume_run(
        request: Request, run_id: str, key: Annotated[ClientKey | None, Depends(caller)]
    ) -> JSONResponse:
        body = await read_json_object(request, limit)
        if body:
            raise RequestError(400, "The body of a resume must be {}.", code="invalid_request")
        return JSONResponse((await agents.resume(run_id_of(run_id), key)).to_json())

    @app.get("/v1/agent-runs/{run_id}/passport")
    async def get_run_passport(
        run_id: str, key: Annotated[ClientKey | None, Depends(caller)]
    ) -> Response:
        row = await agents.passport(run_id_of(run_id), key)
        return Response(row.body, media_type="application/json")
