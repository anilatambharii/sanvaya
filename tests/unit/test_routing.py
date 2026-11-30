"""Fault injection: timeouts, 429, 5xx, errors that must not be retried, broken streams."""

import asyncio
import json
import logging
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from mocked_gateway import QUESTION, TOOL, error_of, events_of, message_of, tool_result
from sanvaya.cli.commands import main
from sanvaya.config import load_settings
from sanvaya.config.models import RouteConfig
from sanvaya.gateway import create_app
from sanvaya.providers import ProviderError
from sanvaya.routing import Attempt, Limits, Router, Target, open_stream
from sanvaya.routing.backoff import delay, retry_after_seconds
from sanvaya.routing.router import log_attempt
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig, client_key_entry

Fault = Callable[[httpx.Request], Any]  # returns a response, or an awaitable of one


def status(code: int, **headers: str) -> Fault:
    return lambda _: httpx.Response(code, headers=headers, json={"error": {"message": "no"}})


def raising(error: Exception) -> Fault:
    def fault(_: httpx.Request) -> httpx.Response:
        raise error

    return fault


def hanging(_: httpx.Request) -> Any:
    async def never() -> httpx.Response:
        await asyncio.sleep(30)
        raise AssertionError("the attempt was not cut off")

    return never()


def answers(text: str = "ok", **message: Any) -> Fault:
    body = {
        "id": "1",
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": text, **message},
                "finish_reason": "tool_calls" if message else "stop",
            }
        ],
    }
    return lambda _: httpx.Response(200, json=body)


class Pieces(httpx.AsyncByteStream):
    """A stream that sends pieces and then ends, breaks or hangs."""

    def __init__(self, pieces: list[str], then: str = "end") -> None:
        self.pieces, self.then, self.closed = pieces, then, False

    async def __aiter__(self) -> AsyncIterator[bytes]:
        for piece in self.pieces:
            yield f"data: {piece}\n\n".encode()
        if self.then == "break":
            raise httpx.ReadError("connection lost")
        if self.then == "hang":
            await asyncio.sleep(30)

    async def aclose(self) -> None:
        self.closed = True


def streams(stream: Pieces) -> Fault:
    return lambda _: httpx.Response(
        200, stream=stream, headers={"content-type": "text/event-stream"}
    )


def chunk(reason: str | None = None, **delta: Any) -> str:
    return json.dumps({"choices": [{"index": 0, "delta": delta, "finish_reason": reason}]})


def complete(text: str = "ok") -> Pieces:
    return Pieces([chunk(content=text), chunk("stop"), "[DONE]"])


class Time:
    """A clock that only moves when something waits for a retry."""

    def __init__(self) -> None:
        self.now = 0.0
        self.waits: list[float] = []

    def clock(self) -> float:
        return self.now

    async def sleep(self, seconds: float) -> None:
        self.waits.append(seconds)
        self.now += seconds


class Chain:
    """A gateway with one route over several providers, each following its own script."""

    def __init__(
        self,
        write_config: WriteConfig,
        *scripts: list[Fault],
        types: tuple[str, ...] = (),
        models: tuple[str, ...] = (),
        **route: Any,
    ) -> None:
        names = [f"p{n}" for n in range(len(scripts))]
        self.scripts = {name: list(script) for name, script in zip(names, scripts, strict=True)}
        self.calls: list[str] = []
        self.time = Time()
        self.attempts: list[Attempt] = []
        providers = {}
        for number, name in enumerate(names):
            kind = types[number] if types else "openai_compatible"
            providers[name] = {
                "type": kind,
                "base_url": f"https://{name}.example/v1",
                "api_key": {"env": "OPENAI_API_KEY"},
            }
        targets = [
            {"provider": name, "model": models[n] if models else f"model-{n}"}
            for n, name in enumerate(names)
        ]
        data = {
            "version": 0,
            "client_keys": [client_key_entry()],
            "providers": providers,
            "routes": [{"model": "r", "targets": targets, **route}],
        }
        self.config = write_config(data)
        router = Router(
            sleep=self.time.sleep,
            clock=self.time.clock,
            random=lambda: 0.5,
            record=self.attempts.append,
        )

        def transport(name: str) -> httpx.MockTransport:
            async def handle(request: httpx.Request) -> httpx.Response:
                self.calls.append(name)
                result = self.scripts[name].pop(0)(request)
                if isinstance(result, httpx.Response):
                    return result
                response: httpx.Response = await result
                return response

            return httpx.MockTransport(handle)

        settings = load_settings(self.config, ENV)
        self.app = create_app(settings, transport=transport, router=router)

    def post(self, path: str, body: dict[str, Any]) -> httpx.Response:
        async def send() -> httpx.Response:
            transport = httpx.ASGITransport(app=self.app)
            async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
                headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
                return await client.post(path, json=body, headers=headers)

        return asyncio.run(send())

    def chat(self, *messages: Any, **extra: Any) -> httpx.Response:
        body = {"model": "r", "messages": list(messages) or [QUESTION], **extra}
        return self.post("/v1/chat/completions", body)

    def outcomes(self) -> list[tuple[str, str]]:
        return [(a.provider, a.outcome) for a in self.attempts]


