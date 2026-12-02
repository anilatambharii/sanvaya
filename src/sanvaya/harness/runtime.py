"""What an agent needs that does not change from run to run: its tools, policy and gate.

Each agent's tools are checked against what the agent is allowed to be granted before the server
starts, so a mistake in the settings shows up as a start-up error and not as a refusal in the
middle of a run.
"""

import os
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path

from keelgate.approvals import ApprovalQueue, SqliteApprovalStore
from keelgate.audit import AuditLog, SqliteAuditStore
from keelgate.capabilities import (
    GrantSigner,
    GrantVerifier,
    InMemoryRevocationList,
    SqliteBudgetLedger,
)
from keelgate.loop import ContextSource, SqliteCheckpointStore
from keelgate.policy import RegoEngine, pack_path
from keelgate.tools import SqliteIdempotencyStore, Tool, ToolGateway, ToolRegistry

from sanvaya.config.agents import AgentConfig
from sanvaya.config.files import resolve_path
from sanvaya.harness.loader import LoadError, load_entry
from sanvaya.passport.content import canonical, sha256_of
from sanvaya.passport.models import PolicyUsed, ToolAllowed

CHECKPOINTS = "checkpoints.sqlite"
APPROVALS = "approvals.sqlite"
IDEMPOTENCY = "idempotency.sqlite"
LEDGER = "tool_costs.sqlite"


@dataclass(frozen=True)
class AgentParts:
    """The code of an agent, loaded from its settings. No stores are opened to get these."""

    config: AgentConfig
    registry: ToolRegistry
    engine: RegoEngine
    sources: tuple[ContextSource, ...]

    def tools_allowed(self) -> list[ToolAllowed]:
        return [
            ToolAllowed(
                name=tool.name,
                side_effect=tool.spec.side_effect.value,
                schema_sha256=sha256_of(
                    canonical(tool.spec.input_schema or tool.spec.input_model.model_json_schema())
                ),
            )
            for tool in _tools_of(self.registry)
        ]

    def policy_used(self) -> list[PolicyUsed]:
        return [PolicyUsed(engine=self.engine.name, version=self.engine.policy_version)]


def load_agent(config: AgentConfig, base_dir: Path) -> AgentParts:
    """Load an agent's tools, policy and context sources, or raise ``LoadError``."""
    registry = load_entry(config.tools, base_dir)()
    if not isinstance(registry, ToolRegistry):
        raise LoadError(f"agent '{config.name}': {config.tools} did not return a ToolRegistry")
    if not len(registry):
        raise LoadError(f"agent '{config.name}': {config.tools} returned no tools")
    for tool in _tools_of(registry):
        if str(tool.spec.capability) not in config.capabilities:
            raise LoadError(
                f"agent '{config.name}': tool '{tool.name}' needs the capability "
                f"'{tool.spec.capability}', which the agent does not list"
            )
    sources: list[ContextSource] = []
    for spec in config.context_sources:
        source = load_entry(spec, base_dir)()
        if not callable(getattr(source, "retrieve", None)):
            raise LoadError(f"agent '{config.name}': {spec} did not return a context source")
        sources.append(source)
    return AgentParts(config, registry, _engine(config, base_dir), tuple(sources))


def _tools_of(registry: ToolRegistry) -> list[Tool]:
    return [tool for name in registry.names() if (tool := registry.get(name)) is not None]


def _engine(config: AgentConfig, base_dir: Path) -> RegoEngine:
    policy = config.policy
    directory = (
        pack_path("finance_basic") if policy.pack is None else resolve_path(policy.pack, base_dir)
    )
    try:
        return RegoEngine(directory, query=policy.query)
    except Exception as exc:  # a pack that does not compile fails here, at start-up
        raise LoadError(
            f"agent '{config.name}': the policy could not be loaded ({type(exc).__name__})"
        ) from exc


@dataclass(frozen=True)
class AgentRuntime:
    """An agent, with the gate that its tools are called through."""

    parts: AgentParts
    gateway: ToolGateway
    approvals: ApprovalQueue


class AgentState:
    """The files that let a run continue: checkpoints, approvals, tool results and the audit log.

    They hold what the model and the tools said, unredacted. They sit in a folder that only
    this user can open, outside any Git repository.
    """

    def __init__(self, directory: Path, audit_path: Path) -> None:
        directory.mkdir(mode=0o700, parents=True, exist_ok=True)
        for name in (CHECKPOINTS, APPROVALS, IDEMPOTENCY, LEDGER):
            _private(directory / name)
        self.checkpoints = SqliteCheckpointStore(directory / CHECKPOINTS)
        self.idempotency = SqliteIdempotencyStore(directory / IDEMPOTENCY)
        self.ledger = SqliteBudgetLedger(directory / LEDGER)
        self._approval_store = SqliteApprovalStore(directory / APPROVALS)
        # The same file as the server's own audit chain, so that one chain tells the story.
        self._audit_store = SqliteAuditStore(audit_path)
        self.audit = AuditLog(self._audit_store)
        # A new key for each start of the server. A grant lasts one start or resume of a run,
        # so none outlives the key that signed it.
        self.signer = GrantSigner.generate(key_id="sanvaya")
        self.revocations = InMemoryRevocationList()
        self.verifier = GrantVerifier(
            {self.signer.key_id: self.signer.public_key_pem()}, revocations=self.revocations
        )

    def approvals(self, ttl_seconds: int) -> ApprovalQueue:
        return ApprovalQueue(
            store=self._approval_store, audit=self.audit, default_ttl=timedelta(seconds=ttl_seconds)
        )

    def runtime(self, parts: AgentParts) -> "AgentRuntime":
        queue = self.approvals(parts.config.approval_ttl_seconds)
        gateway = ToolGateway(
            registry=parts.registry,
            verifier=self.verifier,
            engine=parts.engine,
            audit=self.audit,
            approvals=queue,
            ledger=self.ledger,
            idempotency=self.idempotency,
        )
        return AgentRuntime(parts, gateway, queue)

    def close(self) -> None:
        self.checkpoints.close()
        self.idempotency.close()
        self.ledger.close()
        self._approval_store.close()
        self.audit.close()


def _private(path: Path) -> None:
    """Create a file that only this user can read, where the system supports that."""
    os.close(os.open(path, os.O_CREAT | os.O_RDWR, 0o600))
