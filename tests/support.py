"""Shared test data and types."""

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
