"""Settings for the store, prices, budgets and the cache, and what the CLI says about them."""

from pathlib import Path
from typing import Any

import pytest

from sanvaya.cli import main
from sanvaya.config import ConfigError, load_config, load_settings
from sanvaya.store import StoreError
from support import ENV, WriteConfig, base_config, client_key_entry


def price(model: str, **changes: Any) -> dict[str, Any]:
    return {
        "provider": "openai",
        "model": model,
        "input_usd_per_million": 1,
        "output_usd_per_million": 2,
        **changes,
    }


def budget(**changes: Any) -> dict[str, Any]:
    return {"name": "cap", "period": "month", "limit_usd": 25, **changes}


def spending_config(tmp_path: Path, **changes: Any) -> dict[str, Any]:
    return {
        **base_config(),
        "store": {"sqlite_path": str(tmp_path / "s.db")},
        "prices": [price("model-a"), price("model-b")],
        **changes,
    }


def problems(write_config: WriteConfig, data: dict[str, Any]) -> str:
    with pytest.raises(ConfigError) as caught:
        load_config(write_config(data))
    return "\n".join(caught.value.problems)


@pytest.mark.parametrize(
    "extra",
    [
        {"prices": [price("model-a")]},
        {"budgets": [budget(route="fast")], "prices": [price("model-a")]},
        {"routes": [{**base_config()["routes"][0], "cache": {"ttl_seconds": 60}}]},
    ],
)
def test_what_is_kept_needs_a_store(write_config: WriteConfig, extra: dict[str, Any]) -> None:
    assert "need 'store'" in problems(write_config, {**base_config(), **extra})


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"prices": [price("model-a"), price("model-a")]}, "two prices"),
        ({"prices": [price("model-a", provider="nobody")]}, "price names a provider"),
        ({"prices": [price("model-a", input_usd_per_million=-1)]}, "greater than or equal to 0"),
        ({"prices": [price("model-a", output_usd_per_million=".nan")]}, "prices.0"),
        ({"budgets": [budget()]}, "exactly one of"),
        ({"budgets": [budget(route="fast", team="platform")]}, "exactly one of"),
        ({"budgets": [budget(route="fast", limit_usd=0)]}, "greater than 0"),
        ({"budgets": [budget(route="fast", period="week")]}, "budgets.0.period"),
        ({"budgets": [budget(route="fast"), budget(route="smart")]}, "names must be unique"),
        ({"budgets": [budget(route="nothing")]}, "names a route that is not defined"),
        ({"budgets": [budget(team="nobody")]}, "names a team that is not defined"),
        ({"budgets": [budget(key="nobody")]}, "names a key that is not defined"),
        ({"budgets": [budget(agent="a")]}, "Extra inputs are not permitted"),
        ({"store": {"sqlite_path": "x", "postgres": "y"}}, "Extra inputs are not permitted"),
        ({"store": {"sqlite_path": "x", "reservation_ttl_seconds": 1}}, "reservation_ttl"),
    ],
)
def test_mistakes_are_refused(
    write_config: WriteConfig, tmp_path: Path, changes: dict[str, Any], message: str
) -> None:
    assert message in problems(write_config, spending_config(tmp_path, **changes))


def test_every_model_a_budget_covers_needs_a_price(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    routes = base_config()["routes"]
    routes[0]["targets"].append({"provider": "openai", "model": "unpriced-fallback"})
    data = spending_config(tmp_path, routes=routes, budgets=[budget(route="fast")])
    assert "'openai/unpriced-fallback' needs a price" in problems(write_config, data)
    # A budget that cannot reach that route does not ask for its price.
    load_config(write_config({**data, "budgets": [budget(route="smart")]}))


@pytest.mark.parametrize("scope", [{"team": "platform"}, {"key": "app"}])
def test_a_budget_covers_only_the_routes_its_keys_may_use(
    write_config: WriteConfig, tmp_path: Path, scope: dict[str, str]
) -> None:
    prices = [price("model-b")]
    limited = spending_config(
        tmp_path,
        prices=prices,
        budgets=[budget(**scope)],
        client_keys=[client_key_entry(routes=["smart"])],
    )
    load_config(write_config(limited))
    unlimited = {**limited, "client_keys": [client_key_entry()]}
    assert "'openai/model-a' needs a price" in problems(write_config, unlimited)


def test_only_a_compatible_server_may_turn_off_stream_usage(write_config: WriteConfig) -> None:
    data = base_config()
    data["providers"]["openai"]["stream_usage"] = False
    assert "openai_compatible" in problems(write_config, data)


def test_the_database_path_is_relative_to_the_configuration(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    path = write_config(store={"sqlite_path": "data/s.db"})
    assert load_settings(path, ENV).store_path == (tmp_path / "data" / "s.db").resolve()


def test_without_a_store_nothing_is_kept(write_config: WriteConfig) -> None:
    assert load_settings(write_config(), ENV).store_path is None


@pytest.mark.parametrize(
    ("make", "message"),
    [
        (lambda folder: (folder / ".git").mkdir(), "outside any Git repository"),
        (lambda folder: (folder / "s.db").mkdir(), "is a directory"),
    ],
)
def test_an_unsafe_database_path_is_refused(
    write_config: WriteConfig, tmp_path: Path, make: Any, message: str
) -> None:
    make(tmp_path)
    path = write_config(store={"sqlite_path": "s.db"})
    with pytest.raises(ConfigError) as caught:
        load_settings(path, ENV)
    assert message in "\n".join(caught.value.problems)


def test_check_reports_spending_settings_without_creating_the_database(
    write_config: WriteConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV["OPENAI_API_KEY"])
    data = spending_config(tmp_path, budgets=[budget(route="fast", mode="soft")])
    data["routes"][0]["cache"] = {"ttl_seconds": 90}
    assert main(["check", "--config", str(write_config(data))]) == 0
    output = capsys.readouterr().out
    assert "store:       sqlite" in output
    assert "budget:      cap: soft limit 25 USD per month for route fast" in output
    assert "cache: 90s" in output
    assert not (tmp_path / "s.db").exists()


def test_up_stops_if_the_store_cannot_be_opened(
    write_config: WriteConfig,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", ENV["OPENAI_API_KEY"])

    def refuse(_: object) -> None:
        raise StoreError("the database was written by a newer version")

    monkeypatch.setattr("sanvaya.store.sqlite.SqliteStore.open", refuse)
    assert main(["up", "--config", str(write_config(spending_config(tmp_path)))]) == 1
    assert "error: store: the database was written by a newer" in capsys.readouterr().err
