"""Build one adapter for each configured provider."""

from collections.abc import Callable, Mapping

import httpx
from pydantic import SecretStr

from sanvaya.config.models import ProviderConfig, ProviderType
from sanvaya.config.settings import Settings
from sanvaya.providers import anthropic, gemini, openai
from sanvaya.providers.base import Provider
from sanvaya.providers.http import UpstreamHttp, new_client

TransportFactory = Callable[[str], httpx.AsyncBaseTransport | None]

# For 'openai_compatible', the configuration always sets base_url.
_DEFAULT_BASE_URLS = {
    ProviderType.OPENAI: openai.DEFAULT_BASE_URL,
    ProviderType.ANTHROPIC: anthropic.DEFAULT_BASE_URL,
    ProviderType.GEMINI: gemini.DEFAULT_BASE_URL,
}


def build_providers(
    settings: Settings, transport: TransportFactory | None = None
) -> Mapping[str, Provider]:
    """``transport`` lets a test answer for a provider without a network."""
    providers: dict[str, Provider] = {}
    for name, config in settings.config.providers.items():
        client = new_client(
            ca_context=settings.ca_contexts.get(name),
            transport=None if transport is None else transport(name),
        )
        providers[name] = _adapter(config, settings.provider_keys.get(name), client)
    return providers


def build_upstream(
    config: ProviderConfig, secret: SecretStr | None, client: httpx.AsyncClient
) -> UpstreamHttp:
    return UpstreamHttp(
        client,
        base_url=config.base_url or _DEFAULT_BASE_URLS[config.type],
        headers=_headers(config.type, secret),
        secret=secret,
    )


def _adapter(
    config: ProviderConfig, secret: SecretStr | None, client: httpx.AsyncClient
) -> Provider:
    upstream = build_upstream(config, secret, client)
    if config.type is ProviderType.ANTHROPIC:
        return anthropic.AnthropicProvider(
            upstream,
            client,
            default_max_tokens=config.default_max_tokens or anthropic.DEFAULT_MAX_TOKENS,
        )
    if config.type is ProviderType.GEMINI:
        return gemini.GeminiProvider(upstream, client)
    return openai.OpenAIProvider(upstream, client)


def _headers(kind: ProviderType, secret: SecretStr | None) -> dict[str, str]:
    headers = {}
    if kind is ProviderType.ANTHROPIC:
        headers["anthropic-version"] = anthropic.API_VERSION
    if secret is None:
        return headers
    value = secret.get_secret_value()
    if kind is ProviderType.ANTHROPIC:
        headers["x-api-key"] = value
    elif kind is ProviderType.GEMINI:
        headers["x-goog-api-key"] = value
    else:
        headers["Authorization"] = f"Bearer {value}"
    return headers
