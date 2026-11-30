"""The configuration file, as typed models.

Unknown keys are refused. Validation messages never include the value that failed, because a
user may paste a key into the wrong field.
"""

from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from sanvaya.config.network import check_endpoint_url, is_cleartext_remote, is_loopback_host

Name = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_.:-]{0,127}$")]
ModelName = Annotated[str, Field(min_length=1, max_length=256, pattern=r"^\S+$")]
FilePath = Annotated[str, Field(min_length=1)]


class StrictModel(BaseModel):
    """Base model: immutable, no unknown keys, no input echoed in errors."""

    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class SecretRef(StrictModel):
    """Where to read a secret from. The configuration file never holds the secret itself."""

    env: Annotated[str, Field(pattern=r"^[A-Z_][A-Z0-9_]{0,127}$")] | None = None
    file_key: Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}$")] | None = None

    @model_validator(mode="before")
    @classmethod
    def _must_be_a_mapping(cls, value: Any) -> Any:
        if isinstance(value, str):
            raise ValueError(  # noqa: TRY004 - Pydantic only reports ValueError
                "must be a reference such as {env: NAME}; never write a key in this file"
            )
        return value

    @model_validator(mode="after")
    def _exactly_one_source(self) -> Self:
        if (self.env is None) == (self.file_key is None):
            raise ValueError("set exactly one of 'env' or 'file_key'")
        return self


class TlsMode(StrEnum):
    OFF = "off"
    BUILTIN = "builtin"
    PROXY = "proxy"


class TlsConfig(StrictModel):
    mode: TlsMode = TlsMode.OFF
    cert_file: FilePath | None = None
    key_file: FilePath | None = None

    @field_validator("mode", mode="before")
    @classmethod
    def _yaml_off_is_a_boolean(cls, value: Any) -> Any:
        return TlsMode.OFF if value is False else value  # YAML 1.1 reads a bare `off` as False

    @model_validator(mode="after")
    def _files_match_mode(self) -> Self:
        has_files = self.cert_file is not None, self.key_file is not None
        if self.mode is TlsMode.BUILTIN and not all(has_files):
            raise ValueError("mode 'builtin' needs both cert_file and key_file")
        if self.mode is not TlsMode.BUILTIN and any(has_files):
            raise ValueError("cert_file and key_file are only used with mode 'builtin'")
        return self


class ToolStateConfig(StrictModel):
    """Limits on the model data kept in memory so that Claude and Gemini tool use works."""

    ttl_seconds: Annotated[int, Field(ge=60, le=24 * 60 * 60)] = 60 * 60
    max_bytes_per_team: Annotated[int, Field(ge=1024 * 1024, le=1024 * 1024 * 1024)] = (
        16 * 1024 * 1024
    )


class ServerConfig(StrictModel):
    host: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]+$")] = "127.0.0.1"
    port: Annotated[int, Field(ge=1, le=65535)] = 8080
    max_request_bytes: Annotated[int, Field(ge=1024, le=100 * 1024 * 1024)] = 10 * 1024 * 1024
    tls: TlsConfig = TlsConfig()
    tool_state: ToolStateConfig = ToolStateConfig()


class ClientKeyConfig(StrictModel):
    """A key that applications use to call this server. It is never a provider key."""

    name: Name
    team: Name
    secret: SecretRef
    routes: Annotated[tuple[ModelName, ...], Field(min_length=1)] | None = None


class ProviderType(StrEnum):
    OPENAI = "openai"
    ANTHROPIC = "anthropic"
    GEMINI = "gemini"
    OPENAI_COMPATIBLE = "openai_compatible"


