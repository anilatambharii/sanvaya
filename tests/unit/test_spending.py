"""Budgets and the cache through the whole gateway, with a mocked provider."""

import asyncio
import json
import logging
import sqlite3
import time
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from mocked_gateway import (
    OTHER_CLIENT_KEY,
    QUESTION,
    TOOL,
    MockedGateway,
    error_of,
    events_of,
    json_answer,
    sse_answer,
    stream_failure,
)
from sanvaya.budgets import Call, Meter
from sanvaya.config import load_settings
from sanvaya.store import Caller, SqliteStore, StoreError
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig, client_key_entry

# Chosen so that one token costs one millionth of a dollar, in and out.
UNIT = {"input_usd_per_million": 1, "output_usd_per_million": 1}
USAGE = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
# The output limit that requests here ask for, so that holds have a known size.
ASKED = {"max_tokens": 1000}


def price(model: str, **changes: Any) -> dict[str, Any]:
    return {"provider": "up", "model": model, **UNIT, **changes}


def budget(limit_microusd: int, **changes: Any) -> dict[str, Any]:
    fields = {"name": "cap", "team": "platform", "period": "day"}
    if changes.keys() & {"key", "route"}:
        del fields["team"]
    return {**fields, "limit_usd": f"{limit_microusd / 1_000_000:.6f}", **changes}


def route(name: str, *models: str, **settings: Any) -> dict[str, Any]:
    targets = [{"provider": "up", "model": model} for model in models or (f"{name}-upstream",)]
    return {"model": name, "targets": targets, "retries": 0, **settings}


def answer(text: str = "Hello", *, finish: str = "stop", usage: Any = USAGE, **message: Any) -> Any:
    body: dict[str, Any] = {
        "id": "chatcmpl-1",
        "object": "chat.completion",
        "model": "m-upstream",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text, **message},
                "finish_reason": finish,
            }
        ],
    }
    if usage is not None:
        body["usage"] = usage
    return json_answer(body)


def piece(delta: dict[str, Any] | None = None, **fields: Any) -> dict[str, Any]:
    choices = [] if delta is None else [{"index": 0, "delta": delta, "finish_reason": None}]
    return {"id": "chatcmpl-1", "object": "chat.completion.chunk", "choices": choices, **fields}


def streamed(*, usage: Any = USAGE, done: bool = True) -> httpx.Response:
    events: list[Any] = [piece({"role": "assistant", "content": "Hel"}), piece({"content": "lo"})]
    if usage is not None:
        events.append(piece(usage=usage))
    response = sse_answer(events)
    if not done:
        return response
    content = response.content + b"data: [DONE]\n\n"
    return httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})


class Spending:
    """A gateway with a store, and a way to look into the store."""

    def __init__(self, write_config: WriteConfig, tmp_path: Path, **config: Any) -> None:
        self.path = tmp_path / "spend.db"
        routes = config.pop("routes", [route("m"), route("m2")])
        prices = config.pop("prices", [price("m-upstream"), price("m2-upstream")])
        provider = config.pop("provider", None)
        kind = config.pop("kind", "openai")
        self.gateway = MockedGateway(
            write_config,
            kind,
            provider=provider,
            store={"sqlite_path": str(self.path)},
            routes=routes,
            prices=prices,
            **config,
        )

    def answers(self, *answers: Any) -> None:
        self.gateway.answers.extend(answers)

    def chat(self, **extra: Any) -> httpx.Response:
        return self.gateway.chat(**{**ASKED, **extra})

    def query(self, query: str) -> list[tuple[Any, ...]]:
        with closing(sqlite3.connect(self.path)) as db:
            return db.execute(query).fetchall()

    def spend(self) -> list[tuple[Any, ...]]:
        return self.query(
            "SELECT model, input_tokens, output_tokens, cost_microusd, usage_source "
            "FROM spend ORDER BY started_at"
        )

    def holds(self) -> int:
        return int(self.query("SELECT COUNT(*) FROM reservations")[0][0])

    @property
    def calls(self) -> int:
        return len(self.gateway.requests)


Make = Callable[..., Spending]


@pytest.fixture
def make(write_config: WriteConfig, tmp_path: Path) -> Make:
    return lambda **config: Spending(write_config, tmp_path, **config)


