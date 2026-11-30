"""The Gemini adapter against scripted API answers."""

import base64
import struct
from typing import Any

import httpx
import pytest

from mocked_gateway import (
    QUESTION,
    TOOL,
    MockedGateway,
    error_of,
    events_of,
    json_answer,
    message_of,
    sse_answer,
    stream_failure,
    tool_result,
)
from support import PROVIDER_KEY, WriteConfig

THOUGHT = {"text": "thinking about it", "thought": True}
CALL = {
    "functionCall": {"id": "gem-1", "name": "weather", "args": {"city": "Pune"}},
    "thoughtSignature": "c2lnbmVk",
}
CALL_WITHOUT_ID = {"functionCall": {"name": "weather", "args": {"city": "Delhi"}}}
USAGE = {
    "promptTokenCount": 10,
    "cachedContentTokenCount": 4,
    "candidatesTokenCount": 5,
    "thoughtsTokenCount": 2,
    "totalTokenCount": 17,
}


def reply(*parts: Any, reason: str | None = "STOP", **extra: Any) -> dict[str, Any]:
    candidate: dict[str, Any] = {"content": {"role": "model", "parts": list(parts)}}
    if reason is not None:
        candidate["finishReason"] = reason
    return {
        "candidates": [candidate],
        "usageMetadata": USAGE,
        "modelVersion": "gemini-reported",
        "responseId": "resp-1",
        **extra,
    }


def answer(*parts: Any, **extra: Any) -> httpx.Response:
    return json_answer(reply(*parts, **extra) if parts else reply({"text": "31 C"}, **extra))


@pytest.fixture
def gemini(write_config: WriteConfig) -> MockedGateway:
    return MockedGateway(write_config, "gemini")


def test_a_request_is_translated(gemini: MockedGateway) -> None:
    gemini.answers.append(answer())
    response = gemini.chat(
        {"role": "system", "content": "Be brief."},
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        QUESTION,
        max_tokens=99,
        stop=["END"],
        temperature=0.2,
        top_p=0.9,
        tools=[TOOL, {"type": "function", "function": {"name": "now"}}],
        tool_choice={"type": "function", "function": {"name": "weather"}},
    )
    assert response.status_code == 200
    request = gemini.requests[0]
    assert str(request.url) == (
        "https://generativelanguage.googleapis.com/v1beta/models/m-upstream:generateContent"
    )
    assert request.headers["x-goog-api-key"] == PROVIDER_KEY
    assert PROVIDER_KEY not in str(request.url)
    assert "authorization" not in request.headers
    assert gemini.sent() == {
        "contents": [
            {"role": "user", "parts": [{"text": "hi"}]},
            {"role": "model", "parts": [{"text": "hello"}]},
            {"role": "user", "parts": [{"text": "weather in Pune?"}]},
        ],
        "systemInstruction": {"parts": [{"text": "Be brief."}]},
        "tools": [
            {
                "functionDeclarations": [
                    {
                        "name": "weather",
                        "description": "Look up the weather",
                        "parametersJsonSchema": TOOL["function"]["parameters"],
                    },
                    {"name": "now"},
                ]
            }
        ],
        "toolConfig": {
            "functionCallingConfig": {"mode": "ANY", "allowedFunctionNames": ["weather"]}
        },
        "generationConfig": {
            "maxOutputTokens": 99,
            "stopSequences": ["END"],
            "temperature": 0.2,
            "topP": 0.9,
        },
    }


@pytest.mark.parametrize(
    ("choice", "mode"), [("auto", "AUTO"), ("none", "NONE"), ("required", "ANY")]
)
def test_tool_choice(choice: str, mode: str, gemini: MockedGateway) -> None:
    gemini.answers.append(answer())
    gemini.chat(tools=[TOOL], tool_choice=choice, parallel_tool_calls=True)
    assert gemini.sent()["toolConfig"] == {"functionCallingConfig": {"mode": mode}}
    assert "generationConfig" not in gemini.sent()