PASSING = {
    "429": status(429),
    "500": status(500),
    "503": status(503),
    "529": status(529),
    "408": status(408),
    "connect": raising(httpx.ConnectError("refused")),
    "read-timeout": raising(httpx.ReadTimeout("slow")),
    "dropped": raising(httpx.RemoteProtocolError("closed")),
}


@pytest.mark.parametrize("fault", PASSING.values(), ids=PASSING.keys())
def test_a_passing_failure_is_retried_then_falls_back(
    fault: Fault, write_config: WriteConfig
) -> None:
    chain = Chain(write_config, [fault, fault], [answers("from the second")])
    assert message_of(chain.chat())["content"] == "from the second"
    assert chain.calls == ["p0", "p0", "p1"]
    assert chain.time.waits == [0.25]  # half of 0.5 seconds; no wait before another target
    assert [a.number for a in chain.attempts] == [1, 2, 3]


def test_a_retry_can_succeed(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [status(500), answers()], [])
    assert chain.chat().status_code == 200
    assert chain.outcomes() == [("p0", "upstream_error"), ("p0", "ok")]


def test_waits_grow_and_the_last_error_is_returned(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [status(500)] * 3, [status(503)] * 2 + [status(429)], retries=2)
    assert error_of(chain.chat()) == (429, "upstream_rate_limited")
    assert chain.time.waits == [0.25, 0.5, 0.25, 0.5]
    assert len(chain.attempts) == 6


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        (status(400), (400, "upstream_refused")),
        (status(401), (502, "upstream_auth_error")),
        (status(403), (502, "upstream_auth_error")),
        (status(404), (404, "upstream_refused")),
        (status(422), (422, "upstream_refused")),
        (status(302), (502, "upstream_bad_response")),
        (status(204), (502, "upstream_error")),
        (lambda _: httpx.Response(200, text="not json"), (502, "upstream_bad_response")),
    ],
    ids=["400", "401", "403", "404", "422", "redirect", "204", "not-json"],
)
def test_other_failures_are_returned_at_once(
    fault: Fault, expected: tuple[int, str], write_config: WriteConfig
) -> None:
    chain = Chain(write_config, [fault], [answers()], retries=3)
    assert error_of(chain.chat()) == expected
    assert chain.calls == ["p0"]


def test_a_failure_that_cannot_pass_ends_a_fallback_too(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [status(500)], [status(401)], [answers()], retries=0)
    assert error_of(chain.chat()) == (502, "upstream_auth_error")
    assert chain.calls == ["p0", "p1"]


def test_a_short_retry_after_is_waited_for(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [status(429, **{"Retry-After": "7"}), answers()])
    assert chain.chat().status_code == 200
    assert chain.time.waits == [7.0]


def test_a_long_retry_after_moves_on_without_waiting(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [status(429, **{"Retry-After": "60"})], [answers()], retries=3)
    assert chain.chat().status_code == 200
    assert (chain.calls, chain.time.waits) == (["p0", "p1"], [])


def test_the_clients_retry_after_comes_from_the_last_error(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [status(429, **{"Retry-After": "60"})])
    response = chain.chat()
    assert (response.status_code, response.headers["retry-after"]) == (429, "60")


