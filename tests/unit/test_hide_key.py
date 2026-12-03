"""A provider error must not carry the provider key, whole, encoded or cut short."""

import base64
import json
from urllib.parse import quote

import pytest

from sanvaya.providers.http import PARTIAL_KEY_RUN, hide_key

# Made up for the test. It has characters that change when escaped or encoded.
KEY = 'fake/key+with"quote&0123456789abcdefghij'


def test_a_whole_key_is_replaced() -> None:
    assert hide_key(f"bad key {KEY} given", KEY) == "bad key [provider key] given"


@pytest.mark.parametrize(
    "form",
    [
        quote(KEY, safe=""),
        json.dumps(KEY)[1:-1],
        base64.b64encode(KEY.encode()).decode(),
        base64.urlsafe_b64encode(KEY.encode()).decode(),
    ],
    ids=["url", "json", "base64", "base64-url"],
)
def test_an_encoded_key_is_replaced(form: str) -> None:
    shown = hide_key(f"echo: {form}", KEY)
    assert form not in shown
    assert "[provider key]" in shown


def test_a_cut_short_key_is_hidden() -> None:
    cut = KEY[5 : 5 + PARTIAL_KEY_RUN + 6]
    shown = hide_key(f"starts {cut} ends", KEY)
    assert cut not in shown
    assert "[part of the provider key]" in shown
    assert shown.startswith("starts ")
    assert shown.endswith(" ends")


def test_a_run_shorter_than_the_limit_is_left_alone() -> None:
    short = KEY[: PARTIAL_KEY_RUN - 1]
    assert hide_key(f"text {short} text", KEY) == f"text {short} text"


def test_an_ordinary_message_is_unchanged() -> None:
    message = "The request was invalid: max_tokens must be positive."
    assert hide_key(message, KEY) == message


def test_a_short_key_is_replaced_only_whole() -> None:
    assert hide_key("a b-c d", "b-c") == "a [provider key] d"


def test_an_empty_key_changes_nothing() -> None:
    assert hide_key("anything", "") == "anything"
