"""The unmodified OpenAI SDK against a running gateway, over HTTP and over HTTPS.

The provider is simulated, so this shows conformance to our reading of the wire format, not
to a live service. Everything listens on loopback.
"""

import socket
from collections.abc import Iterator
from dataclasses import dataclass
from typing import Any

import openai
import pytest

from fake_provider import TEXT, Seen, fake_provider, serving, trusting
from sanvaya.config import load_settings
from sanvaya.gateway import base_url, build_server
from support import CLIENT_KEY, ENV, PROVIDER_KEY, Certificates, WriteConfig, client_key_entry

MODELS = {
    "default": "upstream-model",
    "limited": "rate-limited",
    "redirecting": "redirect",
    "breaking": "breaks",
    "endless": "endless",
}


@dataclass
class Gateway:
    client: openai.OpenAI
    seen: Seen
    url: str


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    for sock in sockets:
        sock.bind(("127.0.0.1", 0))
    ports = [sock.getsockname()[1] for sock in sockets]
    for sock in sockets:
        sock.close()
    return ports


NATIVE = {"claude": "anthropic", "gemini": "gemini"}


def gateway_config(provider_url: str, **provider: Any) -> dict[str, Any]:
    def entry(kind: str) -> dict[str, Any]:
        key = {"env": "OPENAI_API_KEY"}
        return {"type": kind, "base_url": provider_url, "api_key": key, **provider}

    return {
        "version": 0,
        "providers": {
            "up": entry("openai_compatible"),
            **{alias: entry(kind) for alias, kind in NATIVE.items()},
        },
        "routes": [
            *(
                {"model": alias, "targets": [{"provider": "up", "model": model}]}
                for alias, model in MODELS.items()
            ),
            *(
                {"model": alias, "targets": [{"provider": alias, "model": f"{alias}-sim"}]}
                for alias in NATIVE
            ),
        ],
    }


@pytest.fixture(params=["http", "https"])
def gateway(
    request: pytest.FixtureRequest, write_config: WriteConfig, certificates: Certificates
) -> Iterator[Gateway]:
    secure = request.param == "https"
    provider_port, port = free_ports(2)
    server: dict[str, Any] = {"port": port}
    if secure:
        server["tls"] = {
            "mode": "builtin",
            "cert_file": str(certificates.cert),
            "key_file": str(certificates.key),
        }
    provider = {"ca_bundle": str(certificates.ca)} if secure else {}
    with fake_provider(provider_port, certificates if secure else None) as (url, seen):
        config = gateway_config(url, **provider)
        config |= {"server": server, "client_keys": [client_key_entry()]}
        settings = load_settings(write_config(config), ENV)
        with serving(build_server(settings)):
            options: dict[str, Any] = {"trust_env": False}
            if secure:
                options["verify"] = trusting(certificates)
            client = openai.OpenAI(
                base_url=f"{base_url(settings)}/v1",
                api_key=CLIENT_KEY,
                max_retries=0,
                timeout=20,
                http_client=openai.DefaultHttpxClient(**options),
            )
            with client:
                yield Gateway(client, seen, base_url(settings))


def say(gateway: Gateway, model: str, **extra: Any) -> Any:
    messages: Any = [{"role": "user", "content": "hi"}]
    return gateway.client.chat.completions.create(model=model, messages=messages, **extra)


def test_models(gateway: Gateway) -> None:
    assert [model.id for model in gateway.client.models.list()] == [*MODELS, *NATIVE]


WEATHER: Any = {
    "type": "function",
    "function": {
        "name": "weather",
        "parameters": {"type": "object", "properties": {"city": {"type": "string"}}},
    },
}


def run_tool_loop(gateway: Gateway, model: str, *, stream: bool) -> str:
    """A whole tool conversation, written the way an application would write it."""
    completions = gateway.client.chat.completions
    messages: Any = [{"role": "user", "content": "weather in Pune?"}]
    if stream:
        with completions.stream(model=model, messages=messages, tools=[WEATHER]) as events:
            first = events.get_final_completion().choices[0]
        calls = first.message.tool_calls or []
        sent_back: Any = {
            "role": "assistant",
            "content": first.message.content,
            "tool_calls": [
                {
                    "id": c.id,
                    "type": "function",
                    "function": {"name": c.function.name, "arguments": c.function.arguments},
                }
                for c in calls
            ],
        }
    else:
        first = completions.create(model=model, messages=messages, tools=[WEATHER]).choices[0]
        calls = first.message.tool_calls or []
        sent_back = first.message.model_dump()  # nulls and all
    assert first.finish_reason == "tool_calls"
    messages += [sent_back]
    messages += [{"role": "tool", "tool_call_id": c.id, "content": "31 C"} for c in calls]
    answer = completions.create(model=model, messages=messages, tools=[WEATHER])
    return answer.choices[0].message.content or ""


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
@pytest.mark.parametrize("model", list(NATIVE))
def test_tool_use_through_a_translating_adapter(gateway: Gateway, model: str, stream: bool) -> None:
    # The simulated provider refuses the second request unless its own data comes back.
    assert run_tool_loop(gateway, model, stream=stream) == "31 C"
    assert all(CLIENT_KEY not in str(seen) for seen in gateway.seen.requests)


