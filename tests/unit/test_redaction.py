"""Keys and some personal data are removed, in time that does not grow badly."""

import time

import pytest
from pydantic import SecretStr

from sanvaya.redaction import MAX_DEPTH, REPLACEMENT, Scrubber, TooDeepError

CONFIGURED = "plain-configured-value-with-no-known-shape-0123456789"  # pragma: allowlist secret
SCRUBBER = Scrubber([SecretStr(CONFIGURED)])


# Built from parts so that secret scanners do not take these made-up values for real ones.
@pytest.mark.parametrize(
    "secret",
    [
        CONFIGURED,
        "sk-" + "a" * 40,
        "sk-ant-api03-" + "b" * 40,
        "AIza" + "c" * 35,
        "hf_" + "d" * 34,
        "ghp_" + "e" * 36,
        "github_pat_" + "f" * 50,
        "xoxb-" + "1234567890-abcdefghij",
        "AKIA" + "ABCDEFGH12345678",
        "eyJ" + "a" * 20 + "." + "b" * 20 + "." + "c" * 20,
        "Bearer " + "g" * 32,
        "someone@example.com",
        "123-45-6789",
        "+1 415-555-0134",
        "4111 1111 1111 1111",
        "GB82WEST12345698765432",
    ],
)
def test_it_is_removed_from_text(secret: str) -> None:
    assert SCRUBBER.text(f"before {secret} after") == f"before {REPLACEMENT} after"


def test_a_private_key_block_is_removed_whole() -> None:
    block = "-----BEGIN RSA " + "PRIVATE KEY-----\nMIIEabc+/=\n-----END RSA PRIVATE KEY-----"
    assert SCRUBBER.text(f"a {block} b") == f"a {REPLACEMENT} b"


def test_a_value_inside_a_longer_one_does_not_leave_a_part_behind() -> None:
    scrubber = Scrubber([SecretStr("short-secret"), SecretStr("short-secret-and-more")])
    assert scrubber.text("short-secret-and-more") == REPLACEMENT


def test_every_string_and_key_of_a_value_is_redacted() -> None:
    value = {"list": [{"someone@example.com": CONFIGURED}], "n": 4111111111111111, "x": None}
    assert SCRUBBER.value(value) == {
        "list": [{REPLACEMENT: REPLACEMENT}],
        "n": 4111111111111111,  # numbers are left as they are
        "x": None,
    }


def test_deep_nesting_is_not_walked() -> None:
    value: object = "x"
    for _ in range(MAX_DEPTH + 1):
        value = [value]
    with pytest.raises(TooDeepError):
        SCRUBBER.value(value)


def test_ids_and_counts_that_sanvaya_made_are_left_alone() -> None:
    digits = "4111111111111111"  # a run id can happen to hold a valid card number
    attributes = {
        "sanvaya.run_id": digits,
        "gen_ai.usage.input_tokens": 12,
        "anything.else": digits,
    }
    assert SCRUBBER.redactor.attributes(attributes) == {**attributes, "anything.else": REPLACEMENT}


@pytest.mark.parametrize(
    "text",
    [
        CONFIGURED,
        "sk-" + "a" * 40,
        "AIza" + "c" * 35,
    ],
)
def test_text_that_holds_a_key_is_recognised(text: str) -> None:
    assert SCRUBBER.holds_key(f'{{"content": "{text}"}}')


def test_a_configured_value_is_recognised_as_json_escapes_it() -> None:
    scrubber = Scrubber([SecretStr('quote"and\\backslash')])
    assert scrubber.holds_key(r'{"content": "quote\"and\\backslash"}')


def test_ordinary_text_and_personal_data_do_not_count_as_a_key() -> None:
    assert not SCRUBBER.holds_key('{"content": "write to someone@example.com about risk-taking"}')


@pytest.mark.parametrize(
    "unit",
    [
        "a",
        "eyJ-",
        "eyJa.",
        "bearer ",
        "a.",
        "a@",
        "1 ",
        "sk-",
        "+1 555 ",
        "AB12",
        "AIza",
        "ghp_",
        "xoxb-",
        "ASIA",
        "-----BEGIN ",
        "-----BEGIN " + "PRIVATE KEY-----",
        "-----BEGIN " + "PRIVATE KEY-----\n-----END PRIVATE KEY-----",
    ],
)
def test_long_awkward_text_is_handled_quickly(unit: str) -> None:
    text = unit * (256 * 1024 // len(unit))
    started = time.perf_counter()
    SCRUBBER.text(text)
    SCRUBBER.holds_key(text)
    # Generous, so that a slow machine passes. A pattern with quadratic time takes minutes.
    assert time.perf_counter() - started < 20


def _jwt(payload: int) -> str:
    return "eyJ" + "h" * 20 + ".eyJ" + "Q" * payload + "." + "s" * 43


# Fake secrets built to be far longer than any real one. None of the filler may be left.
@pytest.mark.parametrize(
    "secret",
    [
        _jwt(5_000),
        "Bearer " + _jwt(5_000),
        "Bearer " + "Q" * 5_000,
        "sk-" + "Q" * 600,
        "AIza" + "Q" * 600,
        "hf_" + "Q" * 600,
        "ghp_" + "Q" * 600,
        "github_pat_" + "Q" * 600,
        "xoxb-" + "Q" * 600,
        "someone@" + "Q" * 300 + ".com",
        "-----BEGIN "
        + "PRIVATE KEY-----\n"
        + "\n".join(["Q" * 64] * 400)
        + "\n-----END PRIVATE KEY-----",
        # An encrypted key has header lines, and a copy may be cut off before its end line.
        "-----BEGIN RSA " + "PRIVATE KEY-----\nProc-Type: 4,ENCRYPTED\n\n" + "Q" * 3_000,
    ],
    ids=lambda secret: f"{secret[:14]!r}-{len(secret)}",
)
def test_a_very_long_secret_leaves_nothing_behind(secret: str) -> None:
    for text in (secret, f"before {secret}", f"before {secret} after"):
        assert "Q" not in SCRUBBER.text(text)
        assert SCRUBBER.holds_key(text) or "@" in secret


def test_a_long_configured_key_is_removed_whole() -> None:
    key = "Q" * 6_000
    assert "Q" not in Scrubber([SecretStr(key)]).text(f"a {key} b")


def test_a_short_placeholder_key_does_not_wreck_ordinary_text() -> None:
    scrubber = Scrubber([SecretStr("none"), SecretStr("ollama"), SecretStr("8-chars!")])
    text = "none of the ollama models, 8-chars!"
    assert scrubber.text(text) == f"none of the ollama models, {REPLACEMENT}"
    assert not scrubber.holds_key("none of the ollama models")