def an_estimate(spending: Spending, row: tuple[Any, ...]) -> bool:
    """True for a row that was charged what had been held: all the output that was asked."""
    return row[2] == ASKED["max_tokens"] and row[3] == row[1] + row[2] and row[4] == "estimated"


# Recording what is used


def test_the_providers_counts_are_recorded(make: Make) -> None:
    spending = make()
    spending.answers(answer())
    assert spending.chat().status_code == 200
    assert spending.spend() == [("m-upstream", 7, 3, 10, "provider")]
    assert spending.holds() == 0
    assert spending.query("SELECT key_name, team, route, provider, operation FROM spend") == [
        ("app", "platform", "m", "up", "chat")
    ]


def test_an_answer_without_usage_is_charged_what_was_held(make: Make) -> None:
    spending = make()
    spending.answers(answer(usage=None))
    assert spending.chat().status_code == 200
    (row,) = spending.spend()
    assert an_estimate(spending, row)


def test_a_model_without_a_price_has_its_tokens_recorded(make: Make) -> None:
    spending = make(prices=[])
    spending.answers(answer())
    assert spending.chat().status_code == 200
    assert spending.spend() == [("m-upstream", 7, 3, None, "provider")]


def test_embeddings_are_metered_on_their_input_only(make: Make) -> None:
    spending = make(budgets=[budget(100)])
    body = {"object": "list", "data": [{"embedding": [0.1]}], "usage": {"prompt_tokens": 4}}
    spending.answers(json_answer(body))
    response = spending.gateway.post({"model": "m", "input": "hello"}, path="/v1/embeddings")
    assert response.status_code == 200
    assert spending.spend() == [("m-upstream", 4, 0, 4, "provider")]


# Limits


def test_a_request_without_room_is_refused_before_the_provider(make: Make) -> None:
    spending = make(budgets=[budget(500)])
    response = spending.chat()
    assert error_of(response) == (429, "budget_exceeded")
    assert response.json()["error"]["type"] == "insufficient_quota"
    assert "'cap'" in response.json()["error"]["message"]
    assert response.headers["x-should-retry"] == "false"
    assert spending.calls == 0
    assert spending.spend() == []
    assert spending.holds() == 0


def test_recorded_spending_uses_up_a_budget(make: Make) -> None:
    spending = make(budgets=[budget(1100)])
    big = {"prompt_tokens": 40, "completion_tokens": 60}
    spending.answers(answer(usage=big))
    assert spending.chat().status_code == 200
    assert error_of(spending.chat()) == (429, "budget_exceeded")
    assert spending.calls == 1


def test_a_soft_limit_answers_with_a_warning(make: Make, caplog: pytest.LogCaptureFixture) -> None:
    spending = make(budgets=[budget(500, mode="soft", name="watch")])
    spending.answers(answer(), streamed())
    for extra in ({}, {"stream": True}):
        response = spending.chat(**extra)
        assert response.status_code == 200
        assert response.headers["x-sanvaya-budget-warning"] == "watch"
    assert "soft budget passed route=m budgets=watch" in caplog.text


def test_no_warning_while_there_is_room(make: Make) -> None:
    spending = make(budgets=[budget(100_000, mode="soft")])
    spending.answers(answer())
    assert "x-sanvaya-budget-warning" not in spending.chat().headers


@pytest.mark.parametrize(
    ("scope", "other_key_is_limited"),
    [({"key": "app"}, False), ({"team": "platform"}, False), ({"route": "m"}, True)],
)
def test_a_budget_applies_to_its_scope(
    make: Make, scope: dict[str, str], other_key_is_limited: bool
) -> None:
    spending = make(budgets=[budget(500, **scope)])
    assert error_of(spending.chat()) == (429, "budget_exceeded")
    spending.answers(answer(), answer())
    theirs = spending.gateway.post(
        {"model": "m", "messages": [QUESTION], **ASKED}, key=OTHER_CLIENT_KEY
    )
    assert theirs.status_code == (429 if other_key_is_limited else 200)
    # A key budget and a team budget follow the caller to every route; a route budget stays.
    elsewhere = spending.gateway.post({"model": "m2", "messages": [QUESTION], **ASKED})
    assert elsewhere.status_code == (200 if other_key_is_limited else 429)


