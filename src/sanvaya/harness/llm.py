"""The bridge from Keelgate's loop to Sanvaya's routes.

An agent's model calls take the same path as a client's request: the route's targets, retries
and fallbacks, budgets and prices, and a span for each attempt. The only difference is that
they join the trace of the run instead of starting one.
"""

import html
import json
import re
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from keelgate.llm import (
    FinishReason,
    LLMError,
    LLMRequest,
    LLMResponse,
    Message,
    Role,
    ToolCall,
    Usage,
)

from sanvaya._brand import SLUG
from sanvaya.budgets import BudgetExceededError, Charge
from sanvaya.config.settings import ClientKey
from sanvaya.passport.content import digest
from sanvaya.providers import JsonObject, ProviderError
from sanvaya.routing import Attempt
from sanvaya.telemetry import Tracing

if TYPE_CHECKING:
    from sanvaya.gateway.inference import Inference
    from sanvaya.telemetry.tracing import AttributeValue

MAX_TOOL_CALLS = 64
MAX_NAME_LENGTH = 200
# How the loop marks each outside item it puts in a prompt. See Keelgate's context builder.
_FENCE = re.compile(r'<untrusted id="([^"]*)"')
_FINISH = {
    "stop": FinishReason.STOP,
    "tool_calls": FinishReason.TOOL_CALLS,
    "function_call": FinishReason.TOOL_CALLS,
    "length": FinishReason.LENGTH,
}


@dataclass
class ModelCall:
    """What is known about one model call after it has ended. It holds no prompt or answer."""

    role: str  # "planner" or "verifier"
    messages_sha256: str
    sent_item_ids: tuple[str, ...]
    attempts: list[Attempt] = field(default_factory=list)
    charges: list[Charge] = field(default_factory=list)
    finish_reason: str | None = None
    model: str | None = None  # as the provider reported it


class Calls:
    """The model calls of one start or resume of a run, and why a call failed if one did."""

    def __init__(self) -> None:
        self.made: list[ModelCall] = []
        # The reason for a failure that Keelgate can only see as an error: a budget, a timeout.
        self.cause: str | None = None


class RoutedLLM:
    """Keelgate's ``LLMClient``, answered by one of this server's routes."""

    name = SLUG

    def __init__(
        self,
        *,
        role: str,
        route: str,
        run_id: str,
        inference: "Inference",
        tracing: Tracing,
        key: ClientKey | None,
        calls: Calls,
    ) -> None:
        self._role = role
        self._route = route
        self._run_id = run_id
        self._inference = inference
        self._tracing = tracing
        self._key = key
        self._calls = calls

    async def complete(self, request: LLMRequest) -> LLMResponse:
        # The route is the one this agent was set up with. The model name in the request is
        # whatever the planner was given, and is not trusted to choose a route.
        body = chat_body(request, self._route)
        call = ModelCall(
            self._role, str(digest(body["messages"])), tuple(sent_item_ids(request.messages))
        )
        self._calls.made.append(call)
        trace = self._tracing.request(
            "chat",
            self._route,
            {f"{SLUG}.run_id": self._run_id, f"{SLUG}.role": self._role},
            join=True,
        )

        def observe(attempt: Attempt) -> None:
            call.attempts.append(attempt)
            trace.attempt("chat", attempt)

        try:
            value, charge = await self._inference.agent_chat(
                self._route, body, self._key, observe=observe, charged=call.charges.append
            )
            response = llm_response(value, charge)
        except BaseException as error:
            failure = _failure(error)
            trace.end({}, error=failure)
            if failure == "internal_error":
                raise
            self._calls.cause = failure
            if isinstance(error, LLMError):
                raise
            # Fixed wording, so that nothing from a provider reaches the run's record.
            raise LLMError(f"the model call failed: {failure}", provider=SLUG) from None
        call.finish_reason = response.finish_reason.value
        call.model = response.model or None
        attributes: dict[str, AttributeValue] = {
            "gen_ai.usage.input_tokens": response.usage.input_tokens,
            "gen_ai.usage.output_tokens": response.usage.output_tokens,
        }
        trace.end(attributes, error=None)
        return response


