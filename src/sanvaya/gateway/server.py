"""Run the application with Uvicorn, over HTTPS when TLS is built in."""

import ssl
from collections.abc import Callable

import uvicorn

from sanvaya.config.settings import Settings
from sanvaya.gateway.app import create_app


def build_server(settings: Settings) -> uvicorn.Server:
    server = settings.config.server
    return uvicorn.Server(
        uvicorn.Config(
            create_app(settings),
            host=server.host,
            port=server.port,
            ssl_context_factory=_context_factory(settings.tls_context),
            access_log=False,  # request lines can carry data that must not be logged
            proxy_headers=False,  # no forwarded header is trusted
            server_header=False,
            ws="none",
        )
    )


def _context_factory(
    context: ssl.SSLContext | None,
) -> Callable[[uvicorn.Config, Callable[[], ssl.SSLContext]], ssl.SSLContext] | None:
    """Hand Uvicorn the context that was already validated, instead of letting it build one."""
    if context is None:
        return None
    return lambda _config, _default: context


def base_url(settings: Settings) -> str:
    server = settings.config.server
    scheme = "https" if settings.tls_context else "http"
    host = f"[{server.host}]" if ":" in server.host else server.host
    return f"{scheme}://{host}:{server.port}"
