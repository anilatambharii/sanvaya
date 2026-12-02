"""Settings for agents: what each one may use, what stops it, and who decides for it.

An agent is code and settings that the operator wrote. A caller of the HTTP API only names an
agent and a goal. Loading ``tools`` and ``context_sources`` runs operator code, so this file
is part of the trusted base.
"""

from typing import Annotated, Any, Literal, Self

from pydantic import Field, field_validator, model_validator

from sanvaya.config.base import FilePath, ModelName, Name, StrictModel

# A Python file or a module, a colon, and a name in it: 'tools.py:build' or 'pkg.mod:build'.
EntryPoint = Annotated[str, Field(pattern=r"^.+:[A-Za-z_][A-Za-z0-9_]*$", max_length=1024)]
# One of Rego's data paths, such as data.refunds.decision.
PolicyQuery = Annotated[str, Field(pattern=r"^data(\.[A-Za-z_][A-Za-z0-9_]*)+$", max_length=256)]
Capability = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]{0,63}:[a-z][a-z0-9_]{0,63}$")]

# Keelgate's shipped pack and the rule that decides in it.
DEFAULT_QUERY = "data.keelgate.finance_basic.decision"


class PolicyConfig(StrictModel):
    """The rules that decide whether a tool call may run, wait for a person, or is refused."""

    # A folder of .rego files. Unset means Keelgate's finance_basic pack.
    pack: FilePath | None = None
    query: PolicyQuery = DEFAULT_QUERY
    # Facts for the policy, such as limits. They come from here and never from the model.
    limits: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def _query_matches_pack(self) -> Self:
        if self.pack is None and self.query != DEFAULT_QUERY:
            raise ValueError("a 'query' other than the default needs a 'pack'")
        return self


class StopConfig(StrictModel):
    """Limits for one run. The first one reached stops it, and a person can resume it."""

    max_iterations: Annotated[int, Field(ge=1, le=1000)] = 10
    max_tokens: Annotated[int, Field(ge=1)] | None = None
    max_dollars: Annotated[float, Field(gt=0, allow_inf_nan=False)] | None = None
    timeout_seconds: Annotated[float, Field(gt=0, le=7 * 24 * 60 * 60)] | None = None
    max_verifier_rejections: Annotated[int, Field(ge=1, le=100)] = 3


class GrantConfig(StrictModel):
    """The authority given to one start or resume of a run."""

    ttl_seconds: Annotated[int, Field(ge=60, le=24 * 60 * 60)] = 60 * 60
    # In the cost units that the agent's tools declare. It is not money.
    max_cost: Annotated[float, Field(ge=0, allow_inf_nan=False)] = 100.0


class AgentConfig(StrictModel):
    name: Name
    # The route that answers the agent's model calls. The usual retries and fallbacks apply.
    route: ModelName
    # Builds the agent's tools: a function that returns a Keelgate ToolRegistry.
    tools: EntryPoint
    # What the agent may be granted. A tool outside this list is refused.
    capabilities: Annotated[tuple[Capability, ...], Field(min_length=1)]
    policy: PolicyConfig = PolicyConfig()
    stop: StopConfig = StopConfig()
    grant: GrantConfig = GrantConfig()
    # How long a person has to decide, before the request counts as refused.
    approval_ttl_seconds: Annotated[int, Field(ge=60, le=7 * 24 * 60 * 60)] = 24 * 60 * 60
    # A route whose model checks the answer before the run ends. Unset means no check.
    verifier_route: ModelName | None = None
    # 'every_step' asks the verifier after each step of the loop, which is one more model call
    # each time. 'final_answer' asks only when the model has proposed an answer; a step with no
    # answer is let through without a call.
    verifier_runs: Literal["every_step", "final_answer"] = "every_step"
    # Functions that return extra context for the model, such as notes from a document store.
    context_sources: tuple[EntryPoint, ...] = ()
    planner_max_tokens: Annotated[int, Field(ge=1, le=100_000)] = 1024

    @model_validator(mode="after")
    def _verifier_runs_needs_a_verifier(self) -> Self:
        if self.verifier_runs != "every_step" and self.verifier_route is None:
            raise ValueError("'verifier_runs' needs a 'verifier_route'")
        return self

    @field_validator("capabilities")
    @classmethod
    def _no_duplicates(cls, value: tuple[str, ...]) -> tuple[str, ...]:
        if len(set(value)) != len(value):
            raise ValueError("a capability is listed twice")
        return value
