"""Checks that refuse a request before it reaches any route.

These are plain ASGI middleware. FastAPI's ``@app.middleware("http")`` hides a client's
disconnect from the code inside it, and routing needs to see that to stop paying for retries.
"""

from collections.abc import Callable

from fastapi import Request, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from sanvaya.config.network import host_from_header, is_loopback_host, is_loopback_origin
from sanvaya.exposure import ExposureGuard
from sanvaya.gateway.errors import error_response

Check = Callable[[Request], Response | None]  # a response means: refuse with this


class Refuse:
    def __init__(self, app: ASGIApp, check: Check) -> None:
        self._app = app
        self._check = check

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            refusal = self._check(Request(scope))
            if refusal is not None:
                await refusal(scope, receive, send)
                return
        await self._app(scope, receive, send)


def without_approval(exposure: ExposureGuard) -> Check:
    def check(_: Request) -> Response | None:
        # The server also stops. This covers requests that arrive while it does.
        if exposure.problem() is None:
            return None
        return error_response(
            503,
            "This server is no longer approved to take requests.",
            error_type="server_error",
            code="exposure_not_approved",
        )

    return check


def web_pages(request: Request) -> Response | None:
    """For a server without keys: any web page open on this machine could try to use it."""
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
    return None
