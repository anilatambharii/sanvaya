"""The Gemini API, through ``generateContent`` and ``batchEmbedContents``.

Chat and embeddings requests and answers are translated. Gemini's thought signatures have no
place in Chat Completions, so a turn that asks for tools is kept in ``TurnMemory`` and its
parts are sent back exactly as Gemini produced them. Only turns of the current tool
conversation are sent back that way; Gemini checks signatures only there. The gateway gives
each call its own id, because Gemini's ids are optional.
"""

import base64
import json
import re
import secrets
import struct
import time
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import httpx

from sanvaya.providers.chat_format import (
    SAMPLING_FIELDS,
    AssistantTurn,
    ChatRequest,
    Chunks,
    JsonObject,
    Tool,
    ToolCall,
    ToolResult,
    ToolResults,
    Turn,
    UserTurn,
    arguments_json,
    completion,
    invalid_request,
    parse_chat_request,
    tool_call_object,
    unsupported,
    usage,
)
from sanvaya.providers.errors import ProviderError, bad_answer, broken_stream
from sanvaya.providers.http import UpstreamHttp
from sanvaya.providers.toolstate import TurnMemory
from sanvaya.providers.translated import expect, json_events

DEFAULT_BASE_URL = "https://generativelanguage.googleapis.com/v1beta"
DONE = "[DONE]"

_CHOICE_MODES = {"auto": "AUTO", "none": "NONE", "required": "ANY", "function": "ANY"}
_BLOCKED = frozenset({"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"})
_PART_FIELDS = frozenset({"text", "thought", "thoughtSignature", "functionCall"})
_EMBEDDING_FIELDS = frozenset({"model", "input", "encoding_format", "dimensions"})


class GeminiProvider:
    def __init__(self, upstream: UpstreamHttp, client: httpx.AsyncClient) -> None:
        self._upstream = upstream
        self._client = client

    async def chat(self, request: Mapping[str, Any], model: str, memory: TurnMemory) -> JsonObject:
        body = _chat_body(_parse(request), memory)
        answer = await self._upstream.post_json(f"{_model_path(model)}:generateContent", body)
        reply = _Reply()
        reply.add(answer)
        finish = reply.finish_reason()
        if finish is None:
            raise bad_answer("The provider's answer has no result.")
        if finish == "tool_calls":
            memory.remember(reply.text, reply.calls, reply.parts)
        return completion(
            answer_id=reply.answer_id or _new_id("chatcmpl"),
            model=reply.model or model,
            text=reply.text,
            calls=reply.calls,
            finish_reason=finish,
            token_usage=reply.token_usage,
        )

    @asynccontextmanager
    async def chat_stream(
        self, request: Mapping[str, Any], model: str, memory: TurnMemory
    ) -> AsyncIterator[AsyncIterator[str]]:
        parsed = _parse(request)
        body = _chat_body(parsed, memory)
        path = f"{_model_path(model)}:streamGenerateContent?alt=sse"
        async with self._upstream.stream(path, body) as response:
            yield _stream(response, model, memory, include_usage=parsed.include_usage)

    async def embeddings(self, request: Mapping[str, Any], model: str) -> JsonObject:
        fields = {name: value for name, value in request.items() if value is not None}
        for name in fields:
            if name not in _EMBEDDING_FIELDS:
                raise unsupported(f"'{name}'")
        texts = _embedding_texts(fields.get("input"))
        encoding = fields.get("encoding_format", "float")
        if encoding not in ("float", "base64"):
            raise invalid_request("'encoding_format' must be 'float' or 'base64'.")
        options: JsonObject = {}
        if "dimensions" in fields:
            size = fields["dimensions"]
            if type(size) is not int or size < 1:
                raise invalid_request("'dimensions' must be a positive whole number.")
            options["outputDimensionality"] = size
        body = {
            "requests": [
                {"model": f"models/{_bare(model)}", "content": {"parts": [{"text": t}]}, **options}
                for t in texts
            ]
        }
        answer = await self._upstream.post_json(f"{_model_path(model)}:batchEmbedContents", body)
        return _embedding_answer(answer, len(texts), model, encoding)

    async def aclose(self) -> None:
        await self._client.aclose()


def _bare(model: str) -> str:
    return model.removeprefix("models/")


def _model_path(model: str) -> str:
    # Quoted so that a configured name cannot change which address is called.
    return f"/models/{quote(_bare(model), safe='')}"


def _new_id(prefix: str) -> str:
    return f"{prefix}-{secrets.token_hex(12)}"


def _parse(request: Mapping[str, Any]) -> ChatRequest:
    parsed = parse_chat_request(request, sampling=SAMPLING_FIELDS)
    if parsed.parallel_tool_calls is False:
        raise unsupported("'parallel_tool_calls': false")
    if any(tool.strict for tool in parsed.tools):
        raise unsupported("A 'strict' tool")
    return parsed


