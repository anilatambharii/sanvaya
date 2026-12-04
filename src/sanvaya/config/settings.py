"""Turn a configuration into everything the server needs, or report every problem."""

import hashlib
import ssl
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import SecretStr

from sanvaya.config.errors import ConfigError
from sanvaya.config.files import is_inside_repository, is_readable_by_others, resolve_path
from sanvaya.config.loader import load_config
from sanvaya.config.models import Config, TlsMode
from sanvaya.config.network import is_cleartext_remote
from sanvaya.config.secrets import load_secrets_file, resolve_secret
from sanvaya.tls import TlsError, ca_context, server_context

MIN_CLIENT_KEY_LENGTH = 32


@dataclass(frozen=True)
class ClientKey:
    name: str
    team: str
    digest: bytes
    routes: frozenset[str] | None  # None means every route
    agents: frozenset[str]  # none unless listed
    max_concurrent: int | None = None  # requests at once; None means no limit


@dataclass(frozen=True)
class Settings:
    config: Config
    base_dir: Path  # where the configuration file is; relative paths in it start here
    client_keys: tuple[ClientKey, ...]
    provider_keys: Mapping[str, SecretStr]
    tls_context: ssl.SSLContext | None
    certificate_sha256: str | None
    ca_contexts: Mapping[str, ssl.SSLContext]  # by provider name
    store_path: Path | None
    audit_path: Path | None
    agents_dir: Path | None
    telemetry_headers: Mapping[str, SecretStr]
    telemetry_ca_context: ssl.SSLContext | None
    # Every key this server was given. They are kept only to remove them from anything
    # that is written down or sent to a collector.
    known_secrets: tuple[SecretStr, ...]
    warnings: tuple[str, ...]


def digest_key(key: str) -> bytes:
    return hashlib.sha256(key.encode()).digest()


def store_paths(config: Config, base_dir: Path) -> tuple[Path, Path] | None:
    """Where the database and the audit log are, or None without a store."""
    if config.store is None:
        return None
    database = resolve_path(config.store.sqlite_path, base_dir)
    if config.store.audit_path is None:
        return database, database.with_name(f"{database.name}.audit")
    return database, resolve_path(config.store.audit_path, base_dir)


def agents_dir_of(config: Config, base_dir: Path) -> Path | None:
    """Where agent runs keep their state, or None without a store."""
    if config.store is None or not config.agents:
        return None
    if config.store.agents_path is not None:
        return resolve_path(config.store.agents_path, base_dir)
    database = resolve_path(config.store.sqlite_path, base_dir)
    return database.with_name(f"{database.name}.agents")


def load_settings(path: Path, env: Mapping[str, str]) -> Settings:
    return _Resolver(load_config(path), path.resolve().parent, env).resolve()


