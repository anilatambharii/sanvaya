"""Token estimates, usage reported by providers, and cost."""

from decimal import Decimal
from typing import Any

import pytest

from sanvaya.budgets.pricing import (
    DEFAULT_MAX_OUTPUT_TOKENS,
    Usage,
    cost_microusd,
    estimate_input_tokens,
    output_limit,
    read_usage,
)
from sanvaya.config.spending import PriceConfig


def price(**changes: Any) -> PriceConfig:
    fields: dict[str, Any] = {
        "provider": "up",
        "model": "model",
        "input_usd_per_million": 2,
        "output_usd_per_million": 10,
    }
    return PriceConfig.model_validate({**fields, **changes})


def test_cost_is_in_millionths_of_a_dollar() -> None:
    # A million tokens in and out cost the two prices added together.
    assert cost_microusd(price(), Usage(1_000_000, 0, 1_000_000)) == 12_000_000
    assert cost_microusd(price(), Usage(3, 0, 1)) == 16


def test_part_of_a_millionth_is_rounded_up() -> None:
    cheap = price(input_usd_per_million=0.15, output_usd_per_million=0)
    assert cheap.input_usd_per_million == Decimal("0.15")  # no binary rounding
    assert cost_microusd(cheap, Usage(1, 0, 0)) == 1
    assert cost_microusd(cheap, Usage(20, 0, 0)) == 3


def test_cached_input_has_its_own_price_when_set() -> None:
    usage = Usage(100, 40, 0)
    assert cost_microusd(price(), usage) == 200
    assert cost_microusd(price(cached_input_usd_per_million=0.5), usage) == 140
    assert cost_microusd(price(cached_input_usd_per_million=0), Usage(10, 99, 0)) == 0


def test_a_huge_cost_is_kept_within_what_can_be_stored() -> None:
    dear = price(input_usd_per_million=1_000_000_000)
    assert cost_microusd(dear, Usage(10**12, 0, 0)) == 10**15


def test_input_is_estimated_from_what_is_sent() -> None:
    short = {"model": "alias", "messages": [{"role": "user", "content": "a" * 30}]}
    long = {"model": "alias", "messages": [{"role": "user", "content": "a" * 3000}]}
    assert estimate_input_tokens(long) - estimate_input_tokens(short) == 990
    # The model name and stream settings are not part of the prompt.
    assert estimate_input_tokens({**short, "model": "x" * 99, "stream": True}) == (
        estimate_input_tokens(short)
    )
    tools = {**short, "tools": [{"type": "function", "function": {"name": "n" * 300}}]}
    assert estimate_input_tokens(tools) > estimate_input_tokens(short) + 100


def test_other_scripts_count_more_than_one_character_in_three() -> None:
    text = "न" * 300  # three bytes each in UTF-8
    assert estimate_input_tokens({"input": text}) >= 300
    assert estimate_input_tokens({"input": "\ud800"}) > 0  # a lone surrogate does not fail


@pytest.mark.parametrize(("given", "tokens"), [([1, 2, 3], 3), ([[1, 2], [3, 4, 5]], 5)])
def test_embedding_token_numbers_are_counted(given: list[Any], tokens: int) -> None:
    assert estimate_input_tokens({"input": given}) == tokens


def test_deeply_nested_input_does_not_fail() -> None:
    nested: list[Any] = [1]
    for _ in range(500):
        nested = [nested]
    assert estimate_input_tokens({"input": nested}) > 300


@pytest.mark.parametrize("given", [["a", "b"], [], [[1], "a"], [True, False]])
def test_other_embedding_input_is_estimated_by_size(given: list[Any]) -> None:
    assert estimate_input_tokens({"input": given}) >= 4


@pytest.mark.parametrize(
    ("request_fields", "configured", "provider_default", "expected"),
    [
        ({"max_tokens": 50}, 900, 800, 50),
        ({"max_completion_tokens": 70, "max_tokens": 50}, None, None, 70),
        ({}, 900, 800, 800),  # what the adapter sends
        ({}, 900, None, 900),
        ({}, None, None, DEFAULT_MAX_OUTPUT_TOKENS),
        ({"max_tokens": 10, "n": 3}, None, None, 30),
        ({"max_tokens": -1, "n": 0}, 900, None, 900),
        ({"max_tokens": True, "n": "2"}, 900, None, 900),
        ({"max_tokens": 10**30}, None, None, 10**12),
    ],
)
def test_the_output_to_hold_for(
    request_fields: dict[str, Any],
    configured: int | None,
    provider_default: int | None,
    expected: int,
) -> None:
    configured_price = price(max_output_tokens=configured)
    assert output_limit(request_fields, configured_price, provider_default) == expected


def test_a_model_without_a_price_uses_the_default_output() -> None:
    assert output_limit({}, None, None) == DEFAULT_MAX_OUTPUT_TOKENS


def test_usage_is_read_from_the_openai_shape() -> None:
    value = {
        "prompt_tokens": 9,
        "completion_tokens": 4,
        "prompt_tokens_details": {"cached_tokens": 6},
    }
    assert read_usage(value, needs_output=True) == Usage(9, 6, 4)
    assert read_usage({"prompt_tokens": 9}, needs_output=False) == Usage(9, 0, 0)


@pytest.mark.parametrize(
    "value",
    [
        None,
        "usage",
        {},
        {"prompt_tokens": 9},
        {"prompt_tokens": -1, "completion_tokens": 1},
        {"prompt_tokens": 1.5, "completion_tokens": 1},
        {"prompt_tokens": True, "completion_tokens": 1},
        {"prompt_tokens": 1, "completion_tokens": 10**20},
    ],
)
def test_unusable_usage_is_not_guessed_at(value: Any) -> None:
    assert read_usage(value, needs_output=True) is None
