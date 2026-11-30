"""What a translated route accepts. Everything else is refused, never silently dropped."""

from typing import Any

import pytest

from sanvaya.providers.chat_format import parse_chat_request
from sanvaya.providers.errors import ProviderError

USER = {"role": "user", "content": "hi"}
CALL = {"id": "a", "type": "function", "function": {"name": "f", "arguments": "{}"}}
ASKED = {"role": "assistant", "tool_calls": [CALL]}
RESULT = {"role": "tool", "tool_call_id": "a", "content": "ok"}
TOOL = {"type": "function", "function": {"name": "f"}}


def refused(request: dict[str, Any]) -> str:
    with pytest.raises(ProviderError) as caught:
        parse_chat_request({"messages": [USER], **request}, sampling=("temperature",))
    assert (caught.value.status, caught.value.error_type) == (400, "invalid_request_error")
    return caught.value.code


@pytest.mark.parametrize(
    "request_fields",
    [
        {"logprobs": True},
        {"user": "someone"},
        {"top_p": 0.5},
        {"n": 2},
        {"messages": [{**USER, "name": "n"}]},
        {"messages": [{"role": "function", "content": "x"}]},
        {"messages": [{"role": "user", "content": [{"type": "image_url", "image_url": {}}]}]},
        {"messages": [{"role": "user", "content": [{"type": "text", "text": "a", "x": 1}]}]},
        {"messages": [USER, {"role": "system", "content": "late"}]},
        {"messages": [USER, {"role": "assistant", "content": "a", "audio": {"id": "1"}}]},
        {"messages": [USER, {**ASKED, "tool_calls": [{**CALL, "type": "custom"}]}]},
        {"messages": [USER, {**ASKED, "tool_calls": [{**CALL, "extra_content": {"a": 1}}]}]},
        {"tools": [{"type": "web_search"}]},
        {"tools": [{**TOOL, "cache_control": {}}]},
        {"tools": [{"type": "function", "function": {"name": "f", "examples": [1]}}]},
        {"tools": [TOOL], "tool_choice": {"type": "allowed_tools"}},
        {"stream_options": {"include_obfuscation": True}},
    ],
)
def test_unsupported(request_fields: dict[str, Any]) -> None:
    assert refused(request_fields) == "unsupported_parameter"


@pytest.mark.parametrize(
    "request_fields",
    [
        {"messages": "hi"},
        {"messages": [1]},
        {"messages": [{"role": "system", "content": "only"}]},
        {"messages": [{"role": "user", "content": None}]},
        {"messages": [{"role": "user", "content": []}]},
        {"messages": [USER, {"role": "assistant"}]},
        {"messages": [USER, {**ASKED, "tool_calls": "f"}]},
        {"messages": [USER, {**ASKED, "tool_calls": [1]}]},
        {"messages": [USER, {**ASKED, "tool_calls": [CALL, CALL]}]},
        {"messages": [USER, {**ASKED, "tool_calls": [{**CALL, "id": ""}]}]},
        *(
            {
                "messages": [
                    USER,
                    {
                        **ASKED,
                        "tool_calls": [{**CALL, "function": {"name": "f", "arguments": bad}}],
                    },
                ]
            }
            for bad in ("[1]", "{", 3, None)
        ),
        {"messages": [RESULT]},
        {"messages": [USER, {"role": "assistant", "content": "a"}, RESULT]},
        {"messages": [USER, ASKED, {**RESULT, "tool_call_id": "b"}]},
        {"messages": [USER, ASKED, {**RESULT, "tool_call_id": ["a"]}]},
        {"messages": [USER, ASKED, RESULT, RESULT]},
        {"max_tokens": 0},
        {"max_tokens": True},
        {"max_tokens": 5, "max_completion_tokens": 6},
        {"stop": 4},
        {"stop": [""]},
        {"stream_options": []},
        {"temperature": "hot"},
        {"temperature": True},
        {"tools": {}},
        {"tools": [1]},
        {"tools": [{"type": "function", "function": {"name": "f", "description": 1}}]},
        {"tools": [{"type": "function", "function": {"name": "f", "parameters": []}}]},
        {"tools": [{"type": "function", "function": {"name": "f", "strict": "yes"}}]},
        {"tools": [{"type": "function", "function": {}}]},
        {"tool_choice": "auto"},
        {"parallel_tool_calls": True},
        {"tools": [TOOL], "parallel_tool_calls": "no"},
        {"tools": [TOOL], "tool_choice": 1},
        {"tools": [TOOL], "tool_choice": {"type": "function", "function": {}}},
    ],
)
def test_invalid(request_fields: dict[str, Any]) -> None:
    assert refused(request_fields) == "invalid_request"


def test_nulls_count_as_left_out() -> None:
    parsed = parse_chat_request(
        {"messages": [USER], "stop": None, "logprobs": None, "temperature": None},
        sampling=("temperature",),
    )
    assert (parsed.stop, dict(parsed.sampling), parsed.max_tokens) == ((), {}, None)


def test_only_unanswered_loop_turns_are_marked_as_current() -> None:
    messages = [USER, ASKED, RESULT, {"role": "assistant", "content": "done"}, USER, ASKED, RESULT]
    parsed = parse_chat_request({"messages": messages}, sampling=())
    marks = [t.in_current_loop for t in parsed.turns if hasattr(t, "in_current_loop")]
    assert marks == [False, False, True]