class _Resolver:
    def __init__(self, config: Config, base_dir: Path, env: Mapping[str, str]) -> None:
        self._config = config
        self._base_dir = base_dir
        self._env = env
        self._problems: list[str] = []
        self._warnings: list[str] = []
        self._file_secrets: dict[str, SecretStr] = {}
        self._certificate_sha256: str | None = None
        self._ca_contexts: dict[str, ssl.SSLContext] = {}
        self._client_secrets: list[SecretStr] = []

    def resolve(self) -> Settings:
        self._read_secrets_file()
        provider_keys = self._provider_keys()
        client_keys = self._client_keys({key.get_secret_value() for key in provider_keys.values()})
        tls_context = self._tls_context()
        self._check_providers()
        store_path, audit_path = self._store_paths()
        agents_dir = self._agents_dir()
        telemetry_headers, telemetry_ca_context = self._telemetry()
        if self._problems:
            raise ConfigError(self._problems)
        if not client_keys:
            self._warnings.append(
                "no client keys: anyone who can run programs on this machine can use the server"
            )
        if self._config.server.tls.mode is TlsMode.PROXY:
            self._warnings.append(
                "tls mode 'proxy': this server speaks plain HTTP and cannot verify the proxy; "
                "allow only the proxy to reach this port"
            )
        return Settings(
            config=self._config,
            base_dir=self._base_dir,
            client_keys=client_keys,
            provider_keys=provider_keys,
            tls_context=tls_context,
            certificate_sha256=self._certificate_sha256,
            ca_contexts=self._ca_contexts,
            store_path=store_path,
            audit_path=audit_path,
            agents_dir=agents_dir,
            telemetry_headers=telemetry_headers,
            telemetry_ca_context=telemetry_ca_context,
            known_secrets=(
                *provider_keys.values(),
                *self._client_secrets,
                *telemetry_headers.values(),
            ),
            warnings=tuple(self._warnings),
        )

    def _private_file(self, value: str, label: str) -> Path | None:
        path = resolve_path(value, self._base_dir)
        if not path.is_file():
            self._problems.append(f"{label}: file not found: {path}")
        elif is_inside_repository(path):
            self._problems.append(f"{label}: must be outside any Git repository: {path}")
        else:
            return path
        return None

    def _warn_if_shared(self, path: Path, label: str) -> None:
        if is_readable_by_others(path):
            self._warnings.append(f"{label}: other users on this machine can read {path}")

    def _read_secrets_file(self) -> None:
        if self._config.secrets_file is None:
            return
        path = self._private_file(self._config.secrets_file, "secrets_file")
        if path is None:
            return
        self._warn_if_shared(path, "secrets_file")
        try:
            self._file_secrets = load_secrets_file(path)
        except ConfigError as exc:
            self._problems.extend(exc.problems)

    def _provider_keys(self) -> dict[str, SecretStr]:
        keys: dict[str, SecretStr] = {}
        for name, provider in self._config.providers.items():
            if provider.api_key is None:
                continue
            secret = resolve_secret(provider.api_key, self._env, self._file_secrets)
            if secret is None:
                self._problems.append(f"providers.{name}.api_key: {_MISSING}")
            else:
                keys[name] = secret
        return keys

    def _client_keys(self, provider_values: set[str]) -> tuple[ClientKey, ...]:
        keys: list[ClientKey] = []
        seen: set[str] = set()
        for item in self._config.client_keys:
            label = f"client_keys.{item.name}.secret"
            secret = resolve_secret(item.secret, self._env, self._file_secrets)
            if secret is None:
                self._problems.append(f"{label}: {_MISSING}")
                continue
            value = secret.get_secret_value()
            if len(value) < MIN_CLIENT_KEY_LENGTH:
                self._problems.append(
                    f"{label}: must be at least {MIN_CLIENT_KEY_LENGTH} random characters"
                )
            elif value in provider_values:
                self._problems.append(f"{label}: must not be the same as a provider key")
            elif value in seen:
                self._problems.append(f"{label}: is the same as another client key")
            seen.add(value)
            self._client_secrets.append(secret)
            routes = None if item.routes is None else frozenset(item.routes)
            keys.append(
                ClientKey(
                    item.name,
                    item.team,
                    digest_key(value),
                    routes,
                    frozenset(item.agents),
                    item.max_concurrent_requests,
                )
            )
        return tuple(keys)

    def _tls_context(self) -> ssl.SSLContext | None:
        tls = self._config.server.tls
        if tls.cert_file is None or tls.key_file is None:
            return None
        cert = self._private_file(tls.cert_file, "server.tls.cert_file")
        key = self._private_file(tls.key_file, "server.tls.key_file")
        if cert is None or key is None:
            return None
        self._warn_if_shared(key, "server.tls.key_file")
        try:
            context = server_context(cert, key)
        except TlsError as exc:
            self._problems.append(f"server.tls: {exc}")
            return None
        self._certificate_sha256 = hashlib.sha256(cert.read_bytes()).hexdigest()
        return context

    def _store_paths(self) -> tuple[Path | None, Path | None]:
        paths = store_paths(self._config, self._base_dir)
        if paths is None:
            return None, None
        database, audit = paths
        if database == audit:
            self._problems.append("store.audit_path: must not be the same file as sqlite_path")
        # They hold cached answers and Passports, which can hold personal data.
        for label, path in (("store.sqlite_path", database), ("store.audit_path", audit)):
            if is_inside_repository(path):
                self._problems.append(f"{label}: must be outside any Git repository: {path}")
            elif path.is_dir():
                self._problems.append(f"{label}: is a directory: {path}")
            elif path.exists():
                self._warn_if_shared(path, label)
        return database, audit

    def _agents_dir(self) -> Path | None:
        directory = agents_dir_of(self._config, self._base_dir)
        if directory is None:
            return None
        # Checkpoints and approvals hold what the model and the tools said, unredacted.
        if is_inside_repository(directory):
            self._problems.append(
                f"store.agents_path: must be outside any Git repository: {directory}"
            )
        elif directory.exists() and not directory.is_dir():
            self._problems.append(f"store.agents_path: is not a directory: {directory}")
        elif directory.is_dir():
            self._warn_if_shared(directory, "store.agents_path")
        return directory

    def _telemetry(self) -> tuple[dict[str, SecretStr], ssl.SSLContext | None]:
        telemetry = self._config.telemetry
        if telemetry is None:
            return {}, None
        headers: dict[str, SecretStr] = {}
        for name, ref in telemetry.headers.items():
            secret = resolve_secret(ref, self._env, self._file_secrets)
            if secret is None:
                self._problems.append(f"telemetry.headers.{name}: {_MISSING}")
            else:
                headers[name] = secret
        if is_cleartext_remote(telemetry.traces_url):
            self._warnings.append(
                "telemetry: sends traces over unencrypted HTTP (allow_insecure_http)"
            )
        context = None
        if telemetry.ca_bundle is not None:
            try:
                context = ca_context(resolve_path(telemetry.ca_bundle, self._base_dir))
            except TlsError as exc:
                self._problems.append(f"telemetry.ca_bundle: {exc}")
        return headers, context

    def _check_providers(self) -> None:
        for name, provider in self._config.providers.items():
            if provider.base_url is not None and is_cleartext_remote(provider.base_url):
                self._warnings.append(
                    f"providers.{name}: sends requests over unencrypted HTTP (allow_insecure_http)"
                )
            if provider.ca_bundle is not None:
                try:
                    bundle = resolve_path(provider.ca_bundle, self._base_dir)
                    self._ca_contexts[name] = ca_context(bundle)
                except TlsError as exc:
                    self._problems.append(f"providers.{name}.ca_bundle: {exc}")


_MISSING = (
    "the referenced secret is missing, blank, or has spaces or unusual characters around or in it"
)
