"""Start-up checks: secrets, key strength, certificate files."""

import shutil
import ssl
from pathlib import Path
from typing import Any

import pytest

from sanvaya.config import ConfigError, load_settings
from sanvaya.config.files import is_readable_by_others
from support import (
    CLIENT_KEY,
    ENV,
    PROVIDER_KEY,
    Certificates,
    WriteConfig,
    base_config,
    client_key_entry,
)


def problems(path: Path, env: dict[str, str] = ENV) -> tuple[str, ...]:
    with pytest.raises(ConfigError) as caught:
        load_settings(path, env)
    for secret in env.values():
        if len(secret.strip()) > 8:
            assert secret.strip() not in str(caught.value)
    return caught.value.problems


def tls(cert: Path, key: Path) -> dict[str, Any]:
    return {"tls": {"mode": "builtin", "cert_file": str(cert), "key_file": str(key)}}


def test_secrets_are_resolved_and_hidden(write_config: WriteConfig) -> None:
    settings = load_settings(write_config(client_keys=[client_key_entry()]), ENV)
    assert settings.provider_keys["openai"].get_secret_value() == PROVIDER_KEY
    assert settings.client_keys[0].team == "platform"
    assert settings.tls_context is None
    shown = repr(settings)
    assert PROVIDER_KEY not in shown
    assert CLIENT_KEY not in shown


def test_no_client_keys_is_warned_about(write_config: WriteConfig) -> None:
    assert any("no client keys" in w for w in load_settings(write_config(), ENV).warnings)


@pytest.mark.parametrize("value", [None, "", "   ", " padded-key ", "line\nbreak", "non-ascii-é"])
def test_unusable_secrets_are_reported(write_config: WriteConfig, value: str | None) -> None:
    env = {} if value is None else {"OPENAI_API_KEY": value}
    assert any("providers.openai.api_key" in p for p in problems(write_config(), env))


def test_every_problem_is_reported_at_once(write_config: WriteConfig) -> None:
    found = problems(write_config(client_keys=[client_key_entry()]), {})
    assert len(found) == 2


@pytest.mark.parametrize(
    ("client_value", "expected"),
    [
        ("short-key", "at least 32"),
        (PROVIDER_KEY, "same as a provider key"),
    ],
)
def test_weak_or_reused_client_keys(
    write_config: WriteConfig, client_value: str, expected: str
) -> None:
    env = {**ENV, "APP_KEY": client_value}
    found = problems(write_config(client_keys=[client_key_entry()]), env)
    assert any(expected in p for p in found)


def test_two_clients_cannot_share_a_key(write_config: WriteConfig) -> None:
    entries = [client_key_entry(), client_key_entry(name="other")]
    assert any("another client key" in p for p in problems(write_config(client_keys=entries)))


def secrets_config(secrets_path: Path) -> dict[str, Any]:
    data = base_config()
    data["providers"]["openai"]["api_key"] = {"file_key": "openai_key"}
    data["secrets_file"] = str(secrets_path)
    return data


def test_secrets_file(write_config: WriteConfig, tmp_path: Path) -> None:
    secrets_path = tmp_path / "secrets.yaml"
    secrets_path.write_text(f"openai_key: {PROVIDER_KEY}\n", encoding="utf-8")
    secrets_path.chmod(0o600)
    settings = load_settings(write_config(secrets_config(secrets_path)), {})
    assert settings.provider_keys["openai"].get_secret_value() == PROVIDER_KEY


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (None, "file not found"),
        ("- a\n- b\n", "must be a mapping"),
        ("openai_key: 5\n", "must be a mapping"),
        ('openai_key: "unterminated\n', "invalid YAML"),
        ("something_else: x\n", "providers.openai.api_key"),
    ],
)
def test_bad_secrets_files(
    write_config: WriteConfig, tmp_path: Path, content: str | None, expected: str
) -> None:
    secrets_path = tmp_path / "secrets.yaml"
    if content is not None:
        secrets_path.write_text(content, encoding="utf-8")
    found = problems(write_config(secrets_config(secrets_path)), {})
    assert any(expected in p for p in found)


