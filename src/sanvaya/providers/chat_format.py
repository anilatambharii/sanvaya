"""The part of the Chat Completions format that can be translated for other providers.

Used by adapters whose provider speaks another format. What is not handled here is refused
with an error. It is never silently dropped.
"""

import json
import time
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from sanvaya.providers.errors import ProviderError

JsonObject = dict[str, Any]

_ALWAYS_SUPPORTED = frozenset(
    {
        "model",
        "messages",
        "stream",
        "stream_options",
        "max_tokens",
        "max_completion_tokens",
        "stop",
        "tools",
        "tool_choice",
        "parallel_tool_calls",
        "n",
    }
)
SAMPLING_FIELDS = frozenset({"temperature", "top_p"})


@dataclass(frozen=True)
class ToolCall:
    id: str
    name: str
    arguments: JsonObject


@dataclass(frozen=True)
class UserTurn:
    texts: tuple[str, ...]


@dataclass(frozen=True)
class AssistantTurn:
    texts: tuple[str, ...]
    calls: tuple[ToolCall, ...]
    # True for a tool call in the tool conversation that is still going on.
    in_current_loop: bool = False

    @property
    def text(self) -> str:
        return "".join(self.texts)


@dataclass(frozen=True)
class ToolResult:
    call: ToolCall
    texts: tuple[str, ...]


@dataclass(frozen=True)
class ToolResults:
    """The results for the assistant turn just before, in the order of its calls."""

    results: tuple[ToolResult, ...]


Turn = UserTurn | AssistantTurn | ToolResults


@dataclass(frozen=True)
class Tool:
    name: str
    description: str | None
    parameters: JsonObject | None
    strict: bool | None


@dataclass(frozen=True)
class ToolChoice:
    mode: str  # "auto", "none", "required" or "function"
    name: str | None = None  # set for "function"


@dataclass(frozen=True)
class ChatRequest:
    system: tuple[str, ...]
    turns: tuple[Turn, ...]
    tools: tuple[Tool, ...]
    tool_choice: ToolChoice | None
    parallel_tool_calls: bool | None
    max_tokens: int | None
    stop: tuple[str, ...]
    sampling: Mapping[str, float]
    include_usage: bool


def invalid_request(message: str, *, code: str = "invalid_request") -> ProviderError:
    return ProviderError(
        400, message, code=code, error_type="invalid_request_error", nothing_sent=True
    )


def unsupported(what: str) -> ProviderError:
    return invalid_request(f"{what} is not supported for this model.", code="unsupported_parameter")


def parse_chat_request(request: Mapping[str, Any], *, sampling: Collection[str]) -> ChatRequest:
    """``sampling`` names the sampling fields that this provider accepts."""
    # A field set to null means the same as a field left out.
    fields = {name: value for name, value in request.items() if value is not None}
    for name in fields:
        if name not in _ALWAYS_SUPPORTED and name not in sampling:
            raise unsupported(f"'{name}'")
    if fields.get("n", 1) != 1:
        raise unsupported("More than one answer ('n')")
    system, turns = _messages(fields.get("messages"))
    tools = _tools(fields.get("tools", []))
    choice = _tool_choice(fields.get("tool_choice"))
    parallel = fields.get("parallel_tool_calls")
    if parallel is not None and not isinstance(parallel, bool):
        raise invalid_request("'parallel_tool_calls' must be true or false.")
    if not tools and (choice is not None or parallel is not None):
        raise invalid_request("'tool_choice' and 'parallel_tool_calls' need 'tools'.")
    return ChatRequest(
        system=system,
        turns=turns,
        tools=tools,
        tool_choice=choice,
        parallel_tool_calls=parallel,
        max_tokens=_max_tokens(fields),
        stop=_stop(fields.get("stop", [])),
        sampling={name: _number(fields[name], name) for name in sampling if name in fields},
        include_usage=_include_usage(fields.get("stream_options", {})),
    )


