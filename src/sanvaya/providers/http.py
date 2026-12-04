"""Outbound HTTP shared by adapters: strict TLS, no redirects, safe errors."""

import base64
import json
import ssl
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from email.utils import parsedate_to_datetime
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from sanvaya import __version__
from sanvaya._brand import SLUG
from sanvaya.providers.errors import ProviderError, bad_answer, timed_out
from sanvaya.providers.sse import SseError

# How long a whole attempt may take is set per route and enforced by routing.
CONNECT_TIMEOUT = 10.0
ANSWER_TIMEOUT = httpx.Timeout(None, connect=CONNECT_TIMEOUT)
# A stream that sends nothing at all for this long is taken to be dead.
STREAM_TIMEOUT = httpx.Timeout(None, connect=CONNECT_TIMEOUT, read=600.0)
MAX_UPSTREAM_MESSAGE = 2000
# A longest number of seconds a provider's Retry-After may hold; more digits are not a wait.
MAX_RETRY_AFTER_DIGITS = 9
# A run of this many characters of a key, found in an error message, is taken as a copy of it.
PARTIAL_KEY_RUN = 12
# No connection was made, so the provider never saw the request.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def clean_retry_after(value: str | None) -> str | None:
    """Keep a provider's ``Retry-After`` only if it is a number of seconds or an HTTP date.

    The value goes on to the client in a header, so anything else, such as a long text, a
    non-ASCII character or a copy of a key, is dropped instead of passed on.
    """
    if value is None:
        return None
    text = value.strip()
    if text.isascii() and text.isdigit() and len(text) <= MAX_RETRY_AFTER_DIGITS:
        return text
    if len(text) > 64 or not text.isascii() or not text.isprintable():  # noqa: PLR2004
        return None
    try:
        when = parsedate_to_datetime(text)
    except (ValueError, TypeError):
        return None
    return text if when.tzinfo is not None else None


def key_forms(key: str) -> set[str]:
    """The key as a provider might repeat it: as it is, URL-encoded, JSON-escaped, in base64."""
    return {
        key,
        quote(key, safe=""),
        json.dumps(key)[1:-1],
        base64.b64encode(key.encode()).decode(),
        base64.urlsafe_b64encode(key.encode()).decode(),
    }


class KeyWatch:
    """Notice the key in what a provider sends back, in chunks, even across a chunk boundary."""

    def __init__(self, key: str) -> None:
        self._forms = [form.encode() for form in key_forms(key)]
        self._keep = max(len(form) for form in self._forms) - 1
        self._tail = b""

    def sees(self, chunk: bytes) -> bool:
        data = self._tail + chunk
        self._tail = data[-self._keep :] if self._keep else b""
        return any(form in data for form in self._forms)


def hide_key(message: str, key: str) -> str:
    """Replace the key, and its common encodings, in ``message``. Also hide any long run of it.

    A provider that echoes a key back may quote it, URL-encode it, escape it for JSON, put it in
    base64, or cut it short. A copy that is changed in any other way is not found.
    """
    if not key:
        return message
    for form in sorted(key_forms(key), key=len, reverse=True):
        message = message.replace(form, "[provider key]")
    if len(key) < PARTIAL_KEY_RUN:
        return message
    runs = {key[i : i + PARTIAL_KEY_RUN] for i in range(len(key) - PARTIAL_KEY_RUN + 1)}
    hidden = [False] * len(message)
    for start in range(len(message) - PARTIAL_KEY_RUN + 1):
        if message[start : start + PARTIAL_KEY_RUN] in runs:
            hidden[start : start + PARTIAL_KEY_RUN] = [True] * PARTIAL_KEY_RUN
    pieces: list[str] = []
    for index, char in enumerate(message):
        if not hidden[index]:
            pieces.append(char)
        elif index == 0 or not hidden[index - 1]:
            pieces.append("[part of the provider key]")
    return "".join(pieces)


def _leaked_key() -> ProviderError:
    # The answer is dropped, not cleaned: it may have been changed in a way that is not found.
    return ProviderError(
        502,
        "The provider's answer was dropped because it held the gateway's provider key.",
        code="upstream_leaked_key",
        may_have_cost=True,
    )


def _watch_stream(response: httpx.Response, watch: KeyWatch) -> None:
    """Make the stream end, as a broken stream, if the provider sends the key in it."""
    original = response.aiter_bytes

    async def guarded(chunk_size: int | None = None) -> AsyncIterator[bytes]:
        async for chunk in original(chunk_size):
            if watch.sees(chunk):
                raise SseError("the provider's stream held the gateway's provider key")
            yield chunk

    response.aiter_bytes = guarded  # type: ignore[method-assign]


def new_client(
    *, ca_context: ssl.SSLContext | None, transport: httpx.AsyncBaseTransport | None = None
) -> httpx.AsyncClient:
    """Build the client for one provider.

    ``trust_env`` is off so that proxy variables and netrc files cannot redirect a request,
    or add credentials to it. Certificates are always verified.
    """
    return httpx.AsyncClient(
        verify=ca_context if ca_context is not None else True,
        follow_redirects=False,
        trust_env=False,
        timeout=ANSWER_TIMEOUT,
        transport=transport,
        headers={"User-Agent": f"{SLUG}/{__version__}"},
    )


