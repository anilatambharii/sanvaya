"""Pass a provider's stream on to the client, noting what it uses on the way."""

import json
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass
from typing import Any

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from sanvaya.budgets import CHAT, Charge, Usage, read_usage
from sanvaya.gateway.errors import error_body
from sanvaya.providers import ProviderError
from sanvaya.routing import OpenStream, StreamPins


def asking_for_usage(body: Mapping[str, Any]) -> tuple[dict[str, Any], bool]:
    """Return the request to send, and whether the client asked for usage itself.

    A request whose ``stream_options`` is malformed is left for the provider to refuse.
    """
    options = body.get("stream_options")
    if options is None:
        options = {}
    if not isinstance(options, dict):
        return dict(body), True
    wanted = bool(options.get("include_usage"))
    return {**body, "stream_options": {**options, "include_usage": True}}, wanted


@dataclass
class StreamCharge:
    """Settle a stream's charge with the usage it reported, once it ends."""

    charge: Charge
    hide_usage: bool  # the gateway asked for it, and the client did not
    usage: Usage | None = None

    def observe(self, data: str) -> bool:
        """Note any usage. Return False for an event the client should not see."""
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return True
        if not isinstance(body, dict) or not isinstance(body.get("usage"), dict):
            return True
        self.usage = read_usage(body["usage"], needs_output=self.charge.call.operation == CHAT)
        # The event that carries only usage has an empty list of choices.
        return not (self.hide_usage and body.get("choices") == [])

    async def end(self) -> None:
        await self.charge.used(self.usage)


def relayed(
    stream: OpenStream,
    pins: StreamPins | None,
    charge: StreamCharge | None,
    headers: Mapping[str, str],
) -> StreamingResponse:
    async def close() -> None:
        try:
            await stream.close()
        finally:
            # Also reached when the request is cancelled because the client left.
            if charge is not None:
                await charge.end()

    async def relay() -> AsyncIterator[bytes]:
        try:
            async for data in stream.events():
                if pins is not None:
                    pins.observe(data)
                if charge is None or charge.observe(data):
                    yield _event(data)
        except ProviderError as exc:
            # Headers are already sent. An error event is how OpenAI clients learn of this,
            # and leaving out [DONE] keeps a cut-off answer from looking complete.
            yield _event(json.dumps(error_body(exc.message, exc.error_type, exc.code)))
        finally:
            await close()

    return StreamingResponse(
        relay(),
        media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", **headers},
        # Also closes the upstream connection if the body is never read.
        background=BackgroundTask(close),
    )


def _event(data: str) -> bytes:
    lines = "".join(f"data: {line}\n" for line in data.split("\n"))
    return f"{lines}\n".encode()
