"""Open a provider's stream as far as its first data.

Nothing has reached the client until then, so a stream that fails before it can still be
retried or answered by another target. After it, a failure ends the client's stream.
"""

from collections.abc import AsyncIterator
from contextlib import AbstractAsyncContextManager
from dataclasses import dataclass

from sanvaya.providers.errors import broken_stream


@dataclass
class OpenStream:
    first: str
    rest: AsyncIterator[str]
    context: AbstractAsyncContextManager[AsyncIterator[str]]
    closed: bool = False

    async def events(self) -> AsyncIterator[str]:
        yield self.first
        async for data in self.rest:
            yield data

    async def close(self) -> None:
        """Close the provider's connection. Safe to call more than once."""
        if not self.closed:
            self.closed = True
            await self.context.__aexit__(None, None, None)


async def open_stream(context: AbstractAsyncContextManager[AsyncIterator[str]]) -> OpenStream:
    rest = await context.__aenter__()
    try:
        first = await anext(rest)
    except StopAsyncIteration:
        await context.__aexit__(None, None, None)
        raise broken_stream(retryable=True) from None
    except BaseException:  # also when the attempt runs out of time
        await context.__aexit__(None, None, None)
        raise
    return OpenStream(first, rest, context)
