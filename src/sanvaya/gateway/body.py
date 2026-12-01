"""Read a request body within a size limit and check the little the gateway relies on."""

import json
from typing import Any

from fastapi import Request


class RequestError(Exception):
    """The request cannot be handled. The message is shown to the client."""

    def __init__(self, status: int, message: str, *, code: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code


async def read_json_object(request: Request, limit: int) -> dict[str, Any]:
    media_type = request.headers.get("content-type", "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        # This also stops a web page from posting here without the browser asking first.
        raise RequestError(
            415, "Content-Type must be application/json.", code="unsupported_media_type"
        )
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            raise RequestError(
                413, f"The request body is larger than {limit} bytes.", code="request_too_large"
            )
    try:
        value = json.loads(body, parse_constant=_refuse_constant)
        # JSON can escape half of a surrogate pair. Such text cannot be sent on as UTF-8.
        if b"\\u" in body or b"\xed" in body:
            json.dumps(value, ensure_ascii=False).encode()
    except (ValueError, RecursionError):  # UnicodeEncodeError is a ValueError
        raise RequestError(400, "The body is not valid JSON.", code="invalid_json") from None
    if not isinstance(value, dict):
        raise RequestError(400, "The body must be a JSON object.", code="invalid_request")
    return value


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


def require_input(body: dict[str, Any]) -> None:
    if not body.get("input"):
        raise RequestError(400, "'input' is required.", code="invalid_request")


def wants_stream(body: dict[str, Any]) -> bool:
    stream = body.get("stream", False)
    if stream is not None and not isinstance(stream, bool):
        raise RequestError(400, "'stream' must be true or false.", code="invalid_request")
    return bool(stream)
