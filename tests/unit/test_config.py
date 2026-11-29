"""Loading the configuration, and never repeating a secret while doing so."""

from pathlib import Path
from typing import Any

import pytest

from sanvaya.config import ConfigError, load_config
from support import WriteConfig, base_config, client_key_entry

PLANTED = "sk-planted-secret-value-0123456789"


def failure(path: Path) -> str:
    with pytest.raises(ConfigError) as caught:
        load_config(path)
    assert caught.value.__cause__ is None
    assert caught.value.__suppress_context__ or caught.value.__context__ is None
    return str(caught.value)


@pytest.mark.parametrize(
    "api_key",
    [PLANTED, {"env": PLANTED}, {"file_key": PLANTED}, {"env": "A", "file_key": PLANTED}],
)
def test_a_key_pasted_into_the_file_is_never_echoed(
    write_config: WriteConfig, api_key: Any
) -> None:
    data = base_config()
    data["providers"]["openai"]["api_key"] = api_key
    message = failure(write_config(data))
    assert "api_key" in message
    assert PLANTED not in message


@pytest.mark.parametrize(
    "text",
    [
        f'version: 0\napi_key: "{PLANTED}\n',
        f"version: 0\napi_key: *{PLANTED}\n",
        f"version: 0\n  {PLANTED}: : :\n",
        f"a: {PLANTED}\na: {PLANTED}\n",
        f"version: 0\x00{PLANTED}",
    ],
)
def test_yaml_errors_do_not_quote_the_file(tmp_path: Path, text: str) -> None:
    path = tmp_path / "sanvaya.yaml"
    path.write_text(text, encoding="utf-8")
    message = failure(path)
    assert "invalid YAML" in message
    assert PLANTED not in message


def test_duplicate_keys_are_refused(tmp_path: Path) -> None:
    path = tmp_path / "sanvaya.yaml"
    path.write_text("version: 0\nserver: {port: 1}\nserver: {port: 2}\n", encoding="utf-8")
    assert "duplicate key at line 3" in failure(path)


def test_merge_keys_still_work(tmp_path: Path) -> None:
    path = tmp_path / "sanvaya.yaml"
    path.write_text(
        "version: 0\n"
        "providers:\n"
        "  a: &base {type: openai, api_key: {env: OPENAI_API_KEY}}\n"
        "  b: {<<: *base}\n"
        "routes: [{model: m, targets: [{provider: b, model: x}]}]\n",
        encoding="utf-8",
    )
    assert load_config(path).providers["b"].type.value == "openai"


def test_missing_and_unreadable_files(tmp_path: Path) -> None:
    assert "file not found" in failure(tmp_path / "absent.yaml")
    binary = tmp_path / "binary.yaml"
    binary.write_bytes(b"\xff\xfe\x00")
    assert "cannot read" in failure(binary)


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        ({"surprise": 1}, "surprise"),
        ({"version": 1}, "version"),
        ({"providers": {}}, "providers"),
        ({"routes": []}, "routes"),
        ({"routes": [{"model": "x", "targets": []}]}, "targets"),
        (
            {"routes": [{"model": "x", "targets": [{"provider": "nope", "model": "m"}]}]},
            "provider that is not defined",
        ),
        ({"client_keys": [client_key_entry(routes=["nope"])]}, "route that is not defined"),
        ({"client_keys": [client_key_entry(), client_key_entry()]}, "names must be unique"),
        ({"client_keys": [client_key_entry(routes=[])]}, "routes"),
        ({"client_keys": [client_key_entry(secret={"file_key": "x"})]}, "needs secrets_file"),
    ],
)
def test_invalid_configurations(
    write_config: WriteConfig, overrides: dict[str, Any], expected: str
) -> None:
    assert expected in failure(write_config(**overrides))


def test_duplicate_route_names(write_config: WriteConfig) -> None:
    route = {"model": "same", "targets": [{"provider": "openai", "model": "m"}]}
    assert "route model names must be unique" in failure(write_config(routes=[route, route]))


@pytest.mark.parametrize(
    ("provider", "expected"),
    [
        ({"type": "openai_compatible"}, "needs a base_url"),
        ({"type": "anthropic"}, "needs an api_key"),
        ({"type": "openai", "api_key": {}}, "exactly one of"),
    ],
)
def test_incomplete_providers(
    write_config: WriteConfig, provider: dict[str, Any], expected: str
) -> None:
    data = base_config()
    data["providers"]["openai"] = provider
    assert expected in failure(write_config(data))
