"""What the adapters for other wire formats share."""

import json
from collections.abc import AsyncIterator
from typing import Any, TypeVar

import httpx

from sanvaya.providers.chat_format import JsonObject
from sanvaya.providers.errors import bad_answer, broken_stream
from sanvaya.providers.sse import SseError, event_data

T = TypeVar("T")


def expect(value: Any, kind: type[T]) -> T:
    """Check the type of something in a provider's answer."""
    if not isinstance(value, kind) or (kind is int and isinstance(value, bool)):
        raise bad_answer("The provider's answer does not have the expected shape.")
    return value


async def json_events(response: httpx.Response) -> AsyncIterator[JsonObject]:
    """Yield each event of a stream as an object. A broken stream raises ``ProviderError``."""
    try:
        async for data in event_data(response.aiter_bytes()):
            value = json.loads(data)
            if not isinstance(value, dict):
                raise broken_stream("The provider sent an event that is not a JSON object.")
            yield value
    except httpx.HTTPError:
        raise broken_stream(retryable=True) from None
    except (SseError, ValueError, RecursionError):
        raise broken_stream() from None
