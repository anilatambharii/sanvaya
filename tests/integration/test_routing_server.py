"""Fallback and time limits over real sockets, with the OpenAI SDK as the client.

What a mock cannot show: that a call which is cut off really ends, that the provider's
connection is closed, and that retries stop once the client has gone.
"""

import time
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import openai
import pytest

from fake_provider import TEXT, Seen, fake_provider, serving
from sanvaya.config import load_settings
from sanvaya.gateway import base_url, build_server
from support import CLIENT_KEY, ENV, WriteConfig, client_key_entry, free_ports


def chain(alias: str, *models: str, **settings: Any) -> dict[str, Any]:
    targets = [{"provider": "up", "model": model} for model in models]
    return {"model": alias, "targets": targets, **settings}


ROUTES = [
    chain("after-error", "unavailable", "good", retries=0),
    chain("after-hang", "slow", "good", retries=0, timeout_seconds=0.5),
    chain("after-silence", "silent", "good", retries=0, timeout_seconds=0.5),
    chain("always-down", "unavailable", retries=5),
]


@contextmanager
def running(
    write_config: WriteConfig, port: int, provider_port: int, *, keys: bool
) -> Iterator[tuple[openai.OpenAI, Seen]]:
    with fake_provider(provider_port) as (url, seen):
        up = {"type": "openai_compatible", "base_url": url}
        config: dict[str, Any] = {
            "version": 0,
            "server": {"port": port},
            "providers": {"up": up},
            "routes": ROUTES,
        }
        if keys:
            config["client_keys"] = [client_key_entry()]
        settings = load_settings(write_config(config), ENV)
        client = openai.OpenAI(
            base_url=f"{base_url(settings)}/v1",
            api_key=CLIENT_KEY,
            max_retries=0,
            timeout=20,
            http_client=openai.DefaultHttpxClient(trust_env=False),
        )
        with serving(build_server(settings)), client:
            yield client, seen


def asked(seen: Seen) -> list[str]:
    return [body["model"] for _, _, body in seen.requests]


def say(client: openai.OpenAI, model: str, **extra: Any) -> Any:
    messages: Any = [{"role": "user", "content": "hi"}]
    return client.chat.completions.create(model=model, messages=messages, **extra)


@pytest.fixture
def ports() -> tuple[int, int]:
    first, second = free_ports(2)
    return first, second


@pytest.mark.parametrize(
    ("route", "first"),
    [("after-error", "unavailable"), ("after-hang", "slow")],
)
def test_the_next_target_answers(
    route: str, first: str, write_config: WriteConfig, ports: tuple[int, int]
) -> None:
    with running(write_config, *ports, keys=True) as (client, seen):
        started = time.monotonic()
        assert say(client, route).choices[0].message.content == TEXT
        assert time.monotonic() - started < 5
        assert asked(seen) == [first, "good"]


def test_a_silent_stream_is_dropped_and_the_next_target_streams(
    write_config: WriteConfig, ports: tuple[int, int]
) -> None:
    with running(write_config, *ports, keys=True) as (client, seen):
        chunks = list(say(client, "after-silence", stream=True))
        assert "".join(c.choices[0].delta.content or "" for c in chunks) == TEXT
        assert asked(seen) == ["silent", "good"]
        assert seen.silent_closed.wait(timeout=15), "the silent connection stayed open"


# Without client keys a middleware wraps the request, which must not hide the disconnect.
@pytest.mark.parametrize("keys", [True, False], ids=["with-keys", "without-keys"])
def test_retries_stop_when_the_client_has_gone(
    keys: bool, write_config: WriteConfig, ports: tuple[int, int]
) -> None:
    with running(write_config, *ports, keys=keys) as (client, seen):
        with pytest.raises(openai.APITimeoutError):
            say(client.with_options(timeout=1.5), "always-down")
        time.sleep(3)
        # Six attempts, a second apart, would be made for a client that stayed.
        assert 1 <= len(asked(seen)) <= 3
