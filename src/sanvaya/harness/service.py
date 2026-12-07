"""Start, resume and report on agent runs.

A run belongs to a team. Another team's run looks the same as one that does not exist. The call
that starts or resumes a run waits for it, but the run does not stop if the caller goes away:
it stops where Keelgate's loop stops it, and can be resumed.
"""

import asyncio
import json
import logging
import uuid
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any

from keelgate.capabilities import CapabilityGrant, issue_grant
from keelgate.loop import (
    ActionStatus,
    LLMPlanner,
    LLMVerifier,
    Loop,
    LoopResult,
    LoopState,
    NotReplayableError,
    Recording,
    StopConditions,
    StopReason,
    Verifier,
)
from keelgate.policy import PolicyContext

from sanvaya.background import Writes
from sanvaya.budgets import Meter
from sanvaya.config.agents import AgentConfig
from sanvaya.config.base import NO_TEAM
from sanvaya.config.settings import ClientKey, Settings
from sanvaya.harness.llm import RoutedLLM
from sanvaya.harness.record import REPLAY_MEANS, AgentDraft, Ending, Facts, build
from sanvaya.harness.recording import Recorder, RecordingGateway, RecordingSource
from sanvaya.harness.runtime import AgentRuntime, AgentState, load_agent
from sanvaya.harness.verifier import AnswerOnly
from sanvaya.passport import NA, Passports
from sanvaya.passport.content import digest
from sanvaya.passport.models import ExposureApproval, NotApplicable, Status
from sanvaya.redaction import Scrubber
from sanvaya.request_error import RequestError
from sanvaya.store import Caller, PassportRow
from sanvaya.telemetry import Tracing

if TYPE_CHECKING:
    from sanvaya.gateway.inference import Inference

logger = logging.getLogger(__name__)

MAX_GOAL_CHARACTERS = 20_000
MAX_DETAIL = 200
# Where a run waits for something that is not a failure. A person can resume it later.
_PAUSED = frozenset(
    {
        StopReason.APPROVAL_PENDING,
        StopReason.OUTCOME_UNKNOWN,
        StopReason.TOKEN_BUDGET,
        StopReason.DOLLAR_BUDGET,
        StopReason.MAX_ITERATIONS,
        StopReason.TIMEOUT,
        StopReason.COST_UNKNOWN,
    }
)


CLOSED_ACTION = "agent.action.closed"
CLOSED_BY = "sanvaya"
# The error code with which Keelgate's loop closes an action that a person rejected or let
# expire. It does this itself, without calling the tool gate.
_NOT_GRANTED = "approval_not_granted"


def _closed_in(history: list[LoopState]) -> dict[str, tuple[str, str]]:
    """Every action that the loop closed after a decision: action id to (tool, approval id).

    It is read from the saved checkpoints, so it says what the loop did, not what an approval
    says now. An approval can be rejected, or expire, after the loop last looked at it.
    """
    closed: dict[str, tuple[str, str]] = {}
    for state in history:
        for action in state.actions:
            if (
                action.status is ActionStatus.DENIED
                and action.approval_id
                and action.outcome is not None
                and action.outcome.error_code == _NOT_GRANTED
            ):
                closed[action.action_id] = (action.tool, action.approval_id)
    return closed


def tenant_of(key: ClientKey | None) -> str:
    """The name that Keelgate keeps a team's runs, approvals and audit records under."""
    return NO_TEAM if key is None else key.team


def status_of(reason: StopReason | None) -> Status:
    if reason is StopReason.GOAL_REACHED:
        return "completed"
    return "paused" if reason in _PAUSED else "failed"


@dataclass(frozen=True)
class RunView:
    """What a caller is told about a run."""

    run_id: str
    agent: str
    status: str
    stop_reason: str | None
    resumable: bool
    final_answer: str | None
    iteration: int
    revision: int
    trace_id: str
    approval: dict[str, Any] | None

    def to_json(self) -> dict[str, Any]:
        return {
            "id": self.run_id,
            "object": "agent_run",
            "agent": self.agent,
            "status": self.status,
            "stop_reason": self.stop_reason,
            "resumable": self.resumable,
            "final_answer": self.final_answer,
            "iteration": self.iteration,
            "revision": self.revision,
            "trace_id": self.trace_id,
            "approval": self.approval,
        }


def _not_found(what: str, code: str) -> RequestError:
    return RequestError(404, f"No such {what} for this key.", code=code)


