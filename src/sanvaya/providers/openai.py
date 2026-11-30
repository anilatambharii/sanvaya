"""OpenAI and OpenAI-compatible servers: the request and the answer pass through.

Only ``model`` is replaced, with the provider's model name.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx

from sanvaya.providers.chat_format import JsonObject
from sanvaya.providers.errors import broken_stream
from sanvaya.providers.http import UpstreamHttp
from sanvaya.providers.sse import SseError, event_data
from sanvaya.providers.toolstate import TurnMemory

DEFAULT_BASE_URL = "https://api.openai.com/v1"
DONE = "[DONE]"


class OpenAIProvider:
    def __init__(self, upstream: UpstreamHttp, client: httpx.AsyncClient) -> None:
        self._upstream = upstream
        self._client = client

    # ``memory`` is not needed: what a tool conversation needs is in the messages themselves.
    async def chat(
        self,
        request: Mapping[str, Any],
        model: str,
        memory: TurnMemory,  # noqa: ARG002
    ) -> JsonObject:
        return await self._upstream.post_json("/chat/completions", {**request, "model": model})

    @asynccontextmanager
    async def chat_stream(
        self,
        request: Mapping[str, Any],
        model: str,
        memory: TurnMemory,  # noqa: ARG002
    ) -> AsyncIterator[AsyncIterator[str]]:
        body = {**request, "model": model}
        async with self._upstream.stream("/chat/completions", body) as response:
            yield _events(response)

    async def embeddings(self, request: Mapping[str, Any], model: str) -> JsonObject:
        return await self._upstream.post_json("/embeddings", {**request, "model": model})

    async def aclose(self) -> None:
        await self._client.aclose()


async def _events(response: httpx.Response) -> AsyncIterator[str]:
    try:
        async for data in event_data(response.aiter_bytes()):
            yield data
            if data == DONE:
                return
    except httpx.HTTPError:
        raise broken_stream(retryable=True) from None
    except SseError:
        raise broken_stream() from None
    raise broken_stream(retryable=True)  # it ended without saying it was complete