def _chat_body(request: ChatRequest, memory: TurnMemory) -> JsonObject:
    body: JsonObject = {"contents": _contents(request.turns, memory)}
    if request.system:
        body["systemInstruction"] = {"parts": [{"text": text} for text in request.system]}
    if request.tools:
        body["tools"] = [{"functionDeclarations": [_declaration(t) for t in request.tools]}]
    if request.tool_choice is not None:
        calling: JsonObject = {"mode": _CHOICE_MODES[request.tool_choice.mode]}
        if request.tool_choice.name is not None:
            calling["allowedFunctionNames"] = [request.tool_choice.name]
        body["toolConfig"] = {"functionCallingConfig": calling}
    generation: JsonObject = {}
    if request.max_tokens is not None:
        generation["maxOutputTokens"] = request.max_tokens
    if request.stop:
        generation["stopSequences"] = list(request.stop)
    if "temperature" in request.sampling:
        generation["temperature"] = request.sampling["temperature"]
    if "top_p" in request.sampling:
        generation["topP"] = request.sampling["top_p"]
    if generation:
        body["generationConfig"] = generation
    return body


def _declaration(tool: Tool) -> JsonObject:
    declaration: JsonObject = {"name": tool.name}
    if tool.description is not None:
        declaration["description"] = tool.description
    if tool.parameters is not None:
        declaration["parametersJsonSchema"] = tool.parameters
    return declaration


def _contents(turns: tuple[Turn, ...], memory: TurnMemory) -> list[JsonObject]:
    contents: list[JsonObject] = []
    # How Gemini knows each call of the latest assistant turn: the client's id -> Gemini's.
    wire_ids: dict[str, str | None] = {}
    for turn in turns:
        if isinstance(turn, UserTurn):
            contents.append({"role": "user", "parts": [{"text": t} for t in turn.texts]})
        elif isinstance(turn, ToolResults):
            parts = [_result_part(result, wire_ids[result.call.id]) for result in turn.results]
            contents.append({"role": "user", "parts": parts})
        else:
            parts, wire_ids = _model_parts(turn, memory)
            contents.append({"role": "model", "parts": parts})
    return contents


def _model_parts(
    turn: AssistantTurn, memory: TurnMemory
) -> tuple[list[JsonObject], dict[str, str | None]]:
    if turn.in_current_loop:
        parts = memory.recall(turn)
        originals = [p["functionCall"].get("id") for p in parts if "functionCall" in p]
        return parts, {c.id: i for c, i in zip(turn.calls, originals, strict=True)}
    parts = [{"text": text} for text in turn.texts if text]
    parts += [
        {"functionCall": {"id": call.id, "name": call.name, "args": call.arguments}}
        for call in turn.calls
    ]
    return parts, {call.id: call.id for call in turn.calls}


def _result_part(result: ToolResult, wire_id: str | None) -> JsonObject:
    text = "".join(result.texts)
    try:
        value = json.loads(text)
    except (ValueError, RecursionError):
        value = None
    # Gemini wants an object. Other results go under "output", the name its API gives them.
    response = value if isinstance(value, dict) else {"output": text}
    answer: JsonObject = {"name": result.call.name, "response": response}
    if wire_id is not None:
        answer["id"] = wire_id
    return {"functionResponse": answer}


@dataclass
class _Reply:
    """One answer, whether it arrives whole or in pieces."""

    parts: list[JsonObject] = field(default_factory=list)
    calls: list[ToolCall] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)
    answer_id: str | None = None
    model: str | None = None
    reason: str | None = None
    blocked: bool = False
    token_usage: JsonObject | None = None

    @property
    def text(self) -> str:
        return "".join(self.texts)

    def add(self, piece: JsonObject) -> tuple[str, list[ToolCall]]:
        """Take in a piece and return the new text and tool calls it holds."""
        self.answer_id = piece.get("responseId") or self.answer_id
        self.model = piece.get("modelVersion") or self.model
        self.token_usage = _token_usage(piece.get("usageMetadata")) or self.token_usage
        feedback = piece.get("promptFeedback")
        if isinstance(feedback, dict) and feedback.get("blockReason"):
            self.blocked = True
        candidates = expect(piece.get("candidates") or [], list)
        if not candidates:
            return "", []
        candidate = expect(candidates[0], dict)
        content = expect(candidate.get("content") or {}, dict)
        text, calls = [], []
        for value in expect(content.get("parts") or [], list):
            part = expect(value, dict)
            if not part or not _PART_FIELDS.issuperset(part):
                raise bad_answer("The provider's answer has content the gateway does not handle.")
            self.parts.append(part)
            if "functionCall" in part:
                call = expect(part["functionCall"], dict)
                calls.append(
                    ToolCall(
                        _new_id("call"),
                        expect(call.get("name"), str),
                        expect(call.get("args") or {}, dict),
                    )
                )
            elif "text" in part and not part.get("thought"):
                text.append(expect(part["text"], str))
        if candidate.get("finishReason"):
            self.reason = expect(candidate["finishReason"], str)
        self.texts += text
        self.calls += calls
        return "".join(text), calls

    def finish_reason(self) -> str | None:
        if self.reason is None:
            return "content_filter" if self.blocked else None
        if self.reason == "STOP":
            return "tool_calls" if self.calls else "stop"
        if self.reason == "MAX_TOKENS":
            return "length"
        if self.reason in _BLOCKED:
            return "content_filter"
        named = f" ({self.reason})" if re.fullmatch(r"[A-Z_]{1,64}", self.reason) else ""
        raise bad_answer(f"The provider stopped without a usable answer{named}.")