class ProviderConfig(StrictModel):
    type: ProviderType
    base_url: str | None = None
    api_key: SecretRef | None = None
    allow_insecure_http: bool = False
    ca_bundle: FilePath | None = None
    # Claude needs an output limit on every request. This one applies when a client sends none.
    default_max_tokens: Annotated[int, Field(ge=1)] | None = None

    @field_validator("base_url")
    @classmethod
    def _safe_url(cls, value: str | None) -> str | None:
        if value is not None:
            check_endpoint_url(value)
        return value

    @model_validator(mode="after")
    def _rules_for_type(self) -> Self:
        compatible = self.type is ProviderType.OPENAI_COMPATIBLE
        if self.default_max_tokens is not None and self.type is not ProviderType.ANTHROPIC:
            raise ValueError("default_max_tokens is only used by type 'anthropic'")
        if compatible and self.base_url is None:
            raise ValueError("type 'openai_compatible' needs a base_url")
        if not compatible and self.api_key is None:
            raise ValueError(f"type '{self.type.value}' needs an api_key reference")
        if not compatible and self.allow_insecure_http:
            raise ValueError("allow_insecure_http is only allowed for 'openai_compatible'")
        if (
            self.base_url is not None
            and is_cleartext_remote(self.base_url)
            and not self.allow_insecure_http
        ):
            raise ValueError(
                "base_url must use https://, unless the host is loopback or a trusted "
                "'openai_compatible' server sets allow_insecure_http: true"
            )
        return self


class TargetConfig(StrictModel):
    provider: Name
    model: ModelName


class RouteConfig(StrictModel):
    """A model name that clients can ask for, and the provider models behind it.

    The targets are tried in order. Listing more than one turns on fallback.
    """

    model: ModelName
    targets: Annotated[tuple[TargetConfig, ...], Field(min_length=1)]
    # A retry or a fallback can be billed twice: a provider may have done the work already.
    retries: Annotated[int, Field(ge=0, le=5)] = 1
    timeout_seconds: Annotated[float, Field(gt=0, le=3600)] = 600
    total_timeout_seconds: Annotated[float, Field(gt=0, le=7200)] = 900

    @model_validator(mode="after")
    def _targets_differ(self) -> Self:
        if len(set(self.targets)) != len(self.targets):
            raise ValueError("a route lists the same target twice; use 'retries' instead")
        return self


class Config(StrictModel):
    version: Literal[0]
    server: ServerConfig = ServerConfig()
    secrets_file: FilePath | None = None
    client_keys: tuple[ClientKeyConfig, ...] = ()
    providers: Annotated[dict[Name, ProviderConfig], Field(min_length=1)]
    routes: Annotated[tuple[RouteConfig, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def _references_resolve(self) -> Self:
        routes = [route.model for route in self.routes]
        if len(set(routes)) != len(routes):
            raise ValueError("route model names must be unique")
        names = [key.name for key in self.client_keys]
        if len(set(names)) != len(names):
            raise ValueError("client key names must be unique")
        for route in self.routes:
            if any(target.provider not in self.providers for target in route.targets):
                raise ValueError(f"route '{route.model}' names a provider that is not defined")
        for key in self.client_keys:
            if set(key.routes or ()) - set(routes):
                raise ValueError(f"client key '{key.name}' names a route that is not defined")
        references = [p.api_key for p in self.providers.values() if p.api_key is not None]
        references += [key.secret for key in self.client_keys]
        if self.secrets_file is None and any(ref.file_key for ref in references):
            raise ValueError("a 'file_key' reference needs secrets_file to be set")
        return self

    @model_validator(mode="after")
    def _exposure_is_protected(self) -> Self:
        """Refuse to start in any setup where others could reach the server unprotected."""
        local = is_loopback_host(self.server.host)
        mode = self.server.tls.mode
        if not local and not self.client_keys:
            raise ValueError("listening beyond loopback needs at least one client key")
        if not local and mode is TlsMode.OFF:
            raise ValueError("listening beyond loopback needs server.tls.mode 'builtin' or 'proxy'")
        if mode is TlsMode.PROXY and not self.client_keys:
            raise ValueError("server.tls.mode 'proxy' needs at least one client key")
        return self
