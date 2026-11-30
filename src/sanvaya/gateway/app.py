"""The HTTP application."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Annotated, Literal

from fastapi import Depends, FastAPI, Header, Request, Response
from pydantic import BaseModel
from starlette.exceptions import HTTPException

from sanvaya import __version__
from sanvaya._brand import PRODUCT_NAME, SLUG
from sanvaya.config.network import host_from_header, is_loopback_host, is_loopback_origin
from sanvaya.config.settings import ClientKey, Settings
from sanvaya.exposure import ExposureError, ExposureGuard, needs_approval, surface_of
from sanvaya.gateway.auth import authenticate
from sanvaya.gateway.body import RequestError, read_json_object
from sanvaya.gateway.errors import AuthenticationError, error_response
from sanvaya.gateway.inference import Inference
from sanvaya.providers import ProviderError, ToolStateStore, TransportFactory, build_providers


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


def create_app(
    settings: Settings,
    exposure: ExposureGuard | None = None,
    *,
    transport: TransportFactory | None = None,
) -> FastAPI:
    """Build the application. Settings that reach beyond this machine need an ``exposure`` guard.

    ``transport`` lets a test answer for a provider without a network.
    """
    if needs_approval(settings) and (exposure is None or exposure.surface != surface_of(settings)):
        raise ExposureError("these settings reach beyond this machine and are not approved")
    # The interactive docs and OpenAPI routes would be unauthenticated, so they are off.
    providers = build_providers(settings, transport)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        yield
        for provider in providers.values():
            await provider.aclose()

    app = FastAPI(
        title=PRODUCT_NAME,
        version=__version__,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    held = settings.config.server.tool_state
    tool_state = ToolStateStore(
        ttl_seconds=held.ttl_seconds, max_bytes_per_team=held.max_bytes_per_team
    )
    inference = Inference(settings, providers, tool_state)
    limit = settings.config.server.max_request_bytes

    if exposure is not None:

        @app.middleware("http")
        async def refuse_without_approval(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            # The server also stops. This covers requests that arrive while it does.
            if exposure.problem() is not None:
                return error_response(
                    503,
                    "This server is no longer approved to take requests.",
                    error_type="server_error",
                    code="exposure_not_approved",
                )
            return await call_next(request)

    if not settings.client_keys:

        @app.middleware("http")
        async def refuse_web_pages(
            request: Request, call_next: Callable[[Request], Awaitable[Response]]
        ) -> Response:
            # Without keys, any web page open on this machine could try to use the server.
            # Through DNS rebinding the browser sends the attacker's name as Host.
            if not is_loopback_host(host_from_header(request.headers.get("host", ""))):
                return error_response(
                    421,
                    "Without client keys, only loopback host names are accepted.",
                    error_type="invalid_request_error",
                    code="misdirected_request",
                )
            # A page can also call 127.0.0.1 directly. The browser then names the page here.
            origin = request.headers.get("origin")
            if origin is not None and not is_loopback_origin(origin):
                return error_response(
                    403,
                    "Without client keys, requests from other web origins are refused.",
                    error_type="invalid_request_error",
                    code="forbidden_origin",
                )
            return await call_next(request)

    def caller(authorization: Annotated[str | None, Header()] = None) -> ClientKey | None:
        return authenticate(authorization, settings.client_keys)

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
        headers = None if exc.retry_after is None else {"Retry-After": exc.retry_after}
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
        return await inference.chat(await read_json_object(request, limit), key)

    @app.post("/v1/embeddings")
    async def embeddings(
        request: Request, key: Annotated[ClientKey | None, Depends(caller)]
    ) -> Response:
        return await inference.embeddings(await read_json_object(request, limit), key)

    return app
