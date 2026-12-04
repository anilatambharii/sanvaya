"""The configuration file, as typed models.

Unknown keys are refused. Validation messages never include the value that failed, because a
user may paste a key into the wrong field.
"""

from enum import StrEnum
from typing import Annotated, Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from sanvaya.config.agents import AgentConfig
from sanvaya.config.base import NO_TEAM, FilePath, ModelName, Name, SecretRef, StrictModel
from sanvaya.config.network import check_endpoint_url, is_cleartext_remote, is_loopback_host
from sanvaya.config.observability import PassportConfig, TelemetryConfig
from sanvaya.config.spending import (
    BudgetConfig,
    CacheConfig,
    PriceConfig,
    ScopeKind,
    StoreConfig,
)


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
    # How long a client may take to send the request line and headers, and then the body. A client
    # that is slower is cut off with a 408. This applies before any key is checked.
    header_timeout_seconds: Annotated[int, Field(ge=1, le=300)] = 20
    body_timeout_seconds: Annotated[int, Field(ge=1, le=3600)] = 120
    # Connections open at once. One more is refused with a 503 and closed.
    max_connections: Annotated[int, Field(ge=1, le=100_000)] = 1000
    # Connections open at once from one address. Not applied in proxy mode, where every
    # connection comes from the proxy.
    max_connections_per_address: Annotated[int, Field(ge=1, le=100_000)] = 100
    # How long a client may leave a full output buffer unread before it is disconnected.
    write_timeout_seconds: Annotated[int, Field(ge=1, le=3600)] = 60
    tls: TlsConfig = TlsConfig()
    tool_state: ToolStateConfig = ToolStateConfig()


class ClientKeyConfig(StrictModel):
    """A key that applications use to call this server. It is never a provider key."""

    name: Name
    team: Name
    secret: SecretRef
    routes: Annotated[tuple[ModelName, ...], Field(min_length=1)] | None = None
    # The agents this key may run. Unlike routes, none is allowed unless they are listed.
    agents: tuple[Name, ...] = ()
    # How many requests this key may have running at once. Unset means no limit.
    max_concurrent_requests: Annotated[int, Field(ge=1, le=100_000)] | None = None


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
    # With a store, Sanvaya asks a stream to report its token use. Turn this off for a server
    # that refuses 'stream_options'; each stream is then charged an estimate.
    stream_usage: bool = True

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
        if not compatible and not self.stream_usage:
            raise ValueError("stream_usage can only be turned off for 'openai_compatible'")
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
    cache: CacheConfig | None = None  # off unless set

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
    store: StoreConfig | None = None
    prices: tuple[PriceConfig, ...] = ()
    budgets: tuple[BudgetConfig, ...] = ()
    telemetry: TelemetryConfig | None = None
    passports: PassportConfig | None = None
    agents: tuple[AgentConfig, ...] = ()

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
        self._agents_resolve(set(routes))
        references = [p.api_key for p in self.providers.values() if p.api_key is not None]
        references += [key.secret for key in self.client_keys]
        if self.telemetry is not None:
            references += self.telemetry.headers.values()
        if self.secrets_file is None and any(ref.file_key for ref in references):
            raise ValueError("a 'file_key' reference needs secrets_file to be set")
        return self

    def _agents_resolve(self, routes: set[str]) -> None:
        agents = [agent.name for agent in self.agents]
        if len(set(agents)) != len(agents):
            raise ValueError("agent names must be unique")
        if self.agents and self.store is None:
            raise ValueError("agents need 'store' to be set, because each run has a Passport")
        for agent in self.agents:
            if agent.route not in routes or agent.verifier_route not in routes | {None}:
                raise ValueError(f"agent '{agent.name}' names a route that is not defined")
        for key in self.client_keys:
            if set(key.agents) - set(agents):
                raise ValueError(f"client key '{key.name}' names an agent that is not defined")
            if key.team == NO_TEAM:
                raise ValueError(f"'{NO_TEAM}' is reserved and cannot be a team name")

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

    @model_validator(mode="after")
    def _spending_is_complete(self) -> Self:
        needs_store = self.prices or self.budgets or self.passports is not None
        if (needs_store or any(r.cache for r in self.routes)) and self.store is None:
            raise ValueError("prices, budgets, passports and route caches need 'store' to be set")
        priced = {(price.provider, price.model) for price in self.prices}
        if len(priced) != len(self.prices):
            raise ValueError("a provider model has two prices")
        if any(price.provider not in self.providers for price in self.prices):
            raise ValueError("a price names a provider that is not defined")
        if len({budget.name for budget in self.budgets}) != len(self.budgets):
            raise ValueError("budget names must be unique")
        for budget in self.budgets:
            routes = self._routes_under(budget)
            if routes is None:
                kind = budget.scope[0].value
                raise ValueError(f"budget '{budget.name}' names a {kind} that is not defined")
            # Without a price, spending cannot be counted, so a limit would not hold.
            for route in routes:
                for target in route.targets:
                    if (target.provider, target.model) not in priced:
                        raise ValueError(
                            f"budget '{budget.name}' covers route '{route.model}', so "
                            f"'{target.provider}/{target.model}' needs a price "
                            "(use 0 for a model that costs nothing)"
                        )
        return self

    def _routes_under(self, budget: BudgetConfig) -> list[RouteConfig] | None:
        """The routes whose spending a budget can count, or ``None`` if its scope is unknown."""
        kind, value = budget.scope
        if kind is ScopeKind.ROUTE:
            return [route for route in self.routes if route.model == value] or None
        keys = [
            key
            for key in self.client_keys
            if (key.name if kind is ScopeKind.KEY else key.team) == value
        ]
        if not keys:
            return None
        return [
            route
            for route in self.routes
            if any(key.routes is None or route.model in key.routes for key in keys)
        ]
