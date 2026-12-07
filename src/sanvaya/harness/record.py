"""The Agent Passport of an agent run.

One revision describes one start or resume. Its model calls, tool calls, policy decisions and
approvals are the ones of that revision, and what the run knew and how far it got are as of its
end. Earlier revisions are kept. Replaying a run, which reads the checkpoints, covers all of it.
"""

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from keelgate.approvals import ApprovalRequest
from keelgate.context import ContextItem
from keelgate.loop import LoopState

from sanvaya.config.models import Config
from sanvaya.config.observability import PassportContent
from sanvaya.config.spending import BudgetConfig
from sanvaya.harness.recording import Recorder
from sanvaya.harness.runtime import AgentParts
from sanvaya.harness.verifier import NOT_CHECKED
from sanvaya.passport.content import NOT_RECORDED, record
from sanvaya.passport.models import (
    NA,
    Allowed,
    ApprovalDecision,
    AuditReference,
    BudgetApplied,
    ContextSource,
    ExposureApproval,
    Header,
    Knew,
    Limits,
    ModelCall,
    ModelIdentity,
    NotApplicable,
    Passport,
    ProviderAttempt,
    Recorded,
    Replay,
    Status,
    Stopped,
    TargetAllowed,
    Tokens,
    UsageSource,
)
from sanvaya.passport.recorder import MAX_FINISH_REASON_LENGTH, MAX_FINISH_REASONS, iso
from sanvaya.passport.seal import serialize
from sanvaya.redaction import Scrubber
from sanvaya.store import Caller, PassportRow

UNFINISHED = "unfinished"
MAX_DETAIL = 200
# A tool name or call id comes from the model, so it is cut and scrubbed before it is recorded.
MAX_NAME_LENGTH = 128
REPLAY_MEANS = (
    "A replay runs the recorded plans, verdicts and tool results through a fresh loop. No "
    "model is asked, no tool runs and no policy is checked. It shows that the loop gives the "
    "same result again. It does not show that a model would answer the same, or that policy "
    "would decide the same today."
)


@dataclass(frozen=True)
class Ending:
    """How a start or resume ended."""

    reason: str
    status: Status
    detail: str | None = None
    answer_sha256: str | None = None


@dataclass
class Facts:
    """Everything a revision's Passport is made of."""

    config: Config
    parts: AgentParts
    scrubber: Scrubber
    content: PassportContent
    caller: Caller
    run_id: str
    revision: int
    started: float
    trace_id: str
    as_of: datetime
    goal: Any
    budgets: tuple[BudgetConfig, ...]
    exposure: ExposureApproval | NotApplicable
    grant: dict[str, Any] | NotApplicable
    recorder: Recorder = field(default_factory=Recorder)
    state: LoopState | None = None
    approvals: list[ApprovalRequest] = field(default_factory=list)
    replay: tuple[bool, str] = (False, "the run has not ended")
    ended: float | None = None
    ending: Ending | None = None
    audit: AuditReference | NotApplicable = NA


@dataclass
class AgentDraft:
    """A revision that is being written. Its starting record is saved before any work."""

    caller: Caller
    facts: Facts

    def row(self, passport: Passport) -> PassportRow:
        return PassportRow(
            run_id=passport.header.run_id,
            revision=passport.header.revision,
            started_at=self.facts.started,
            team=self.caller.team,
            route=self.caller.route,
            status=passport.header.status,
            stop_reason=passport.stopped.reason,
            body=serialize(passport),
        )


def build(facts: Facts) -> Passport:
    config = facts.parts.config
    return Passport(
        passport_version="0",
        header=Header(
            run_id=facts.run_id,
            kind="agent_run",
            team=facts.caller.team or NA,
            key_name=facts.caller.key or NA,
            agent=config.name,
            parent_run_id=NA,
            started_at=iso(facts.started),
            ended_at=NA if facts.ended is None else iso(facts.ended),
            status="incomplete" if facts.ending is None else facts.ending.status,
            revision=facts.revision,
            audit=facts.audit,
        ),
        allowed=_allowed(facts),
        knew=_knew(facts),
        stopped=_stopped(facts),
        replay=_replay(facts),
    )


def _allowed(facts: Facts) -> Allowed:
    config = facts.config
    agent = facts.parts.config
    route = next(r for r in config.routes if r.model == agent.route)
    return Allowed(
        route=route.model,
        operation="agent_run",
        targets=[
            TargetAllowed(
                provider=target.provider,
                provider_type=config.providers[target.provider].type.value,
                model=target.model,
            )
            for target in route.targets
        ],
        limits=Limits(
            retries_per_target=route.retries,
            attempt_timeout_seconds=route.timeout_seconds,
            total_timeout_seconds=route.total_timeout_seconds,
            cache_ttl_seconds=NA,  # an agent's model calls are not cached
        ),
        budgets=[
            BudgetApplied(
                name=budget.name,
                scope_kind=budget.scope[0].value,
                scope_value=budget.scope[1],
                period=budget.period.value,
                limit_usd=str(budget.limit_usd),
                mode=budget.mode.value,
            )
            for budget in facts.budgets
        ],
        grant=facts.grant,
        tools=facts.parts.tools_allowed(),
        policy=facts.parts.policy_used(),
        execution_mode="paper",
        exposure=facts.exposure,
        guardrails=[],
    )


