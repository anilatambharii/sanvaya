"""Hash what went in and out, and keep a redacted copy if that is wanted."""

import hashlib
import json
from typing import Any

from sanvaya.config.observability import PassportContent
from sanvaya.passport.models import NA, NotApplicable, Recorded
from sanvaya.redaction import Scrubber, TooDeepError

# A larger original is hashed and not copied. This also bounds the time redaction takes.
MAX_CONTENT_BYTES = 256 * 1024
NOT_RECORDED = "not recorded"


def canonical(value: Any) -> str:
    """JSON with sorted keys, no spaces and only ASCII, so that equal values hash alike."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def sha256_of(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def digest(value: Any) -> str | NotApplicable:
    try:
        return sha256_of(canonical(value))
    except (ValueError, TypeError, RecursionError):
        return NA


def record(name: str, value: Any, mode: PassportContent, scrubber: Scrubber) -> Recorded:
    try:
        text = canonical(value)
    except (ValueError, TypeError, RecursionError):
        return Recorded(
            name=name, sha256=NA, recording="not_kept", content=NOT_RECORDED, truncated=False
        )
    original = sha256_of(text)
    if mode is PassportContent.HASH_ONLY:
        return Recorded(
            name=name,
            sha256=original,
            recording="hash_only",
            content=NOT_RECORDED,
            truncated=False,
        )
    if len(text) <= MAX_CONTENT_BYTES:
        try:
            copy = scrubber.value(value)
        except TooDeepError:
            pass
        else:
            return Recorded(
                name=name, sha256=original, recording="redacted", content=copy, truncated=False
            )
    return Recorded(
        name=name, sha256=original, recording="not_kept", content=NOT_RECORDED, truncated=False
    )
