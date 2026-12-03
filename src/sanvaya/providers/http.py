"""Outbound HTTP shared by adapters: strict TLS, no redirects, safe errors."""

import base64
import json
import ssl
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any
from urllib.parse import quote

import httpx
from pydantic import SecretStr

from sanvaya import __version__
from sanvaya._brand import SLUG
from sanvaya.providers.errors import ProviderError, bad_answer, timed_out

# How long a whole attempt may take is set per route and enforced by routing.
CONNECT_TIMEOUT = 10.0
ANSWER_TIMEOUT = httpx.Timeout(None, connect=CONNECT_TIMEOUT)
# A stream that sends nothing at all for this long is taken to be dead.
STREAM_TIMEOUT = httpx.Timeout(None, connect=CONNECT_TIMEOUT, read=600.0)
MAX_UPSTREAM_MESSAGE = 2000
# A run of this many characters of a key, found in an error message, is taken as a copy of it.
PARTIAL_KEY_RUN = 12
# No connection was made, so the provider never saw the request.
_NEVER_SENT = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout)


def hide_key(message: str, key: str) -> str:
    """Replace the key, and its common encodings, in ``message``. Also hide any long run of it.

    A provider that echoes a key back may quote it, URL-encode it, escape it for JSON, put it in
    base64, or cut it short. A copy that is changed in any other way is not found.
    """
    if not key:
        return message
    forms = {
        key,
        quote(key, safe=""),
        json.dumps(key)[1:-1],
        base64.b64encode(key.encode()).decode(),
        base64.urlsafe_b64encode(key.encode()).decode(),
    }
    for form in sorted(forms, key=len, reverse=True):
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
        if not isinstance(answer, dict):
            raise bad_answer("The provider's answer is not a JSON object.")
        return answer

    @asynccontextmanager
    async def stream(self, path: str, body: Mapping[str, Any]) -> AsyncIterator[httpx.Response]:
        async with self._open(path, body, STREAM_TIMEOUT) as response:
            if "text/event-stream" not in response.headers.get("content-type", ""):
                raise bad_answer("The provider did not answer with an event stream.")
            yield response

    @asynccontextmanager
    async def _open(
        self, path: str, body: Mapping[str, Any], waits: httpx.Timeout
    ) -> AsyncIterator[httpx.Response]:
        try:
            async with self._client.stream(
                "POST",
                f"{self._base_url}{path}",
                json=body,
                headers=self._headers,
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
        except httpx.HTTPError as exc:
            # The class name says what failed. The text could hold a URL, so it is left out.
            raise ProviderError(
                502,
                f"Could not complete the request to the provider ({type(exc).__name__}).",
                code="upstream_connection_error",
                retryable=True,
                may_have_cost=not isinstance(exc, _NEVER_SENT),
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
                retry_after=response.headers.get("retry-after"),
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
            retry_after=response.headers.get("retry-after"),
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
            message = hide_key(message, self._secret.get_secret_value())
        return message[:MAX_UPSTREAM_MESSAGE]
