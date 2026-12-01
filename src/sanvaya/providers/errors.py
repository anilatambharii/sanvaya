"""Why a provider could not answer, in terms that are safe to show a client."""

from collections.abc import Mapping


class ProviderError(Exception):
    """A request could not be answered by a provider.

    ``status`` and the other fields describe the answer for the gateway's client. The message
    must never carry a provider key.

    ``retryable`` means another attempt may succeed: a timeout, a connection problem, 408, 429
    or a 5xx. ``nothing_sent`` means the gateway refused before calling the provider, because
    this provider cannot take the request. ``may_have_cost`` is False only when the provider
    cannot have billed the call: it was never sent, or the provider answered with an error
    status. ``headers`` are added to the client's answer.
    """

    def __init__(
        self,
        status: int,
        message: str,
        *,
        code: str,
        error_type: str = "api_error",
        retry_after: str | None = None,
        retryable: bool = False,
        nothing_sent: bool = False,
        may_have_cost: bool = True,
        headers: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.error_type = error_type
        self.retry_after = retry_after
        self.retryable = retryable
        self.nothing_sent = nothing_sent
        self.may_have_cost = may_have_cost and not nothing_sent
        self.headers = dict(headers or {})


def bad_answer(message: str) -> ProviderError:
    return ProviderError(502, message, code="upstream_bad_response")


def broken_stream(
    message: str = "The provider's stream ended before the answer was complete.",
    *,
    retryable: bool = False,
) -> ProviderError:
    return ProviderError(502, message, code="upstream_stream_error", retryable=retryable)


def timed_out(*, may_have_cost: bool = True) -> ProviderError:
    return ProviderError(
        504,
        "The provider did not answer in time.",
        code="upstream_timeout",
        retryable=True,
        may_have_cost=may_have_cost,
    )
