"""A provider answer that holds the gateway's provider key is dropped, in whole or in a stream."""

import asyncio
import base64
import time
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from sanvaya.providers.errors import ProviderError
from sanvaya.providers.http import MAX_UPSTREAM_MESSAGE, KeyWatch, UpstreamHttp
from sanvaya.providers.sse import SseError, event_data

KEY = "fake-provider-key-0123456789abcdefghijklmnop"  # pragma: allowlist secret


def upstream_for(
    handler: Callable[[httpx.Request], httpx.Response],
) -> tuple[httpx.AsyncClient, UpstreamHttp]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    return client, UpstreamHttp(
        client, base_url="https://up.example", headers={}, secret=SecretStr(KEY)
    )


@pytest.mark.parametrize(
    "form",
    [KEY, base64.b64encode(KEY.encode()).decode(), KEY.replace("-", "%2D")],
    ids=["plain", "base64", "not-a-known-form"],
)
def test_a_successful_answer_with_the_key_is_dropped(form: str) -> None:
    async def attempt() -> object:
        client, upstream = upstream_for(
            lambda _request: httpx.Response(200, json={"choices": [{"text": f"my key is {form}"}]})
        )
        async with client:
            return await upstream.post_json("/x", {})

    if form == KEY.replace("-", "%2D"):
        # Changed in a way that is not searched for: still passed on. This is the stated gap.
        assert asyncio.run(attempt())
        return
    with pytest.raises(ProviderError) as raised:
        asyncio.run(attempt())
    assert raised.value.code == "upstream_leaked_key"
    assert KEY not in raised.value.message
    assert raised.value.may_have_cost


def test_an_ordinary_answer_is_passed_on() -> None:
    async def attempt() -> dict[str, object]:
        client, upstream = upstream_for(lambda _r: httpx.Response(200, json={"ok": True}))
        async with client:
            return await upstream.post_json("/x", {})

    assert asyncio.run(attempt()) == {"ok": True}


def test_the_key_split_across_two_chunks_is_still_noticed() -> None:
    watch = KeyWatch(KEY)
    assert not watch.sees(b"data: " + KEY.encode()[:15])
    assert watch.sees(KEY.encode()[15:] + b"\n\n")


def test_a_chunk_without_the_key_is_not_a_leak() -> None:
    watch = KeyWatch(KEY)
    assert not any(watch.sees(b"data: hello world\n\n") for _ in range(3))


def test_a_stream_that_carries_the_key_ends_as_a_broken_stream() -> None:
    chunks = [b"data: one\n\n", f"data: the key {KEY}\n\n".encode(), b"data: three\n\n"]

    async def attempt() -> list[str]:
        client, upstream = upstream_for(
            lambda _r: httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                content=b"".join(chunks),
            )
        )
        seen: list[str] = []
        async with client, upstream.stream("/x", {}) as response:
            async for data in event_data(response.aiter_bytes()):
                seen.append(data)
        return seen

    with pytest.raises(SseError):
        asyncio.run(attempt())


def test_a_huge_provider_message_does_not_stall_and_is_cut() -> None:
    message = "x" * 20_000_000 + KEY
    body = {"error": {"message": f"{KEY} " + message}}

    async def attempt() -> str:
        client, upstream = upstream_for(lambda _r: httpx.Response(400, json=body))
        async with client:
            with pytest.raises(ProviderError) as raised:
                await upstream.post_json("/x", {})
        return raised.value.message

    started = time.monotonic()
    shown = asyncio.run(attempt())
    assert time.monotonic() - started < 5
    assert KEY not in shown and len(shown) <= MAX_UPSTREAM_MESSAGE