class AgentRuns:
    def __init__(
        self,
        *,
        settings: Settings,
        runtimes: Mapping[str, AgentRuntime],
        state: AgentState,
        inference: "Inference",
        passports: Passports,
        tracing: Tracing,
        scrubber: Scrubber,
        meter: Meter,
        exposure: Callable[[], ExposureApproval | NotApplicable],
    ) -> None:
        self._config = settings.config
        self._runtimes = runtimes
        self._state = state
        self._inference = inference
        self._passports = passports
        self._tracing = tracing
        self._scrubber = scrubber
        self._meter = meter
        self._exposure = exposure
        self._writes = Writes()
        self._busy: set[tuple[str, str]] = set()

    @classmethod
    def from_settings(
        cls,
        settings: Settings,
        *,
        inference: "Inference",
        passports: Passports,
        tracing: Tracing,
        scrubber: Scrubber,
        meter: Meter,
        exposure: Callable[[], ExposureApproval | NotApplicable],
    ) -> "AgentRuns":
        """Load every agent and open the files that runs continue from."""
        if settings.agents_dir is None or settings.audit_path is None:
            raise ValueError("agent runs need a store")
        state = AgentState(settings.agents_dir, settings.audit_path)
        try:
            runtimes = {
                agent.name: state.runtime(load_agent(agent, settings.base_dir))
                for agent in settings.config.agents
            }
        except BaseException:
            state.close()
            raise
        return cls(
            settings=settings,
            runtimes=runtimes,
            state=state,
            inference=inference,
            passports=passports,
            tracing=tracing,
            scrubber=scrubber,
            meter=meter,
            exposure=exposure,
        )

    # ------------------------------------------------------------------------- the API

    async def start(
        self, agent: str, goal: object, as_of: object, key: ClientKey | None
    ) -> RunView:
        runtime = self._runtime(agent, key)
        text = self._goal(goal)
        moment = _as_of(as_of)
        run_id = uuid.uuid4().hex
        tenant = tenant_of(key)
        return await self._exclusive(
            tenant,
            run_id,
            lambda: self._drive(
                runtime, tenant, key, run_id, goal=text, as_of=moment, trace_id=uuid.uuid4().hex
            ),
        )

    async def resume(self, run_id: str, key: ClientKey | None) -> RunView:
        tenant = tenant_of(key)
        state = await self._load(tenant, run_id, key)
        if state.finished:
            raise RequestError(
                409, "This run has ended and cannot be resumed.", code="run_finished"
            )
        runtime = self._runtime(state.agent_id, key)
        return await self._exclusive(
            tenant,
            run_id,
            lambda: self._drive(
                runtime,
                tenant,
                key,
                run_id,
                goal=state.goal,
                as_of=state.as_of,
                trace_id=state.trace_id,
            ),
        )

    async def view(self, run_id: str, key: ClientKey | None) -> RunView:
        tenant = tenant_of(key)
        state = await self._load(tenant, run_id, key)
        revision = await self._revision(run_id)
        busy = (tenant, run_id) in self._busy
        return await self._view(tenant, state, revision, running=busy)

    async def passport(self, run_id: str, key: ClientKey | None) -> PassportRow:
        await self._load(tenant_of(key), run_id, key)
        row = await asyncio.to_thread(self._passports.store.passport_get, run_id)
        if row is None:
            raise _not_found("run", "run_not_found")
        return row

    async def drain(self) -> None:
        await self._writes.drain()

    def close(self) -> None:
        self._state.close()

    # ------------------------------------------------------------------------ internals

    def _goal(self, value: object) -> str:
        if not isinstance(value, str) or not value.strip() or len(value) > MAX_GOAL_CHARACTERS:
            raise RequestError(
                400,
                f"'goal' must be text of 1 to {MAX_GOAL_CHARACTERS} characters.",
                code="invalid_request",
            )
        # A run's checkpoints and approval requests keep the goal as it is. A key must not get in.
        if self._scrubber.holds_key(value):
            raise RequestError(
                400, "'goal' seems to contain a key. Leave keys out of it.", code="invalid_request"
            )
        return value

    def _runtime(self, agent: str, key: ClientKey | None) -> AgentRuntime:
        runtime = self._runtimes.get(agent)
        # An agent that a key may not run looks the same as one that does not exist.
        if runtime is None or (key is not None and not _may_run(key, agent, runtime)):
            raise _not_found("agent", "agent_not_found")
        return runtime

    async def _load(self, tenant: str, run_id: str, key: ClientKey | None) -> LoopState:
        state = await asyncio.to_thread(self._state.checkpoints.load, tenant, run_id)
        if state is None or (key is not None and state.agent_id not in key.agents):
            raise _not_found("run", "run_not_found")
        return state

    async def _revision(self, run_id: str) -> int:
        row = await asyncio.to_thread(self._passports.store.passport_get, run_id)
        return 0 if row is None else row.revision

    async def _exclusive(
        self, tenant: str, run_id: str, work: Callable[[], Awaitable[RunView]]
    ) -> RunView:
        token = (tenant, run_id)
        if token in self._busy:
            raise RequestError(409, "This run is being worked on now.", code="run_busy")
        self._busy.add(token)

        async def guarded() -> RunView:
            try:
                return await work()
            finally:
                self._busy.discard(token)

        task = self._writes.start(guarded())
        task.add_done_callback(_note_failure)
        # Shielded: a caller that goes away does not stop a run halfway through a tool.
        return await asyncio.shield(task)

    async def _drive(
        self,
        runtime: AgentRuntime,
        tenant: str,
        key: ClientKey | None,
        run_id: str,
        *,
        goal: str,
        as_of: datetime,
        trace_id: str,
    ) -> RunView:
        agent = runtime.parts.config
        caller = Caller(
            None if key is None else key.name, None if key is None else key.team, agent.route
        )
        previous = await asyncio.to_thread(self._state.checkpoints.load, tenant, run_id)
        first = previous is None
        revision = 1 if first else await self._revision(run_id) + 1
        # The tool cost limit is for the whole run. A new grant gets what the earlier ones left.
        spent = 0.0 if first else await asyncio.to_thread(self._tool_cost, run_id)
        signed = issue_grant(
            self._state.signer,
            agent_id=agent.name,
            tenant_id=tenant,
            capabilities=agent.capabilities,
            max_cost=max(0.0, agent.grant.max_cost - spent),
            ttl=timedelta(seconds=agent.grant.ttl_seconds),
        )
        facts = Facts(
            config=self._config,
            parts=runtime.parts,
            scrubber=self._scrubber,
            content=self._passports.content,
            caller=caller,
            run_id=run_id,
            revision=revision,
            started=self._passports.now(),
            trace_id=trace_id,
            as_of=as_of,
            goal=goal,
            budgets=tuple(self._meter.budgets_for(caller)),
            exposure=NA,
            grant=_claims(signed.grant, run_max_cost=agent.grant.max_cost, spent_before=spent),
        )
        # A request that a person decided is settled by the loop itself on a resume, without
        # another call to the tool gate. So the ones it was waiting for are noted here.
        for action in () if previous is None else previous.actions:
            facts.recorder.note_approval(action.approval_id)
        draft = AgentDraft(caller, facts)

        def start_record(exposure: ExposureApproval | NotApplicable) -> AgentDraft:
            facts.exposure = exposure
            self._passports.store.passport_start(draft.row(build(facts)))
            return draft

        # Before any work: if the record cannot be written, nothing is done.
        await self._passports.begin(start_record)
        loop = self._loop(runtime, facts, signed.token, key)
        stop = _stop(agent)
        try:
            if first:
                result = await loop.run(
                    goal=goal,
                    tenant_id=tenant,
                    agent_id=agent.name,
                    as_of=as_of,
                    run_id=run_id,
                    trace_id=trace_id,
                    stop=stop,
                )
            else:
                result = await loop.resume(tenant, run_id, stop=stop)
        except BaseException as error:
            facts.ending = Ending("internal_error", "failed", type(error).__name__)
            # The loop may have closed an action before it failed.
            await self._record_closed(runtime, tenant, facts)
            await self._end(runtime, tenant, facts, draft, None)
            raise
        facts.ending = _ending(result, facts.recorder)
        await self._record_closed(runtime, tenant, facts)
        await self._end(runtime, tenant, facts, draft, result.state)
        return await self._view(tenant, result.state, revision, running=False)

    async def _record_closed(self, runtime: AgentRuntime, tenant: str, facts: Facts) -> None:
        """Write to the audit chain each action that a person's decision closed without a run.

        The loop closes such an action itself on a resume, and the tool gate is not called, so
        nothing else records it. Each start or resume writes the ones that are not in the chain
        yet, so one that a failure left out is written by the next. It must not stop a run's
        answer from being given.
        """
        try:
            await asyncio.to_thread(self._write_closed, runtime, tenant, facts)
        except Exception:
            logger.exception("a closed action could not be written to the audit chain")

    def _write_closed(self, runtime: AgentRuntime, tenant: str, facts: Facts) -> None:
        closed = _closed_in(self._state.checkpoints.history(tenant, facts.run_id))
        if not closed:
            return
        written = {
            record.payload.get("action_id")
            for record in self._state.audit.records(tenant)
            if record.event_type == CLOSED_ACTION
            and isinstance(record.payload, dict)
            and record.payload.get("run_id") == facts.run_id
        }
        for action_id, (tool, approval_id) in closed.items():
            if action_id in written:
                continue
            request = runtime.approvals.get(tenant, approval_id)
            self._state.audit.append(
                tenant_id=tenant,
                event_type=CLOSED_ACTION,
                actor=CLOSED_BY,
                payload={
                    "run_id": facts.run_id,
                    "trace_id": facts.trace_id,
                    "revision": facts.revision,
                    "action_id": action_id,
                    "tool": tool,
                    "approval_id": approval_id,
                    "decision": request.status.value,
                    "result": "the action was closed without running",
                },
            )

    def _tool_cost(self, run_id: str) -> float:
        """What the tools of this run cost under the grants of its earlier starts and resumes."""
        total = 0.0
        revision = 1
        while (row := self._passports.store.passport_get(run_id, revision)) is not None:
            try:
                grant = json.loads(row.body).get("allowed", {}).get("grant")
            except (ValueError, AttributeError):
                logger.exception("revision %d of run %s cannot be read", revision, run_id)
                raise RequestError(
                    500,
                    "An earlier record of this run cannot be read, so what its tools cost is "
                    "not known. Nothing was run.",
                    code="run_record_unreadable",
                ) from None
            if isinstance(grant, dict) and isinstance(grant.get("grant_id"), str):
                total += self._state.ledger.spent(grant["grant_id"])
            revision += 1
        return total

    def _loop(self, runtime: AgentRuntime, facts: Facts, token: str, key: ClientKey | None) -> Loop:
        agent = runtime.parts.config
        recorder = facts.recorder

        def model(role: str, route: str) -> RoutedLLM:
            return RoutedLLM(
                role=role,
                route=route,
                run_id=facts.run_id,
                inference=self._inference,
                tracing=self._tracing,
                key=key,
                calls=recorder.calls,
            )

        verifier: Verifier | None = None
        if agent.verifier_route is not None:
            verifier = LLMVerifier(model("verifier", agent.verifier_route), agent.verifier_route)
            if agent.verifier_runs == "final_answer":
                verifier = AnswerOnly(verifier)
        limits = dict(agent.policy.limits)
        return Loop(
            gateway=RecordingGateway(runtime.gateway, recorder, self._scrubber, facts.content),
            registry=runtime.parts.registry,
            planner=LLMPlanner(
                model("planner", agent.route), agent.route, max_tokens=agent.planner_max_tokens
            ),
            checkpoints=self._state.checkpoints,
            grant_token=token,
            # The policy sees the server's clock. A caller's 'as_of' decides only what the model
            # is shown, so it cannot be used to step around a rule that depends on the date.
            policy_context=lambda _moment: PolicyContext(
                as_of=datetime.now(UTC), execution_mode="paper", limits=limits
            ),
            verifier=verifier,
            audit=self._state.audit,
            approvals=runtime.approvals,
            context_sources=[RecordingSource(s, recorder) for s in runtime.parts.sources],
        )

    async def _end(
        self,
        runtime: AgentRuntime,
        tenant: str,
        facts: Facts,
        draft: AgentDraft,
        state: LoopState | None,
    ) -> None:
        """Complete the revision's record. It must not stop a run's answer from being given."""
        facts.state = state
        facts.ended = self._passports.now()
        try:
            facts.approvals = await asyncio.to_thread(
                self._decisions, runtime, tenant, facts.recorder.approval_ids
            )
            facts.replay = await asyncio.to_thread(self._replayable, tenant, facts.run_id, state)
        except Exception:
            logger.exception(
                "a run's approvals or replay check could not be read: %s", facts.run_id
            )
            facts.replay = (False, "the check of whether it can be replayed could not be made")
        passport = build(facts)
        await self._passports.finish(draft, passport)

    @staticmethod
    def _decisions(runtime: AgentRuntime, tenant: str, ids: list[str]) -> list[Any]:
        return [runtime.approvals.get(tenant, approval_id) for approval_id in ids]

    def _replayable(self, tenant: str, run_id: str, state: LoopState | None) -> tuple[bool, str]:
        if state is None or state.stop_reason is not StopReason.GOAL_REACHED:
            return False, "the run has not reached its goal, so there is no whole run to replay yet"
        try:
            Recording.from_store(self._state.checkpoints, tenant, run_id=run_id).check_replayable()
        except NotReplayableError as exc:
            return False, self._scrubber.text(f"not replayable: {exc}"[:MAX_DETAIL])
        return True, REPLAY_MEANS

    async def _view(
        self, tenant: str, state: LoopState, revision: int, *, running: bool
    ) -> RunView:
        reason = state.stop_reason
        runtime = self._runtimes.get(state.agent_id)
        approval = None
        for action in state.actions:
            if action.status is ActionStatus.AWAITING_APPROVAL and action.approval_id and runtime:
                approval = await asyncio.to_thread(
                    self._pending, runtime, tenant, action.approval_id
                )
        status = "running" if running else ("interrupted" if reason is None else status_of(reason))
        return RunView(
            run_id=state.run_id,
            agent=state.agent_id,
            status=status,
            stop_reason=None if reason is None else reason.value,
            resumable=not state.finished and not running,
            final_answer=state.final_answer,
            iteration=state.iteration,
            revision=revision,
            trace_id=state.trace_id,
            approval=approval,
        )

    @staticmethod
    def _pending(runtime: AgentRuntime, tenant: str, approval_id: str) -> dict[str, Any] | None:
        try:
            request = runtime.approvals.get(tenant, approval_id)
        except Exception:  # an approval that cannot be read is not shown
            return None
        return {
            "id": request.request_id,
            "tool": request.tool_name,
            "tier": request.tier.value,
            "status": request.status.value,
            "expires_at": request.expires_at.isoformat(),
        }