@pytest.mark.parametrize("model", list(NATIVE))
def test_plain_streams_through_a_translating_adapter(gateway: Gateway, model: str) -> None:
    chunks = list(say(gateway, model, stream=True, stream_options={"include_usage": True}))
    assert "".join(c.choices[0].delta.content or "" for c in chunks if c.choices) == "31 C"
    assert chunks[-1].usage.total_tokens == 5


def test_gemini_embeddings_as_the_sdk_asks_for_them(gateway: Gateway) -> None:
    # The SDK asks for base64 unless told otherwise, and decodes it itself.
    answer = gateway.client.embeddings.create(model="gemini", input=["a", "b"])
    assert [item.embedding for item in answer.data] == [[0.5, -0.25], [0.5, -0.25]]


def test_claude_embeddings_are_a_clear_error(gateway: Gateway) -> None:
    with pytest.raises(openai.BadRequestError, match="does not offer an embeddings API"):
        gateway.client.embeddings.create(model="claude", input="hi")


def test_chat(gateway: Gateway) -> None:
    answer = say(gateway, "default", temperature=0.2, extra_body={"anything": [1]})
    assert answer.choices[0].message.content == TEXT
    assert answer.usage.total_tokens == 5
    kind, headers, body = gateway.seen.requests[-1]
    assert kind == "chat"
    assert body["model"] == "upstream-model"
    assert (body["temperature"], body["anything"]) == (0.2, [1])  # passed through
    assert headers["authorization"] == f"Bearer {PROVIDER_KEY}"
    assert CLIENT_KEY not in str(headers) + str(body)
    assert headers["user-agent"].startswith("sanvaya/")  # not the client's headers


def test_chat_with_tools(gateway: Gateway) -> None:
    tool: Any = {"type": "function", "function": {"name": "lookup", "parameters": {}}}
    call = say(gateway, "default", tools=[tool]).choices[0].message.tool_calls[0]
    assert (call.id, call.function.name) == ("call_1", "lookup")


def test_stream(gateway: Gateway) -> None:
    chunks = list(say(gateway, "default", stream=True))
    assert "".join(c.choices[0].delta.content or "" for c in chunks) == TEXT
    assert chunks[-1].choices[0].finish_reason == "stop"


def test_a_stream_that_breaks_raises_and_is_not_taken_for_complete(gateway: Gateway) -> None:
    received = []
    with pytest.raises(openai.APIError, match="ended before the answer was complete"):
        received.extend(say(gateway, "breaking", stream=True))
    assert received


def test_a_client_that_leaves_closes_the_provider_stream(gateway: Gateway) -> None:
    with say(gateway, "endless", stream=True) as events:
        next(iter(events))
    assert gateway.seen.stream_closed.wait(timeout=15), "the provider stream stayed open"


def test_embeddings(gateway: Gateway) -> None:
    answer = gateway.client.embeddings.create(model="default", input="hi")
    assert answer.data[0].embedding == [0.5, -0.25]
    assert gateway.seen.requests[-1][2]["model"] == "upstream-model"


def test_errors_arrive_as_sdk_exceptions(gateway: Gateway) -> None:
    with pytest.raises(openai.NotFoundError):
        say(gateway, "unknown")
    with pytest.raises(openai.RateLimitError, match="slow down") as limited:
        say(gateway, "limited")
    assert limited.value.response.headers["retry-after"] == "7"
    with pytest.raises(openai.RateLimitError):
        say(gateway, "limited", stream=True)
    with pytest.raises(openai.InternalServerError, match="redirect"):
        say(gateway, "redirecting")
    assert all(kind != "redirect-followed" for kind, _, _ in gateway.seen.requests)
    with pytest.raises(openai.AuthenticationError):
        stranger = gateway.client.with_options(api_key="wrong")  # pragma: allowlist secret
        say(Gateway(stranger, gateway.seen, ""), "default")


@pytest.mark.parametrize("trusted", [False, True])
def test_an_untrusted_provider_certificate_is_refused(
    trusted: bool, write_config: WriteConfig, certificates: Certificates
) -> None:
    provider_port, port = free_ports(2)
    with fake_provider(provider_port, certificates) as (url, seen):
        provider = {"ca_bundle": str(certificates.ca)} if trusted else {}
        config = gateway_config(url, **provider) | {"server": {"port": port}}
        settings = load_settings(write_config(config), ENV)
        client = openai.OpenAI(
            base_url=f"{base_url(settings)}/v1",
            api_key="unused",  # pragma: allowlist secret
            max_retries=0,
            http_client=openai.DefaultHttpxClient(trust_env=False),
        )
        with serving(build_server(settings)), client:
            gateway = Gateway(client, seen, "")
            if trusted:
                assert say(gateway, "default").choices[0].message.content == TEXT
            else:
                with pytest.raises(openai.InternalServerError, match="ConnectError"):
                    say(gateway, "default")
                assert seen.requests == []  # nothing, and no key, reached the provider
