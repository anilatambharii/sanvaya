"""Read server-sent events.

``httpx``'s line splitting also breaks on characters such as U+2028, which may appear
unescaped inside a JSON string, so lines are split here on line feeds only.
"""

from collections.abc import AsyncIterator

MAX_EVENT_BYTES = 10 * 1024 * 1024


class SseError(Exception):
    """The stream is not usable."""


async def event_data(chunks: AsyncIterator[bytes]) -> AsyncIterator[str]:
    """Yield the data of each complete event. An unfinished event at the end is dropped."""
    pending = bytearray()
    data: list[bytes] = []
    size = 0
    async for chunk in chunks:
        pending += chunk
        *lines, rest = pending.split(b"\n")
        pending = bytearray(rest)
        for raw in lines:
            line = bytes(raw).removesuffix(b"\r")
            if not line:
                if data:
                    yield _decode(b"\n".join(data))
                data, size = [], 0
            elif line.startswith(b"data:"):
                value = line[len(b"data:") :].removeprefix(b" ")
                data.append(value)
                size += len(value)
        if size + len(pending) > MAX_EVENT_BYTES:
            raise SseError("an event is too large")


def _decode(data: bytes) -> str:
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise SseError("an event is not valid UTF-8") from None
