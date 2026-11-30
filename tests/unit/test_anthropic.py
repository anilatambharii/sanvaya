"""The Anthropic adapter against scripted Messages API answers."""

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
    message_of,
    sse_answer,
    tool_result,
)
from support import PROVIDER_KEY, WriteConfig

THINKING = {"type": "thinking", "thinking": "", "signature": "c2lnbmVk"}
REDACTED = {"type": "redacted_thinking", "data": "b3BhcXVl"}
TEXT = {"type": "text", "text": "Let me check."}
TOOL_USE = {"type": "tool_use", "id": "toolu_1", "name": "weather", "input": {"city": "Pune"}}
USAGE = {
    "input_tokens": 10,
    "cache_creation_input_tokens": 3,
    "cache_read_input_tokens": 7,
    "output_tokens": 5,
}


def answer(*blocks: Any, stop: str = "end_turn", **extra: Any) -> httpx.Response:
    return json_answer(
        {
            "id": "msg_1",
            "type": "message",
            "role": "assistant",
            "model": "claude-reported",
            "content": list(blocks) or [{"type": "text", "text": "31 C"}],
            "stop_reason": stop,
            "usage": USAGE,
            **extra,
        }
    )


def tool_answer() -> httpx.Response:
    return answer(THINKING, REDACTED, TEXT, TOOL_USE, stop="tool_use")


@pytest.fixture
def claude(write_config: WriteConfig) -> MockedGateway:
    return MockedGateway(write_config, "anthropic")


def test_a_request_is_translated(claude: MockedGateway) -> None:
    claude.answers.append(answer())
    response = claude.chat(
        {"role": "system", "content": "Be brief."},
        {"role": "developer", "content": [{"type": "text", "text": "Use metric."}]},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello", "refusal": None, "annotations": []},
        QUESTION,
        stop="END",
        tools=[TOOL, {"type": "function", "function": {"name": "now", "strict": True}}],
        tool_choice="required",
        temperature=None,
        n=1,
    )
    assert response.status_code == 200
    request = claude.requests[0]
    assert str(request.url) == "https://api.anthropic.com/v1/messages"
    assert request.headers["x-api-key"] == PROVIDER_KEY
    assert request.headers["anthropic-version"] == "2026-10-21"
    assert "authorization" not in request.headers
    schema = TOOL["function"]["parameters"]
    assert claude.sent() == {
        "model": "m-upstream",
        "max_tokens": 16000,
        "system": [{"type": "text", "text": "Be brief."}, {"type": "text", "text": "Use metric."}],
        "messages": [
            {"role": "user", "content": [{"type": "text", "text": "hi"}]},
            {"role": "assistant", "content": [{"type": "text", "text": "hello"}]},
            {"role": "user", "content": [{"type": "text", "text": "weather in Pune?"}]},
        ],
        "stop_sequences": ["END"],
        "tools": [
            {"name": "weather", "description": "Look up the weather", "input_schema": schema},
            {"name": "now", "input_schema": {"type": "object", "properties": {}}, "strict": True},
        ],
        "tool_choice": {"type": "any"},
    }


@pytest.mark.parametrize(
    ("extra", "expected"),
    [({"max_tokens": 50}, 50), ({"max_completion_tokens": 60}, 60), ({}, 900)],
)
def test_the_output_limit(extra: dict[str, Any], expected: int, write_config: WriteConfig) -> None:
    claude = MockedGateway(write_config, "anthropic", provider={"default_max_tokens": 900})
    claude.answers.append(answer())
    claude.chat(**extra)
    assert claude.sent()["max_tokens"] == expected


@pytest.mark.parametrize(
    ("extra", "expected"),
    [
        ({}, None),
        ({"tool_choice": "auto"}, {"type": "auto"}),
        ({"tool_choice": "none", "parallel_tool_calls": False}, {"type": "none"}),
        (
            {"parallel_tool_calls": False},
            {"type": "auto", "disable_parallel_tool_use": True},
        ),
        (
            {"tool_choice": {"type": "function", "function": {"name": "weather"}}},
            {"type": "tool", "name": "weather"},
        ),
    ],
)
def test_tool_choice(extra: dict[str, Any], expected: Any, claude: MockedGateway) -> None:
    claude.answers.append(answer())
    claude.chat(tools=[TOOL], **extra)
    assert claude.sent().get("tool_choice") == expected


@pytest.mark.parametrize("field", ["temperature", "top_p"])
def test_sampling_fields_are_refused_even_at_their_defaults(
    field: str, claude: MockedGateway
) -> None:
    response = claude.chat(**{field: 1})
    assert error_of(response) == (400, "unsupported_parameter")
    assert f"does not accept '{field}'" in response.json()["error"]["message"]
    assert claude.requests == []


