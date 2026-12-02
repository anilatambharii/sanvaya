"""Remove keys, and some personal data, from anything written down or sent to a collector.

Keys this server was given are removed wherever they appear, by their exact value, unless
they are very short. Other keys and personal data are found by patterns, which miss things:
names, addresses and unfamiliar key formats get through.

Keelgate's ``Redactor`` does the work, with its own default patterns and a few more here for
formats it does not cover. No repeat is capped, so a secret of any length is removed whole.
Keelgate keeps the time linear for the patterns that could otherwise take far longer on long
text. Each pattern added here starts with fixed text, which keeps it linear too.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

from keelgate.telemetry import Redactor
from keelgate.telemetry.attributes import (
    GEN_AI_USAGE_INPUT_TOKENS,
    GEN_AI_USAGE_OUTPUT_TOKENS,
    RUN_ID,
)
from pydantic import SecretStr

from sanvaya._brand import SLUG

REPLACEMENT = "[REDACTED]"
MAX_DEPTH = 64
# A shorter value is not searched for. Local model servers are often given a placeholder
# key such as "none", and removing that word everywhere would wreck what is kept.
MIN_KNOWN_LENGTH = 8

Pattern = tuple[str, re.Pattern[str]]

# Keelgate's patterns. They go first: a pattern added after them cannot cut up a secret that
# one of theirs would have removed whole.
KEELGATE_PATTERNS: tuple[Pattern, ...] = Redactor().patterns
_NEEDED_NAMES = frozenset(
    {"api_key", "aws_key", "jwt", "bearer", "google_api_key", "hugging_face_token"}
)
if not {name for name, _ in KEELGATE_PATTERNS} >= _NEEDED_NAMES:
    # A Keelgate release that renamed a pattern would leave keys out of the cache check.
    raise ImportError("this version of Keelgate does not have the key patterns Sanvaya needs")

# Formats Keelgate does not cover. The private key pattern ends at its END line, or at the end
# of the text if there is none, so that a copy cut short leaves no part of the key behind.
EXTRA_PATTERNS: tuple[Pattern, ...] = (
    ("github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,})")),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}")),
    ("aws_temporary_key", re.compile(r"\bASIA[0-9A-Z]{16}\b")),
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----"
            r"[\s\S]*?(?:-----END [A-Z ]{0,40}PRIVATE KEY-----|\Z)"
        ),
    ),
)

_CACHE_CHECK = tuple(p for p in KEELGATE_PATTERNS if p[0] in _NEEDED_NAMES) + EXTRA_PATTERNS

# Span attributes whose values Sanvaya makes itself. A run of digits inside a random id can
# look like a card number, and redacting it would stop the trace being found.
_OWN_VALUES = frozenset(
    {
        f"{SLUG}.run_id",
        RUN_ID,
        "keelgate.trace_id",
        GEN_AI_USAGE_INPUT_TOKENS,
        GEN_AI_USAGE_OUTPUT_TOKENS,
    }
)


class _SpanRedactor(Redactor):
    def attributes(self, attributes: Mapping[str, Any] | None) -> dict[str, Any]:
        redacted = super().attributes(attributes)
        for name in _OWN_VALUES.intersection(attributes or {}):
            redacted[name] = (attributes or {})[name]
        return redacted


class TooDeepError(Exception):
    """A value is nested further than is walked."""


class Scrubber:
    def __init__(self, known: Iterable[SecretStr] = ()) -> None:
        # Longest first, so that a key that contains another is removed whole.
        values = {secret.get_secret_value() for secret in known}
        searched = (value for value in values if len(value) >= MIN_KNOWN_LENGTH)
        self._known = tuple(sorted(searched, key=len, reverse=True))
        configured = tuple(("configured", re.compile(re.escape(v))) for v in self._known)
        self._redactor = _SpanRedactor(
            patterns=configured + KEELGATE_PATTERNS + EXTRA_PATTERNS, replacement=REPLACEMENT
        )
        self._cache_check = Redactor(
            patterns=_CACHE_CHECK, replacement=REPLACEMENT, redact_cards=False
        )

    @property
    def redactor(self) -> Redactor:
        """For Keelgate's tracing, which redacts every span before it is exported."""
        return self._redactor

    def text(self, value: str) -> str:
        # A lone surrogate is valid in JSON but cannot be stored as UTF-8.
        return self._redactor.text(value.encode("utf-8", "replace").decode("utf-8"))

    def value(self, value: Any, depth: int = 0) -> Any:
        """Return a copy of a JSON value with every string and object key redacted."""
        if depth > MAX_DEPTH:
            raise TooDeepError
        if isinstance(value, str):
            return self.text(value)
        if isinstance(value, dict):
            return {self.text(str(k)): self.value(v, depth + 1) for k, v in value.items()}
        if isinstance(value, list):
            return [self.value(item, depth + 1) for item in value]
        return value

    def holds_key(self, text: str) -> bool:
        """True if JSON text holds a configured key, or something shaped like a key."""
        if any(value in text or _in_json(value) in text for value in self._known):
            return True
        return self._cache_check.text(text) != text


def _in_json(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')
