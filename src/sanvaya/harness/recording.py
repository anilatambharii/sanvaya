"""Watch one start or resume of a run, for its Agent Passport.

Keelgate's loop is given wrappers that pass everything on unchanged and note what went by:
each tool call with its policy decision, and the extra context that was offered. They change
nothing, and a failure in them is not allowed to change what a tool does.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any

from keelgate.context import ContextItem
from keelgate.loop import ContextSource, LoopState
from keelgate.tools import ToolOutcome

from sanvaya.config.observability import PassportContent
from sanvaya.harness.llm import Calls
from sanvaya.passport.content import canonical, record, sha256_of
from sanvaya.passport.models import NA, Recorded
from sanvaya.redaction import Scrubber

# Keelgate keeps this much of a tool's output in a checkpoint, and a replay reads that copy.
KEELGATE_OUTPUT_LIMIT = 16_000


@dataclass(frozen=True)
class ToolCallRecord:
    """One call that went through the tool gate."""

    tool: str
    call_id: str
    args_sha256: str
    status: str
    error_code: str | None
    replayed: bool
    policy: dict[str, Any]
    approval_id: str | None
    output: Recorded | None


@dataclass
class Recorder:
    """Everything noted during one start or resume."""

    calls: Calls = field(default_factory=Calls)
    tools: list[ToolCallRecord] = field(default_factory=list)
    # The approvals this run waited for or used, in the order they came up.
    approval_ids: list[str] = field(default_factory=list)
    offered: dict[str, ContextItem] = field(default_factory=dict)

    def note_approval(self, approval_id: str | None) -> None:
        if approval_id is not None and approval_id not in self.approval_ids:
            self.approval_ids.append(approval_id)


class RecordingGateway:
    """Passes each tool call to the real gate, and notes how it went."""

    def __init__(
        self, inner: Any, recorder: Recorder, scrubber: Scrubber, content: PassportContent
    ) -> None:
        self._inner = inner
        self._recorder = recorder
        self._scrubber = scrubber
        self._content = content

    async def call(
        self, *, tool_name: str, arguments: Mapping[str, Any], grant_token: str, context: Any
    ) -> ToolOutcome:
        outcome: ToolOutcome = await self._inner.call(
            tool_name=tool_name, arguments=arguments, grant_token=grant_token, context=context
        )
        self._recorder.note_approval(getattr(context, "approval_id", None))
        self._recorder.note_approval(outcome.approval_id)
        self._recorder.tools.append(self._note(tool_name, arguments, outcome))
        return outcome

    def _note(
        self, tool: str, arguments: Mapping[str, Any], outcome: ToolOutcome
    ) -> ToolCallRecord:
        return ToolCallRecord(
            tool=tool,
            call_id=outcome.call_id,
            # The arguments came from JSON, so they can always be written out and hashed.
            args_sha256=sha256_of(canonical(dict(arguments))),
            status=outcome.status.value,
            error_code=None if outcome.error is None else outcome.error.code.value,
            replayed=outcome.replayed,
            policy=_policy_of(outcome),
            approval_id=outcome.approval_id,
            output=self._output_of(tool, outcome),
        )

    def _output_of(self, tool: str, outcome: ToolOutcome) -> Recorded | None:
        if outcome.output is None:
            return None
        name = f"tool:{tool}:{outcome.call_id}"
        try:
            text = outcome.output.unwrap_untrusted().model_dump_json()
            value = json.loads(text)
        except (ValueError, TypeError, RecursionError):
            return Recorded(
                name=name, sha256=NA, recording="not_kept", content="not recorded", truncated=False
            )
        kept = record(name, value, self._content, self._scrubber)
        return kept.model_copy(update={"truncated": len(text) > KEELGATE_OUTPUT_LIMIT})


def _policy_of(outcome: ToolOutcome) -> dict[str, Any]:
    policy = outcome.policy
    if policy is None:
        # Keelgate asks policy about PROPOSE and WRITE tools only. A READ tool needs a grant,
        # and a call refused earlier, for a missing grant for example, never reaches policy.
        return {"effect": "not consulted"}
    return {
        "effect": policy.effect.value,
        "engine": policy.engine,
        "version": policy.policy_version,
        "reasons": list(policy.reasons),
        "approval_tier": None if policy.approval_tier is None else policy.approval_tier.value,
    }


class RecordingSource:
    """Passes on the extra context of a source, and notes which items were offered."""

    def __init__(self, inner: ContextSource, recorder: Recorder) -> None:
        self._inner = inner
        self._recorder = recorder

    def retrieve(self, state: LoopState) -> Sequence[ContextItem]:
        items = self._inner.retrieve(state)
        for item in items:
            self._recorder.offered[item.item_id] = item
        return items
