"""A limit on how many requests one client key may have running at once.

A client key may set ``max_concurrent_requests``. A request beyond it gets a ``429`` and is not
passed on. A request counts from its arrival until its answer, or its stream, has been sent. Only
a request that carries a valid key is counted, so an unknown caller cannot use up a key's share.
"""

from collections.abc import MutableMapping, Sequence
from typing import Any

from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from sanvaya.config.settings import ClientKey
from sanvaya.gateway.auth import authenticate
from sanvaya.gateway.errors import AuthenticationError

_Message = MutableMapping[str, Any]
_REFUSED = {
    "error": {
        "message": "Too many requests are running for this client key. Try again shortly.",
        "type": "rate_limit_error",
        "param": None,
        "code": "too_many_concurrent_requests",
    }
}


class KeyLimit:
    def __init__(self, app: ASGIApp, keys: Sequence[ClientKey]) -> None:
        self._app = app
        self._keys = tuple(keys)
        self._limited = any(key.max_concurrent is not None for key in keys)
        self._running: dict[str, int] = {}

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        key = self._key_of(scope) if self._limited and scope["type"] == "http" else None
        if key is None or key.max_concurrent is None:
            await self._app(scope, receive, send)
            return
        if self._running.get(key.name, 0) >= key.max_concurrent:
            reply = JSONResponse(_REFUSED, status_code=429, headers={"retry-after": "1"})
            await reply(scope, receive, send)
            return
        self._running[key.name] = self._running.get(key.name, 0) + 1
        try:
            await self._app(scope, receive, send)
        finally:
            self._running[key.name] -= 1

    def _key_of(self, scope: Scope) -> ClientKey | None:
        header = next((value for name, value in scope["headers"] if name == b"authorization"), None)
        try:
            return authenticate(None if header is None else header.decode("latin-1"), self._keys)
        except AuthenticationError:
            return None
