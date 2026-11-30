"""How long to wait before trying the same target again."""

import time
from collections.abc import Callable
from email.utils import parsedate_to_datetime

BASE_SECONDS = 0.5
CAP_SECONDS = 8.0
# A provider that asks for a longer wait is not tried again for this request.
MAX_RETRY_AFTER_SECONDS = 20.0


def retry_after_seconds(value: str | None, now: Callable[[], float] = time.time) -> float | None:
    """Read a ``Retry-After`` header: a number of seconds, or a date."""
    if value is None:
        return None
    text = value.strip()
    if text.isascii() and text.isdigit():
        return float(text)
    try:
        when = parsedate_to_datetime(text)
    except ValueError:
        return None
    if when.tzinfo is None:
        return None
    return max(0.0, when.timestamp() - now())


def delay(retry: int, retry_after: str | None, random: Callable[[], float]) -> float | None:
    """Return the wait before retry number ``retry`` (from 0), or ``None`` to not retry.

    The wait grows with each retry and is spread at random, so that many callers do not
    return at the same moment. A provider's ``Retry-After`` is never cut short.
    """
    asked = retry_after_seconds(retry_after)
    if asked is not None and asked > MAX_RETRY_AFTER_SECONDS:
        return None
    spread = random() * min(CAP_SECONDS, BASE_SECONDS * float(2**retry))
    return spread if asked is None else max(asked, spread)
