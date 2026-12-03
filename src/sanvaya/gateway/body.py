"""Read a request body within a size limit and check the little the gateway relies on."""

import json
import math
from typing import Any

from fastapi import Request
from starlette.requests import ClientDisconnect

from sanvaya.request_error import RequestError


async def read_json_object(request: Request, limit: int) -> dict[str, Any]:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        # This also stops a web page from posting here without the browser asking first.
        raise RequestError(
            415, "Content-Type must be application/json.", code="unsupported_media_type"
        )
    body = bytearray()
    try:
        async for chunk in request.stream():
            body += chunk
            if len(body) > limit:
                raise RequestError(
                    413, f"The request body is larger than {limit} bytes.", code="request_too_large"
                )
    except ClientDisconnect:
        # Nobody is left to answer. This is not a fault of the server, so no traceback.
        raise RequestError(
            400, "The client closed the connection before the body was sent.", code="client_gone"
        ) from None
    try:
        value = json.loads(body, parse_constant=_refuse_constant, parse_float=_finite)
        # JSON can escape half of a surrogate pair. Such text cannot be sent on as UTF-8.
        if b"\\u" in body or b"\xed" in body:
            json.dumps(value, ensure_ascii=False).encode()
    except (ValueError, RecursionError):  # UnicodeEncodeError is a ValueError
        raise RequestError(400, "The body is not valid JSON.", code="invalid_json") from None
    if not isinstance(value, dict):
        raise RequestError(400, "The body must be a JSON object.", code="invalid_request")
    return value


def _finite(text: str) -> float:
    number = float(text)
    if not math.isfinite(number):  # a number such as 1e999 is read as infinity
        raise ValueError("a number is too large")
    return number


def _refuse_constant(_name: str) -> None:
    raise ValueError("NaN and Infinity are not JSON")


def require_model(body: dict[str, Any]) -> str:
    model = body.get("model")
    if not isinstance(model, str) or not model:
        raise RequestError(400, "'model' must be a non-empty string.", code="invalid_request")
    return model


def require_messages(body: dict[str, Any]) -> None:
    messages = body.get("messages")
    if not isinstance(messages, list) or not messages:
        raise RequestError(400, "'messages' must be a non-empty list.", code="invalid_request")
    # These are forwarded as they are on OpenAI-format routes, and the budget hold reads them.
    # A float or a string would be passed on, but counted as the default, so it is refused.
    for name in ("max_tokens", "max_completion_tokens", "n"):
        value = body.get(name)
        if value is not None and (type(value) is not int or value < 1):
            raise RequestError(
                400, f"'{name}' must be a whole number of at least 1.", code="invalid_request"
            )


def require_input(body: dict[str, Any]) -> None:
    if not body.get("input"):
        raise RequestError(400, "'input' is required.", code="invalid_request")


def wants_stream(body: dict[str, Any]) -> bool:
    stream = body.get("stream", False)
    if stream is not None and not isinstance(stream, bool):
        raise RequestError(400, "'stream' must be true or false.", code="invalid_request")
    return bool(stream)
