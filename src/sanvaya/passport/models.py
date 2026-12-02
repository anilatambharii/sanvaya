"""The Agent Passport, version 0: one record of one request or agent run.

The four main sections answer four questions: what was it allowed to do, what did it know, why
did it stop, and can it be replayed. Every field is always present. One with nothing to report
holds an empty list or the words "not applicable".

Some fields are reserved for features that are not built. They are part of version 0 so that
later work does not need a new shape, and each says so below.
"""

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

NotApplicable = Literal["not applicable"]
NA: NotApplicable = "not applicable"

# "paused" is an agent run that stopped and can be resumed, for example to wait for a person.
Kind = Literal["request", "agent_run"]
Status = Literal["incomplete", "completed", "failed", "paused"]
Use = Literal["offered", "sent"]
# "not_kept" means the original was too large or too deeply nested to keep a copy.
Recording = Literal["redacted", "hash_only", "not_kept"]
UsageSource = Literal["provider", "estimated", "not applicable"]


class _Part(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", hide_input_in_errors=True)


class AuditReference(_Part):
    """Where the hash of this Passport is in the audit chain."""

    tenant: str
    seq: int
    hash: str


class Header(_Part):
    run_id: str
    kind: Kind
    team: str | NotApplicable
    key_name: str | NotApplicable
    agent: str | NotApplicable
    parent_run_id: str | NotApplicable  # reserved for linked runs
    started_at: str
    ended_at: str | NotApplicable
    status: Status
    revision: int
    audit: AuditReference | NotApplicable


# ---------------------------------------------------------------- what was it allowed to do


class TargetAllowed(_Part):
    provider: str
    provider_type: str
    model: str


class Limits(_Part):
    retries_per_target: int
    attempt_timeout_seconds: float
    total_timeout_seconds: float
    cache_ttl_seconds: int | NotApplicable


class BudgetApplied(_Part):
    name: str
    scope_kind: str
    scope_value: str
    period: str
    limit_usd: str  # a decimal number, as text so that no precision is lost
    mode: str


class ToolAllowed(_Part):
    name: str
    side_effect: str
    schema_sha256: str


class PolicyUsed(_Part):
    engine: str
    version: str


class ExposureApproval(_Part):
    """The approval under which the server could be reached from beyond its machine."""

    approval_id: str
    method: str
    approved_by: str
    approved_at: str
    expires_at: str


class GuardrailConfigured(_Part):  # reserved: no guardrail checks are built
    name: str
    version: str
    location: str


class Allowed(_Part):
    route: str
    operation: str
    targets: list[TargetAllowed]
    limits: Limits
    budgets: list[BudgetApplied]
    grant: dict[str, Any] | NotApplicable  # the claims of an agent run's grant, never its token
    tools: list[ToolAllowed]
    policy: list[PolicyUsed]
    execution_mode: str | NotApplicable  # "paper" for an agent run
    exposure: ExposureApproval | NotApplicable
    guardrails: list[GuardrailConfigured]


# ---------------------------------------------------------------- what did it know


class ContextSource(_Part):
    origin: str
    trust: str
    published_at: str | NotApplicable
    sha256: str
    use: Use


class MemoryItem(_Part):  # reserved: no managed memory is built
    record_id: str
    version: str
    scope: str
    tier: str
    use: Use


class Transformation(_Part):  # reserved: nothing optimises model input or choice
    name: str
    version: str
    before_sha256: str
    after_sha256: str
    approved_by: str


class ModelCall(_Part):
    role: str  # "request" for a gateway request, "planner" or "verifier" for an agent run
    attempt: int
    provider: str
    model: str
    # Of the messages, or the embedding input, as the client sent them. An adapter may
    # translate them into another format before they leave.
    messages_sha256: str


class Knew(_Part):
    as_of: str | NotApplicable
    context_sources: list[ContextSource]
    memory: list[MemoryItem]
    transformations: list[Transformation]
    model_calls: list[ModelCall]


# ---------------------------------------------------------------- why did it stop


class Tokens(_Part):
    """Summed over every attempt that was charged."""

    input: int
    cached_input: int
    output: int


class ModelIdentity(_Part):
    provider: str
    model: str


class Stopped(_Part):
    reason: str
    detail: str | NotApplicable
    finish_reasons: list[str]
    attempts_made: int
    iterations: int | NotApplicable
    tokens: Tokens
    # Millionths of a US dollar, from the operator's prices, over every charged attempt.
    cost_microusd: int | Literal["not priced"]
    usage_source: UsageSource
    planner: ModelIdentity | NotApplicable
    verifier: ModelIdentity | NotApplicable
    verifier_verdicts: list[str]


# ---------------------------------------------------------------- can it be replayed


class Recorded(_Part):
    """Something that went in or came out. The hash is of the original."""

    name: str
    sha256: str | NotApplicable  # not applicable if it could not be hashed
    recording: Recording
    content: Any  # the redacted copy, or "not recorded"
    # True if the copy that a replay uses was cut short. The hash is of the whole original.
    truncated: bool


class ProviderAttempt(_Part):
    number: int
    provider: str
    model: str
    outcome: str
    status: int | NotApplicable
    seconds: float
    called: bool


class ApprovalDecision(_Part):
    approval_id: str
    tool: str
    approver: str
    decided_at: str
    tier: str
    decision: str


class GuardrailResult(_Part):  # reserved: no guardrail checks are built
    name: str
    version: str
    location: str
    action: str


class Replay(_Part):
    replayable: bool
    reason: str
    trace_id: str | NotApplicable
    inputs: list[Recorded]
    outputs: list[Recorded]
    attempts: list[ProviderAttempt]
    policy_decisions: list[dict[str, Any]]
    approvals: list[ApprovalDecision]
    guardrail_results: list[GuardrailResult]


class Passport(_Part):
    passport_version: Literal["0"]
    header: Header
    allowed: Allowed
    knew: Knew
    stopped: Stopped
    replay: Replay
