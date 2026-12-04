"""``sanvaya models check``: what each provider offers, compared with the configuration."""

import asyncio
from pathlib import Path
from typing import Any

import httpx
import pytest
from pydantic import SecretStr

from sanvaya.cli import main
from sanvaya.cli import models as models_cli
from sanvaya.config import load_settings
from sanvaya.config.models import ProviderType
from sanvaya.providers.catalog import Listing, available_models, list_all
from sanvaya.providers.errors import ProviderError
from sanvaya.providers.http import UpstreamHttp
from support import ENV, PROVIDER_KEY, WriteConfig


def upstream_for(handler: Any) -> tuple[httpx.AsyncClient, UpstreamHttp]:
    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    upstream = UpstreamHttp(
        client, base_url="https://up.example/v1", headers={}, secret=SecretStr(PROVIDER_KEY)
    )
    return client, upstream


def models_of(kind: ProviderType, handler: Any) -> frozenset[str]:
    async def ask() -> frozenset[str]:
        client, upstream = upstream_for(handler)
        async with client:
            return await available_models(upstream, kind)

    return asyncio.run(ask())


def test_an_openai_style_list() -> None:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"data": [{"id": "a"}, {"id": "b"}, {"nope": 1}]})

    assert models_of(ProviderType.OPENAI, handler) == {"a", "b"}
    assert [r.method for r in seen] == ["GET"]
    assert seen[0].url.path == "/v1/models"
    assert seen[0].content == b""  # a GET carries no body


def test_an_anthropic_list_follows_its_pages() -> None:
    pages = {
        None: {"data": [{"id": "claude-a"}], "has_more": True, "last_id": "claude-a"},
        "claude-a": {"data": [{"id": "claude-b"}], "has_more": False, "last_id": "claude-b"},
    }

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json=pages[request.url.params.get("after_id")])

    assert models_of(ProviderType.ANTHROPIC, handler) == {"claude-a", "claude-b"}


def test_a_gemini_list_follows_its_pages_and_drops_the_prefix() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.params.get("pageToken") == "next":
            return httpx.Response(200, json={"models": [{"name": "models/gem-2"}]})
        return httpx.Response(
            200, json={"models": [{"name": "models/gem-1"}], "nextPageToken": "next"}
        )

    assert models_of(ProviderType.GEMINI, handler) == {"gem-1", "gem-2"}


def test_a_list_that_never_ends_is_stopped() -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, json={"data": [{"id": "x"}], "has_more": True, "last_id": "x"})

    with pytest.raises(ProviderError):
        models_of(ProviderType.ANTHROPIC, handler)


@pytest.mark.parametrize("body", [{"data": "no"}, {"unexpected": []}, {"models": {}}])
def test_a_list_in_the_wrong_form_is_an_error(body: dict[str, Any]) -> None:
    with pytest.raises(ProviderError):
        models_of(ProviderType.OPENAI, lambda _r: httpx.Response(200, json=body))


def test_a_list_that_holds_the_key_is_dropped() -> None:
    answer = {"data": [{"id": f"model-{PROVIDER_KEY}"}]}
    with pytest.raises(ProviderError) as raised:
        models_of(ProviderType.OPENAI, lambda _r: httpx.Response(200, json=answer))
    assert raised.value.code == "upstream_leaked_key"
    assert PROVIDER_KEY not in raised.value.message


def settings_for(write_config: WriteConfig) -> Any:
    routes = [
        {"model": "fast", "targets": [{"provider": "openai", "model": "model-a"}]},
        {"model": "old", "targets": [{"provider": "openai", "model": "model-gone"}]},
    ]
    return load_settings(write_config(routes=routes), ENV)


def test_a_provider_that_refuses_is_reported_without_the_key(write_config: WriteConfig) -> None:
    def transport(_name: str) -> httpx.AsyncBaseTransport:
        return httpx.MockTransport(
            lambda _r: httpx.Response(401, json={"error": {"message": f"bad {PROVIDER_KEY}"}})
        )

    results = asyncio.run(list_all(settings_for(write_config), transport))
    listing = results["openai"]
    assert listing.offered is None and listing.problem is not None
    assert PROVIDER_KEY not in listing.problem


@pytest.fixture
def stub(monkeypatch: pytest.MonkeyPatch) -> None:
    async def fake(settings: Any, transport: Any = None) -> dict[str, Listing]:
        return {"openai": Listing(frozenset({"model-a", "model-z"}))}

    monkeypatch.setattr(models_cli, "list_all", fake)
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)


def test_the_command_names_a_model_that_is_not_offered(
    stub: None, write_config: WriteConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    routes = [
        {"model": "fast", "targets": [{"provider": "openai", "model": "model-a"}]},
        {"model": "old", "targets": [{"provider": "openai", "model": "model-gone"}]},
    ]
    code = main(["models", "check", "--config", str(write_config(routes=routes)), "--all"])
    shown = capsys.readouterr().out
    assert code == 1
    assert "ok       fast -> model-a" in shown
    assert "MISSING  old -> model-gone  (not in the provider's list)" in shown
    assert "offered: model-z" in shown
    assert PROVIDER_KEY not in shown


def test_the_command_succeeds_when_every_model_is_offered(
    stub: None, write_config: WriteConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    routes = [{"model": "fast", "targets": [{"provider": "openai", "model": "model-a"}]}]
    assert main(["models", "check", "--config", str(write_config(routes=routes))]) == 0
    assert "Every model in the configuration is in its provider's list." in capsys.readouterr().out


def test_a_failed_listing_is_trouble(
    monkeypatch: pytest.MonkeyPatch,
    write_config: WriteConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    async def fake(settings: Any, transport: Any = None) -> dict[str, Listing]:
        return {"openai": Listing(None, "The provider refused (status 502)")}

    monkeypatch.setattr(models_cli, "list_all", fake)
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    code = main(["models", "check", "--config", str(write_config())])
    assert code == 1
    assert "could not list its models" in capsys.readouterr().out


def test_the_ordinary_check_does_not_contact_a_provider(
    stub: None, write_config: WriteConfig, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    async def forbidden(*_a: Any, **_k: Any) -> None:
        raise AssertionError("check must stay offline")

    monkeypatch.setattr(models_cli, "list_all", forbidden)
    monkeypatch.setenv("SANVAYA_STATE_DIR", str(tmp_path / "state"))
    assert main(["check", "--config", str(write_config())]) == 0
