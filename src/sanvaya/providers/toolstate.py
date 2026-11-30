"""Keep, for a short time, the model data that a tool conversation needs.

Claude and Gemini return data with a tool call (thinking blocks, thought signatures) that has
to come back with the tool's result. Chat Completions has no field for it, so the gateway
keeps the provider's original turn here and sends it back unchanged. It is held in memory
only: separated by team, limited in size, and expiring. It is lost when the process stops,
and processes do not share it.
"""

import json
import time
from collections import OrderedDict
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field

from sanvaya.providers.chat_format import AssistantTurn, JsonObject, ToolCall, invalid_request
from sanvaya.providers.errors import ProviderError

_Key = tuple[str, str, tuple[str, ...]]  # provider name, provider model, tool call ids


@dataclass
class _Team:
    # Ordered by last use. Every entry lives equally long after it, so the oldest expire first.
    entries: OrderedDict[_Key, tuple[float, bytes]] = field(default_factory=OrderedDict)
    size: int = 0

    def pop(self, key: _Key) -> None:
        entry = self.entries.pop(key, None)
        if entry is not None:
            self.size -= len(entry[1])


class ToolStateStore:
    """Expired entries are removed whenever the store is next used."""

    def __init__(
        self,
        *,
        ttl_seconds: float,
        max_bytes_per_team: int,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._ttl = ttl_seconds
        self._limit = max_bytes_per_team
        self._clock = clock
        self._teams: dict[str | None, _Team] = {}

    def put(self, team: str | None, key: _Key, value: bytes) -> None:
        """Keep ``value``. One that is larger than the team's limit is not kept."""
        self._expire()
        held = self._teams.setdefault(team, _Team())
        held.pop(key)
        if len(value) > self._limit:
            return
        while held.size + len(value) > self._limit:
            held.pop(next(iter(held.entries)))  # only this team's own data makes room
        held.entries[key] = (self._clock() + self._ttl, value)
        held.size += len(value)

    def get(self, team: str | None, key: _Key) -> bytes | None:
        """Return a kept value and let it live for another full period."""
        self._expire()
        held = self._teams.get(team)
        if held is None or key not in held.entries:
            return None
        value = held.entries[key][1]
        held.entries[key] = (self._clock() + self._ttl, value)
        held.entries.move_to_end(key)
        return value

    def _expire(self) -> None:
        now = self._clock()
        for name, held in list(self._teams.items()):
            while held.entries and next(iter(held.entries.values()))[0] <= now:
                held.pop(next(iter(held.entries)))
            if not held.entries:
                del self._teams[name]


@dataclass(frozen=True)
class TurnMemory:
    """The store, limited to one team, one provider and one provider model."""

    store: ToolStateStore
    team: str | None
    provider: str
    model: str

    def remember(self, text: str, calls: Sequence[ToolCall], content: list[JsonObject]) -> None:
        """Keep the provider's ``content`` for a turn that asked for tools.

        ``text`` and ``calls`` are what the client was given, to recognise the turn later.
        """
        record = {"text": text, "calls": [_view(call) for call in calls], "content": content}
        self.store.put(self.team, self._key(calls), json.dumps(record).encode())

    def recall(self, turn: AssistantTurn) -> list[JsonObject]:
        """Return the provider's original content for a turn the client sent back."""
        value = self.store.get(self.team, self._key(turn.calls))
        if value is None:
            raise ProviderError(
                400,
                "The gateway does not hold the model data needed to continue this tool "
                "conversation. It may have expired, been removed to make room or been too "
                "large to keep, the server may have restarted, or the conversation may come "
                "from another model, team or server. Remove the unfinished tool calls and "
                "their results, then ask again.",
                code="tool_state_unavailable",
                error_type="invalid_request_error",
                nothing_sent=True,
            )
        record = json.loads(value)
        if record["text"] != turn.text or record["calls"] != [_view(c) for c in turn.calls]:
            raise invalid_request(
                "An assistant message with tool calls was changed. In the current tool "
                "conversation, send it back as it was received.",
                code="tool_turn_changed",
            )
        content: list[JsonObject] = record["content"]
        return content

    def _key(self, calls: Sequence[ToolCall]) -> _Key:
        return self.provider, self.model, tuple(call.id for call in calls)


def _view(call: ToolCall) -> JsonObject:
    return {"id": call.id, "name": call.name, "arguments": call.arguments}
