"""Problems found by a review on 2026-12-03, each with the test that failed before the fix."""

import asyncio
from typing import ClassVar

import httpx
import pytest
from pydantic import SecretStr

from mocked_gateway import QUESTION, MockedGateway, error_of
from sanvaya.config.network import check_endpoint_url
from sanvaya.providers.errors import ProviderError
from sanvaya.providers.http import UpstreamHttp, clean_retry_after
from support import CLIENT_KEY, WriteConfig


def refusal(**headers: bytes) -> httpx.Response:
    return httpx.Response(
        429,
        headers=[(name.encode(), value) for name, value in headers.items()],
        json={"error": {"message": "slow down"}},
    )


@pytest.mark.parametrize(
    ("value", "kept"),
    [
        (b"7", "7"),
        (b"Wed, 21 Oct 2026 07:28:00 GMT", "Wed, 21 Oct 2026 07:28:00 GMT"),
        (b"fake-key-for-review-0123456789", None),
        (b"x" * 70_000, None),
        ("é€".encode(), None),
        (b"1" * 40, None),
        (b"", None),
    ],
    ids=["seconds", "date", "text", "long", "non-ascii", "many-digits", "empty"],
)
def test_a_provider_retry_after_is_passed_on_only_if_it_is_a_wait(
    value: bytes, kept: str | None, write_config: WriteConfig
) -> None:
    gateway = MockedGateway(write_config, "openai")
    gateway.answers = [refusal(**{"retry-after": value})]
    response = gateway.chat(QUESTION)
    assert response.status_code == 429
    assert response.headers.get("retry-after") == kept


def test_clean_retry_after_handles_none() -> None:
    assert clean_retry_after(None) is None


@pytest.mark.parametrize("number", ["1e999", "-1e999", "1E400"])
def test_a_number_too_large_for_a_float_is_refused_before_anything_is_sent(
    number: str, write_config: WriteConfig
) -> None:
    gateway = MockedGateway(write_config, "openai")

    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=gateway.app, raise_app_exceptions=False)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            message = '{"role":"user","content":"hi"}'
            body = f'{{"model":"m","messages":[{message}],"temperature":{number}}}'
            return await client.post(
                "/v1/chat/completions",
                content=body.encode(),
                headers={
                    "Authorization": f"Bearer {CLIENT_KEY}",
                    "content-type": "application/json",
                },
            )

    response = asyncio.run(send())
    assert error_of(response) == (400, "invalid_json")
    assert gateway.requests == []


def test_a_body_that_cannot_be_encoded_is_refused_without_calling_the_provider() -> None:
    calls: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={})

    async def attempt() -> ProviderError:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            upstream = UpstreamHttp(
                client, base_url="https://up.example", headers={}, secret=SecretStr("k" * 20)
            )
            with pytest.raises(ProviderError) as raised:
                await upstream.post_json("/x", {"temperature": float("inf")})
            return raised.value

    error = asyncio.run(attempt())
    assert (error.status, error.nothing_sent, error.may_have_cost) == (400, True, False)
    assert calls == []


@pytest.mark.parametrize(
    "url",
    [
        "http://127.0.0.1:9/v1\r\nX-Evil: 1",
        "http://127.0.0.1:9/v1\n",
        "https://ex ample.com/v1",
        "https://good.example/v1\t/x",
        "https://good.example/v1/../../x",
        "https://good.example/..",
    ],
    ids=["crlf", "newline", "space", "tab", "dot-dot", "dot-dot-end"],
)
def test_a_base_url_with_hidden_or_climbing_parts_is_refused(url: str) -> None:
    with pytest.raises(ValueError, match=r"control characters|'\.\.'"):
        check_endpoint_url(url)


def test_an_ordinary_base_url_is_still_accepted() -> None:
    check_endpoint_url("https://api.example.com/v1")
    check_endpoint_url("http://127.0.0.1:8000/v1/")


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("max_tokens", 100000.0),
        ("max_tokens", "100000"),
        ("max_tokens", True),
        ("max_tokens", 0),
        ("max_completion_tokens", 1e6),
        ("n", "50"),
        ("n", 50.0),
    ],
)
def test_a_count_that_is_not_a_whole_number_is_refused_not_forwarded(
    field: str, value: object, write_config: WriteConfig
) -> None:
    gateway = MockedGateway(write_config, "openai")
    response = gateway.post({"model": "m", "messages": [QUESTION], field: value})
    assert error_of(response) == (400, "invalid_request")
    assert gateway.requests == []


def test_whole_counts_are_still_forwarded(write_config: WriteConfig) -> None:
    gateway = MockedGateway(write_config, "openai")
    gateway.answers = [
        httpx.Response(
            200,
            json={
                "id": "x",
                "model": "m",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "hi"},
                        "finish_reason": "stop",
                    }
                ],
            },
        )
    ]
    response = gateway.post({"model": "m", "messages": [QUESTION], "max_tokens": 50, "n": 1})
    assert response.status_code == 200
    assert gateway.sent()["max_tokens"] == 50


@pytest.mark.parametrize("path", ["/healthz/", "/v1/models/"])
def test_a_path_with_a_trailing_slash_is_not_redirected_to_the_host_header(
    path: str, write_config: WriteConfig
) -> None:
    gateway = MockedGateway(write_config, "openai")

    async def get() -> httpx.Response:
        transport = httpx.ASGITransport(app=gateway.app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            return await client.get(path, headers={"Host": "evil.example"})

    response = asyncio.run(get())
    assert response.status_code != 307
    assert "location" not in response.headers


def test_a_client_that_leaves_mid_body_is_not_a_server_error(write_config: WriteConfig) -> None:
    from starlette.requests import ClientDisconnect  # noqa: PLC0415

    from sanvaya.gateway.body import read_json_object  # noqa: PLC0415
    from sanvaya.request_error import RequestError  # noqa: PLC0415

    class Gone:
        headers: ClassVar[dict[str, str]] = {"content-type": "application/json"}

        async def stream(self):  # type: ignore[no-untyped-def]
            raise ClientDisconnect
            yield b""  # pragma: no cover

    with pytest.raises(RequestError) as raised:
        asyncio.run(read_json_object(Gone(), 1000))  # type: ignore[arg-type]
    assert raised.value.code == "client_gone"
