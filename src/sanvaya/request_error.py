"""An error that a client caused and that its caller is told about."""


class RequestError(Exception):
    """The request cannot be handled. The message is shown to the client."""

    def __init__(self, status: int, message: str, *, code: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message
        self.code = code