def _token_usage(value: Any) -> JsonObject | None:
    if not isinstance(value, dict):
        return None
    counts = {name: count for name, count in value.items() if type(count) is int}
    if "promptTokenCount" not in counts or "totalTokenCount" not in counts:
        return None
    reasoning = counts.get("thoughtsTokenCount")
    # A count of zero may be left out. OpenAI counts reasoning as part of the answer.
    return usage(
        prompt=counts["promptTokenCount"],
        completion=counts.get("candidatesTokenCount", 0) + (reasoning or 0),
        total=counts["totalTokenCount"],
        cached=counts.get("cachedContentTokenCount"),
        reasoning=reasoning,
    )


async def _stream(
    response: httpx.Response, model: str, memory: TurnMemory, *, include_usage: bool
) -> AsyncIterator[str]:
    reply = _Reply()
    out: Chunks | None = None
    sent_calls = 0
    async for piece in json_events(response):
        if "error" in piece:
            raise _stream_error(piece["error"])
        text, calls = reply.add(piece)
        if out is None:
            out = Chunks(
                reply.answer_id or _new_id("chatcmpl"), reply.model or model, int(time.time())
            )
            yield out.delta({"role": "assistant", "content": ""})
        if text:
            yield out.delta({"content": text})
        for call in calls:
            change = tool_call_object(call.id, call.name, arguments_json(call.arguments))
            yield out.delta({"tool_calls": [{"index": sent_calls, **change}]})
            sent_calls += 1
    # There is no end marker: a stream is complete only if it said why it finished.
    finish = reply.finish_reason()
    if out is None or finish is None:
        raise broken_stream(retryable=True)
    if finish == "tool_calls":
        # Kept before the client hears of the tool calls, so it can answer at once.
        memory.remember(reply.text, reply.calls, reply.parts)
    yield out.delta({}, finish)
    if include_usage and reply.token_usage is not None:
        yield out.usage(reply.token_usage)
    yield DONE


def _stream_error(error: Any) -> ProviderError:
    status = error.get("code") if isinstance(error, dict) else None
    # 429 and 5xx may pass.
    passing = type(status) is int and (status == 429 or status >= 500)  # noqa: PLR2004
    return broken_stream("The provider reported an error during the stream.", retryable=passing)


def _embedding_texts(value: Any) -> list[str]:
    texts = [value] if isinstance(value, str) else value
    if not isinstance(texts, list) or not texts or not all(isinstance(t, str) for t in texts):
        raise invalid_request(
            "'input' must be a string or a list of strings for this model. "
            "Lists of token numbers are not supported."
        )
    return texts


def _embedding_answer(answer: JsonObject, count: int, model: str, encoding: str) -> JsonObject:
    embeddings = expect(answer.get("embeddings"), list)
    if len(embeddings) != count:
        raise bad_answer("The provider returned the wrong number of embeddings.")
    data = []
    for index, item in enumerate(embeddings):
        values = expect(expect(item, dict).get("values"), list)
        if not all(type(v) in (int, float) for v in values):
            raise bad_answer("The provider's embedding is not a list of numbers.")
        vector: Any = values
        if encoding == "base64":
            try:
                packed = struct.pack(f"<{len(values)}f", *values)  # 32-bit floats, as OpenAI
            except (struct.error, OverflowError):
                raise bad_answer("The provider's embedding has a number out of range.") from None
            vector = base64.b64encode(packed).decode()
        data.append({"object": "embedding", "index": index, "embedding": vector})
    result: JsonObject = {"object": "list", "model": model, "data": data}
    token_usage = answer.get("usageMetadata")
    tokens = token_usage.get("promptTokenCount") if isinstance(token_usage, dict) else None
    # Left out rather than made up when the provider does not report it.
    if type(tokens) is int:
        result["usage"] = {"prompt_tokens": tokens, "total_tokens": tokens}
    return result