def test_an_answer_is_translated_and_thinking_is_not_shown(claude: MockedGateway) -> None:
    claude.answers.append(answer(THINKING, TEXT, {"type": "text", "text": " Done."}))
    body = claude.chat().json()
    assert body["object"] == "chat.completion"
    assert (body["id"], body["model"]) == ("msg_1", "claude-reported")
    assert body["choices"] == [
        {
            "index": 0,
            "message": {"role": "assistant", "content": "Let me check. Done."},
            "finish_reason": "stop",
        }
    ]
    assert body["usage"] == {
        "prompt_tokens": 20,  # new, written to the cache and read from it
        "completion_tokens": 5,
        "total_tokens": 25,
        "prompt_tokens_details": {"cached_tokens": 7},
    }


@pytest.mark.parametrize(
    ("stop", "finish"),
    [
        ("stop_sequence", "stop"),
        ("max_tokens", "length"),
        ("model_context_window_exceeded", "length"),
        ("refusal", "content_filter"),
    ],
)
def test_why_it_stopped(stop: str, finish: str, claude: MockedGateway) -> None:
    claude.answers.append(answer(stop=stop))
    assert claude.chat().json()["choices"][0]["finish_reason"] == finish


@pytest.mark.parametrize(
    "bad",
    [
        answer(stop="pause_turn"),
        answer({"type": "server_tool_use", "id": "x"}),
        answer({"type": "text", "text": 3}),
        json_answer({"id": "msg_1"}),
    ],
    ids=["unhandled-stop", "unhandled-block", "wrong-type", "no-content"],
)
def test_answers_that_cannot_be_translated(bad: httpx.Response, claude: MockedGateway) -> None:
    claude.answers.append(bad)
    assert error_of(claude.chat()) == (502, "upstream_bad_response")


def test_a_tool_conversation_sends_claudes_own_turn_back(claude: MockedGateway) -> None:
    claude.answers += [tool_answer(), answer()]
    reply = message_of(claude.chat(tools=[TOOL]))
    call = reply["tool_calls"][0]
    assert call == {
        "id": "toolu_1",
        "type": "function",
        "function": {"name": "weather", "arguments": '{"city": "Pune"}'},
    }
    # The way SDK users send an answer back, with unused fields set to null.
    returned = {**reply, "refusal": None, "function_call": None}
    assert message_of(claude.chat(QUESTION, returned, tool_result(call), tools=[TOOL]))
    assert claude.sent()["messages"][1:] == [
        {"role": "assistant", "content": [THINKING, REDACTED, TEXT, TOOL_USE]},
        {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": "toolu_1",
                    "content": [{"type": "text", "text": "31 C"}],
                }
            ],
        },
    ]


def test_several_steps_are_all_sent_back_and_older_turns_are_rebuilt(
    claude: MockedGateway,
) -> None:
    second_use = {**TOOL_USE, "id": "toolu_2"}
    claude.answers += [tool_answer(), answer(THINKING, second_use, stop="tool_use"), answer()]
    first = message_of(claude.chat())
    steps = [QUESTION, first, tool_result(first["tool_calls"][0])]
    second = message_of(claude.chat(*steps))
    steps += [second, tool_result(second["tool_calls"][0])]
    final = message_of(claude.chat(*steps))
    current = [m["content"] for m in claude.sent()["messages"] if m["role"] == "assistant"]
    assert current == [[THINKING, REDACTED, TEXT, TOOL_USE], [THINKING, second_use]]

    claude.answers.append(answer())
    claude.chat(*steps, final, {"role": "user", "content": "and Delhi?"})
    older = [m["content"] for m in claude.sent()["messages"] if m["role"] == "assistant"]
    # All earlier thinking is left out together; none is removed from the middle.
    assert older == [[TEXT, TOOL_USE], [second_use], [{"type": "text", "text": "31 C"}]]


def test_text_added_after_tool_results_does_not_end_the_tool_conversation(
    claude: MockedGateway,
) -> None:
    claude.answers += [tool_answer(), answer()]
    reply = message_of(claude.chat())
    extra = [{"role": "user", "content": text} for text in ("be quick", "please")]
    claude.chat(QUESTION, reply, tool_result(reply["tool_calls"][0]), *extra)
    assert claude.sent()["messages"][1]["content"][0] == THINKING


def test_results_follow_the_order_of_the_calls(claude: MockedGateway) -> None:
    two = [TOOL_USE, {**TOOL_USE, "id": "toolu_2"}]
    claude.answers += [answer(*two, stop="tool_use"), answer()]
    reply = message_of(claude.chat())
    first, second = reply["tool_calls"]
    claude.chat(QUESTION, reply, tool_result(second, "b"), tool_result(first, "a"))
    sent = claude.sent()["messages"][-1]["content"]
    assert [block["tool_use_id"] for block in sent] == ["toolu_1", "toolu_2"]


