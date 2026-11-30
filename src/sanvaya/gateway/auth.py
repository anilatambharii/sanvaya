"""Client authentication."""

import hmac
from collections.abc import Sequence

from sanvaya.config.settings import ClientKey, digest_key
from sanvaya.gateway.errors import AuthenticationError


def authenticate(authorization: str | None, keys: Sequence[ClientKey]) -> ClientKey | None:
    """Return the caller's key, or None when no client keys are configured.

    Every configured key is compared in constant time, so timing does not show which one matched.
    """
    if not keys:
        return None
    scheme, _, token = (authorization or "").partition(" ")
    presented = digest_key(token)
    match: ClientKey | None = None
    for key in keys:
        if hmac.compare_digest(key.digest, presented):
            match = key
    if scheme.lower() != "bearer" or match is None:
        raise AuthenticationError
    return match
