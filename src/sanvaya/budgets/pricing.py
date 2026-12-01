"""Count tokens and what they cost.

Before a call, the size of the request is only estimated. After it, the provider's own counts
are used when it reports them.
"""

import json
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_CEILING, Decimal
from typing import Any

from sanvaya.config.spending import PriceConfig

# The answer size to hold budget for when nothing else says.
DEFAULT_MAX_OUTPUT_TOKENS = 16_000
# Deliberately on the high side for English text, which has about four bytes to a token.
_BYTES_PER_TOKEN = 3
# Far beyond any real call. Keeps stored numbers within what a database can hold.
_MAX_TOKENS = 10**12
_MAX_MICROUSD = 10**15


@dataclass(frozen=True)
class Usage:
    input_tokens: int
    cached_input_tokens: int  # part of input_tokens
    output_tokens: int


def cost_microusd(price: PriceConfig, usage: Usage) -> int:
    """A price per million tokens in dollars is the same number of millionths per token."""
    cached_price = price.cached_input_usd_per_million
    if cached_price is None:
        cached_price = price.input_usd_per_million
    cached = min(usage.cached_input_tokens, usage.input_tokens)
    total = (
        (usage.input_tokens - cached) * price.input_usd_per_million
        + cached * cached_price
        + usage.output_tokens * price.output_usd_per_million
    )
    return min(int(Decimal(total).to_integral_value(ROUND_CEILING)), _MAX_MICROUSD)


def estimate_input_tokens(request: Mapping[str, Any]) -> int:
    """Estimate from the size of what is sent. It can be too low or too high.

    Embedding input given as token numbers is counted exactly.
    """
    tokens = _token_numbers(request.get("input"))
    if tokens is not None:
        return min(tokens, _MAX_TOKENS)
    sent = {k: v for k, v in request.items() if k not in ("model", "stream", "stream_options")}
    size = len(json.dumps(sent, ensure_ascii=False).encode("utf-8", "surrogatepass"))
    return min(-(-size // _BYTES_PER_TOKEN), _MAX_TOKENS)


def _token_numbers(value: Any) -> int | None:
    """Count a list of token numbers, or a list of such lists."""
    if not isinstance(value, list) or not value:
        return None
    inputs = value if isinstance(value[0], list) else [value]
    for tokens in inputs:
        if not isinstance(tokens, list) or not all(type(token) is int for token in tokens):
            return None
    return sum(len(tokens) for tokens in inputs)


def output_limit(
    request: Mapping[str, Any], price: PriceConfig | None, provider_default: int | None
) -> int:
    """The largest answer to hold budget for.

    ``provider_default`` is the limit the adapter sends when the client sends none.
    """
    asked = [_positive(request.get(name)) for name in ("max_completion_tokens", "max_tokens")]
    configured = None if price is None else price.max_output_tokens
    fallback = provider_default or configured or DEFAULT_MAX_OUTPUT_TOKENS
    each = max((value for value in asked if value is not None), default=fallback)
    return min(each * (_positive(request.get("n")) or 1), _MAX_TOKENS)


def _positive(value: Any) -> int | None:
    return value if type(value) is int and value > 0 else None


def read_usage(value: Any, *, needs_output: bool) -> Usage | None:
    """Read the ``usage`` of an answer in the OpenAI shape, or ``None`` if it is not usable.

    Embeddings have no output, so only chat answers need an output count.
    """
    if not isinstance(value, dict):
        return None
    prompt = _count(value.get("prompt_tokens"))
    completion = _count(value.get("completion_tokens", None if needs_output else 0))
    if prompt is None or completion is None:
        return None
    details = value.get("prompt_tokens_details")
    cached = _count(details.get("cached_tokens")) if isinstance(details, dict) else None
    return Usage(prompt, cached or 0, completion)


def _count(value: Any) -> int | None:
    return value if type(value) is int and 0 <= value <= _MAX_TOKENS else None
