"""The rules for who may reach the server and where it may send data without HTTPS."""

from typing import Any

import pytest

from sanvaya.config import ConfigError, load_config
from sanvaya.config.network import host_from_header, is_loopback_host
from support import WriteConfig, base_config, client_key_entry

BUILTIN = {"mode": "builtin", "cert_file": "a.pem", "key_file": "a.key"}


def problems(write_config: WriteConfig, **overrides: Any) -> str:
    with pytest.raises(ConfigError) as caught:
        load_config(write_config(**overrides))
    return str(caught.value)


@pytest.mark.parametrize("host", ["localhost", "LOCALHOST", "127.0.0.1", "127.8.9.1", "::1"])
def test_loopback_hosts(host: str) -> None:
    assert is_loopback_host(host)


@pytest.mark.parametrize(
    "host",
    ["0.0.0.0", "::", "10.0.0.5", "example.com", "localhost.example.com", "127.0.0.1.nip.io"],
)
def test_remote_hosts(host: str) -> None:
    assert not is_loopback_host(host)


@pytest.mark.parametrize(
    ("header", "host"),
    [("localhost:8080", "localhost"), ("127.0.0.1", "127.0.0.1"), ("[::1]:80", "::1"), ("", "")],
)
def test_host_header(header: str, host: str) -> None:
    assert host_from_header(header) == host


def test_defaults_are_loopback_without_tls(write_config: WriteConfig) -> None:
    server = load_config(write_config()).server
    assert (server.host, server.tls.mode.value) == ("127.0.0.1", "off")


@pytest.mark.parametrize("host", ["0.0.0.0", "::", "10.1.2.3", "gateway.internal"])
def test_remote_bind_without_key_is_refused(write_config: WriteConfig, host: str) -> None:
    message = problems(write_config, server={"host": host, "tls": BUILTIN})
    assert "needs at least one client key" in message


def test_remote_bind_without_tls_is_refused(write_config: WriteConfig) -> None:
    message = problems(write_config, server={"host": "0.0.0.0"}, client_keys=[client_key_entry()])
    assert "needs server.tls.mode 'builtin' or 'proxy'" in message


@pytest.mark.parametrize("tls", [BUILTIN, {"mode": "proxy"}])
def test_remote_bind_with_key_and_tls_is_allowed(
    write_config: WriteConfig, tls: dict[str, str]
) -> None:
    config = load_config(
        write_config(server={"host": "0.0.0.0", "tls": tls}, client_keys=[client_key_entry()])
    )
    assert config.server.host == "0.0.0.0"


def test_proxy_mode_needs_a_key_even_on_loopback(write_config: WriteConfig) -> None:
    message = problems(write_config, server={"tls": {"mode": "proxy"}})
    assert "'proxy' needs at least one client key" in message


@pytest.mark.parametrize(
    "tls",
    [
        {"mode": "builtin"},
        {"mode": "builtin", "cert_file": "a.pem"},
        {"mode": "off", "cert_file": "a.pem", "key_file": "a.key"},
        {"mode": "maybe"},
        {"mode": True},
    ],
)
def test_inconsistent_tls_settings_are_refused(
    write_config: WriteConfig, tls: dict[str, Any]
) -> None:
    assert "server.tls" in problems(write_config, server={"tls": tls})


def test_unquoted_off_is_accepted(write_config: WriteConfig) -> None:
    # YAML 1.1 turns a bare `off` into False.
    config = load_config(write_config(server={"tls": {"mode": False}}))
    assert config.server.tls.mode.value == "off"


def with_provider(provider: dict[str, Any]) -> dict[str, Any]:
    data = base_config()
    data["providers"]["openai"] = provider
    return data


KEY = {"env": "OPENAI_API_KEY"}


@pytest.mark.parametrize(
    "provider",
    [
        {"type": "openai", "api_key": KEY, "base_url": "http://models.example.com/v1"},
        {"type": "openai_compatible", "base_url": "http://10.0.0.9:8000/v1"},
    ],
)
def test_cleartext_remote_provider_is_refused(
    write_config: WriteConfig, provider: dict[str, Any]
) -> None:
    with pytest.raises(ConfigError, match="must use https://"):
        load_config(write_config(with_provider(provider)))


@pytest.mark.parametrize("kind", ["openai", "anthropic", "gemini"])
def test_hosted_providers_cannot_opt_out_of_https(write_config: WriteConfig, kind: str) -> None:
    provider = {"type": kind, "api_key": KEY, "allow_insecure_http": True}
    with pytest.raises(ConfigError, match="only allowed for 'openai_compatible'"):
        load_config(write_config(with_provider(provider)))


@pytest.mark.parametrize(
    "provider",
    [
        {"type": "openai", "api_key": KEY},
        {"type": "openai", "api_key": KEY, "base_url": "https://proxy.example.com/v1"},
        {"type": "openai_compatible", "base_url": "http://127.0.0.1:11434/v1"},
        {"type": "openai_compatible", "base_url": "http://[::1]:8000/v1"},
        {
            "type": "openai_compatible",
            "base_url": "http://10.0.0.9:8000/v1",
            "allow_insecure_http": True,
        },
    ],
)
def test_allowed_provider_endpoints(write_config: WriteConfig, provider: dict[str, Any]) -> None:
    load_config(write_config(with_provider(provider)))


@pytest.mark.parametrize(
    "url",
    [
        "ftp://example.com",
        "example.com/v1",
        "https://",
        "https://user:planted-password@example.com/v1",
        "https://example.com/v1?key=planted-password",
        "https://example.com/v1#planted-password",
        "https://example.com:planted-password/v1",
    ],
)
def test_bad_urls_are_refused_without_being_echoed(write_config: WriteConfig, url: str) -> None:
    data = with_provider({"type": "openai", "api_key": KEY, "base_url": url})
    with pytest.raises(ConfigError) as caught:
        load_config(write_config(data))
    assert "base_url" in str(caught.value)
    assert "planted-password" not in str(caught.value)


def test_there_is_no_switch_to_skip_certificate_checks(write_config: WriteConfig) -> None:
    data = with_provider({"type": "openai", "api_key": KEY, "verify": False})
    with pytest.raises(ConfigError, match="verify"):
        load_config(write_config(data))