def _note_failure(task: "asyncio.Task[Any]") -> None:
    if not task.cancelled() and task.exception() is not None:
        logger.error("an agent run ended with an error", exc_info=task.exception())


def _may_run(key: ClientKey, agent: str, runtime: AgentRuntime) -> bool:
    """A key runs an agent that it lists, and only when it may also use the agent's routes."""
    if agent not in key.agents:
        return False
    if key.routes is None:
        return True
    config = runtime.parts.config
    needed = {config.route, *([] if config.verifier_route is None else [config.verifier_route])}
    return needed <= set(key.routes)


def _as_of(value: object) -> datetime:
    if value is None:
        return datetime.now(UTC)
    try:
        moment = datetime.fromisoformat(value) if isinstance(value, str) else None
    except ValueError:
        moment = None
    if moment is None or moment.tzinfo is None or moment.utcoffset() is None:
        raise RequestError(
            400,
            "'as_of' must be a date and time with a time zone, such as 2026-10-05T14:30:00Z.",
            code="invalid_request",
        )
    return moment


def _stop(agent: AgentConfig) -> StopConditions:
    stop = agent.stop
    return StopConditions(
        max_iterations=stop.max_iterations,
        max_tokens=stop.max_tokens,
        max_dollars=stop.max_dollars,
        timeout=None if stop.timeout_seconds is None else timedelta(seconds=stop.timeout_seconds),
        max_verifier_rejections=stop.max_verifier_rejections,
    )