def assert_not_held(claude: MockedGateway, response: httpx.Response) -> None:
    assert error_of(response) == (400, "tool_state_unavailable")
    assert len(claude.requests) <= 1, "nothing may be sent without the original turn"


@pytest.mark.parametrize("change", ["team", "model", "restart"])
def test_kept_turns_stay_with_their_team_model_and_process(
    change: str, write_config: WriteConfig
) -> None:
    claude = MockedGateway(write_config, "anthropic")
    claude.answers.append(tool_answer())
    reply = message_of(claude.chat())
    messages = [QUESTION, reply, tool_result(reply["tool_calls"][0])]
    if change == "team":
        response = claude.post({"model": "m", "messages": messages}, key=OTHER_CLIENT_KEY)
    elif change == "model":
        response = claude.post({"model": "m2", "messages": messages})
    else:
        claude = MockedGateway(write_config, "anthropic")
        response = claude.chat(*messages)
    assert_not_held(claude, response)


@pytest.mark.parametrize("what", ["content", "arguments", "name"])
def test_a_changed_tool_turn_is_refused_and_not_silently_replaced(
    what: str, claude: MockedGateway
) -> None:
    claude.answers.append(tool_answer())
    reply = message_of(claude.chat())
    call = reply["tool_calls"][0]
    if what == "content":
        reply["content"] = None
    else:
        call["function"][what] = '{"city": "Delhi"}' if what == "arguments" else "other"
    response = claude.chat(QUESTION, reply, tool_result(call))
    assert error_of(response) == (400, "tool_turn_changed")
    assert len(claude.requests) == 1


def test_the_same_arguments_written_differently_are_accepted(claude: MockedGateway) -> None:
    claude.answers += [tool_answer(), answer()]
    reply = message_of(claude.chat())
    reply["tool_calls"][0]["function"]["arguments"] = '{ "city":"Pune" }'
    assert message_of(claude.chat(QUESTION, reply, tool_result(reply["tool_calls"][0])))


def test_a_truncated_answer_with_a_tool_call_is_not_kept(claude: MockedGateway) -> None:
    claude.answers.append(answer(TOOL_USE, stop="max_tokens"))
    reply = message_of(claude.chat())
    response = claude.chat(QUESTION, reply, tool_result(reply["tool_calls"][0]))
    assert error_of(response) == (400, "tool_state_unavailable")


def test_embeddings_are_not_offered(claude: MockedGateway) -> None:
    response = claude.post({"model": "m", "input": "hi"}, path="/v1/embeddings")
    assert error_of(response) == (400, "unsupported_operation")
    assert claude.requests == []


def test_an_overloaded_provider(claude: MockedGateway) -> None:
    body = {"type": "error", "error": {"type": "overloaded_error", "message": "busy"}}
    claude.answers.append(httpx.Response(529, json=body))
    assert error_of(claude.chat()) == (502, "upstream_error")


# Streaming


def start(index: int, block: dict[str, Any]) -> dict[str, Any]:
    return {"type": "content_block_start", "index": index, "content_block": block}


def delta(index: int, kind: str, **fields: str) -> dict[str, Any]:
    return {"type": "content_block_delta", "index": index, "delta": {"type": kind, **fields}}


def stop(index: int) -> dict[str, Any]:
    return {"type": "content_block_stop", "index": index}


BEGIN = {
    "type": "message_start",
    "message": {
        "id": "msg_1",
        "model": "claude-reported",
        "usage": {**USAGE, "output_tokens": 1},
    },
}


def end(reason: str = "tool_use") -> list[dict[str, Any]]:
    return [
        {"type": "message_delta", "delta": {"stop_reason": reason}, "usage": {"output_tokens": 5}},
        {"type": "message_stop"},
    ]


TOOL_STREAM = [
    BEGIN,
    {"type": "ping"},
    {"type": "added_later"},
    start(0, {"type": "thinking", "thinking": "", "signature": ""}),
    delta(0, "thinking_delta", thinking="hmm"),
    delta(0, "signature_delta", signature="c2ln"),
    delta(0, "signature_delta", signature="bmVk"),
    stop(0),
    start(1, {"type": "text", "text": ""}),
    delta(1, "text_delta", text="Let me "),
    delta(1, "text_delta", text="check."),
    stop(1),
    start(2, {**TOOL_USE, "input": {}}),
    delta(2, "input_json_delta", partial_json=""),
    delta(2, "input_json_delta", partial_json='{"city": '),
    delta(2, "input_json_delta", partial_json='"Pune"}'),
    stop(2),
    start(3, {**TOOL_USE, "id": "toolu_2", "name": "now", "input": {}}),
    stop(3),
    *end(),
]