def test_an_attempt_that_takes_too_long_is_cut_off(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [hanging], [answers()], retries=0, timeout_seconds=0.05)
    assert chain.chat().status_code == 200
    assert chain.outcomes() == [("p0", "upstream_timeout"), ("p1", "ok")]


def test_no_attempt_starts_after_the_total_time(write_config: WriteConfig) -> None:
    def slow_failure(chain: Chain) -> Fault:
        def fault(_: httpx.Request) -> httpx.Response:
            chain.time.now += 10
            return httpx.Response(500)

        return fault

    chain = Chain(write_config, [], [answers()], retries=0, total_timeout_seconds=10)
    chain.scripts["p0"].append(slow_failure(chain))
    assert error_of(chain.chat()) == (502, "upstream_error")
    assert chain.calls == ["p0"]


def test_a_wait_longer_than_the_time_left_is_not_started(write_config: WriteConfig) -> None:
    fault = status(429, **{"Retry-After": "15"})
    chain = Chain(write_config, [fault], [answers()], total_timeout_seconds=10)
    assert chain.chat().status_code == 200
    assert (chain.calls, chain.time.waits) == (["p0", "p1"], [])


def test_the_total_time_also_limits_one_attempt(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [hanging], retries=0, total_timeout_seconds=0.05)
    assert error_of(chain.chat()) == (504, "upstream_timeout")


@pytest.mark.parametrize("retries", [0, 3], ids=["before-fallback", "before-retry"])
def test_no_further_attempt_after_the_client_has_gone(retries: int) -> None:
    calls: list[str] = []

    async def call(target: Target) -> str:
        calls.append(target.model)
        raise ProviderError(502, "down", code="upstream_error", retryable=True)

    async def gone() -> bool:
        return True

    nothing: Any = None  # the router does not look inside a target
    targets = [Target(name, nothing, name, nothing) for name in ("a", "b")]
    time = Time()
    router = Router(sleep=time.sleep, clock=time.clock, record=lambda _: None)
    with pytest.raises(ProviderError, match="down"):
        asyncio.run(router.run("r", targets, Limits(retries, 5, 50), call, gone))
    assert calls == ["a"]


# Streams


@pytest.mark.parametrize(
    "first",
    [
        status(500),
        streams(Pieces([])),
        streams(Pieces([], then="break")),
        raising(httpx.ConnectError("refused")),
    ],
    ids=["500", "empty", "broke-at-once", "connect"],
)
def test_a_stream_can_fall_back_before_its_first_byte(
    first: Fault, write_config: WriteConfig
) -> None:
    chain = Chain(write_config, [first], [streams(complete("second"))], retries=0)
    events = events_of(chain.chat(stream=True))
    assert events[0]["choices"][0]["delta"]["content"] == "second"
    assert events[-1] == "[DONE]"
    assert chain.calls == ["p0", "p1"]


def test_a_stream_silent_before_its_first_byte_is_cut_off_and_closed(
    write_config: WriteConfig,
) -> None:
    silent = Pieces([], then="hang")
    chain = Chain(
        write_config, [streams(silent)], [streams(complete())], retries=0, timeout_seconds=0.05
    )
    assert events_of(chain.chat(stream=True))[-1] == "[DONE]"
    assert silent.closed


@pytest.mark.parametrize("then", ["break", "end"])
def test_after_the_first_byte_there_is_no_retry_and_no_fallback(
    then: str, write_config: WriteConfig
) -> None:
    broken = Pieces([chunk(content="half")], then=then)
    chain = Chain(write_config, [streams(broken)], [streams(complete())], retries=3)
    response = chain.chat(stream=True)
    events = events_of(response)
    assert events[0]["choices"][0]["delta"]["content"] == "half"
    assert events[-1]["error"]["code"] == "upstream_stream_error"
    assert "[DONE]" not in response.text
    assert chain.calls == ["p0"]
    assert broken.closed


def test_when_every_stream_fails_early_the_client_gets_an_http_error(
    write_config: WriteConfig,
) -> None:
    chain = Chain(write_config, [status(503)], [streams(Pieces([]))], retries=0)
    assert error_of(chain.chat(stream=True)) == (502, "upstream_stream_error")


