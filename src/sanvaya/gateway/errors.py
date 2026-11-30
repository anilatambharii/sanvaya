"""Errors in the shape OpenAI clients expect."""

from fastapi.responses import JSONResponse


def error_response(
    status: int, message: str, *, error_type: str, code: str, headers: dict[str, str] | None = None
) -> JSONResponse:
    return JSONResponse(error_body(message, error_type, code), status, headers=headers)


def error_body(message: str, error_type: str, code: str) -> dict[str, object]:
    return {"error": {"message": message, "type": error_type, "param": None, "code": code}}


class AuthenticationError(Exception):
    """The request did not present a valid client key."""
