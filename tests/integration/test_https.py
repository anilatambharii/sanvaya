"""A real server on a real socket: HTTPS is served, and only HTTPS."""

import ssl
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from http.client import RemoteDisconnected
from pathlib import Path
from typing import Any

import pytest

from sanvaya.config import load_settings
from sanvaya.config.settings import Settings
from sanvaya.gateway import base_url, build_server
from support import CLIENT_KEY, ENV, Certificates, WriteConfig, client_key_entry


@contextmanager
def running(settings: Settings) -> Iterator[str]:
    server = build_server(settings)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 20
    while not server.started:
        assert thread.is_alive(), "the server stopped during start-up"
        assert time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    try:
        yield base_url(settings)
    finally:
        server.should_exit = True
        thread.join(timeout=20)


def fetch(url: str, context: ssl.SSLContext | None = None, **headers: str) -> tuple[int, Any]:
    handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.build_opener(*handlers).open(request, timeout=10) as response:
        return response.status, response.headers


def https_settings(
    write_config: WriteConfig, certificates: Certificates, port: int, host: str = "127.0.0.1"
) -> Settings:
    server = {
        "host": host,
        "port": port,
        "tls": {
            "mode": "builtin",
            "cert_file": str(certificates.cert),
            "key_file": str(certificates.key),
        },
    }
    return load_settings(write_config(server=server, client_keys=[client_key_entry()]), ENV)


def test_https_is_served_to_clients_that_trust_the_ca(
    write_config: WriteConfig, certificates: Certificates, free_port: int
) -> None:
    trusting = ssl.create_default_context(cafile=certificates.ca)
    with running(https_settings(write_config, certificates, free_port)) as url:
        assert url == f"https://127.0.0.1:{free_port}"
        status, headers = fetch(f"{url}/v1/models", trusting, Authorization=f"Bearer {CLIENT_KEY}")
        assert status == 200
        assert "server" not in headers


def test_untrusted_certificate_and_plain_http_fail(
    write_config: WriteConfig, certificates: Certificates, free_port: int
) -> None:
    with running(https_settings(write_config, certificates, free_port)) as url:
        with pytest.raises(urllib.error.URLError, match="CERTIFICATE_VERIFY_FAILED"):
            fetch(f"{url}/healthz", ssl.create_default_context())
        with pytest.raises((urllib.error.URLError, RemoteDisconnected, ConnectionError)):
            fetch(f"http://127.0.0.1:{free_port}/healthz")


def test_loopback_http_works_without_tls(write_config: WriteConfig, free_port: int) -> None:
    settings = load_settings(write_config(server={"port": free_port}), ENV)
    with running(settings) as url:
        assert fetch(f"{url}/healthz")[0] == 200


def test_ipv6_url_is_bracketed(write_config: WriteConfig) -> None:
    settings = load_settings(write_config(server={"host": "::1"}), ENV)
    assert base_url(settings) == "http://[::1]:8080"


def test_forwarded_headers_are_not_trusted(write_config: WriteConfig, tmp_path: Path) -> None:
    server = build_server(load_settings(write_config(), ENV))
    assert not server.config.proxy_headers
    assert not server.config.access_log