def _failure(error: BaseException) -> str:
    if isinstance(error, BudgetExceededError):
        return error.code
    if isinstance(error, ProviderError):
        return error.code
    if isinstance(error, LLMError):
        return "unreadable_answer"
    return "internal_error"


def chat_body(request: LLMRequest, route: str) -> dict[str, Any]:
    """The request in the shape clients send to ``/v1/chat/completions``."""
    body: dict[str, Any] = {
        "model": route,
        "messages": [_message(message) for message in request.messages],
        "max_tokens": request.max_tokens,
    }
    if request.temperature is not None:
        body["temperature"] = request.temperature
    if request.tools:
        body["tools"] = [
            {
                "type": "function",
                "function": {
                    "name": tool.name,
                    "description": tool.description,
                    "parameters": tool.input_schema,
                },
            }
            for tool in request.tools
        ]
    return body


def _message(message: Message) -> dict[str, Any]:
    entry: dict[str, Any] = {"role": message.role.value, "content": message.content}
    if message.tool_calls:
        entry["tool_calls"] = [
            {
                "id": call.id,
                "type": "function",
                "function": {"name": call.name, "arguments": json.dumps(call.arguments)},
            }
            for call in message.tool_calls
        ]
    if message.role is Role.TOOL and message.tool_call_id is not None:
        entry["tool_call_id"] = message.tool_call_id
    return entry


def sent_item_ids(messages: tuple[Message, ...]) -> list[str]:
    """The ids of the outside items that the loop put in these messages."""
    found: list[str] = []
    for message in messages:
        found.extend(html.unescape(item) for item in _FENCE.findall(message.content))
    return found


def llm_response(value: JsonObject, charge: Charge | None) -> LLMResponse:
    """Read an answer in the OpenAI shape. Nothing in it is trusted."""
    choices = value.get("choices")
    first = choices[0] if isinstance(choices, list) and choices else None
    message = first.get("message") if isinstance(first, dict) else None
    if not isinstance(first, dict) or not isinstance(message, dict):
        raise LLMError("the answer could not be read", provider=SLUG)
    content = message.get("content")
    reason = first.get("finish_reason")
    model = value.get("model")
    identifier = value.get("id")
    return LLMResponse(
        message=Message(
            role=Role.ASSISTANT,
            content=content if isinstance(content, str) else "",
            tool_calls=_tool_calls(message.get("tool_calls")),
        ),
        usage=_usage(charge),
        finish_reason=_FINISH.get(reason, FinishReason.OTHER)
        if isinstance(reason, str)
        else FinishReason.OTHER,
        model=model[:MAX_NAME_LENGTH] if isinstance(model, str) else "",
        response_id=identifier[:MAX_NAME_LENGTH] if isinstance(identifier, str) else None,
    )


def _tool_calls(value: Any) -> tuple[ToolCall, ...]:
    calls: list[ToolCall] = []
    for item in value[:MAX_TOOL_CALLS] if isinstance(value, list) else ():
        function = item.get("function") if isinstance(item, dict) else None
        if not isinstance(function, dict) or not isinstance(function.get("name"), str):
            continue
        identifier = item.get("id")
        calls.append(
            ToolCall(
                id=identifier if isinstance(identifier, str) else f"call_{len(calls)}",
                name=function["name"],
                arguments=_arguments(function.get("arguments")),
            )
        )
    return tuple(calls)


def _arguments(value: Any) -> dict[str, Any]:
    """Arguments arrive as JSON text. Anything else becomes none, which the tool will refuse."""
    if isinstance(value, dict):
        return value
    try:
        parsed = json.loads(value) if isinstance(value, str) else None
    except ValueError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _usage(charge: Charge | None) -> Usage:
    spend = None if charge is None else charge.spend
    if spend is None:
        return Usage()  # the tokens are not known, and the cost is not either
    cost = None if spend.microusd is None else spend.microusd / 1_000_000
    return Usage(input_tokens=spend.input_tokens, output_tokens=spend.output_tokens, cost_usd=cost)
