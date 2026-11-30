"""Anthropic's Messages API, API version 2026-10-21.

Chat requests and answers are translated. Claude's thinking blocks have no place in Chat
Completions, so a turn that asks for tools is kept in ``TurnMemory`` and sent back exactly
as Claude produced it. Only turns of the current tool conversation are sent back that way.
Earlier turns are rebuilt from the client's messages without thinking: leaving all earlier
thinking out is allowed, while leaving some out from the middle is not.
"""

import json
import re
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

import httpx

from sanvaya.providers.chat_format import (
    AssistantTurn,
    ChatRequest,
    Chunks,
    JsonObject,
    ToolCall,
    ToolResults,
    Turn,
    UserTurn,
    arguments_json,
    completion,
    invalid_request,
    parse_chat_request,
    tool_call_object,
    usage,
)
from sanvaya.providers.errors import ProviderError, bad_answer, broken_stream
from sanvaya.providers.http import UpstreamHttp
from sanvaya.providers.toolstate import TurnMemory
from sanvaya.providers.translated import expect, json_events

DEFAULT_BASE_URL = "https://api.anthropic.com/v1"
API_VERSION = "2026-10-21"
DEFAULT_MAX_TOKENS = 16_000
DONE = "[DONE]"

_FINISH_REASONS = {
    "end_turn": "stop",
    "stop_sequence": "stop",
    "max_tokens": "length",
    "model_context_window_exceeded": "length",
    "tool_use": "tool_calls",
    "refusal": "content_filter",
}
_THINKING_BLOCKS = frozenset({"thinking", "redacted_thinking"})
# Errors sent inside a stream that stand for a timeout, 429 or 5xx.
_PASSING_ERRORS = frozenset({"api_error", "overloaded_error", "rate_limit_error", "timeout_error"})


class AnthropicProvider:
    def __init__(
        self, upstream: UpstreamHttp, client: httpx.AsyncClient, *, default_max_tokens: int
    ) -> None:
        self._upstream = upstream
        self._client = client
        self._default_max_tokens = default_max_tokens

    async def chat(self, request: Mapping[str, Any], model: str, memory: TurnMemory) -> JsonObject:
        body = self._body(_parse(request), model, memory)
        answer = await self._upstream.post_json("/messages", body)
        blocks = [expect(block, dict) for block in expect(answer.get("content"), list)]
        text, calls = _read_blocks(blocks)
        stop_reason = expect(answer.get("stop_reason"), str)
        finish = _finish_reason(stop_reason)
        if finish == "tool_calls":
            memory.remember(text, calls, blocks)
        counts = _Usage()
        counts.update(answer.get("usage"))
        return completion(
            answer_id=expect(answer.get("id"), str),
            model=expect(answer.get("model"), str),
            text=text,
            calls=calls,
            finish_reason=finish,
            token_usage=counts.openai(),
        )

    @asynccontextmanager
    async def chat_stream(
        self, request: Mapping[str, Any], model: str, memory: TurnMemory
    ) -> AsyncIterator[AsyncIterator[str]]:
        parsed = _parse(request)
        body = {**self._body(parsed, model, memory), "stream": True}
        async with self._upstream.stream("/messages", body) as response:
            yield _Stream(memory, include_usage=parsed.include_usage).chunks(response)

    async def embeddings(
        self,
        request: Mapping[str, Any],  # noqa: ARG002 - the Provider interface
        model: str,  # noqa: ARG002
    ) -> JsonObject:
        raise invalid_request(
            "Anthropic does not offer an embeddings API. Use a route to another provider.",
            code="unsupported_operation",
        )

    async def aclose(self) -> None:
        await self._client.aclose()

    def _body(self, request: ChatRequest, model: str, memory: TurnMemory) -> JsonObject:
        body: JsonObject = {
            "model": model,
            "max_tokens": request.max_tokens or self._default_max_tokens,
            "messages": [_message(turn, memory) for turn in request.turns],
        }
        if request.system:
            body["system"] = [_text_block(text) for text in request.system]
        if request.stop:
            body["stop_sequences"] = list(request.stop)
        if request.tools:
            body["tools"] = [
                _without_none(
                    name=tool.name,
                    description=tool.description,
                    input_schema=tool.parameters or {"type": "object", "properties": {}},
                    strict=tool.strict,
                )
                for tool in request.tools
            ]
        choice = _tool_choice(request)
        if choice is not None:
            body["tool_choice"] = choice
        return body


def _parse(request: Mapping[str, Any]) -> ChatRequest:
    for name in ("temperature", "top_p"):
        if request.get(name) is not None:
            raise invalid_request(
                f"Claude's API (version {API_VERSION}) does not accept '{name}'. "
                "Remove it for this model.",
                code="unsupported_parameter",
            )
    return parse_chat_request(request, sampling=())