@pytest.mark.parametrize(
    ("kind", "calls"),
    [("overloaded_error", ["p0", "p1"]), ("invalid_request_error", ["p0"])],
)
def test_an_early_claude_stream_error(
    kind: str, calls: list[str], write_config: WriteConfig
) -> None:
    error = json.dumps({"type": "error", "error": {"type": kind}})
    chain = Chain(
        write_config,
        [streams(Pieces([error]))],
        [streams(complete())],
        types=("anthropic", "openai_compatible"),
        retries=0,
    )
    chain.chat(stream=True)
    assert chain.calls == calls


@pytest.mark.parametrize(
    ("code", "calls"), [(503, ["p0", "p1"]), (429, ["p0", "p1"]), (400, ["p0"])]
)
def test_an_early_gemini_stream_error(
    code: int, calls: list[str], write_config: WriteConfig
) -> None:
    chain = Chain(
        write_config,
        [streams(Pieces([json.dumps({"error": {"code": code}})]))],
        [streams(complete())],
        types=("gemini", "openai_compatible"),
        retries=0,
    )
    chain.chat(stream=True)
    assert chain.calls == calls


# Targets that cannot take a request


def test_a_first_target_that_cannot_take_the_request_answers_for_itself(
    write_config: WriteConfig,
) -> None:
    chain = Chain(write_config, [], [answers()], types=("anthropic", "openai_compatible"))
    assert error_of(chain.chat(temperature=0.5)) == (400, "unsupported_parameter")
    assert chain.calls == []
    assert [a.called for a in chain.attempts] == [False]


def test_a_later_target_that_cannot_take_the_request_is_passed_over(
    write_config: WriteConfig,
) -> None:
    chain = Chain(
        write_config,
        [status(500)],
        [],
        [answers("third")],
        types=("openai_compatible", "anthropic", "openai_compatible"),
        retries=0,
    )
    assert message_of(chain.chat(temperature=0.5))["content"] == "third"
    assert chain.calls == ["p0", "p2"]


def test_the_real_failure_is_returned_when_no_other_target_can_help(
    write_config: WriteConfig,
) -> None:
    chain = Chain(
        write_config, [status(429)], [], types=("openai_compatible", "anthropic"), retries=0
    )
    assert error_of(chain.chat(temperature=0.5)) == (429, "upstream_rate_limited")


# Embeddings


def test_embeddings_only_fall_back_to_the_same_model(write_config: WriteConfig) -> None:
    vectors = lambda _: httpx.Response(200, json={"data": []})  # noqa: E731
    chain = Chain(
        write_config,
        [status(500)],
        [],
        [vectors],
        models=("embed-a", "embed-b", "embed-a"),
        retries=0,
    )
    response = chain.post("/v1/embeddings", {"model": "r", "input": "hi"})
    assert response.status_code == 200
    assert chain.calls == ["p0", "p2"]


def test_embeddings_never_switch_models(write_config: WriteConfig) -> None:
    chain = Chain(write_config, [status(500)], [], retries=0)
    response = chain.post("/v1/embeddings", {"model": "r", "input": "hi"})
    assert error_of(response) == (502, "upstream_error")
    assert chain.calls == ["p0"]


# Tool conversations stay where they are

CALL = {"id": "call_9", "type": "function", "function": {"name": "weather", "arguments": "{}"}}
CLAUDE_TOOL_ANSWER = {
    "id": "msg",
    "model": "claude",
    "stop_reason": "tool_use",
    "content": [{"type": "tool_use", "id": "toolu_9", "name": "weather", "input": {}}],
}


def claude_asks(_: httpx.Request) -> httpx.Response:
    return httpx.Response(200, json=CLAUDE_TOOL_ANSWER)


def claude_answers(_: httpx.Request) -> httpx.Response:
    done = {"stop_reason": "end_turn", "content": [{"type": "text", "text": "31 C"}]}
    return httpx.Response(200, json={**CLAUDE_TOOL_ANSWER, **done})


def next_step(chain: Chain, reply: dict[str, Any], **extra: Any) -> httpx.Response:
    results = [tool_result(call) for call in reply["tool_calls"]]
    return chain.chat(QUESTION, reply, *results, tools=[TOOL], **extra)


