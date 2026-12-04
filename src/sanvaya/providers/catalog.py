"""Ask each provider which models it offers, and compare that with the configuration.

This is the only code that asks a provider anything but a model. It is run on request, by
``sanvaya models check``, and sends the provider key to the provider it belongs to, as every call
does. It cannot tell a withdrawn model from one that is only missing from a short list, or from a
name that is an alias, so a result says "not in the provider's list", not "withdrawn".
"""

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from sanvaya.config.models import ProviderType
from sanvaya.config.settings import Settings
from sanvaya.providers.errors import ProviderError, bad_answer
from sanvaya.providers.http import UpstreamHttp, new_client
from sanvaya.providers.registry import TransportFactory, build_upstream

MAX_PAGES = 20
MAX_MODELS = 10_000
PAGE_SIZE = 1000


@dataclass(frozen=True)
class Listing:
    """What one provider offered, or why that could not be found out."""

    offered: frozenset[str] | None
    problem: str | None = None


def strip_prefix(name: str) -> str:
    """Gemini names models 'models/<name>'. Compare without the prefix."""
    return name.removeprefix("models/")


async def available_models(upstream: UpstreamHttp, kind: ProviderType) -> frozenset[str]:
    names: set[str] = set()
    token: str | None = None
    for _ in range(MAX_PAGES):
        answer = await upstream.get_json(_path(kind, token))
        found, token = _page(kind, answer)
        names.update(found)
        if token is None or len(names) > MAX_MODELS:
            return frozenset(strip_prefix(name) for name in names)
    raise bad_answer("The provider's list of models has too many pages.")


def _path(kind: ProviderType, token: str | None) -> str:
    if kind is ProviderType.GEMINI:
        query = {"pageSize": PAGE_SIZE, **({} if token is None else {"pageToken": token})}
    elif kind is ProviderType.ANTHROPIC:
        query = {"limit": PAGE_SIZE, **({} if token is None else {"after_id": token})}
    else:
        return "/models"
    return f"/models?{urlencode(query)}"


def _page(kind: ProviderType, answer: Mapping[str, Any]) -> tuple[list[str], str | None]:
    """The names on a page, and the token for the next page, if there is one."""
    if kind is ProviderType.GEMINI:
        items, key, token = answer.get("models"), "name", answer.get("nextPageToken")
    elif kind is ProviderType.ANTHROPIC:
        items, key = answer.get("data"), "id"
        token = answer.get("last_id") if answer.get("has_more") is True else None
    else:
        items, key, token = answer.get("data"), "id", None
    if not isinstance(items, list):
        raise bad_answer("The provider's list of models is not in the expected form.")
    names = [
        item[key] for item in items if isinstance(item, dict) and isinstance(item.get(key), str)
    ]
    return names, token if isinstance(token, str) and token else None


async def list_all(
    settings: Settings, transport: TransportFactory | None = None
) -> dict[str, Listing]:
    """Ask every configured provider, one after another. A failure is kept, not raised."""
    results: dict[str, Listing] = {}
    for name, config in settings.config.providers.items():
        client = new_client(
            ca_context=settings.ca_contexts.get(name),
            transport=None if transport is None else transport(name),
        )
        try:
            upstream = build_upstream(config, settings.provider_keys.get(name), client)
            results[name] = Listing(await available_models(upstream, config.type))
        except ProviderError as error:
            results[name] = Listing(None, f"{error.message} (status {error.status})")
        finally:
            await client.aclose()
    return results