def test_requests_arriving_together_cannot_pass_a_hard_limit(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    """The provider answers only after every request has been let through or refused."""

    async def scenario() -> tuple[list[int], int]:
        reached = 0
        refused: list[int] = []
        release = asyncio.Event()

        async def provider(_: httpx.Request) -> httpx.Response:
            nonlocal reached
            reached += 1
            await release.wait()
            return answer()

        spending = Spending(write_config, tmp_path, budgets=[budget(5600)])
        spending.gateway.respond = provider
        app = spending.gateway.app
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:

            async def send() -> int:
                response = await client.post(
                    "/v1/chat/completions",
                    json={"model": "m", "messages": [QUESTION], **ASKED},
                    headers={"Authorization": f"Bearer {CLIENT_KEY}"},
                )
                if response.status_code == 429:
                    refused.append(429)
                return response.status_code

            requests = [asyncio.create_task(send()) for _ in range(30)]
            async with asyncio.timeout(60):
                while reached + len(refused) < 30:  # noqa: ASYNC110 - two counters
                    await asyncio.sleep(0.01)
            held_while_waiting = int(
                spending.query("SELECT SUM(amount_microusd) FROM reservations")[0][0]
            )
            release.set()
            return await asyncio.gather(*requests), held_while_waiting

    statuses, held = asyncio.run(scenario())
    # Each request holds a little over 1000, so five fit in 5600 and a sixth does not.
    assert statuses.count(200) == 5
    assert statuses.count(429) == 25
    assert 5000 < held <= 5600


# Failures


def failing(error: type[httpx.HTTPError]) -> Callable[[httpx.Request], httpx.Response]:
    def raise_it(request: httpx.Request) -> httpx.Response:
        raise error("simulated", request=request)  # type: ignore[call-arg]

    return raise_it


@pytest.mark.parametrize("status", [307, 400, 401, 408, 429, 500, 503])
def test_an_error_status_costs_nothing(make: Make, status: int) -> None:
    spending = make(budgets=[budget(100_000)])
    spending.answers(httpx.Response(status, json={"error": {"message": "no"}}))
    assert spending.chat().status_code >= 400
    assert spending.spend() == []
    assert spending.holds() == 0


@pytest.mark.parametrize(
    ("error", "charged"),
    [
        (httpx.ConnectError, False),
        (httpx.ConnectTimeout, False),
        (httpx.PoolTimeout, False),
        (httpx.ReadTimeout, True),
        (httpx.ReadError, True),
        (httpx.RemoteProtocolError, True),
    ],
)
def test_a_lost_call_is_charged_unless_it_never_left(
    make: Make, error: type[httpx.HTTPError], charged: bool
) -> None:
    spending = make(budgets=[budget(100_000)])
    spending.gateway.respond = failing(error)
    assert spending.chat().status_code in (502, 504)
    assert spending.holds() == 0
    assert len(spending.spend()) == (1 if charged else 0)
    assert all(an_estimate(spending, row) for row in spending.spend())


def test_an_unreadable_answer_is_charged(make: Make) -> None:
    spending = make()
    spending.answers(httpx.Response(200, content=b"not json"))
    assert error_of(spending.chat()) == (502, "upstream_bad_response")
    (row,) = spending.spend()
    assert an_estimate(spending, row)


def test_an_attempt_cut_off_by_its_time_limit_is_charged(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    async def hang(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return answer()

    spending = Spending(
        write_config,
        tmp_path,
        routes=[route("m", timeout_seconds=0.2), route("m2")],
        budgets=[budget(100_000)],
    )
    spending.gateway.respond = hang
    assert error_of(spending.chat()) == (504, "upstream_timeout")
    assert spending.holds() == 0
    (row,) = spending.spend()
    assert an_estimate(spending, row)


def test_a_request_an_adapter_refuses_costs_nothing(make: Make) -> None:
    spending = make(kind="anthropic", budgets=[budget(100_000)])
    assert error_of(spending.chat(temperature=0.5)) == (400, "unsupported_parameter")
    assert spending.calls == 0
    assert spending.spend() == []
    assert spending.holds() == 0


def test_claude_without_a_limit_is_held_for_what_the_adapter_sends(make: Make) -> None:
    spending = make(kind="anthropic", provider={"default_max_tokens": 4000}, budgets=[budget(3000)])
    assert error_of(spending.gateway.chat()) == (429, "budget_exceeded")


def test_each_attempt_is_metered(make: Make) -> None:
    spending = make(routes=[route("m", retries=1), route("m2")])
    # The first attempt is lost after the provider may have worked, the second answers.
    calls: list[httpx.Request] = []

    def provider(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        if len(calls) == 1:
            raise httpx.ReadError("simulated", request=request)
        return answer()

    spending.gateway.respond = provider
    assert spending.chat().status_code == 200
    assert [row[4] for row in spending.spend()] == ["estimated", "provider"]


def test_a_fallback_that_does_not_fit_is_passed_over(make: Make) -> None:
    spending = make(
        routes=[route("m", "cheap", "dear"), route("m2")],
        prices=[
            price("cheap"),
            price("dear", output_usd_per_million=1000),
            price("m2-upstream"),
        ],
        budgets=[budget(5000, route="m")],
    )
    spending.answers(httpx.Response(503))
    # The client learns why the first target failed, not that the second was too dear.
    assert error_of(spending.chat()) == (502, "upstream_error")
    assert spending.calls == 1
    assert spending.holds() == 0


def test_a_cheaper_fallback_answers_when_it_fits(make: Make) -> None:
    spending = make(
        routes=[route("m", "first", "second"), route("m2")],
        prices=[price("first"), price("second"), price("m2-upstream")],
        budgets=[budget(5000, route="m")],
    )
    spending.answers(httpx.Response(503), answer())
    assert spending.chat().status_code == 200
    assert [row[0] for row in spending.spend()] == ["second"]


# Streams


def test_a_streams_usage_is_asked_for_recorded_and_hidden(make: Make) -> None:
    spending = make(budgets=[budget(100_000)])
    spending.answers(streamed())
    events = events_of(spending.chat(stream=True))
    assert spending.gateway.sent()["stream_options"] == {"include_usage": True}
    assert [e for e in events if e != "[DONE]" and "usage" in e] == []
    assert events[-1] == "[DONE]"
    assert spending.spend() == [("m-upstream", 7, 3, 10, "provider")]
    assert spending.holds() == 0


def test_a_client_that_asks_for_usage_still_gets_it(make: Make) -> None:
    spending = make()
    spending.answers(streamed())
    events = events_of(spending.chat(stream=True, stream_options={"include_usage": True}))
    assert events[-2]["usage"] == USAGE
    assert spending.spend() == [("m-upstream", 7, 3, 10, "provider")]


def test_other_stream_options_are_kept(make: Make) -> None:
    spending = make()
    spending.answers(streamed())
    events_of(spending.chat(stream=True, stream_options={"include_obfuscation": False}))
    assert spending.gateway.sent()["stream_options"] == {
        "include_obfuscation": False,
        "include_usage": True,
    }


def test_malformed_stream_options_are_left_for_the_provider(make: Make) -> None:
    spending = make()
    spending.answers(httpx.Response(400, json={"error": {"message": "bad stream_options"}}))
    assert error_of(spending.chat(stream=True, stream_options="yes")) == (400, "upstream_refused")
    assert spending.gateway.sent()["stream_options"] == "yes"
    assert spending.holds() == 0


def test_a_server_that_cannot_report_usage_is_charged_an_estimate(make: Make) -> None:
    spending = make(
        kind="openai_compatible",
        provider={"base_url": "http://127.0.0.1:9/v1", "stream_usage": False},
    )
    spending.answers(streamed(usage=None))
    events_of(spending.chat(stream=True))
    assert "stream_options" not in spending.gateway.sent()
    (row,) = spending.spend()
    assert an_estimate(spending, row)


@pytest.mark.parametrize("usage", [None, USAGE], ids=["no-usage", "usage-then-cut"])
def test_a_broken_stream_records_what_is_known(make: Make, usage: Any) -> None:
    spending = make()
    spending.answers(streamed(usage=usage, done=False))
    assert stream_failure(spending.chat(stream=True))["code"] == "upstream_stream_error"
    (row,) = spending.spend()
    if usage is None:
        assert an_estimate(spending, row)
    else:
        assert row == ("m-upstream", 7, 3, 10, "provider")
    assert spending.holds() == 0


def test_a_stream_that_is_refused_costs_nothing(make: Make) -> None:
    spending = make()
    spending.answers(httpx.Response(429, json={"error": {"message": "slow down"}}))
    assert error_of(spending.chat(stream=True)) == (429, "upstream_rate_limited")
    assert spending.spend() == []
    assert spending.holds() == 0


def test_claude_streams_are_metered_without_showing_usage(make: Make) -> None:
    spending = make(kind="anthropic")
    events = [
        {
            "type": "message_start",
            "message": {"id": "msg_1", "model": "c", "usage": {"input_tokens": 7}},
        },
        {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
        {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": "Hi"}},
        {"type": "content_block_stop", "index": 0},
        {
            "type": "message_delta",
            "delta": {"stop_reason": "end_turn"},
            "usage": {"output_tokens": 3},
        },
        {"type": "message_stop"},
    ]
    spending.answers(sse_answer(events))
    seen = events_of(spending.chat(stream=True))
    assert all("usage" not in event for event in seen if event != "[DONE]")
    assert spending.spend() == [("m-upstream", 7, 3, 10, "provider")]


# When the store fails


def broken(*_: Any, **__: Any) -> Any:
    raise StoreError("simulated")


def test_a_hard_budget_that_cannot_be_checked_refuses(
    make: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    spending = make(budgets=[budget(100_000)])
    monkeypatch.setattr(SqliteStore, "reserve", broken)
    assert error_of(spending.chat()) == (503, "store_unavailable")
    assert spending.calls == 0


@pytest.mark.parametrize("budgets", [[], [budget(1, mode="soft")]], ids=["none", "soft"])
def test_without_a_hard_budget_a_failing_store_does_not_stop_requests(
    make: Make, monkeypatch: pytest.MonkeyPatch, budgets: list[Any]
) -> None:
    spending = make(budgets=budgets)
    monkeypatch.setattr(SqliteStore, "reserve", broken)
    spending.answers(answer())
    assert spending.chat().status_code == 200


def test_an_answer_is_delivered_when_recording_it_fails(
    make: Make, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    spending = make()
    monkeypatch.setattr(SqliteStore, "settle", broken)
    spending.answers(answer("private words"))
    assert spending.chat().status_code == 200
    assert "a spend record was not saved" in caplog.text
    assert "private words" not in caplog.text
    assert CLIENT_KEY not in caplog.text
    assert PROVIDER_KEY not in caplog.text


def test_a_request_cancelled_while_holding_leaves_nothing_held(
    write_config: WriteConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "spend.db"
    settings = load_settings(write_config(store={"sqlite_path": str(path)}), ENV)
    store = SqliteStore(path)
    store.open()
    real = store.reserve

    def slow(*args: Any) -> Any:
        time.sleep(0.2)
        return real(*args)

    monkeypatch.setattr(store, "reserve", slow)
    meter = Meter(store, settings.config)
    call = Call(Caller(None, None, "fast"), "openai", "model-a", "chat", {}, None, 1)

    async def scenario() -> None:
        task = asyncio.create_task(meter.open(call))
        await asyncio.sleep(0.05)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        await meter.drain()

    asyncio.run(scenario())
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("SELECT COUNT(*) FROM reservations").fetchone() == (0,)


def test_a_meter_needs_store_settings(write_config: WriteConfig, tmp_path: Path) -> None:
    settings = load_settings(write_config(), ENV)
    with pytest.raises(ValueError, match="store"):
        Meter(SqliteStore(tmp_path / "x.db"), settings.config)


# The cache

CACHED = {"cache": {"ttl_seconds": 60}}


def cached(make: Make, **config: Any) -> Spending:
    return make(routes=[route("m", **CACHED), route("m2", **CACHED)], **config)


def test_a_repeated_request_is_answered_from_the_cache(make: Make) -> None:
    spending = cached(make, budgets=[budget(100_000)])
    spending.answers(answer("once"))
    first, second = spending.chat(), spending.chat()
    assert first.headers["x-sanvaya-cache"] == "miss"
    assert second.headers["x-sanvaya-cache"] == "hit"
    assert second.json() == first.json()
    assert spending.calls == 1
    assert len(spending.spend()) == 1
    assert spending.holds() == 0


def test_a_cache_hit_needs_no_room_in_a_budget(make: Make) -> None:
    spending = cached(make, budgets=[budget(1100)])
    spending.answers(answer(usage={"prompt_tokens": 600, "completion_tokens": 600}))
    spending.chat()
    assert spending.chat().headers["x-sanvaya-cache"] == "hit"
    assert error_of(spending.chat(user="someone else")) == (429, "budget_exceeded")


def test_the_cache_is_not_shared_between_teams(make: Make) -> None:
    spending = cached(make)
    spending.answers(answer("for platform"), answer("for elsewhere"))
    spending.chat()
    body = {"model": "m", "messages": [QUESTION], **ASKED}
    theirs = spending.gateway.post(body, key=OTHER_CLIENT_KEY)
    assert theirs.headers["x-sanvaya-cache"] == "miss"
    assert theirs.json()["choices"][0]["message"]["content"] == "for elsewhere"
    again = spending.gateway.post(body, key=OTHER_CLIENT_KEY)
    assert again.json()["choices"][0]["message"]["content"] == "for elsewhere"
    assert spending.chat().json()["choices"][0]["message"]["content"] == "for platform"
    assert spending.calls == 2


@pytest.mark.parametrize(
    "change",
    [
        {"max_tokens": 999},
        {"temperature": 0.1},
        {"user": "another"},
        {"messages": [{"role": "user", "content": "weather in Pune!"}]},
        {"model": "m2"},
    ],
)
def test_any_difference_in_the_request_is_a_miss(make: Make, change: dict[str, Any]) -> None:
    spending = cached(make)
    spending.answers(answer(), answer())
    body = {"model": "m", "messages": [QUESTION], **ASKED}
    spending.gateway.post(body)
    assert spending.gateway.post({**body, **change}).headers["x-sanvaya-cache"] == "miss"
    assert spending.calls == 2


def test_the_order_of_fields_does_not_matter(make: Make) -> None:
    spending = cached(make)
    spending.answers(answer())
    spending.gateway.post({"model": "m", "messages": [QUESTION], **ASKED})
    reordered = {**ASKED, "stream": False, "messages": [dict(reversed(QUESTION.items()))]}
    assert spending.gateway.post({**reordered, "model": "m"}).headers["x-sanvaya-cache"] == "hit"


def test_a_new_model_behind_a_route_misses(write_config: WriteConfig, tmp_path: Path) -> None:
    def gateway(model: str) -> Spending:
        return Spending(
            write_config,
            tmp_path,
            routes=[route("m", model, **CACHED), route("m2")],
            prices=[],
        )

    old = gateway("old-model")
    old.answers(answer("old"))
    old.chat()
    new = gateway("new-model")
    new.answers(answer("new"))
    assert new.chat().json()["choices"][0]["message"]["content"] == "new"
    assert gateway("old-model").chat().headers["x-sanvaya-cache"] == "hit"


def test_routes_without_a_cache_always_ask(make: Make) -> None:
    spending = make()
    spending.answers(answer(), answer())
    assert "x-sanvaya-cache" not in spending.chat().headers
    spending.chat()
    assert spending.calls == 2


def test_streams_are_not_cached(make: Make) -> None:
    spending = cached(make)
    spending.answers(streamed(), streamed(), answer())
    for _ in range(2):
        assert "x-sanvaya-cache" not in spending.chat(stream=True).headers
    assert spending.chat().headers["x-sanvaya-cache"] == "miss"
    assert spending.calls == 3


@pytest.mark.parametrize(
    "response",
    [
        lambda: answer(finish="length"),
        lambda: answer(finish="content_filter"),
        lambda: answer(
            "",
            finish="tool_calls",
            tool_calls=[{"id": "c", "type": "function", "function": {"name": "n"}}],
        ),
        lambda: answer(tool_calls=[{"id": "c"}]),
        lambda: answer(function_call={"name": "n"}),
        lambda: json_answer({"choices": []}),
        lambda: json_answer({"choices": ["odd"]}),
        lambda: json_answer({"choices": [{"finish_reason": "stop"}]}),
    ],
)
def test_an_unfinished_or_unusual_answer_is_not_cached(
    make: Make, response: Callable[[], httpx.Response]
) -> None:
    spending = cached(make)
    spending.answers(response(), response())
    spending.chat(tools=[TOOL])
    assert spending.chat(tools=[TOOL]).headers["x-sanvaya-cache"] == "miss"
    assert spending.calls == 2


def test_an_error_is_not_cached(make: Make) -> None:
    spending = cached(make)
    spending.answers(httpx.Response(500), answer())
    spending.chat()
    assert spending.chat().status_code == 200


def test_an_answer_from_a_fallback_is_not_cached(make: Make) -> None:
    spending = make(
        routes=[route("m", "first", "second", **CACHED), route("m2")],
        prices=[],
    )
    spending.answers(httpx.Response(503), answer("stand-in"), answer("first again"))
    assert spending.chat().status_code == 200
    again = spending.chat()
    assert again.headers["x-sanvaya-cache"] == "miss"
    assert again.json()["choices"][0]["message"]["content"] == "first again"
    assert spending.chat().headers["x-sanvaya-cache"] == "hit"


def test_embeddings_can_be_cached(make: Make) -> None:
    spending = cached(make)
    body = {"object": "list", "data": [{"embedding": [0.1]}], "usage": {"prompt_tokens": 4}}
    spending.answers(json_answer(body), json_answer({"object": "list", "data": []}))
    request = {"model": "m", "input": "hello"}
    for expected in ("miss", "hit"):
        response = spending.gateway.post(request, path="/v1/embeddings")
        assert response.headers["x-sanvaya-cache"] == expected
    empty = spending.gateway.post({**request, "input": "x"}, path="/v1/embeddings")
    assert empty.status_code == 200
    assert spending.query("SELECT COUNT(*) FROM cache") == [(1,)]


def test_a_very_large_answer_is_not_cached(make: Make) -> None:
    spending = cached(make)
    spending.answers(answer("x" * (1024 * 1024)))
    assert spending.chat().status_code == 200
    assert spending.query("SELECT COUNT(*) FROM cache") == [(0,)]


def test_a_failing_cache_does_not_stop_requests(
    make: Make, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    spending = cached(make)
    monkeypatch.setattr(SqliteStore, "cache_get", broken)
    monkeypatch.setattr(SqliteStore, "cache_put", broken)
    spending.answers(answer())
    with caplog.at_level(logging.ERROR):
        assert spending.chat().status_code == 200
    assert "the cache could not be read" in caplog.text
    assert "the cache could not be written" in caplog.text


def test_a_route_a_key_may_not_use_is_not_served_from_the_cache(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    keys = [
        client_key_entry(),
        {
            "name": "other",
            "team": "platform",
            "secret": {"env": "OTHER_KEY"},
            "routes": ["m2"],
        },
    ]
    spending = Spending(
        write_config,
        tmp_path,
        client_keys=keys,
        routes=[route("m", **CACHED), route("m2")],
    )
    spending.answers(answer())
    spending.chat()
    refused = spending.gateway.post(
        {"model": "m", "messages": [QUESTION], **ASKED}, key=OTHER_CLIENT_KEY
    )
    assert error_of(refused) == (404, "model_not_found")


def test_with_hash_only_passports_no_prompt_is_written_to_the_database(make: Make) -> None:
    spending = cached(make, budgets=[budget(100_000)], passports={"content": "hash_only"})
    spending.answers(answer("an answer"))
    spending.chat(messages=[{"role": "user", "content": "a-very-private-question"}])
    stored = b"".join(file.read_bytes() for file in spending.path.parent.glob("spend.db*"))
    assert b"an answer" in stored  # cached answers are stored as they are
    for secret in (PROVIDER_KEY, CLIENT_KEY, OTHER_CLIENT_KEY, "a-very-private-question"):
        assert secret.encode() not in stored


def test_a_cached_answer_is_stored_as_the_client_got_it(make: Make) -> None:
    spending = cached(make)
    spending.answers(answer())
    response = spending.chat()
    ((stored,),) = spending.query("SELECT answer FROM cache")
    assert json.loads(stored) == response.json()
