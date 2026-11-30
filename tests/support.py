"""Shared test data and types."""

import socket
import ssl
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PROVIDER_KEY = "test-provider-key-aaaaaaaaaaaaaaaaaaaaaaaa"
CLIENT_KEY = "test-client-key-bbbbbbbbbbbbbbbbbbbbbbbbbbbb"
ENV = {"OPENAI_API_KEY": PROVIDER_KEY, "APP_KEY": CLIENT_KEY}


@dataclass(frozen=True)
class Certificates:
    ca: Path
    cert: Path
    key: Path
    other_key: Path
    encrypted_key: Path


def base_config() -> dict[str, Any]:
    return {
        "version": 0,
        "providers": {"openai": {"type": "openai", "api_key": {"env": "OPENAI_API_KEY"}}},
        "routes": [
            {"model": "fast", "targets": [{"provider": "openai", "model": "model-a"}]},
            {"model": "smart", "targets": [{"provider": "openai", "model": "model-b"}]},
        ],
    }


def client_key_entry(**extra: Any) -> dict[str, Any]:
    return {"name": "app", "team": "platform", "secret": {"env": "APP_KEY"}, **extra}


WriteConfig = Callable[..., Path]


def fetch(url: str, context: ssl.SSLContext | None = None, **headers: str) -> tuple[int, Any]:
    handlers: list[urllib.request.BaseHandler] = [urllib.request.ProxyHandler({})]
    if context is not None:
        handlers.append(urllib.request.HTTPSHandler(context=context))
    request = urllib.request.Request(url, headers=headers)
    with urllib.request.build_opener(*handlers).open(request, timeout=10) as response:
        return response.status, response.headers


def free_ports(count: int) -> list[int]:
    sockets = [socket.socket() for _ in range(count)]
    for sock in sockets:
        sock.bind(("127.0.0.1", 0))
    ports = [sock.getsockname()[1] for sock in sockets]
    for sock in sockets:
        sock.close()
    return ports
