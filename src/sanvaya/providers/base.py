"""The interface every provider adapter implements.

Requests and answers use the OpenAI Chat Completions and Embeddings shapes. An adapter for
another wire format translates to and from them, and refuses what it cannot translate.
"""

from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager
from typing import Any, Protocol

JsonObject = dict[str, Any]


class Provider(Protocol):
    async def chat(self, request: Mapping[str, Any], model: str) -> JsonObject:
        """Answer a chat request with the provider's ``model``."""
        ...

    def chat_stream(
        self, request: Mapping[str, Any], model: str
    ) -> AbstractAsyncContextManager[AsyncIterator[str]]:
        """Open a streamed chat answer.

        Entering raises ``ProviderError`` if the provider refuses the request. The iterator
        yields the data of each event, ending with ``[DONE]``, and raises ``ProviderError``
        if the stream breaks.
        """
        ...

    async def embeddings(self, request: Mapping[str, Any], model: str) -> JsonObject:
        """Answer an embeddings request with the provider's ``model``."""
        ...

    async def aclose(self) -> None:
        """Close network connections."""
        ...
