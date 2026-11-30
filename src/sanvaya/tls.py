"""TLS settings for the server and for private certificate authorities."""

import ssl
from pathlib import Path


class TlsError(Exception):
    """A certificate, key or CA bundle cannot be used."""


class _EncryptedKeyError(Exception):
    pass


def _refuse_password() -> str:
    # Without this callback OpenSSL would prompt on the terminal and the server would hang.
    raise _EncryptedKeyError


def server_context(cert_file: Path, key_file: Path) -> ssl.SSLContext:
    """Build the context the server listens with: TLS 1.2 or later."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_cert_chain(cert_file, key_file, password=_refuse_password)
    except _EncryptedKeyError:
        raise TlsError("the private key is encrypted, which is not supported") from None
    except (OSError, ValueError):  # ssl.SSLError is a subclass of OSError
        raise TlsError(
            "cannot load the certificate and key: check that both are PEM files and match"
        ) from None
    return context


def ca_context(path: Path) -> ssl.SSLContext:
    """Build a client context that trusts only the certificate authorities in the file."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    try:
        context.load_verify_locations(cafile=path)
    except (OSError, ValueError):
        raise TlsError("cannot load the CA bundle: it must be a PEM file") from None
    if not context.get_ca_certs():
        raise TlsError("the CA bundle holds no CA certificate")
    return context
