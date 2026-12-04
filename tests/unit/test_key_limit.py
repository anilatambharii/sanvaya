"""A client key's limit on requests running at once."""

import asyncio
from typing import Any

import httpx

from sanvaya.config.settings import ClientKey, digest_key
from sanvaya.gateway.keylimit import KeyLimit

BUSY = "busy-client-key-" + "a" * 30  # pragma: allowlist secret
FREE = "free-client-key-" + "b" * 30  # pragma: allowlist secret
OPEN = "open-client-key-" + "c" * 30  # pragma: allowlist secret


def keys() -> tuple[ClientKey, ...]:
    return (
        ClientKey("busy", "t", digest_key(BUSY), None, frozenset(), 2),
        ClientKey("free", "t", digest_key(FREE), None, frozenset(), 1),
        ClientKey("open", "t", digest_key(OPEN), None, frozenset(), None),
    )


class Slow:
    """An application that holds each request until it is told to finish."""

    def __init__(self) -> None:
        self.release = asyncio.Event()
        self.started = 0

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        self.started += 1
        await self.release.wait()
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})


def test_a_key_cannot_run_more_requests_than_its_limit() -> None:
    async def scenario() -> None:
        slow = Slow()
        transport = httpx.ASGITransport(app=KeyLimit(slow, keys()))  # type: ignore[arg-type]
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:

            def call(key: str) -> asyncio.Task[httpx.Response]:
                return asyncio.create_task(
                    client.get("/", headers={"Authorization": f"Bearer {key}"})
                )

            first, second = call(BUSY), call(BUSY)
            await asyncio.sleep(0.1)
            refused = await call(BUSY)
            assert refused.status_code == 429
            assert refused.json()["error"]["code"] == "too_many_concurrent_requests"
            assert refused.headers["retry-after"] == "1"
            assert slow.started == 2  # the third never reached the application
            other = call(FREE)  # another key has its own share
            await asyncio.sleep(0.1)
            assert slow.started == 3
            slow.release.set()
            assert [r.status_code for r in await asyncio.gather(first, second, other)] == [200] * 3
            assert (await call(BUSY)).status_code == 200  # the slot was given back

    asyncio.run(scenario())


def test_a_key_without_a_limit_and_an_unknown_caller_are_passed_on() -> None:
    async def scenario() -> None:
        slow = Slow()
        slow.release.set()
        transport = httpx.ASGITransport(app=KeyLimit(slow, keys()))  # type: ignore[arg-type]
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            for token in (OPEN, "wrong-key-" + "z" * 30):
                replies = await asyncio.gather(
                    *(
                        client.get("/", headers={"Authorization": f"Bearer {token}"})
                        for _ in range(6)
                    )
                )
                assert {r.status_code for r in replies} == {200}
            assert (await client.get("/")).status_code == 200

    asyncio.run(scenario())


def test_a_failing_request_gives_its_slot_back() -> None:
    async def broken(scope: Any, receive: Any, send: Any) -> None:
        raise RuntimeError("boom")

    async def scenario() -> None:
        limited = KeyLimit(broken, keys())
        transport = httpx.ASGITransport(app=limited, raise_app_exceptions=False)  # type: ignore[arg-type]
        async with httpx.AsyncClient(transport=transport, base_url="http://t") as client:
            for _ in range(5):
                reply = await client.get("/", headers={"Authorization": f"Bearer {FREE}"})
                assert reply.status_code == 500  # never 429: the slot is released each time

    asyncio.run(scenario())