def test_after_a_fallback_to_claude_the_conversation_stays_with_claude(
    write_config: WriteConfig,
) -> None:
    chain = Chain(
        write_config,
        [status(500), answers("must not be asked")],
        [claude_asks, claude_answers],
        types=("openai_compatible", "anthropic"),
        retries=0,
    )
    reply = message_of(chain.chat(tools=[TOOL]))
    assert message_of(next_step(chain, reply))["content"] == "31 C"
    assert chain.calls == ["p0", "p1", "p1"]


def test_a_claude_tool_conversation_never_falls_back_to_another_model(
    write_config: WriteConfig,
) -> None:
    chain = Chain(
        write_config,
        [claude_asks, status(500)],
        [answers("must not be asked")],
        types=("anthropic", "openai_compatible"),
        retries=0,
    )
    reply = message_of(chain.chat(tools=[TOOL]))
    assert error_of(next_step(chain, reply)) == (502, "upstream_error")
    assert chain.calls == ["p0", "p0"]


def test_after_the_conversation_the_first_target_is_tried_first_again(
    write_config: WriteConfig,
) -> None:
    chain = Chain(
        write_config,
        [status(500), answers("first again")],
        [claude_asks, claude_answers],
        types=("openai_compatible", "anthropic"),
        retries=0,
    )
    reply = message_of(chain.chat(tools=[TOOL]))
    done = message_of(next_step(chain, reply))
    history = [QUESTION, reply, tool_result(reply["tool_calls"][0]), done, QUESTION]
    assert message_of(chain.chat(*history, tools=[TOOL]))["content"] == "first again"


@pytest.mark.parametrize("stream", [False, True], ids=["whole", "streamed"])
def test_an_openai_format_conversation_stays_with_its_fallback(
    stream: bool, write_config: WriteConfig
) -> None:
    streamed_call = Pieces(
        [
            chunk(tool_calls=[{"index": 0, **CALL}]),
            chunk(tool_calls=[{"index": 0, "function": {"arguments": ""}}]),
            chunk("tool_calls"),
            "[DONE]",
        ]
    )
    asks = streams(streamed_call) if stream else answers(tool_calls=[CALL])
    chain = Chain(
        write_config, [status(500), answers("not yet")], [asks, answers("same")], retries=0
    )
    first = chain.chat(tools=[TOOL], stream=stream)
    assert first.status_code == 200
    reply = {"role": "assistant", "tool_calls": [CALL]}
    assert message_of(next_step(chain, reply))["content"] == "same"
    assert chain.calls == ["p0", "p1", "p1"]


def test_an_openai_format_conversation_may_still_fall_back_between_its_peers(
    write_config: WriteConfig,
) -> None:
    chain = Chain(
        write_config,
        [status(500), answers("took over")],
        [answers(tool_calls=[CALL]), status(500)],
        retries=0,
    )
    reply = message_of(chain.chat(tools=[TOOL]))
    assert message_of(next_step(chain, reply))["content"] == "took over"
    assert chain.calls == ["p0", "p1", "p1", "p0"]


@pytest.mark.parametrize(
    "messages",
    [
        ["not a message", {"role": "assistant", "tool_calls": "x"}],
        [{"role": "assistant", "tool_calls": [1, {"id": 2}]}],
        [QUESTION],
    ],
)
def test_odd_messages_do_not_trouble_routing(
    messages: list[Any], write_config: WriteConfig
) -> None:
    chain = Chain(write_config, [answers()], [])
    assert chain.chat(*messages).status_code == 200


@pytest.mark.parametrize(
    "body",
    [
        {"choices": "x"},
        {"choices": [1, {"message": "x"}]},
        {"choices": [{"message": {"tool_calls": None}}]},
    ],
)
def test_odd_answers_do_not_trouble_routing(
    body: dict[str, Any], write_config: WriteConfig
) -> None:
    chain = Chain(write_config, [lambda _: httpx.Response(200, json=body)], [])
    assert chain.chat().json() == body