@pytest.mark.parametrize(
    "extra",
    [
        {"tools": [TOOL], "parallel_tool_calls": False},
        {"tools": [{"type": "function", "function": {"name": "n", "strict": True}}]},
        {"response_format": {"type": "json_object"}},
    ],
    ids=["one-call-at-a-time", "strict-tool", "response-format"],
)
def test_what_gemini_routes_do_not_support(extra: dict[str, Any], gemini: MockedGateway) -> None:
    assert error_of(gemini.chat(**extra)) == (400, "unsupported_parameter")
    assert gemini.requests == []


@pytest.mark.parametrize(
    ("configured", "path"),
    [
        ("models/gemini-x", "/v1beta/models/gemini-x:generateContent"),
        ("a/../b?c=1#d", "/v1beta/models/a%2F..%2Fb%3Fc%3D1%23d:generateContent"),
    ],
)
def test_a_model_name_cannot_change_the_address(
    configured: str, path: str, write_config: WriteConfig
) -> None:
    routes = [{"model": "m", "targets": [{"provider": "up", "model": configured}]}]
    gemini = MockedGateway(write_config, "gemini", routes=routes)
    gemini.answers.append(answer())
    gemini.chat()
    assert gemini.requests[0].url.raw_path.decode() == path


def test_an_answer_is_translated_and_thoughts_are_not_shown(gemini: MockedGateway) -> None:
    gemini.answers.append(
        answer(THOUGHT, {"text": "31 "}, {"text": "C", "thoughtSignature": "eA=="})
    )
    body = gemini.chat().json()
    assert (body["id"], body["model"]) == ("resp-1", "gemini-reported")
    assert body["choices"][0] == {
        "index": 0,
        "message": {"role": "assistant", "content": "31 C"},
        "finish_reason": "stop",
    }
    assert body["usage"] == {
        "prompt_tokens": 10,
        "completion_tokens": 7,  # the answer and the reasoning
        "total_tokens": 17,
        "prompt_tokens_details": {"cached_tokens": 4},
        "completion_tokens_details": {"reasoning_tokens": 2},
    }


def test_what_gemini_leaves_out_is_not_made_up(gemini: MockedGateway) -> None:
    candidate = {"content": {"parts": [{"text": "ok"}]}, "finishReason": "STOP"}
    gemini.answers.append(json_answer({"candidates": [candidate]}))
    body = gemini.chat().json()
    assert "usage" not in body
    assert body["model"] == "m-upstream"
    assert body["id"].startswith("chatcmpl-")


@pytest.mark.parametrize(
    ("reason", "finish"),
    [("MAX_TOKENS", "length"), ("SAFETY", "content_filter"), ("RECITATION", "content_filter")],
)
def test_why_it_stopped(reason: str, finish: str, gemini: MockedGateway) -> None:
    gemini.answers.append(json_answer({"candidates": [{"finishReason": reason}]}))
    assert gemini.chat().json()["choices"][0]["finish_reason"] == finish


def test_a_blocked_prompt(gemini: MockedGateway) -> None:
    gemini.answers.append(json_answer({"promptFeedback": {"blockReason": "SAFETY"}}))
    choice = gemini.chat().json()["choices"][0]
    assert (choice["finish_reason"], choice["message"]["content"]) == ("content_filter", None)


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"candidates": [{"finishReason": "MISSING_THOUGHT_SIGNATURE"}]},
        {"candidates": [{"finishReason": "not a reason"}]},
        reply({"inlineData": {"data": "x"}}),
        reply({}),
        reply({"functionCall": {"args": {}}}),
    ],
    ids=["no-result", "failed", "odd-reason", "image", "empty-part", "nameless-call"],
)
def test_answers_that_cannot_be_translated(body: dict[str, Any], gemini: MockedGateway) -> None:
    gemini.answers.append(json_answer(body))
    assert error_of(gemini.chat()) == (502, "upstream_bad_response")


