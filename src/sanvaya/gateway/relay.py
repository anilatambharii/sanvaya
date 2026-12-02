"""Pass a provider's stream on to the client, noting what it uses and how it ends."""

import hashlib
import json
import re
from collections.abc import AsyncIterator, Mapping
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from fastapi.responses import StreamingResponse
from starlette.background import BackgroundTask

from sanvaya.budgets import CHAT, Charge, Usage, read_usage
from sanvaya.gateway.errors import error_body
from sanvaya.gateway.run import Run, ending_for
from sanvaya.passport import Ending
from sanvaya.providers import ProviderError
from sanvaya.routing import OpenStream, StreamPins

if TYPE_CHECKING:
    from hashlib import _Hash

DONE = "[DONE]"
_LINE_END = re.compile(r"\r\n|\r|\n")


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


def finish_reasons_of(answer: Any) -> tuple[str, ...]:
    choices = answer.get("choices") if isinstance(answer, dict) else None
    if not isinstance(choices, list):
        return ()
    found = (c.get("finish_reason") for c in choices if isinstance(c, dict))
    return tuple(reason for reason in found if isinstance(reason, str))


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


@dataclass
class StreamOutcome:
    """How a stream ended. The hash covers the data of every event the provider sent."""

    done: bool = False
    failure: Ending | None = None
    finish_reasons: list[str] = field(default_factory=list)
    hasher: "_Hash" = field(default_factory=hashlib.sha256)

    def observe(self, data: str) -> None:
        self.hasher.update(data.encode("utf-8", "replace") + b"\n")
        if data == DONE:
            self.done = True
        elif '"finish_reason"' in data:
            try:
                self.finish_reasons += finish_reasons_of(json.loads(data))
            except (ValueError, RecursionError):
                return

    def ending(self) -> Ending:
        reasons = tuple(self.finish_reasons)
        if self.failure is not None:
            return Ending(
                self.failure.reason,
                completed=False,
                detail=self.failure.detail,
                finish_reasons=reasons,
            )
        if self.done:
            return Ending(
                "completed",
                completed=True,
                finish_reasons=reasons,
                answer_sha256=self.hasher.hexdigest(),
            )
        # The client left, or the server stopped, before the answer was complete.
        return Ending("interrupted", completed=False, finish_reasons=reasons)


def relayed(
    stream: OpenStream,
    pins: StreamPins | None,
    charge: StreamCharge | None,
    run: Run,
    headers: Mapping[str, str],
) -> StreamingResponse:
    outcome = StreamOutcome()

    async def close() -> None:
        # Each step must also run when the request is cancelled because the client left.
        try:
            await stream.close()
        finally:
            try:
                if charge is not None:
                    await charge.end()
            finally:
                await run.end(outcome.ending())  # after the charge, which it reports

    async def relay() -> AsyncIterator[bytes]:
        try:
            async for data in stream.events():
                outcome.observe(data)
                if pins is not None:
                    pins.observe(data)
                if charge is None or charge.observe(data):
                    yield _event(data)
        except ProviderError as exc:
            outcome.failure = Ending("stream_broken", completed=False, detail=exc.code)
            # Headers are already sent. An error event is how OpenAI clients learn of this,
            # and leaving out [DONE] keeps a cut-off answer from looking complete.
            yield _event(json.dumps(error_body(exc.message, exc.error_type, exc.code)))
        except Exception as exc:
            outcome.failure = ending_for(exc)
            raise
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
    # A client reads a carriage return, a line feed or both as the end of a line, so the data is
    # split on all three. Otherwise a lone carriage return could start a line of its own.
    lines = "".join(f"data: {line}\n" for line in _LINE_END.split(data))
    return f"{lines}\n".encode()
