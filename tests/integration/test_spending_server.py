"""Budgets and Passports over real sockets, with the OpenAI SDK as the client.

What a mock cannot show: that the SDK does not retry a budget refusal, and that a stream's
charge is settled when the client goes away in the middle of it.
"""

import json
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest

from fake_provider import TEXT, Seen, fake_provider, serving
from sanvaya.config import load_settings
from sanvaya.gateway import base_url, build_server
from support import CLIENT_KEY, ENV, WriteConfig, client_key_entry, free_ports

MODELS = {"default": "upstream-model", "endless": "endless", "tight": "upstream-model"}


@contextmanager
def running(
    write_config: WriteConfig, path: Path, *, keys: bool = True
) -> Iterator[tuple[openai.OpenAI, Seen, list[str]]]:
    port, provider_port = free_ports(2)
    with fake_provider(provider_port) as (url, seen):
        config: dict[str, Any] = {
            "version": 0,
            "server": {"port": port},
            "providers": {"up": {"type": "openai_compatible", "base_url": url}},
            "routes": [
                {"model": alias, "targets": [{"provider": "up", "model": model}], "retries": 0}
                for alias, model in MODELS.items()
            ],
            "store": {"sqlite_path": str(path)},
            "prices": [
                {
                    "provider": "up",
                    "model": model,
                    "input_usd_per_million": 1,
                    "output_usd_per_million": 1,
                }
                for model in sorted(set(MODELS.values()))
            ],
            "budgets": [
                {"name": "tiny", "route": "tight", "period": "day", "limit_usd": "0.000001"}
            ],
        }
        if keys:
            config["client_keys"] = [client_key_entry()]
        settings = load_settings(write_config(config), ENV)
        sent: list[str] = []
        http_client = openai.DefaultHttpxClient(
            trust_env=False, event_hooks={"request": [lambda r: sent.append(str(r.url))]}
        )
        client = openai.OpenAI(
            base_url=f"{base_url(settings)}/v1",
            api_key=CLIENT_KEY,
            max_retries=2,
            timeout=20,
            http_client=http_client,
        )
        with serving(build_server(settings)), client:
            yield client, seen, sent


def query(path: Path, text: str) -> list[tuple[Any, ...]]:
    with closing(sqlite3.connect(path)) as db:
        return db.execute(text).fetchall()


def eventually(path: Path, text: str, expected: list[tuple[Any, ...]]) -> None:
    deadline = time.monotonic() + 15
    while query(path, text) != expected:
        assert time.monotonic() < deadline, query(path, text)
        time.sleep(0.05)


def recorded(path: Path, status: str, reason: str, output_tokens: int) -> None:
    """Wait for the one Passport to be finished, then check it."""
    eventually(path, "SELECT status, stop_reason FROM passports", [(status, reason)])
    ((body,),) = query(path, "SELECT body FROM passports")
    passport = json.loads(body)
    assert passport["stopped"]["tokens"]["output"] == output_tokens
    assert passport["header"]["audit"] != "not applicable"


def say(client: openai.OpenAI, model: str, **extra: Any) -> Any:
    messages: Any = [{"role": "user", "content": "hi"}]
    return client.chat.completions.create(model=model, messages=messages, **extra)


def test_the_sdk_does_not_retry_a_budget_refusal(write_config: WriteConfig, tmp_path: Path) -> None:
    with running(write_config, tmp_path / "s.db") as (client, seen, sent):
        with pytest.raises(openai.RateLimitError) as refused:
            say(client, "tight")
        assert refused.value.code == "budget_exceeded"
        assert len(sent) == 1
        assert seen.requests == []
        recorded(tmp_path / "s.db", "failed", "budget_exceeded", 0)


@pytest.mark.parametrize("keys", [True, False], ids=["with-keys", "without-keys"])
def test_a_stream_is_recorded_when_it_completes(
    keys: bool, write_config: WriteConfig, tmp_path: Path
) -> None:
    path = tmp_path / "s.db"
    with running(write_config, path, keys=keys) as (client, seen, _):
        chunks = list(say(client, "default", stream=True))
        assert "".join(c.choices[0].delta.content or "" for c in chunks) == TEXT
        assert seen.requests[0][2]["stream_options"] == {"include_usage": True}
        eventually(path, "SELECT COUNT(*) FROM spend", [(1,)])
        eventually(path, "SELECT COUNT(*) FROM reservations", [(0,)])
        ((tokens,),) = query(path, "SELECT output_tokens FROM spend")
        recorded(path, "completed", "completed", tokens)


@pytest.mark.parametrize("keys", [True, False], ids=["with-keys", "without-keys"])
def test_a_stream_the_client_leaves_is_charged_and_not_left_held(
    keys: bool, write_config: WriteConfig, tmp_path: Path
) -> None:
    path = tmp_path / "s.db"
    with running(write_config, path, keys=keys) as (client, seen, _):
        stream = say(client, "endless", stream=True, max_tokens=500)
        next(iter(stream))
        assert query(path, "SELECT COUNT(*) FROM reservations") == [(1,)]
        stream.close()
        eventually(path, "SELECT output_tokens, usage_source FROM spend", [(500, "estimated")])
        eventually(path, "SELECT COUNT(*) FROM reservations", [(0,)])
        assert seen.stream_closed.wait(timeout=15)
        recorded(path, "failed", "interrupted", 500)


def test_a_client_that_leaves_before_reading_is_charged(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    path = tmp_path / "s.db"
    with running(write_config, path) as (client, _, _sent):
        with httpx.Client(trust_env=False, timeout=10) as raw:
            body = {"model": "endless", "messages": [], "stream": True, "max_tokens": 70}
            body["messages"] = [{"role": "user", "content": "hi"}]
            headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
            url = f"{client.base_url}chat/completions"
            with raw.stream("POST", url, json=body, headers=headers) as response:
                assert response.status_code == 200
        eventually(path, "SELECT output_tokens, usage_source FROM spend", [(70, "estimated")])
        eventually(path, "SELECT COUNT(*) FROM reservations", [(0,)])
        recorded(path, "failed", "interrupted", 70)