def test_a_tool_conversation_sends_geminis_own_parts_back(gemini: MockedGateway) -> None:
    gemini.answers += [answer(THOUGHT, CALL, CALL_WITHOUT_ID), answer()]
    first = message_of(gemini.chat(tools=[TOOL]))
    calls = first["tool_calls"]
    ids = [call["id"] for call in calls]
    # The gateway's own ids, which cannot repeat between conversations.
    assert len(set(ids)) == 2
    assert all(i.startswith("call-") for i in ids)

    results = [tool_result(calls[1], '{"temp": 40}'), tool_result(calls[0], "31 C")]
    message_of(gemini.chat(QUESTION, first, *results, tools=[TOOL]))
    assert gemini.sent()["contents"][1:] == [
        {"role": "model", "parts": [THOUGHT, CALL, CALL_WITHOUT_ID]},
        {
            "role": "user",
            "parts": [
                {
                    "functionResponse": {
                        "name": "weather",
                        "id": "gem-1",
                        "response": {"output": "31 C"},
                    }
                },
                # A JSON object is passed on as it is, and Gemini gave this call no id.
                {"functionResponse": {"name": "weather", "response": {"temp": 40}}},
            ],
        },
    ]


def test_older_tool_turns_are_rebuilt_from_the_clients_messages(gemini: MockedGateway) -> None:
    gemini.answers.append(answer())
    call = {
        "id": "from-elsewhere",
        "type": "function",
        "function": {"name": "weather", "arguments": '{"city": "Pune"}'},
    }
    assistant = {"role": "assistant", "content": None, "tool_calls": [call]}
    done = {"role": "assistant", "content": "31 C"}
    gemini.chat(QUESTION, assistant, tool_result(call, "31"), done, QUESTION)
    contents = gemini.sent()["contents"]
    assert contents[1]["parts"] == [
        {"functionCall": {"id": "from-elsewhere", "name": "weather", "args": {"city": "Pune"}}}
    ]
    assert contents[2]["parts"][0]["functionResponse"]["id"] == "from-elsewhere"


def test_a_tool_turn_that_is_not_held_is_refused(gemini: MockedGateway) -> None:
    call = {"id": "x", "type": "function", "function": {"name": "weather", "arguments": "{}"}}
    assistant = {"role": "assistant", "tool_calls": [call]}
    response = gemini.chat(QUESTION, assistant, tool_result(call))
    assert error_of(response) == (400, "tool_state_unavailable")
    assert gemini.requests == []


def test_a_streamed_tool_conversation(gemini: MockedGateway) -> None:
    pieces = [
        reply(THOUGHT, reason=None),
        reply({"text": "Let me "}, reason=None),
        reply({"text": "check."}, CALL, reason=None),
        reply({"text": "", "thoughtSignature": "eA=="}),
    ]
    gemini.answers += [sse_answer(pieces), answer()]
    response = gemini.chat(stream=True, stream_options={"include_usage": True})
    *chunks, done = events_of(response)
    assert str(gemini.requests[0].url).endswith("m-upstream:streamGenerateContent?alt=sse")
    assert done == "[DONE]"
    deltas = [c["choices"][0]["delta"] for c in chunks if c["choices"]]
    text = "".join(d.get("content") or "" for d in deltas)
    assert text == "Let me check."
    call = next(d["tool_calls"][0] for d in deltas if "tool_calls" in d)
    assert (call["index"], call["function"]["arguments"]) == (0, '{"city": "Pune"}')
    assert chunks[-2]["choices"][0]["finish_reason"] == "tool_calls"
    assert chunks[-1]["usage"]["total_tokens"] == 17

    returned = {k: call[k] for k in ("id", "type", "function")}
    assistant = {"role": "assistant", "content": text, "tool_calls": [returned]}
    message_of(gemini.chat(QUESTION, assistant, tool_result(returned)))
    assert gemini.sent()["contents"][1]["parts"] == [
        THOUGHT,
        {"text": "Let me "},
        {"text": "check."},
        CALL,
        {"text": "", "thoughtSignature": "eA=="},
    ]


