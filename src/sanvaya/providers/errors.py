"""Why a provider could not answer, in terms that are safe to show a client."""


class ProviderError(Exception):
    """A request could not be answered by a provider.

    ``status`` and the other fields describe the answer for the gateway's client. The message
    must never carry a provider key.
    """

    def __init__(
        self,
        status: int,
        message: str,
        *,
        code: str,
        error_type: str = "api_error",
        retry_after: str | None = None,
    ) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
        self.error_type = error_type
        self.retry_after = retry_after


def bad_answer(message: str) -> ProviderError:
    return ProviderError(502, message, code="upstream_bad_response")


def broken_stream(
    message: str = "The provider's stream ended before the answer was complete.",
) -> ProviderError:
    return ProviderError(502, message, code="upstream_stream_error")