def _claims(grant: CapabilityGrant, *, run_max_cost: float, spent_before: float) -> dict[str, Any]:
    """What the grant allowed. The token itself is never recorded.

    ``max_cost`` is what this start or resume may spend: the limit of the run less ``spent_before``.
    """
    return {
        "grant_id": grant.grant_id,
        "agent_id": grant.agent_id,
        "tenant_id": grant.tenant_id,
        "capabilities": sorted(grant.capabilities),
        "max_cost": grant.budget.max_cost,
        "run_max_cost": run_max_cost,
        "spent_before": spent_before,
        "issued_at": grant.issued_at.isoformat(),
        "expires_at": grant.expires_at.isoformat(),
    }


def _ending(result: LoopResult, recorder: Recorder) -> Ending:
    state = result.state
    # A loop that gives back no reason has not been able to say why it stopped.
    reason = state.stop_reason or StopReason.ERROR
    detail = None
    if reason is StopReason.ERROR:
        # The cause Sanvaya saw, such as a budget; or else Keelgate's own note of the error.
        detail = recorder.calls.cause or state.error
    answer = digest(state.final_answer) if state.final_answer is not None else None
    return Ending(
        reason.value, status_of(reason), detail, None if answer in (None, NA) else str(answer)
    )


__all__ = ["AgentRuns", "RunView", "status_of", "tenant_of"]
