"""What would be reachable, in a form that an approval can be tied to."""

import hashlib
import json
import socket
from typing import Any

from sanvaya.config.base import StrictModel
from sanvaya.config.models import TlsMode
from sanvaya.config.network import is_loopback_host
from sanvaya.config.settings import Settings


def digest_of(value: Any) -> str:
    """A hash of settings that are too many to list, so that any change to them shows."""
    text = json.dumps(value, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode()).hexdigest()


class ExposedKey(StrictModel):
    name: str
    team: str
    routes: tuple[str, ...]  # every route the key can use, spelled out
    agents: tuple[str, ...]  # every agent the key can run
    max_concurrent_requests: int | None = None


class ExposedAgent(StrictModel):
    """What an agent can reach: its routes and what it may be granted."""

    name: str
    route: str
    verifier_route: str | None
    capabilities: tuple[str, ...]
    # Everything else about the agent: its tools, policy, grant, limits and context sources.
    config_sha256: str


class Surface(StrictModel):
    """Everything an approval covers. If any of it changes, the approval no longer applies."""

    machine: str
    host: str
    port: int
    tls_mode: str
    certificate_sha256: str | None
    client_keys: tuple[ExposedKey, ...]
    agents: tuple[ExposedAgent, ...]
    # Hashes of the settings that decide what a caller can do and where requests go: the
    # request size limit and tool state settings, each provider, each route, and the other settings.
    server_limits_sha256: str
    providers_sha256: str
    routes_sha256: str
    # The rest of the file: where the secrets come from (the file and each client key's reference,
    # not any value), the store, prices, budgets, Passport mode and telemetry.
    settings_sha256: str

    @property
    def fingerprint(self) -> str:
        canonical = json.dumps(self.model_dump(mode="json"), sort_keys=True, separators=(",", ":"))
        return hashlib.sha256(canonical.encode()).hexdigest()

    def changes_from(self, other: "Surface") -> tuple[str, ...]:
        """Name the parts that differ."""
        return tuple(
            name for name in type(self).model_fields if getattr(self, name) != getattr(other, name)
        )


def needs_approval(settings: Settings) -> bool:
    """True for any address beyond loopback, and for proxy mode: a proxy can publish a port."""
    server = settings.config.server
    return server.tls.mode is TlsMode.PROXY or not is_loopback_host(server.host)


def listen_address(host: str, port: int) -> str:
    return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"


def surface_of(settings: Settings) -> Surface:
    server = settings.config.server
    every_route = frozenset(route.model for route in settings.config.routes)
    keys = (
        ExposedKey(
            name=key.name,
            team=key.team,
            routes=tuple(sorted(every_route if key.routes is None else key.routes)),
            agents=tuple(sorted(key.agents)),
            max_concurrent_requests=key.max_concurrent,
        )
        for key in settings.client_keys
    )
    return Surface(
        machine=socket.gethostname(),
        host=server.host,
        port=server.port,
        tls_mode=server.tls.mode.value,
        certificate_sha256=settings.certificate_sha256,
        server_limits_sha256=digest_of(
            server.model_dump(mode="json", exclude={"host", "port", "tls"})
        ),
        providers_sha256=digest_of(
            {
                name: provider.model_dump(mode="json")
                for name, provider in settings.config.providers.items()
            }
        ),
        routes_sha256=digest_of(
            [route.model_dump(mode="json") for route in settings.config.routes]
        ),
        settings_sha256=digest_of(
            {
                "secrets_file": settings.config.secrets_file,
                # Where each key's secret is read from. The names are in the key list already.
                "client_key_references": sorted(
                    json.dumps(key.secret.model_dump(mode="json"), sort_keys=True)
                    for key in settings.config.client_keys
                ),
                **settings.config.model_dump(
                    mode="json", include={"store", "prices", "budgets", "telemetry", "passports"}
                ),
            }
        ),
        client_keys=tuple(sorted(keys, key=lambda key: key.name)),
        agents=tuple(
            sorted(
                (
                    ExposedAgent(
                        name=agent.name,
                        route=agent.route,
                        verifier_route=agent.verifier_route,
                        capabilities=tuple(sorted(agent.capabilities)),
                        config_sha256=digest_of(agent.model_dump(mode="json")),
                    )
                    for agent in settings.config.agents
                ),
                key=lambda agent: agent.name,
            )
        ),
    )
