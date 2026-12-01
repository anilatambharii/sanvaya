"""Answer a repeated request from the store.

Only an identical request matches, from the same team, for the same route, while the model
behind the route is the same. The cache is an extra: if the store fails, the request goes to
the provider.
"""

import asyncio
import hashlib
import json
import logging
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from sanvaya.store import Store, StoreError

logger = logging.getLogger(__name__)

MAX_ANSWER_BYTES = 1024 * 1024
# Raise this when the meaning of a key or of a cached answer changes.
_KEY_VERSION = 1


def cache_key(
    operation: str, route: str, upstream: Mapping[str, Any], request: Mapping[str, Any]
) -> str:
    """``upstream`` holds the settings that change what the provider is asked."""
    sent = {k: v for k, v in request.items() if k not in ("model", "stream")}
    material = [_KEY_VERSION, operation, route, dict(upstream), sent]
    text = json.dumps(material, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(text.encode()).hexdigest()


def finished_chat(answer: Mapping[str, Any]) -> bool:
    """True for an answer that is complete and asks for nothing more.

    A tool call is not cached: continuing it can need data that the gateway keeps only for
    the conversation that produced it.
    """
    choices = answer.get("choices")
    if not isinstance(choices, list) or not choices:
        return False
    for choice in choices:
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            return False
        message = choice.get("message")
        if not isinstance(message, dict) or message.get("tool_calls"):
            return False
        if message.get("function_call"):
            return False
    return True


def has_embeddings(answer: Mapping[str, Any]) -> bool:
    data = answer.get("data")
    return isinstance(data, list) and bool(data)


def _keep_all(_text: str) -> bool:
    return False


@dataclass(frozen=True)
class ExactCache:
    store: Store
    clock: Callable[[], float] = time.time
    # An answer for which this is True is not kept: it appears to hold a key.
    holds_key: Callable[[str], bool] = _keep_all

    async def get(self, team: str | None, key: str) -> dict[str, Any] | None:
        try:
            # "" stands for a server without keys: a team's name is never empty.
            text = await asyncio.to_thread(self.store.cache_get, team or "", key, self.clock())
        except StoreError:
            logger.exception("the cache could not be read")
            return None
        if text is None:
            return None
        answer: dict[str, Any] = json.loads(text)
        return answer

    async def put(
        self, team: str | None, key: str, answer: Mapping[str, Any], ttl_seconds: int
    ) -> None:
        text = json.dumps(answer)
        if len(text) > MAX_ANSWER_BYTES:
            return
        try:
            await asyncio.to_thread(self._keep, team or "", key, text, ttl_seconds)
        except StoreError:
            logger.exception("the cache could not be written")

    def _keep(self, team: str, key: str, text: str, ttl_seconds: int) -> None:
        if self.holds_key(text):
            logger.warning("an answer was not cached because it appears to hold a key")
            return
        now = self.clock()
        self.store.cache_put(team, key, text, now, now + ttl_seconds)