def _object(value: Any, what: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise invalid_request(f"{what} must be an object.")
    return value


def _string(value: Any, what: str) -> str:
    if not isinstance(value, str) or not value:
        raise invalid_request(f"{what} must be a non-empty string.")
    return value


def _only(value: Mapping[str, Any], allowed: Collection[str], what: str) -> None:
    for name, item in value.items():
        # SDKs send back unused answer fields as null or an empty list.
        if name not in allowed and item not in (None, []):
            raise unsupported(f"'{name}' in {what}")


def _number(value: Any, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise invalid_request(f"'{name}' must be a number.")
    return value


def _max_tokens(fields: Mapping[str, Any]) -> int | None:
    values = {fields[n] for n in ("max_tokens", "max_completion_tokens") if n in fields}
    if not values:
        return None
    if len(values) > 1:
        raise invalid_request("'max_tokens' and 'max_completion_tokens' disagree.")
    value = values.pop()
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise invalid_request("The output token limit must be a positive whole number.")
    return int(value)


def _stop(value: Any) -> tuple[str, ...]:
    items = [value] if isinstance(value, str) else value
    if not isinstance(items, list):
        raise invalid_request("'stop' must be a string or a list of strings.")
    return tuple(_string(item, "Each 'stop' entry") for item in items)


def _include_usage(value: Any) -> bool:
    options = _object(value, "'stream_options'")
    _only(options, {"include_usage"}, "'stream_options'")
    return bool(options.get("include_usage"))


def _texts(content: Any, what: str) -> tuple[str, ...]:
    if isinstance(content, str):
        return (content,)
    if not isinstance(content, list) or not content:
        raise invalid_request(f"The content of {what} must be a string or a list of text parts.")
    texts = []
    for part in content:
        item = _object(part, "A content part")
        if item.get("type") != "text" or not isinstance(item.get("text"), str):
            raise unsupported("Content other than text")
        _only(item, {"type", "text"}, "a content part")
        texts.append(item["text"])
    return tuple(texts)


def _messages(value: Any) -> tuple[tuple[str, ...], tuple[Turn, ...]]:
    if not isinstance(value, list):
        raise invalid_request("'messages' must be a list.")
    items = [_object(item, "Each message") for item in value]
    loop_start = current_loop_start(items)
    system: list[str] = []
    turns: list[Turn] = []
    pending: list[Mapping[str, Any]] = []  # tool messages not yet grouped

    for index, message in enumerate(items):
        role = message.get("role")
        if role == "tool":
            pending.append(message)
            continue
        if pending:
            turns.append(_tool_results(pending, turns))
            pending = []
        if role in ("system", "developer"):
            if turns:
                raise unsupported("A system message after the conversation has started")
            _only(message, {"role", "content"}, "a system message")
            system.extend(_texts(message.get("content"), "a system message"))
        elif role == "user":
            _only(message, {"role", "content"}, "a user message")
            turns.append(UserTurn(_texts(message.get("content"), "a user message")))
        elif role == "assistant":
            turns.append(_assistant(message, in_current_loop=index >= loop_start))
        else:
            raise unsupported("A message with this role")
    if pending:
        turns.append(_tool_results(pending, turns))
    if not turns:
        raise invalid_request("'messages' needs more than system messages.")
    return tuple(system), tuple(turns)


def current_loop_start(messages: Sequence[Mapping[str, Any]]) -> int:
    """Return where the current tool conversation can start.

    A user message starts a new turn, unless it only adds to unanswered tool results.
    """
    start = 0
    unanswered = False  # tool results that the assistant has not replied to
    for index, message in enumerate(messages):
        role = message.get("role")
        if role == "user" and not unanswered:
            start = index
        elif role in ("tool", "assistant"):
            unanswered = role == "tool"
    return start


def _assistant(message: Mapping[str, Any], *, in_current_loop: bool) -> AssistantTurn:
    _only(message, {"role", "content", "tool_calls"}, "an assistant message")
    content = message.get("content")
    texts = () if content in (None, "", []) else _texts(content, "an assistant message")
    raw_calls = message.get("tool_calls") or []
    if not isinstance(raw_calls, list):
        raise invalid_request("'tool_calls' must be a list.")
    calls = tuple(_tool_call(item) for item in raw_calls)
    if not texts and not calls:
        raise invalid_request("An assistant message needs content or tool calls.")
    if len({call.id for call in calls}) != len(calls):
        raise invalid_request("Tool call ids must be different from each other.")
    return AssistantTurn(texts, calls, in_current_loop and bool(calls))


def _tool_call(value: Any) -> ToolCall:
    item = _object(value, "Each tool call")
    if item.get("type") != "function":
        raise unsupported("A tool call that is not a function call")
    _only(item, {"id", "type", "function", "index"}, "a tool call")
    function = _object(item.get("function"), "A tool call's 'function'")
    _only(function, {"name", "arguments"}, "a tool call's function")
    raw = function.get("arguments")
    try:
        arguments = json.loads(raw) if isinstance(raw, str) else None
    except (ValueError, RecursionError):
        arguments = None
    if not isinstance(arguments, dict):
        raise invalid_request("A tool call's 'arguments' must be a JSON object in a string.")
    return ToolCall(
        _string(item.get("id"), "A tool call's 'id'"),
        _string(function.get("name"), "A tool call's function name"),
        arguments,
    )


def _tool_results(messages: Sequence[Mapping[str, Any]], turns: Sequence[Turn]) -> ToolResults:
    previous = turns[-1] if turns else None
    if not isinstance(previous, AssistantTurn) or not previous.calls:
        raise invalid_request("A tool message must follow the assistant message that called it.")
    answers: dict[str, tuple[str, ...]] = {}
    known = {call.id for call in previous.calls}
    for message in messages:
        _only(message, {"role", "content", "tool_call_id"}, "a tool message")
        call_id = message.get("tool_call_id")
        if not isinstance(call_id, str) or call_id not in known or call_id in answers:
            raise invalid_request("Each tool message must answer a different call just made.")
        answers[call_id] = _texts(message.get("content"), "a tool message")
    return ToolResults(
        tuple(ToolResult(call, answers[call.id]) for call in previous.calls if call.id in answers)
    )


def _tools(value: Any) -> tuple[Tool, ...]:
    if not isinstance(value, list):
        raise invalid_request("'tools' must be a list.")
    tools = []
    for entry in value:
        item = _object(entry, "Each tool")
        if item.get("type") != "function":
            raise unsupported("A tool that is not a function")
        _only(item, {"type", "function"}, "a tool")
        function = _object(item.get("function"), "A tool's 'function'")
        _only(function, {"name", "description", "parameters", "strict"}, "a tool's function")
        description = function.get("description")
        parameters = function.get("parameters")
        strict = function.get("strict")
        if description is not None and not isinstance(description, str):
            raise invalid_request("A tool's 'description' must be a string.")
        if parameters is not None and not isinstance(parameters, dict):
            raise invalid_request("A tool's 'parameters' must be a JSON Schema object.")
        if strict is not None and not isinstance(strict, bool):
            raise invalid_request("A tool's 'strict' must be true or false.")
        name = _string(function.get("name"), "A tool's name")
        tools.append(Tool(name, description, parameters, strict))
    return tuple(tools)


def _tool_choice(value: Any) -> ToolChoice | None:
    if value is None:
        return None
    if value in ("auto", "none", "required"):
        return ToolChoice(value)
    item = _object(value, "'tool_choice'")
    if item.get("type") != "function":
        raise unsupported("This 'tool_choice'")
    _only(item, {"type", "function"}, "'tool_choice'")
    function = _object(item.get("function"), "'tool_choice.function'")
    return ToolChoice("function", _string(function.get("name"), "'tool_choice' function name"))


# Building answers


def usage(
    *,
    prompt: int,
    completion: int,
    total: int,
    cached: int | None = None,
    reasoning: int | None = None,
) -> JsonObject:
    result: JsonObject = {
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
    }
    if cached is not None:
        result["prompt_tokens_details"] = {"cached_tokens": cached}
    if reasoning is not None:
        result["completion_tokens_details"] = {"reasoning_tokens": reasoning}
    return result


def tool_call_object(call_id: str, name: str, arguments: str) -> JsonObject:
    return {"id": call_id, "type": "function", "function": {"name": name, "arguments": arguments}}


def arguments_json(arguments: JsonObject) -> str:
    return json.dumps(arguments, ensure_ascii=False)


def completion(
    *,
    answer_id: str,
    model: str,
    text: str,
    calls: Sequence[ToolCall],
    finish_reason: str,
    token_usage: JsonObject | None,
) -> JsonObject:
    message: JsonObject = {"role": "assistant", "content": text or None}
    if calls:
        message["tool_calls"] = [
            tool_call_object(call.id, call.name, arguments_json(call.arguments)) for call in calls
        ]
    answer: JsonObject = {
        "id": answer_id,
        "object": "chat.completion",
        "created": int(time.time()),
        "model": model,
        "choices": [{"index": 0, "message": message, "finish_reason": finish_reason}],
    }
    # Left out rather than reported as zero when the provider does not report it.
    if token_usage is not None:
        answer["usage"] = token_usage
    return answer


@dataclass(frozen=True)
class Chunks:
    """The data of each event in one streamed answer."""

    answer_id: str
    model: str
    created: int

    def delta(self, delta: JsonObject, finish_reason: str | None = None) -> str:
        return self._data([{"index": 0, "delta": delta, "finish_reason": finish_reason}], None)

    def usage(self, token_usage: JsonObject) -> str:
        return self._data([], token_usage)

    def _data(self, choices: list[JsonObject], token_usage: JsonObject | None) -> str:
        body: JsonObject = {
            "id": self.answer_id,
            "object": "chat.completion.chunk",
            "created": self.created,
            "model": self.model,
            "choices": choices,
        }
        if token_usage is not None:
            body["usage"] = token_usage
        return json.dumps(body, ensure_ascii=False)