def test_a_streamed_answer_without_tools(gemini: MockedGateway) -> None:
    gemini.answers.append(sse_answer([reply({"text": "hi"})]))
    chunks = events_of(gemini.chat(stream=True))
    assert chunks[-2]["choices"][0]["finish_reason"] == "stop"
    assert all("usage" not in c for c in chunks[:-1])


@pytest.mark.parametrize(
    "pieces",
    [
        [],
        [reply({"text": "hal"}, reason=None)],
        [{"error": {"message": "private detail"}}],
        [reply({"text": "x"}, reason="OTHER")],
    ],
    ids=["empty", "no-reason", "error", "unusable"],
)
def test_streams_that_cannot_be_trusted_end_with_an_error(
    pieces: list[Any], gemini: MockedGateway
) -> None:
    gemini.answers.append(sse_answer(pieces))
    response = gemini.chat(stream=True)
    assert stream_failure(response)["code"] in ("upstream_stream_error", "upstream_bad_response")
    assert "private detail" not in response.text


def embed(gemini: MockedGateway, **fields: Any) -> httpx.Response:
    return gemini.post({"model": "m", **fields}, path="/v1/embeddings")


def vectors(*rows: list[float], **extra: Any) -> httpx.Response:
    return json_answer({"embeddings": [{"values": row} for row in rows], **extra})


def test_embeddings(gemini: MockedGateway) -> None:
    gemini.answers.append(vectors([0.5, -0.25], [1, 0], usageMetadata={"promptTokenCount": 6}))
    body = embed(gemini, input=["a", "b"], dimensions=2).json()
    assert str(gemini.requests[0].url).endswith("/models/m-upstream:batchEmbedContents")
    assert gemini.sent()["requests"] == [
        {
            "model": "models/m-upstream",
            "content": {"parts": [{"text": text}]},
            "outputDimensionality": 2,
        }
        for text in ("a", "b")
    ]
    assert [item["embedding"] for item in body["data"]] == [[0.5, -0.25], [1, 0]]
    assert body["usage"] == {"prompt_tokens": 6, "total_tokens": 6}


def test_base64_embeddings(gemini: MockedGateway) -> None:
    gemini.answers.append(vectors([0.5, -0.25]))
    body = embed(gemini, input="a", encoding_format="base64").json()
    raw = base64.b64decode(body["data"][0]["embedding"])
    assert struct.unpack("<2f", raw) == (0.5, -0.25)
    assert "usage" not in body  # not reported, so not made up
    assert "outputDimensionality" not in gemini.sent()["requests"][0]


@pytest.mark.parametrize(
    ("fields", "code"),
    [
        ({"input": [1, 2]}, "invalid_request"),
        ({"input": "a", "encoding_format": "int8"}, "invalid_request"),
        ({"input": "a", "dimensions": 0}, "invalid_request"),
        ({"input": "a", "user": "u"}, "unsupported_parameter"),
    ],
)
def test_bad_embedding_requests(fields: dict[str, Any], code: str, gemini: MockedGateway) -> None:
    assert error_of(embed(gemini, **fields)) == (400, code)
    assert gemini.requests == []


@pytest.mark.parametrize(
    "bad",
    [
        vectors(),
        vectors(["x"]),  # type: ignore[list-item]
        json_answer({"embeddings": [1]}),
        vectors([1e39]),
    ],
    ids=["too-few", "not-numbers", "not-objects", "out-of-range"],
)
def test_bad_embedding_answers(bad: httpx.Response, gemini: MockedGateway) -> None:
    gemini.answers.append(bad)
    response = embed(gemini, input="a", encoding_format="base64")
    assert error_of(response) == (502, "upstream_bad_response")
