"""Chat and embeddings with a mocked provider, including every way an answer can go wrong."""

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from typing import Any

import httpx
import pytest

from sanvaya.config import load_settings
from sanvaya.gateway import create_app
from sanvaya.providers.sse import MAX_EVENT_BYTES, SseError, event_data
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig, base_config, client_key_entry

Handler = Callable[[httpx.Request], httpx.Response]
CHAT = {"model": "fast", "messages": [{"role": "user", "content": "hi"}]}
AUTH = {"Authorization": f"Bearer {CLIENT_KEY}"}


def ok(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json={"id": "1"})


def post(
    write_config: WriteConfig,
    handler: Handler = ok,
    *,
    path: str = "/v1/chat/completions",
    body: Any = CHAT,
    headers: dict[str, str] | None = None,
    content: bytes | None = None,
    **config: Any,
) -> httpx.Response:
    settings = load_settings(write_config(client_keys=[client_key_entry()], **config), ENV)
    app = create_app(settings, transport=lambda _: httpx.MockTransport(handler))

    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            return await client.post(
                path,
                content=json.dumps(body).encode() if content is None else content,
                headers={"Content-Type": "application/json", **AUTH, **(headers or {})},
            )

    return asyncio.run(send())


def error(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["error"]["code"]


@pytest.mark.parametrize(
    ("base_url", "expected"),
    [
        (None, "https://api.openai.com/v1/chat/completions"),
        ("https://proxy.example/openai/v1/", "https://proxy.example/openai/v1/chat/completions"),
    ],
)
def test_where_requests_go(base_url: str | None, expected: str, write_config: WriteConfig) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(request)

    providers = base_config()["providers"]
    if base_url:
        providers["openai"]["base_url"] = base_url
    assert post(write_config, handler, providers=providers).status_code == 200
    assert str(seen[0].url) == expected


def test_a_provider_without_a_key_gets_no_authorization(write_config: WriteConfig) -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return ok(request)

    local = {"type": "openai_compatible", "base_url": "http://localhost:1234/v1"}
    routes = [{"model": "fast", "targets": [{"provider": "local", "model": "m"}]}]
    post(write_config, handler, providers={"local": local}, routes=routes)
    assert "authorization" not in seen[0].headers


def test_only_the_first_target_is_used_and_check_says_so(write_config: WriteConfig) -> None:
    targets = [{"provider": "openai", "model": m} for m in ("first", "second")]
    routes = [{"model": "fast", "targets": targets}]
    asked: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(json.loads(request.content)["model"])
        return httpx.Response(500)

    assert post(write_config, handler, routes=routes).status_code == 502
    assert asked == ["first"]
    settings = load_settings(write_config(routes=routes), ENV)
    assert any("only the first target" in warning for warning in settings.warnings)


@pytest.mark.parametrize("path", ["/v1/chat/completions", "/v1/embeddings"])
def test_a_client_key_is_required(path: str, write_config: WriteConfig) -> None:
    def never(_: httpx.Request) -> httpx.Response:
        raise AssertionError("the provider must not be called")

    response = post(write_config, never, path=path, headers={"Authorization": "Bearer no"})
    assert error(response) == (401, "invalid_api_key")


def test_a_route_outside_the_keys_list_looks_unknown(write_config: WriteConfig) -> None:
    settings = load_settings(write_config(client_keys=[client_key_entry(routes=["smart"])]), ENV)
    app = create_app(settings, transport=lambda _: httpx.MockTransport(ok))

    async def send(model: str) -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            body = {**CHAT, "model": model}
            return await client.post("/v1/chat/completions", json=body, headers=AUTH)

    denied, unknown = asyncio.run(send("fast")), asyncio.run(send("nothing"))
    assert error(denied) == (404, "model_not_found")
    assert denied.json() == unknown.json()
    assert asyncio.run(send("smart")).status_code == 200


def test_unbuilt_provider_types_are_refused(write_config: WriteConfig) -> None:
    providers = {"openai": {"type": "anthropic", "api_key": {"env": "OPENAI_API_KEY"}}}
    assert error(post(write_config, providers=providers)) == (400, "provider_not_supported")


@pytest.mark.parametrize(
    ("body", "code"),
    [
        ([], "invalid_request"),
        ({"messages": [1]}, "invalid_request"),
        ({"model": "", "messages": [1]}, "invalid_request"),
        ({"model": 3, "messages": [1]}, "invalid_request"),
        ({"model": "fast"}, "invalid_request"),
        ({"model": "fast", "messages": []}, "invalid_request"),
        ({**CHAT, "stream": "yes"}, "invalid_request"),
    ],
)
def test_bad_chat_requests(body: Any, code: str, write_config: WriteConfig) -> None:
    assert error(post(write_config, body=body)) == (400, code)


def test_embeddings_need_input(write_config: WriteConfig) -> None:
    response = post(write_config, path="/v1/embeddings", body={"model": "fast"})
    assert error(response) == (400, "invalid_request")


@pytest.mark.parametrize(
    "content",
    [b"{", b'{"model": NaN}', b"\xff\xfe\x00", b"[" * 100_000],
    ids=["truncated", "nan", "not-utf8", "too-deep"],
)
def test_invalid_json(content: bytes, write_config: WriteConfig) -> None:
    assert error(post(write_config, content=content)) == (400, "invalid_json")


def test_only_json_is_accepted(write_config: WriteConfig) -> None:
    response = post(write_config, headers={"Content-Type": "text/plain"})
    assert error(response) == (415, "unsupported_media_type")


def test_request_size_is_limited(write_config: WriteConfig) -> None:
    server = {"max_request_bytes": 1024}
    big = {**CHAT, "padding": "x" * 2000}
    assert error(post(write_config, body=big, server=server)) == (413, "request_too_large")
    assert post(write_config, server=server).status_code == 200


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (httpx.Response(401, json={"error": {"message": "bad key"}}), (502, "upstream_auth_error")),
        (httpx.Response(403), (502, "upstream_auth_error")),
        (httpx.Response(302, headers={"Location": "https://x"}), (502, "upstream_bad_response")),
        (httpx.Response(400, json={"error": {"message": "no"}}), (400, "upstream_refused")),
        (httpx.Response(404, text="nope"), (404, "upstream_refused")),
        (httpx.Response(422, json={"error": {"message": 7}}), (422, "upstream_refused")),
        (httpx.Response(429), (429, "upstream_rate_limited")),
        (httpx.Response(500, text="stack trace"), (502, "upstream_error")),
        (httpx.Response(200, text="not json"), (502, "upstream_bad_response")),
        (httpx.Response(200, json=[1]), (502, "upstream_bad_response")),
    ],
)
def test_upstream_answers(
    answer: httpx.Response, expected: tuple[int, str], write_config: WriteConfig
) -> None:
    response = post(write_config, lambda _: answer)
    assert error(response) == expected
    assert "stack trace" not in response.text
    assert "bad key" not in response.text


