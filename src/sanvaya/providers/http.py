"""Outbound HTTP shared by adapters: strict TLS, no redirects, safe errors."""

import ssl
from collections.abc import AsyncIterator, Mapping
from contextlib import asynccontextmanager
from typing import Any

import httpx
from pydantic import SecretStr

from sanvaya import __version__
from sanvaya._brand import SLUG
from sanvaya.providers.errors import ProviderError

# Configurable timeouts arrive with routing (milestone M3).
TIMEOUT = httpx.Timeout(600.0, connect=10.0)
MAX_UPSTREAM_MESSAGE = 2000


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
        timeout=TIMEOUT,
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
        async with self._open(path, body) as response:
            try:
                await response.aread()
                answer = response.json()
            except ValueError:
                raise _bad_answer("The provider's answer is not valid JSON.") from None
        if not isinstance(answer, dict):
            raise _bad_answer("The provider's answer is not a JSON object.")
        return answer

    @asynccontextmanager
    async def stream(self, path: str, body: Mapping[str, Any]) -> AsyncIterator[httpx.Response]:
        async with self._open(path, body) as response:
            if "text/event-stream" not in response.headers.get("content-type", ""):
                raise _bad_answer("The provider did not answer with an event stream.")
            yield response

    @asynccontextmanager
    async def _open(self, path: str, body: Mapping[str, Any]) -> AsyncIterator[httpx.Response]:
        try:
            async with self._client.stream(
                "POST", f"{self._base_url}{path}", json=body, headers=self._headers
            ) as response:
                if response.status_code != 200:  # noqa: PLR2004
                    await response.aread()
                    raise self._refusal(response)
                yield response
        except httpx.TimeoutException:
            raise ProviderError(
                504, "The provider did not answer in time.", code="upstream_timeout"
            ) from None
        except httpx.HTTPError as exc:
            # The class name says what failed. The text could hold a URL, so it is left out.
            raise ProviderError(
                502,
                f"Could not complete the request to the provider ({type(exc).__name__}).",
                code="upstream_connection_error",
            ) from None

    def _refusal(self, response: httpx.Response) -> ProviderError:
        status = response.status_code
        if 300 <= status < 400:  # noqa: PLR2004
            return _bad_answer("The provider answered with a redirect, which is not followed.")
        if status in (401, 403):
            # The client's key is fine: the gateway's provider key or its access is not.
            return ProviderError(
                502,
                "The provider refused the gateway's credentials or access.",
                code="upstream_auth_error",
            )
        if status == 429:  # noqa: PLR2004
            return ProviderError(
                429,
                self._upstream_message(response, "The provider's rate limit was reached."),
                code="upstream_rate_limited",
                error_type="rate_limit_error",
                retry_after=response.headers.get("retry-after"),
            )
        if 400 <= status < 500:  # noqa: PLR2004
            return ProviderError(
                status,
                self._upstream_message(response, "The provider refused the request."),
                code="upstream_refused",
                error_type="invalid_request_error",
            )
        return ProviderError(
            502, f"The provider failed with status {status}.", code="upstream_error"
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
            message = message.replace(self._secret.get_secret_value(), "[provider key]")
        return message[:MAX_UPSTREAM_MESSAGE]


def _bad_answer(message: str) -> ProviderError:
    return ProviderError(502, message, code="upstream_bad_response")