def _without_none(**fields: Any) -> JsonObject:
    return {name: value for name, value in fields.items() if value is not None}


def _text_block(text: str) -> JsonObject:
    return {"type": "text", "text": text}


def _message(turn: Turn, memory: TurnMemory) -> JsonObject:
    if isinstance(turn, UserTurn):
        return {"role": "user", "content": [_text_block(text) for text in turn.texts]}
    if isinstance(turn, ToolResults):
        return {
            "role": "user",
            "content": [
                {
                    "type": "tool_result",
                    "tool_use_id": result.call.id,
                    "content": [_text_block(text) for text in result.texts],
                }
                for result in turn.results
            ],
        }
    return {"role": "assistant", "content": _assistant_content(turn, memory)}


def _assistant_content(turn: AssistantTurn, memory: TurnMemory) -> list[JsonObject]:
    if turn.in_current_loop:
        return memory.recall(turn)
    content = [_text_block(text) for text in turn.texts if text]
    content += [
        {"type": "tool_use", "id": call.id, "name": call.name, "input": call.arguments}
        for call in turn.calls
    ]
    return content


def _tool_choice(request: ChatRequest) -> JsonObject | None:
    choice = request.tool_choice
    one_at_a_time = request.parallel_tool_calls is False
    if choice is None and not one_at_a_time:
        return None
    mode = "auto" if choice is None else choice.mode
    result: JsonObject = {"type": {"required": "any", "function": "tool"}.get(mode, mode)}
    if choice is not None and choice.name is not None:
        result["name"] = choice.name
    if one_at_a_time and mode != "none":
        result["disable_parallel_tool_use"] = True
    return result


def _finish_reason(stop_reason: str) -> str:
    # "pause_turn" belongs to server-side tools, which the gateway never asks for.
    if stop_reason not in _FINISH_REASONS:
        raise bad_answer("The provider stopped for a reason the gateway does not handle.")
    return _FINISH_REASONS[stop_reason]


def _read_blocks(blocks: list[JsonObject]) -> tuple[str, list[ToolCall]]:
    texts: list[str] = []
    calls: list[ToolCall] = []
    for block in blocks:
        kind = block.get("type")
        if kind == "text":
            texts.append(expect(block.get("text"), str))
        elif kind == "tool_use":
            calls.append(
                ToolCall(
                    expect(block.get("id"), str),
                    expect(block.get("name"), str),
                    expect(block.get("input"), dict),
                )
            )
        elif kind not in _THINKING_BLOCKS:
            raise bad_answer("The provider's answer has content the gateway does not handle.")
    return "".join(texts), calls


class _Usage:
    """Token counts. In a stream they arrive in parts, and later values replace earlier."""

    def __init__(self) -> None:
        self._counts: dict[str, int] = {}

    def update(self, value: Any) -> None:
        if isinstance(value, dict):
            self._counts.update({k: v for k, v in value.items() if type(v) is int})

    def openai(self) -> JsonObject | None:
        counts = self._counts
        if "input_tokens" not in counts or "output_tokens" not in counts:
            return None
        cached = counts.get("cache_read_input_tokens", 0)
        prompt = counts["input_tokens"] + counts.get("cache_creation_input_tokens", 0) + cached
        return usage(
            prompt=prompt,
            completion=counts["output_tokens"],
            total=prompt + counts["output_tokens"],
            cached=cached if "cache_read_input_tokens" in counts else None,
        )


