"""What went wrong with a provider, in terms that are safe to show a client."""


class ProviderError(Exception):
    """An upstream request failed.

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
