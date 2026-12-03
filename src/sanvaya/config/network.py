"""Rules for which network addresses may be used without HTTPS."""

import ipaddress
from urllib.parse import urlsplit


def is_loopback_host(host: str) -> bool:
    """Return True only for ``localhost`` and literal loopback addresses.

    Other names are not resolved: a name that points at loopback today may not tomorrow, so it is
    treated as remote.
    """
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def host_from_header(value: str) -> str:
    """Return the host part of a ``Host`` header, without port or IPv6 brackets."""
    if value.startswith("["):
        return value[1:].partition("]")[0]
    return value.partition(":")[0]


def is_loopback_origin(origin: str) -> bool:
    """Return True if an ``Origin`` header names a page served from this machine."""
    try:
        return is_loopback_host(urlsplit(origin).hostname or "")
    except ValueError:
        return False


def check_endpoint_url(url: str) -> None:
    """Refuse URLs that are malformed or that could carry a secret.

    Error messages never repeat the URL, because a mistyped one may contain a credential.
    """
    try:
        parts = urlsplit(url)
        _ = parts.port  # raises for a port that is not a number in range
    except ValueError:
        raise ValueError("is not a valid URL") from None
    if parts.scheme not in {"http", "https"} or not parts.hostname:
        raise ValueError("must be an http:// or https:// URL with a host")
    if parts.username is not None or parts.password is not None:
        raise ValueError("must not contain a user name or password")
    if parts.query or parts.fragment:
        raise ValueError("must not contain a query string or fragment")
    # urlsplit drops tabs and line breaks silently, and httpx later refuses them.
    if any(char.isspace() or not char.isprintable() for char in url):
        raise ValueError("must not contain spaces or control characters")
    if ".." in parts.path.split("/"):
        raise ValueError("must not contain a '..' path segment")


def is_cleartext_remote(url: str) -> bool:
    """Return True if requests to this URL would cross a network unencrypted."""
    parts = urlsplit(url)
    return parts.scheme == "http" and not is_loopback_host(parts.hostname or "")
