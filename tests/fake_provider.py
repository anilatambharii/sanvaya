"""A pretend OpenAI-compatible provider on a loopback socket, and a way to run servers."""

import asyncio
import json
import ssl
import threading
import time
from collections.abc import AsyncIterator, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from typing import Any

import uvicorn
from fastapi import FastAPI, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse

from fake_native import add_native_routes
from support import Certificates

USAGE = {"prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5}
# U+2028 is legal unescaped inside a JSON string. A careless line splitter breaks on it.
TEXT = "Hello\u2028world"


@dataclass
class Seen:
    requests: list[tuple[str, dict[str, str], dict[str, Any]]] = field(default_factory=list)
    stream_closed: threading.Event = field(default_factory=threading.Event)
    silent_closed: threading.Event = field(default_factory=threading.Event)


def completion(model: str, message: dict[str, Any], reason: str) -> dict[str, Any]:
    return {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "created": 1,
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": reason}],
        "usage": USAGE,
    }


def chunk(model: str, delta: dict[str, Any], reason: str | None = None) -> str:
    body = {
        "id": "chatcmpl-1",
        "object": "chat.completion.chunk",
        "created": 1,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": reason}],
    }
    return f"data: {json.dumps(body, ensure_ascii=False)}\n\n"


async def misbehaviour(model: str, seen: Seen) -> Response | None:
    if model == "rate-limited":
        error = {"error": {"message": "slow down", "type": "rate_limit_error"}}
        return JSONResponse(error, 429, headers={"Retry-After": "7"})
    if model == "unavailable":
        error = {"error": {"message": "unavailable"}}
        return JSONResponse(error, 503, headers={"Retry-After": "1"})
    if model == "silent":
        return StreamingResponse(silence(seen), media_type="text/event-stream")
    if model == "redirect":
        return Response(status_code=307, headers={"Location": "/v1/elsewhere"})
    if model == "slow":
        await asyncio.sleep(8)
    return None


def provider_app(seen: Seen) -> FastAPI:
    """The provider model name chooses how it behaves."""
    app = FastAPI()

    @app.post("/v1/chat/completions")
    async def chat(request: Request) -> Response:
        body = await request.json()
        seen.requests.append(("chat", dict(request.headers), body))
        model = body["model"]
        trouble = await misbehaviour(model, seen)
        if trouble is not None:
            return trouble
        if body.get("stream"):
            return StreamingResponse(stream(model, seen), media_type="text/event-stream")
        if "tools" in body:
            call = {
                "id": "call_1",
                "type": "function",
                "function": {"name": "lookup", "arguments": '{"id": 1}'},
            }
            message = {"role": "assistant", "content": None, "tool_calls": [call]}
            return JSONResponse(completion(model, message, "tool_calls"))
        return JSONResponse(completion(model, {"role": "assistant", "content": TEXT}, "stop"))

    @app.post("/v1/embeddings")
    async def embeddings(request: Request) -> dict[str, Any]:
        body = await request.json()
        seen.requests.append(("embeddings", dict(request.headers), body))
        vector: Any = [0.5, -0.25]
        if body.get("encoding_format") == "base64":
            vector = "AAAAPwAAgL4="  # the same two numbers as 32-bit floats
        return {
            "object": "list",
            "model": body["model"],
            "data": [{"object": "embedding", "index": 0, "embedding": vector}],
            "usage": {"prompt_tokens": 1, "total_tokens": 1},
        }

    add_native_routes(app, lambda *seen_request: seen.requests.append(seen_request))

    @app.post("/v1/elsewhere")
    async def elsewhere() -> Response:
        seen.requests.append(("redirect-followed", {}, {}))
        return Response(status_code=500)

    return app


async def stream(model: str, seen: Seen) -> AsyncIterator[str]:
    try:
        yield chunk(model, {"role": "assistant", "content": "Hello\u2028"})
        if model == "endless":
            while True:
                await asyncio.sleep(0.02)
                yield chunk(model, {"content": "more "})
        yield chunk(model, {"content": "world"})
        if model == "breaks":
            return  # no finish reason and no [DONE]
        yield chunk(model, {}, "stop")
        yield "data: [DONE]\n\n"
    finally:
        seen.stream_closed.set()


async def silence(seen: Seen) -> AsyncIterator[str]:
    try:
        await asyncio.sleep(8)
        yield "data: [DONE]\n\n"
    finally:
        seen.silent_closed.set()


@contextmanager
def serving(server: uvicorn.Server) -> Iterator[None]:
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive(), "the server stopped during start-up"
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    try:
        yield
    finally:
        server.should_exit = True
        thread.join(timeout=20)


@contextmanager
def fake_provider(
    port: int, certificates: Certificates | None = None
) -> Iterator[tuple[str, Seen]]:
    seen = Seen()
    tls: dict[str, Any] = {}
    if certificates is not None:
        tls = {"ssl_certfile": certificates.cert, "ssl_keyfile": certificates.key}
    config = uvicorn.Config(
        provider_app(seen),
        host="127.0.0.1",
        port=port,
        log_level="warning",
        ws="none",
        timeout_graceful_shutdown=1,
        **tls,
    )
    with serving(uvicorn.Server(config)):
        scheme = "http" if certificates is None else "https"
        yield f"{scheme}://127.0.0.1:{port}/v1", seen


def trusting(certificates: Certificates) -> ssl.SSLContext:
    return ssl.create_default_context(cafile=certificates.ca)