@pytest.mark.parametrize("then", ["break", "garbage"])
def test_a_translated_stream_that_breaks_later_ends_with_an_error(
    then: str, write_config: WriteConfig
) -> None:
    begin = json.dumps({"type": "message_start", "message": {"id": "m", "model": "c"}})
    stream = Pieces([begin], then="break") if then == "break" else Pieces([begin, "not json"])
    chain = Chain(write_config, [streams(stream)], types=("anthropic",), retries=3)
    events = events_of(chain.chat(stream=True))
    assert events[-1]["error"]["code"] == "upstream_stream_error"
    assert chain.calls == ["p0"]


def test_without_its_note_a_conversation_follows_the_usual_order(
    write_config: WriteConfig,
) -> None:
    chain = Chain(write_config, [answers("usual")], [])
    reply = {"role": "assistant", "tool_calls": [CALL]}  # as after a restart
    assert message_of(next_step(chain, reply))["content"] == "usual"


def test_a_stream_that_ends_without_yielding_counts_as_broken() -> None:
    # No adapter does this today. The interface allows it, and it must not become a crash.
    closed: list[bool] = []

    @asynccontextmanager
    async def nothing() -> AsyncIterator[AsyncIterator[str]]:
        async def events() -> AsyncIterator[str]:
            return
            yield ""

        try:
            yield events()
        finally:
            closed.append(True)

    with pytest.raises(ProviderError) as caught:
        asyncio.run(open_stream(nothing()))
    assert caught.value.retryable
    assert closed == [True]


def test_odd_stream_data_does_not_trouble_routing(write_config: WriteConfig) -> None:
    odd = [json.dumps({"choices": [{"index": "x"}]}), "[1]", "not json", "[DONE]"]
    chain = Chain(write_config, [streams(Pieces(odd))], [])
    response = chain.chat(stream=True)
    assert response.text == "".join(f"data: {piece}\n\n" for piece in odd)


# Records, settings and timing


def test_failures_are_logged_without_prompts_or_keys(
    write_config: WriteConfig, caplog: pytest.LogCaptureFixture
) -> None:
    chain = Chain(write_config, [status(500)], retries=0)
    chain.chat({"role": "user", "content": "a private question"})
    with caplog.at_level(logging.INFO, logger="sanvaya"):
        for attempt in chain.attempts:
            log_attempt(attempt)
    assert caplog.records[-1].levelno == logging.WARNING
    assert "provider=p0 model=model-0 outcome=upstream_error status=502" in caplog.text
    for secret in ("a private question", PROVIDER_KEY, CLIENT_KEY):
        assert secret not in caplog.text


def test_check_shows_the_order_of_targets(
    write_config: WriteConfig, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    chain = Chain(write_config, [], [])
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    assert main(["check", "--config", str(chain.config)]) == 0
    assert "r -> p0/model-0 then p1/model-1 (retries: 1)" in capsys.readouterr().out


@pytest.mark.parametrize(
    "extra",
    [
        {"retries": -1},
        {"retries": 6},
        {"timeout_seconds": 0},
        {"total_timeout_seconds": 7201},
        {"targets": [{"provider": "p", "model": "m"}] * 2},
    ],
)
def test_route_settings_have_limits(extra: dict[str, Any]) -> None:
    targets = [{"provider": "p", "model": "m"}]
    with pytest.raises(ValidationError):
        RouteConfig.model_validate({"model": "r", "targets": targets, **extra})


@pytest.mark.parametrize(
    ("header", "seconds"),
    [
        (None, None),
        (" 12 ", 12.0),
        ("Thu, 01 Jan 1970 00:01:40 GMT", 40.0),
        ("Thu, 01 Jan 1970 00:00:10 GMT", 0.0),
        ("Thu, 01 Jan 1970 00:01:40", None),
        ("soon", None),
        ("-5", None),
        ("1.5", None),
    ],
)
def test_reading_retry_after(header: str | None, seconds: float | None) -> None:
    assert retry_after_seconds(header, now=lambda: 60.0) == seconds


def test_the_wait_is_spread_capped_and_never_shorter_than_asked() -> None:
    assert delay(0, None, lambda: 1.0) == 0.5
    assert delay(10, None, lambda: 1.0) == 8.0
    assert delay(3, None, lambda: 0.0) == 0.0
    assert delay(0, "3", lambda: 1.0) == 3.0
    assert delay(10, "3", lambda: 1.0) == 8.0
    assert delay(0, "21", lambda: 1.0) is None