def test_secrets_file_inside_a_repository_is_refused(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    repository = tmp_path / "repository"
    (repository / ".git").mkdir(parents=True)
    secrets_path = repository / "secrets.yaml"
    secrets_path.write_text(f"openai_key: {PROVIDER_KEY}\n", encoding="utf-8")
    found = problems(write_config(secrets_config(secrets_path)), {})
    assert any("outside any Git repository" in p for p in found)


@pytest.mark.skipif("__import__('os').name == 'nt'", reason="POSIX file permissions")
def test_a_shared_secrets_file_is_warned_about(write_config: WriteConfig, tmp_path: Path) -> None:
    secrets_path = tmp_path / "secrets.yaml"
    secrets_path.write_text(f"openai_key: {PROVIDER_KEY}\n", encoding="utf-8")
    secrets_path.chmod(0o644)
    assert is_readable_by_others(secrets_path)
    warnings = load_settings(write_config(secrets_config(secrets_path)), {}).warnings
    assert any("other users" in w for w in warnings)


def test_builtin_tls_requires_modern_protocols(
    write_config: WriteConfig, certificates: Certificates
) -> None:
    path = write_config(server=tls(certificates.cert, certificates.key))
    context = load_settings(path, ENV).tls_context
    assert context is not None
    assert context.minimum_version == ssl.TLSVersion.TLSv1_2


def test_certificate_paths_are_relative_to_the_config_file(
    write_config: WriteConfig, certificates: Certificates, tmp_path: Path
) -> None:
    shutil.copy(certificates.cert, tmp_path / "server.pem")
    shutil.copy(certificates.key, tmp_path / "server.key")
    path = write_config(server=tls(Path("server.pem"), Path("server.key")))
    assert load_settings(path, ENV).tls_context is not None


@pytest.mark.parametrize(
    ("which", "expected"),
    [("other_key", "check that both are PEM files and match"), ("encrypted_key", "encrypted")],
)
def test_unusable_private_keys(
    write_config: WriteConfig, certificates: Certificates, which: str, expected: str
) -> None:
    path = write_config(server=tls(certificates.cert, getattr(certificates, which)))
    assert any(expected in p for p in problems(path))


def test_missing_certificate(
    write_config: WriteConfig, certificates: Certificates, tmp_path: Path
) -> None:
    path = write_config(server=tls(tmp_path / "absent.pem", certificates.key))
    assert any("server.tls.cert_file: file not found" in p for p in problems(path))


def test_private_key_inside_a_repository_is_refused(
    write_config: WriteConfig, certificates: Certificates, tmp_path: Path
) -> None:
    (tmp_path / "repository" / ".git").mkdir(parents=True)
    inside = tmp_path / "repository" / "server.key"
    shutil.copy(certificates.key, inside)
    path = write_config(server=tls(certificates.cert, inside))
    assert any("outside any Git repository" in p for p in problems(path))


def with_ca_bundle(bundle: Path) -> dict[str, Any]:
    data = base_config()
    data["providers"]["openai"]["ca_bundle"] = str(bundle)
    return data


def test_ca_bundle(write_config: WriteConfig, certificates: Certificates) -> None:
    load_settings(write_config(with_ca_bundle(certificates.ca)), ENV)


@pytest.mark.parametrize("content", [None, "not a certificate"])
def test_bad_ca_bundle(write_config: WriteConfig, tmp_path: Path, content: str | None) -> None:
    bundle = tmp_path / "bundle.pem"
    if content is not None:
        bundle.write_text(content, encoding="utf-8")
    found = problems(write_config(with_ca_bundle(bundle)))
    assert any("providers.openai.ca_bundle" in p for p in found)


def test_a_server_certificate_is_not_a_ca_bundle(
    write_config: WriteConfig, certificates: Certificates
) -> None:
    found = problems(write_config(with_ca_bundle(certificates.cert)))
    assert any("holds no CA certificate" in p for p in found)


def test_insecure_provider_exception_is_reported(write_config: WriteConfig) -> None:
    data = base_config()
    data["providers"]["openai"] = {
        "type": "openai_compatible",
        "base_url": "http://10.0.0.9:8000/v1",
        "allow_insecure_http": True,
    }
    warnings = load_settings(write_config(data), {}).warnings
    assert any("unencrypted HTTP" in w for w in warnings)


def test_proxy_mode_is_warned_about(write_config: WriteConfig) -> None:
    path = write_config(server={"tls": {"mode": "proxy"}}, client_keys=[client_key_entry()])
    assert any("cannot verify the proxy" in w for w in load_settings(path, ENV).warnings)