class UpstreamHttp:
    """POST JSON to one provider and turn every failure into a ``ProviderError``."""

    def __init__(
        self,
        client: httpx.AsyncClient,
        *,
        base_url: str,
        headers: Mapping[str, str],
        secret: SecretStr | None,
    ) -> None:
        self._client = client
        self._base_url = base_url.rstrip("/")
        self._headers = dict(headers)
        self._secret = secret

    async def post_json(self, path: str, body: Mapping[str, Any]) -> dict[str, Any]:
        async with self._open(path, body, ANSWER_TIMEOUT) as response:
            try:
                await response.aread()
                answer = response.json()
            except ValueError:
                raise bad_answer("The provider's answer is not valid JSON.") from None
            if self._secret is not None and KeyWatch(self._secret.get_secret_value()).sees(
                response.content
            ):
                raise _leaked_key()
        if not isinstance(answer, dict):
            raise bad_answer("The provider's answer is not a JSON object.")
        return answer

    async def get_json(self, path: str) -> dict[str, Any]:
        """GET a JSON object, for a provider's list of models. Same limits and checks as a POST."""
        async with self._open(path, None, ANSWER_TIMEOUT, method="GET") as response:
            try:
                await response.aread()
                answer = response.json()
            except ValueError:
                raise bad_answer("The provider's answer is not valid JSON.") from None
            if self._secret is not None and KeyWatch(self._secret.get_secret_value()).sees(
                response.content
            ):
                raise _leaked_key()
        if not isinstance(answer, dict):
            raise bad_answer("The provider's answer is not a JSON object.")
        return answer

    @asynccontextmanager
    async def stream(self, path: str, body: Mapping[str, Any]) -> AsyncIterator[httpx.Response]:
        async with self._open(path, body, STREAM_TIMEOUT) as response:
            if "text/event-stream" not in response.headers.get("content-type", ""):
                raise bad_answer("The provider did not answer with an event stream.")
            if self._secret is not None:
                _watch_stream(response, KeyWatch(self._secret.get_secret_value()))
            yield response

    @asynccontextmanager
    async def _open(
        self,
        path: str,
        body: Mapping[str, Any] | None,
        waits: httpx.Timeout,
        method: str = "POST",
    ) -> AsyncIterator[httpx.Response]:
        try:
            # Encoded here so that a number httpx would refuse, such as 1e999, is caught before
            # anything is sent, and is not taken for a call that may have cost money.
            content = (
                None
                if body is None
                else json.dumps(
                    body, ensure_ascii=False, separators=(",", ":"), allow_nan=False
                ).encode("utf-8")
            )
        except ValueError:  # includes UnicodeEncodeError
            raise ProviderError(
                400,
                "The request holds a value that cannot be sent as JSON.",
                code="invalid_request",
                error_type="invalid_request_error",
                nothing_sent=True,
            ) from None
        try:
            async with self._client.stream(
                method,
                f"{self._base_url}{path}",
                content=content,
                headers=(
                    self._headers
                    if content is None
                    else {**self._headers, "content-type": "application/json"}
                ),
                timeout=waits,
            ) as response:
                if response.status_code != 200:  # noqa: PLR2004
                    await response.aread()
                    refusal = self._refusal(response)
                    # Our reading: a provider does not bill a call that it answers with an
                    # error status.
                    refusal.may_have_cost = False
                    raise refusal
                yield response
        except httpx.TimeoutException as exc:
            raise timed_out(may_have_cost=not isinstance(exc, _NEVER_SENT)) from None
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            # The class name says what failed. The text could hold a URL, so it is left out.
            raise ProviderError(
                502,
                f"Could not complete the request to the provider ({type(exc).__name__}).",
                code="upstream_connection_error",
                retryable=True,
                may_have_cost=not isinstance(exc, (*_NEVER_SENT, httpx.InvalidURL)),
            ) from None

    def _refusal(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        if 300 <= status < 400:  # noqa: PLR2004
            return bad_answer("The provider answered with a redirect, which is not followed.")
        if status in (401, 403):
            # The client's key is fine: the gateway's provider key or its access is not.
            return ProviderError(
                502,
                "The provider refused the gateway's credentials or access.",
                code="upstream_auth_error",
            )
        if status == 408:  # noqa: PLR2004
            return ProviderError(
                408,
                "The provider gave up waiting for the request.",
                code="upstream_timeout",
                retryable=True,
            )
        if status == 429:  # noqa: PLR2004
            return ProviderError(
                429,
                self._upstream_message(response, "The provider's rate limit was reached."),
                code="upstream_rate_limited",
                error_type="rate_limit_error",
                retry_after=clean_retry_after(response.headers.get("retry-after")),
                retryable=True,
            )
        if 400 <= status < 500:  # noqa: PLR2004
            return ProviderError(
                status,
                self._upstream_message(response, "The provider refused the request."),
                code="upstream_refused",
                error_type="invalid_request_error",
            )
        return ProviderError(
            502,
            f"The provider failed with status {status}.",
            code="upstream_error",
            retryable=status >= 500,  # noqa: PLR2004
            retry_after=clean_retry_after(response.headers.get("retry-after")),
        )

    def _upstream_message(self, response: httpx.Response, fallback: str) -> str:
        """Pass on the provider's explanation of a client's mistake, without any key."""
        try:
            message = response.json()["error"]["message"]
        except (ValueError, KeyError, TypeError):
            return fallback
        if not isinstance(message, str):
            return fallback
        if self._secret is not None:
            # Cut first, with room to spare, so that a huge message does not stall the server while
            # it is searched. A key that straddles the cut is beyond the final cut as well.
            message = hide_key(message[: 4 * MAX_UPSTREAM_MESSAGE], self._secret.get_secret_value())
        return message[:MAX_UPSTREAM_MESSAGE]
