"""Build one adapter for each configured provider that has one."""

from collections.abc import Callable, Mapping

import httpx

from sanvaya.config.models import ProviderType
from sanvaya.config.settings import Settings
from sanvaya.providers.base import Provider
from sanvaya.providers.http import UpstreamHttp, new_client
from sanvaya.providers.openai import DEFAULT_BASE_URL, OpenAIProvider

# Adapters for the other provider types are not built yet.
SUPPORTED_TYPES = frozenset({ProviderType.OPENAI, ProviderType.OPENAI_COMPATIBLE})

TransportFactory = Callable[[str], httpx.AsyncBaseTransport | None]


def build_providers(
    settings: Settings, transport: TransportFactory | None = None
) -> Mapping[str, Provider]:
    """``transport`` lets a test answer for a provider without a network."""
    providers: dict[str, Provider] = {}
    for name, config in settings.config.providers.items():
        if config.type not in SUPPORTED_TYPES:
            continue
        secret = settings.provider_keys.get(name)
        headers = {}
        if secret is not None:
            headers["Authorization"] = f"Bearer {secret.get_secret_value()}"
        client = new_client(
            ca_context=settings.ca_contexts.get(name),
            transport=None if transport is None else transport(name),
        )
        upstream = UpstreamHttp(
            client, base_url=config.base_url or DEFAULT_BASE_URL, headers=headers, secret=secret
        )
        providers[name] = OpenAIProvider(upstream, client)
    return providers
