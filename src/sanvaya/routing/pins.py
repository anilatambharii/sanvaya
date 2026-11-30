"""Keep a tool conversation with the target that started it.

After a fallback, the next step of a tool conversation must not return to the first target:
that target does not have the model data the conversation needs, and may be a different
model. For routes with several targets, the gateway notes which one asked for each set of
tool calls. The note is kept like tool conversation data: per team, in memory and expiring.
"""

import json
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from typing import Any

from sanvaya.providers.chat_format import current_loop_start
from sanvaya.providers.toolstate import ToolStateStore

_MARK = "\x00route"  # cannot be a provider name, so notes and kept turns never collide

Pinned = tuple[str, str]  # provider name, provider model


@dataclass(frozen=True)
class Pins:
    store: ToolStateStore
    team: str | None
    route: str

    def remember(self, call_ids: tuple[str, ...], target: Pinned) -> None:
        if call_ids:
            self.store.put(self.team, (_MARK, self.route, call_ids), json.dumps(target).encode())

    def find(self, messages: Sequence[Any]) -> Pinned | None:
        """Return who asked for the latest tool calls of the current tool conversation."""
        call_ids = _current_call_ids(messages)
        if not call_ids:
            return None
        value = self.store.get(self.team, (_MARK, self.route, call_ids))
        if value is None:
            return None
        provider, model = json.loads(value)
        return provider, model


def _current_call_ids(messages: Sequence[Any]) -> tuple[str, ...]:
    # Called before an adapter checks the request, so nothing about its shape is assumed.
    items = [message for message in messages if isinstance(message, dict)]
    for message in reversed(items[current_loop_start(items) :]):
        if message.get("role") == "assistant" and message.get("tool_calls"):
            return _ids(message["tool_calls"])
    return ()


def _ids(calls: Any) -> tuple[str, ...]:
    if not isinstance(calls, list):
        return ()
    ids = tuple(call.get("id") for call in calls if isinstance(call, dict))
    return tuple(i for i in ids if isinstance(i, str) and i)


def _choices(body: Any) -> Iterator[dict[str, Any]]:
    choices = body.get("choices") if isinstance(body, dict) else None
    if isinstance(choices, list):
        yield from (choice for choice in choices if isinstance(choice, dict))


def pin_answer(pins: Pins, target: Pinned, answer: Any) -> None:
    """Note the tool calls in a whole answer. An answer in another shape is left alone."""
    for choice in _choices(answer):
        message = choice.get("message")
        if isinstance(message, dict):
            pins.remember(_ids(message.get("tool_calls")), target)


@dataclass
class StreamPins:
    """Note the tool calls of a streamed answer as they go by."""

    pins: Pins
    target: Pinned
    seen: dict[Any, list[str]] = field(default_factory=dict)  # call ids, by choice

    def observe(self, data: str) -> None:
        """Call before passing ``data`` on, so the note is there when the client replies."""
        try:
            body = json.loads(data)
        except (ValueError, RecursionError):
            return  # the closing marker, or something that is not for the gateway to judge
        for choice in _choices(body):
            number = choice.get("index", 0)
            if not isinstance(number, int):
                continue
            delta = choice.get("delta")
            if isinstance(delta, dict):
                self.seen.setdefault(number, []).extend(_ids(delta.get("tool_calls")))
            if choice.get("finish_reason") is not None:
                self.pins.remember(tuple(self.seen.pop(number, [])), self.target)