@pytest.mark.parametrize(
    ("raised", "expected"),
    [
        (httpx.ReadTimeout("slow"), (504, "upstream_timeout")),
        (httpx.ConnectError("https://secret-host"), (502, "upstream_connection_error")),
    ],
)
def test_transport_failures(
    raised: Exception, expected: tuple[int, str], write_config: WriteConfig
) -> None:
    def fail(_: httpx.Request) -> httpx.Response:
        raise raised

    response = post(write_config, fail)
    assert error(response) == expected
    assert "secret-host" not in response.text


def test_a_provider_message_never_carries_the_provider_key(write_config: WriteConfig) -> None:
    message = f"key {PROVIDER_KEY} cannot use this model " + "x" * 5000
    answer = httpx.Response(400, json={"error": {"message": message}})
    response = post(write_config, lambda _: answer)
    assert PROVIDER_KEY not in response.text
    shown = response.json()["error"]["message"]
    assert "[provider key]" in shown
    assert len(shown) <= 2000


def test_a_stream_request_answered_without_a_stream(write_config: WriteConfig) -> None:
    response = post(write_config, body={**CHAT, "stream": True})
    assert error(response) == (502, "upstream_bad_response")


def sse(content: bytes) -> Handler:
    return lambda _: httpx.Response(
        200, content=content, headers={"content-type": "text/event-stream"}
    )


@pytest.mark.parametrize("content", [b"", b"data: {}\n\n", b"data: \xff\n\n"])
def test_a_broken_stream_ends_with_an_error_and_no_done(
    content: bytes, write_config: WriteConfig
) -> None:
    response = post(write_config, sse(content), body={**CHAT, "stream": True})
    last = response.text.strip().split("\n\n")[-1]
    assert json.loads(last.removeprefix("data: "))["error"]["code"] == "upstream_stream_error"
    assert "[DONE]" not in response.text


def test_a_complete_stream_is_relayed(write_config: WriteConfig) -> None:
    content = b": comment\r\nevent: x\r\ndata: {\r\ndata: }\r\n\r\ndata: [DONE]\n\ndata: late\n\n"
    response = post(write_config, sse(content), body={**CHAT, "stream": True})
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.text == "data: {\ndata: }\n\ndata: [DONE]\n\n"


def read_events(chunks: list[bytes]) -> list[str]:
    async def source() -> AsyncIterator[bytes]:
        for piece in chunks:
            yield piece

    async def collect() -> list[str]:
        return [data async for data in event_data(source())]

    return asyncio.run(collect())


def test_events_split_at_any_byte() -> None:
    raw = "data: a\u2028b \u00e9\r\n\r\ndata:c\n\ndata: unfinished".encode()
    assert read_events([raw[i : i + 1] for i in range(len(raw))]) == ["a\u2028b \u00e9", "c"]


@pytest.mark.parametrize(
    "chunks",
    [[b"data: " + b"x" * (MAX_EVENT_BYTES + 1)], [b"data: " + b"x" * 1024 * 1024 + b"\n"] * 11],
    ids=["one-line", "many-lines"],
)
def test_an_endless_event_is_refused(chunks: list[bytes]) -> None:
    with pytest.raises(SseError, match="too large"):
        read_events(chunks)


def test_proxy_variables_are_ignored(
    write_config: WriteConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HTTPS_PROXY", "http://proxy.invalid:3128")
    settings = load_settings(write_config(), ENV)
    from sanvaya.providers.http import new_client  # noqa: PLC0415

    client = new_client(ca_context=settings.ca_contexts.get("openai"))
    assert not client.trust_env
    assert not client.follow_redirects
    asyncio.run(client.aclose())


def test_shutting_down_closes_provider_connections(write_config: WriteConfig) -> None:
    app = create_app(load_settings(write_config(), ENV))

    async def cycle() -> None:
        async with app.router.lifespan_context(app):
            pass

    asyncio.run(cycle())
