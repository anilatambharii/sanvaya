"""What would be reachable, in a form that an approval can be tied to."""

import hashlib
import json
import socket

from sanvaya.config.base import StrictModel
from sanvaya.config.models import TlsMode
from sanvaya.config.network import is_loopback_host
from sanvaya.config.settings import Settings


class ExposedKey(StrictModel):
    name: str
    team: str
    routes: tuple[str, ...]  # every route the key can use, spelled out
    agents: tuple[str, ...]  # every agent the key can run


class ExposedAgent(StrictModel):
    """What an agent can reach: its routes and what it may be granted."""

    name: str
    route: str
    verifier_route: str | None
    capabilities: tuple[str, ...]


class Surface(StrictModel):
    """Everything an approval covers. If any of it changes, the approval no longer applies."""

    machine: str
    host: str
    port: int
    tls_mode: str
    certificate_sha256: str | None
    client_keys: tuple[ExposedKey, ...]
    agents: tuple[ExposedAgent, ...]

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
        )
        for key in settings.client_keys
    )
    return Surface(
        machine=socket.gethostname(),
        host=server.host,
        port=server.port,
        tls_mode=server.tls.mode.value,
        certificate_sha256=settings.certificate_sha256,
        client_keys=tuple(sorted(keys, key=lambda key: key.name)),
        agents=tuple(
            sorted(
                (
                    ExposedAgent(
                        name=agent.name,
                        route=agent.route,
                        verifier_route=agent.verifier_route,
                        capabilities=tuple(sorted(agent.capabilities)),
                    )
                    for agent in settings.config.agents
                ),
                key=lambda agent: agent.name,
            )
        ),
    )