def assembled(chunks: list[Any]) -> tuple[str, list[dict[str, Any]]]:
    """Put a streamed answer together the way a client does."""
    text, calls = "", []
    for chunk in chunks:
        for choice in chunk["choices"]:
            text += choice["delta"].get("content") or ""
            for change in choice["delta"].get("tool_calls", []):
                if change["index"] == len(calls):
                    calls.append({"id": change["id"], "type": "function", "function": {}})
                    calls[-1]["function"] = {"name": change["function"]["name"], "arguments": ""}
                calls[change["index"]]["function"]["arguments"] += change["function"]["arguments"]
    return text, calls


def test_a_streamed_tool_conversation(claude: MockedGateway) -> None:
    claude.answers += [sse_answer(TOOL_STREAM), answer()]
    events = events_of(claude.chat(stream=True, stream_options={"include_usage": True}))
    assert claude.sent()["stream"] is True
    *chunks, done = events
    assert done == "[DONE]"
    assert chunks[0]["choices"][0]["delta"] == {"role": "assistant", "content": ""}
    assert chunks[-2]["choices"][0]["finish_reason"] == "tool_calls"
    assert chunks[-1]["choices"] == []
    assert chunks[-1]["usage"]["total_tokens"] == 25
    text, calls = assembled(chunks)
    assert text == "Let me check."
    assert [c["function"]["arguments"] for c in calls] == ['{"city": "Pune"}', "{}"]

    reply = {"role": "assistant", "content": text, "tool_calls": calls}
    claude.chat(QUESTION, reply, *(tool_result(call) for call in calls))
    assert claude.sent()["messages"][1]["content"] == [
        {"type": "thinking", "thinking": "hmm", "signature": "c2lnbmVk"},
        {"type": "text", "text": "Let me check."},
        TOOL_USE,
        {**TOOL_USE, "id": "toolu_2", "name": "now", "input": {}},
    ]


def test_usage_is_only_streamed_when_asked_for(claude: MockedGateway) -> None:
    text = [BEGIN, start(0, {"type": "text", "text": "Hi"}), stop(0), *end("end_turn")]
    claude.answers.append(sse_answer(text))
    chunks = events_of(claude.chat(stream=True))[:-1]
    assert assembled(chunks)[0] == "Hi"
    assert all("usage" not in chunk for chunk in chunks)


def test_a_stream_cut_off_inside_a_tool_call_ends_normally_and_keeps_nothing(
    claude: MockedGateway,
) -> None:
    events = [
        BEGIN,
        start(0, {**TOOL_USE, "input": {}}),
        delta(0, "input_json_delta", partial_json='{"ci'),
        stop(0),
        *end("max_tokens"),
    ]
    claude.answers.append(sse_answer(events))
    chunks = events_of(claude.chat(stream=True))
    assert chunks[-2]["choices"][0]["finish_reason"] == "length"


@pytest.mark.parametrize(
    "events",
    [
        [],
        [BEGIN],
        [{"type": "message_stop"}],
        [BEGIN, {"type": "message_stop"}],
        [delta(0, "text_delta", text="x")],
        [BEGIN, delta(4, "text_delta", text="x")],
        [BEGIN, start(0, {"type": "server_tool_use"})],
        [BEGIN, start(0, {"type": "text", "text": ""}), delta(0, "citations_delta")],
        [
            BEGIN,
            start(0, {**TOOL_USE, "input": {}}),
            delta(0, "input_json_delta", partial_json="{"),
            stop(0),
            *end(),
        ],
        [BEGIN, ["not", "an", "object"]],
    ],
    ids=[
        "empty",
        "unfinished",
        "stop-without-start",
        "no-reason",
        "delta-first",
        "unknown-block",
        "unhandled-block",
        "unhandled-delta",
        "bad-arguments",
        "not-an-object",
    ],
)
def test_streams_that_cannot_be_trusted_end_with_an_error(
    events: list[Any], claude: MockedGateway
) -> None:
    claude.answers.append(sse_answer(events))
    response = claude.chat(stream=True)
    last = events_of(response)[-1]
    assert last["error"]["code"] in ("upstream_stream_error", "upstream_bad_response")
    assert "[DONE]" not in response.text


@pytest.mark.parametrize(
    ("kind", "shown"),
    [("overloaded_error", "(overloaded_error)."), ("<script>", "during the stream.")],
)
def test_an_error_in_the_stream(kind: str, shown: str, claude: MockedGateway) -> None:
    error = {"type": "error", "error": {"type": kind, "message": "private detail"}}
    claude.answers.append(sse_answer([BEGIN, error]))
    last = events_of(claude.chat(stream=True))[-1]
    assert last["error"]["message"].endswith(shown)
    assert "private detail" not in last["error"]["message"]


def test_a_refused_stream_is_an_ordinary_error_response(claude: MockedGateway) -> None:
    claude.answers.append(httpx.Response(400, json={"error": {"message": "no such model"}}))
    assert error_of(claude.chat(stream=True)) == (400, "upstream_refused")
