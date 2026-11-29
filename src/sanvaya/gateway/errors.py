"""Errors in the shape OpenAI clients expect."""

from fastapi.responses import JSONResponse


def error_response(
    status: int, message: str, *, error_type: str, code: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    body = {"error": {"message": message, "type": error_type, "param": None, "code": code}}
    return JSONResponse(body, status_code=status, headers=headers)


class AuthenticationError(Exception):
    """The request did not present a valid client key."""