@dataclass
class _Stream:
    """Turn Claude's stream into Chat Completions chunks, keeping the blocks as they build."""

    memory: TurnMemory
    include_usage: bool
    blocks: dict[int, JsonObject] = field(default_factory=dict)
    inputs: dict[int, str] = field(default_factory=dict)  # tool input JSON, by block
    calls: list[ToolCall] = field(default_factory=list)
    call_numbers: dict[int, int] = field(default_factory=dict)  # block to tool call
    counts: _Usage = field(default_factory=_Usage)
    out: Chunks | None = None
    stop_reason: str | None = None

    async def chunks(self, response: httpx.Response) -> AsyncIterator[str]:
        async for event in json_events(response):
            kind = event.get("type")
            if kind == "message_stop":
                # Kept before the client hears of the tool calls, so it can answer at once.
                for chunk in self._finish():
                    yield chunk
                return
            for chunk in self._handle(kind, event):
                yield chunk
        raise broken_stream(retryable=True)

    def _handle(self, kind: Any, event: JsonObject) -> list[str]:
        if kind == "message_start":
            return self._start(expect(event.get("message"), dict))
        if kind == "content_block_start":
            return self._block_start(event)
        if kind == "content_block_delta":
            return self._block_delta(event)
        if kind == "content_block_stop":
            return self._block_stop(expect(event.get("index"), int))
        if kind == "message_delta":
            self.stop_reason = expect(event.get("delta"), dict).get("stop_reason")
            self.counts.update(event.get("usage"))
        if kind == "error":
            raise _stream_error(event)
        return []  # "ping", and event types added later

    def _start(self, message: JsonObject) -> list[str]:
        self.out = Chunks(
            expect(message.get("id"), str), expect(message.get("model"), str), int(time.time())
        )
        self.counts.update(message.get("usage"))
        return [self.out.delta({"role": "assistant", "content": ""})]

    def _output(self) -> Chunks:
        if self.out is None:
            raise broken_stream("The provider's stream did not start as expected.")
        return self.out

    def _block(self, index: int) -> JsonObject:
        if index not in self.blocks:
            raise broken_stream("The provider's stream named a block it never started.")
        return self.blocks[index]

    def _block_start(self, event: JsonObject) -> list[str]:
        index = expect(event.get("index"), int)
        block = dict(expect(event.get("content_block"), dict))
        self.blocks[index] = block
        kind = block.get("type")
        if kind == "text":
            text = expect(block.get("text"), str)
            return [self._output().delta({"content": text})] if text else []
        if kind == "tool_use":
            number = self.call_numbers[index] = len(self.call_numbers)
            self.inputs[index] = ""
            call = tool_call_object(
                expect(block.get("id"), str), expect(block.get("name"), str), ""
            )
            return [self._output().delta({"tool_calls": [{"index": number, **call}]})]
        if kind not in _THINKING_BLOCKS:
            raise broken_stream("The provider sent content the gateway does not handle.")
        return []

    def _block_delta(self, event: JsonObject) -> list[str]:
        index = expect(event.get("index"), int)
        block = self._block(index)
        delta = expect(event.get("delta"), dict)
        kind = delta.get("type")
        if kind == "text_delta":
            text = expect(delta.get("text"), str)
            block["text"] = expect(block.get("text"), str) + text
            return [self._output().delta({"content": text})]
        if kind == "input_json_delta" and index in self.inputs:
            part = expect(delta.get("partial_json"), str)
            self.inputs[index] += part
            return [self._arguments(index, part)] if part else []
        if kind in ("thinking_delta", "signature_delta"):
            name = "thinking" if kind == "thinking_delta" else "signature"
            block[name] = block.get(name, "") + expect(delta.get(name), str)
            return []
        # A change that cannot be applied would make the kept turn differ from Claude's.
        raise broken_stream("The provider sent a change the gateway does not handle.")

    def _arguments(self, index: int, part: str) -> str:
        change = {"index": self.call_numbers[index], "function": {"arguments": part}}
        return self._output().delta({"tool_calls": [change]})

    def _block_stop(self, index: int) -> list[str]:
        block = self._block(index)
        if index not in self.inputs:
            return []
        raw = self.inputs[index]
        try:
            value = json.loads(raw or "{}")
        except (ValueError, RecursionError):
            return []  # cut off by the output limit; the stop reason will say so
        block["input"] = expect(value, dict)
        self.calls.append(ToolCall(block["id"], block["name"], value))
        # The client must receive arguments that parse, even when there are none.
        return [] if raw else [self._arguments(index, arguments_json(value))]

    def _finish(self) -> list[str]:
        out = self._output()
        if self.stop_reason is None:
            raise broken_stream()
        finish = _finish_reason(self.stop_reason)
        blocks = [self.blocks[index] for index in sorted(self.blocks)]
        if finish == "tool_calls":
            if len(self.calls) != len(self.call_numbers):
                raise broken_stream("The provider's tool call arguments are not valid JSON.")
            text = "".join(b["text"] for b in blocks if b.get("type") == "text")
            self.memory.remember(text, self.calls, blocks)
        result = [out.delta({}, finish)]
        token_usage = self.counts.openai()
        if self.include_usage and token_usage is not None:
            result.append(out.usage(token_usage))
        return [*result, DONE]


def _stream_error(event: JsonObject) -> ProviderError:
    error = event.get("error")
    kind = error.get("type") if isinstance(error, dict) else None
    # Only a plain identifier is passed on.
    named = f" ({kind})" if isinstance(kind, str) and re.fullmatch(r"[a-z_]{1,64}", kind) else ""
    return broken_stream(
        f"The provider reported an error during the stream{named}.",
        retryable=kind in _PASSING_ERRORS if isinstance(kind, str) else False,
    )
