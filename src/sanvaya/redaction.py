"""Remove keys, and some personal data, from anything written down or sent to a collector.

Keys this server was given are removed wherever they appear, by their exact value, unless
they are very short. Other keys and personal data are found by patterns, which miss things:
names, addresses and unfamiliar key formats get through.

Keelgate's ``Redactor`` does the work, with patterns of our own. Several of its default
patterns take time that grows with the square of the length of ordinary text, so each pattern
here has a bounded repeat.
"""

import re
from collections.abc import Iterable, Mapping
from typing import Any

from keelgate.telemetry import Redactor
from keelgate.telemetry.attributes import GEN_AI_USAGE_INPUT_TOKENS, GEN_AI_USAGE_OUTPUT_TOKENS
from pydantic import SecretStr

from sanvaya._brand import SLUG

REPLACEMENT = "[REDACTED]"
MAX_DEPTH = 64
# A shorter value is not searched for. Local model servers are often given a placeholder
# key such as "none", and removing that word everywhere would wreck what is kept.
MIN_KNOWN_LENGTH = 8

Pattern = tuple[str, re.Pattern[str]]

KEY_PATTERNS: tuple[Pattern, ...] = (
    ("api_key", re.compile(r"\b(?:sk|pk|rk)-[A-Za-z0-9_-]{16,512}")),
    ("google_key", re.compile(r"\bAIza[A-Za-z0-9_-]{30,128}")),
    ("hugging_face", re.compile(r"\bhf_[A-Za-z0-9]{30,128}")),
    ("github", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{30,255}|github_pat_[A-Za-z0-9_]{30,255})")),
    ("slack", re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,255}")),
    ("aws_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    (
        "jwt",
        re.compile(r"\beyJ[A-Za-z0-9_-]{8,2048}\.[A-Za-z0-9_-]{8,4096}\.[A-Za-z0-9_-]{8,1024}"),
    ),
    ("bearer", re.compile(r"(?i)\bbearer\s{1,8}[A-Za-z0-9._~+/=-]{16,4096}")),
    (
        "private_key",
        re.compile(
            r"-----BEGIN [A-Z ]{0,40}PRIVATE KEY-----"
            r"(?:[A-Za-z0-9+/=\s\\]{0,16384}-----END [A-Z ]{0,40}PRIVATE KEY-----)?"
        ),
    ),
)

PERSONAL_PATTERNS: tuple[Pattern, ...] = (
    ("email", re.compile(r"[A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9.-]{1,253}\.[A-Za-z]{2,24}")),
    ("ssn", re.compile(r"(?<!\d)\d{3}-\d{2}-\d{4}(?!\d)")),
    (
        "phone",
        re.compile(r"(?<![\w.])(?:\+?\d{1,3}[ .-]?)?(?:\(\d{3}\)|\d{3})[ .-]\d{3}[ .-]\d{4}(?!\d)"),
    ),
    ("iban", re.compile(r"\b[A-Z]{2}\d{2}[A-Z0-9]{11,30}\b")),
)

# Span attributes whose values Sanvaya makes itself. A run of digits inside a random id can
# look like a card number, and redacting it would stop the trace being found.
_OWN_VALUES = frozenset({f"{SLUG}.run_id", GEN_AI_USAGE_INPUT_TOKENS, GEN_AI_USAGE_OUTPUT_TOKENS})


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
        patterns = tuple(("configured", re.compile(re.escape(v))) for v in self._known)
        self._redactor = _SpanRedactor(
            patterns=patterns + KEY_PATTERNS + PERSONAL_PATTERNS, replacement=REPLACEMENT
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
        return any(pattern.search(text) for _, pattern in KEY_PATTERNS)


def _in_json(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')