def _knew(facts: Facts) -> Knew:
    state = facts.state
    recorder = facts.recorder
    sent = {item for call in recorder.calls.made for item in call.sent_item_ids}
    items: dict[str, ContextItem] = dict(recorder.offered)
    for item in () if state is None else state.observations:
        items.setdefault(item.item_id, item)
    scrub = facts.scrubber.text
    sources = []
    for item_id, item in items.items():
        sources.append(_source(item, "offered", scrub))
        if item_id in sent:
            sources.append(_source(item, "sent", scrub))
    return Knew(
        as_of=facts.as_of.isoformat(),
        context_sources=sources,
        memory=[],
        transformations=[],
        model_calls=[
            ModelCall(
                role=call.role,
                attempt=attempt.number,
                provider=attempt.provider,
                model=attempt.model,
                messages_sha256=call.messages_sha256,
            )
            for call in recorder.calls.made
            for attempt in call.attempts
            if attempt.called
        ],
    )


def _source(item: ContextItem, use: Any, scrub: Callable[[str], str]) -> ContextSource:
    return ContextSource(
        origin=scrub(item.provenance.origin),
        trust=item.trust.value,
        published_at=NA if item.published_at is None else item.published_at.isoformat(),
        sha256=item.content_sha256,
        use=use,
    )


def _stopped(facts: Facts) -> Stopped:
    recorder = facts.recorder
    ending = facts.ending
    state = facts.state
    charges = [charge for call in recorder.calls.made for charge in call.charges]
    spends = [charge.spend for charge in charges if charge.spend is not None]
    usage: UsageSource = NA
    if spends:
        usage = "estimated" if any(s.estimated for s in spends) else "provider"
    costs = [spend.microusd for spend in spends]
    scrub = facts.scrubber.text
    finish = [
        scrub(call.finish_reason[:MAX_FINISH_REASON_LENGTH])
        for call in recorder.calls.made
        if call.finish_reason is not None
    ]
    return Stopped(
        reason=UNFINISHED if ending is None else ending.reason,
        detail=NA if ending is None or ending.detail is None else scrub(ending.detail[:MAX_DETAIL]),
        finish_reasons=finish[:MAX_FINISH_REASONS],
        attempts_made=sum(
            1 for call in recorder.calls.made for attempt in call.attempts if attempt.called
        ),
        iterations=NA if state is None else state.iteration,
        tokens=Tokens(
            input=sum(s.input_tokens for s in spends),
            cached_input=sum(s.cached_input_tokens for s in spends),
            output=sum(s.output_tokens for s in spends),
        ),
        cost_microusd="not priced" if None in costs else sum(c for c in costs if c is not None),
        usage_source=usage,
        planner=_identity(facts, "planner"),
        verifier=_identity(facts, "verifier"),
        verifier_verdicts=[
            f"{verdict.iteration}: {verdict.decision}"
            + (" (not checked)" if NOT_CHECKED in verdict.reasons else "")
            for verdict in (state.verdicts if state else ())
        ],
    )


def _identity(facts: Facts, role: str) -> ModelIdentity | NotApplicable:
    """The provider and model that answered the last call in a role, as this revision saw it."""
    for call in reversed(facts.recorder.calls.made):
        if call.role != role:
            continue
        for attempt in reversed(call.attempts):
            if attempt.called and attempt.outcome == "ok":
                return ModelIdentity(provider=attempt.provider, model=attempt.model)
    return NA


def _replay(facts: Facts) -> Replay:
    recorder = facts.recorder
    scrub = facts.scrubber.text
    ending = facts.ending
    outputs: list[Recorded] = [tool.output for tool in recorder.tools if tool.output is not None]
    if ending is not None and ending.answer_sha256 is not None:
        # The answer is not copied, as for a request. Its hash shows whether a copy is the same.
        outputs.append(
            Recorded(
                name="answer",
                sha256=ending.answer_sha256,
                recording="hash_only",
                content=NOT_RECORDED,
                truncated=False,
            )
        )
    replayable, reason = facts.replay
    return Replay(
        replayable=replayable,
        reason=reason,
        trace_id=facts.trace_id,
        inputs=[record("goal", facts.goal, facts.content, facts.scrubber)],
        outputs=outputs,
        attempts=[
            ProviderAttempt(
                number=a.number,
                provider=a.provider,
                model=a.model,
                outcome=a.outcome,
                status=NA if a.status is None else a.status,
                seconds=round(max(a.seconds, 0.0), 3),
                called=a.called,
            )
            for call in recorder.calls.made
            for a in call.attempts
        ],
        policy_decisions=[
            {
                "tool": scrub(tool.tool[:MAX_NAME_LENGTH]),
                "call_id": scrub(tool.call_id[:MAX_NAME_LENGTH]),
                "status": tool.status,
                "error_code": tool.error_code,
                "args_sha256": tool.args_sha256,
                **tool.policy,
            }
            for tool in recorder.tools
        ],
        approvals=[_decision(request) for request in facts.approvals],
        guardrail_results=[],
    )


def _decision(request: ApprovalRequest) -> ApprovalDecision:
    return ApprovalDecision(
        approval_id=request.request_id,
        tool=request.tool_name,
        approver=request.decided_by or NA,
        decided_at=NA if request.decided_at is None else request.decided_at.isoformat(),
        tier=request.tier.value,
        decision=request.status.value,
    )
