"""Agent runs through the HTTP API: what happens, what is recorded, and who may do what."""

import asyncio
import contextlib
import json
import re
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from keelgate.approvals import ApprovalQueue, ApprovalTier, Approver, SqliteApprovalStore
from keelgate.telemetry import activate

from agents import GOAL, AgentGateway, agent_config, lookup, refund, say, tool_call
from sanvaya.config.spending import Period, ScopeKind
from sanvaya.passport import problems
from sanvaya.store import PassportRow, SqliteStore, StoreError
from support import CLIENT_KEY, PROVIDER_KEY, WriteConfig, client_key_entry

Make = Callable[..., AgentGateway]
APPROVAL_SPAN = "keelgate.approval.approve"


def decide(
    gateway: AgentGateway, *, approve: bool = True, tenant: str = "platform"
) -> tuple[str, str]:
    """Decide the one request that is waiting, as a person would. Returns its id and decision."""
    store = SqliteApprovalStore(gateway.agents_dir / "approvals.sqlite")
    queue = ApprovalQueue(store=store)
    try:
        (waiting,) = queue.list_pending(tenant)
        person = Approver(
            approver_id="dana", tenant_id=tenant, max_tier=ApprovalTier.EXPLICIT_SIGNOFF
        )
        if approve:
            queue.approve(tenant, waiting.request_id, person, note="checked the order")
        else:
            queue.reject(tenant, waiting.request_id, person, note="not owed")
        return waiting.request_id, "approved" if approve else "rejected"
    finally:
        store.close()


def paused_run(gateway: AgentGateway, **extra: Any) -> dict[str, Any]:
    run: dict[str, Any] = gateway.start(**extra).json()
    assert (run["status"], run["stop_reason"]) == ("paused", "approval_pending"), run
    return run


def all_text_of(gateway: AgentGateway) -> str:
    """Every name, attribute and event of every span of runs, as one string."""
    parts = []
    for span in gateway.spans.get_finished_spans():
        parts.append(span.name)
        parts.append(json.dumps(dict(span.attributes or {}), default=str))
        for event in span.events:
            parts.append(event.name)
            parts.append(json.dumps(dict(event.attributes or {}), default=str))
    return "\n".join(parts)


# -------------------------------------------------------------------- what happens


def test_a_small_refund_goes_ahead_and_the_run_completes(agents: Make) -> None:
    gateway = agents(lookup(), refund(30), say("Refunded 30 on A-1002."))
    response = gateway.start()
    assert response.status_code == 200, response.text
    run = response.json()
    assert (run["status"], run["stop_reason"]) == ("completed", "goal_reached")
    assert run["final_answer"] == "Refunded 30 on A-1002."
    assert run["approval"] is None and run["resumable"] is False
    assert run["revision"] == 1 and run["iteration"] == 3
    assert gateway.get(run["id"]).json() == run


def test_a_larger_refund_waits_for_a_person_and_then_continues(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Refunded 120 on A-1002."))
    waiting = paused_run(gateway)
    assert waiting["resumable"] is True
    assert waiting["approval"]["tool"] == "issue_refund"
    assert waiting["approval"]["tier"] == "ONE_CLICK"
    # Nothing has run yet, and asking again does not run it.
    assert gateway.get(waiting["id"]).json() == waiting
    approval_id, _ = decide(gateway)
    assert waiting["approval"]["id"] == approval_id
    done = gateway.resume(waiting["id"]).json()
    assert (done["status"], done["stop_reason"]) == ("completed", "goal_reached")
    assert (done["trace_id"], done["revision"]) == (waiting["trace_id"], 2)


def test_a_refund_above_the_largest_is_refused_and_the_agent_goes_on(agents: Make) -> None:
    gateway = agents(lookup(), refund(900), say("I could not refund that much."))
    run = gateway.start().json()
    assert (run["status"], run["stop_reason"]) == ("completed", "goal_reached")
    decisions = gateway.passport(run["id"])["replay"]["policy_decisions"]
    refused = next(d for d in decisions if d["tool"] == "issue_refund")
    assert (refused["effect"], refused["status"], refused["error_code"]) == (
        "DENY",
        "DENIED",
        "policy_denied",
    )
    assert refused["reasons"] == [
        "the refund is above the largest that may be issued",
        "the refunds for this order would be more than its total",
    ]
    outputs = gateway.passport(run["id"])["replay"]["outputs"]
    assert all(not o["name"].startswith("tool:issue_refund") for o in outputs)


def test_a_rejected_request_does_not_run_and_the_agent_is_told(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("The refund was not approved."))
    waiting = paused_run(gateway)
    decide(gateway, approve=False)
    done = gateway.resume(waiting["id"]).json()
    assert (done["status"], done["final_answer"]) == ("completed", "The refund was not approved.")
    second = gateway.passport(waiting["id"], 2)
    (approval,) = second["replay"]["approvals"]
    assert (approval["decision"], approval["approver"]) == ("REJECTED", "dana")
    assert all(not o["name"].startswith("tool:issue_refund") for o in second["replay"]["outputs"])


def test_the_run_goes_on_from_its_files_after_the_server_restarts(
    agents: Make, tmp_path: Path
) -> None:
    first = agents(lookup(), refund(120))
    waiting = paused_run(first)
    decide(first)
    first.close()
    activate(None)
    second = agents(say("Refunded 120 after a restart."))
    done = second.resume(waiting["id"]).json()
    assert (done["status"], done["revision"]) == ("completed", 2)
    # The model was asked only to plan the final answer: the saved plan was not planned again.
    assert len(second.requests) == 1


def test_a_server_without_client_keys_runs_agents_for_no_team(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Done."), client_keys=[])
    run = gateway.call(
        "POST", "/v1/agent-runs", {"agent": "refunds", "goal": GOAL}, key=None
    ).json()
    assert run["stop_reason"] == "approval_pending"
    decide(gateway, tenant="no-team")
    done = gateway.call("POST", f"/v1/agent-runs/{run['id']}/resume", {}, key=None).json()
    assert done["status"] == "completed"
    header = gateway.passport(run["id"], 2)["header"]
    assert (header["team"], header["key_name"]) == ("not applicable", "not applicable")


# ------------------------------------------------------------- the Passport of a run


def test_the_passport_of_a_run_says_what_was_allowed_known_and_decided(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Refunded 120 on A-1002."))
    waiting = paused_run(gateway)
    decide(gateway)
    run = gateway.resume(waiting["id"]).json()
    first, second = gateway.passport(run["id"], 1), gateway.passport(run["id"], 2)
    assert [first["header"]["status"], second["header"]["status"]] == ["paused", "completed"]
    assert (second["header"]["kind"], second["header"]["agent"]) == ("agent_run", "refunds")

    allowed = second["allowed"]
    assert allowed["execution_mode"] == "paper" and allowed["operation"] == "agent_run"
    assert {t["name"]: t["side_effect"] for t in allowed["tools"]} == {
        "issue_refund": "WRITE",
        "lookup_order": "READ",
    }
    assert allowed["policy"][0]["engine"] == "rego-inprocess"
    assert set(allowed["grant"]) == {
        "grant_id",
        "agent_id",
        "tenant_id",
        "capabilities",
        "max_cost",
        "run_max_cost",
        "spent_before",
        "issued_at",
        "expires_at",
    }
    assert allowed["grant"]["capabilities"] == ["orders:read", "refunds:paper_issue"]

    knew = second["knew"]
    assert knew["as_of"] != "not applicable"
    uses = sorted((s["origin"], s["use"]) for s in knew["context_sources"])
    assert uses == [
        ("tool:issue_refund", "offered"),
        ("tool:issue_refund", "sent"),
        ("tool:lookup_order", "offered"),
        ("tool:lookup_order", "sent"),
    ]
    assert {s["trust"] for s in knew["context_sources"]} == {"untrusted"}
    assert {c["role"] for c in knew["model_calls"]} == {"planner"}

    stopped = second["stopped"]
    assert (stopped["reason"], stopped["iterations"]) == ("goal_reached", 3)
    assert stopped["verifier_verdicts"] == ["1: ACCEPT", "2: ACCEPT", "3: ACCEPT"]
    assert stopped["planner"] == {"provider": "up", "model": "assistant-upstream"}

    replay = second["replay"]
    assert replay["replayable"] is True and replay["trace_id"] == run["trace_id"]
    assert [a["decision"] for a in replay["approvals"]] == ["CONSUMED"]
    assert first["replay"]["approvals"][0]["decision"] == "PENDING"
    assert first["stopped"]["reason"] == "approval_pending"
    assert first["replay"]["replayable"] is False


def test_each_revision_is_sealed_and_a_change_to_one_is_found(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Done."))
    waiting = paused_run(gateway)
    decide(gateway)
    run = gateway.resume(waiting["id"]).json()
    for revision in (1, 2):
        assert problems(gateway.row(run["id"], revision), gateway.chain) == []
    row = gateway.row(run["id"], 2)
    with SqliteStore(gateway.database)._connection() as db:
        db.execute(
            "UPDATE passports SET body = ? WHERE run_id = ? AND revision = 2",
            (row.body.replace("refunds", "refundz", 1), run["id"]),
        )
    assert problems(gateway.row(run["id"], 2), gateway.chain) != []
    assert problems(gateway.row(run["id"], 1), gateway.chain) == []


def test_the_same_chain_holds_the_loop_the_tools_the_approval_and_the_passports(
    agents: Make,
) -> None:
    gateway = agents(lookup(), refund(120), say("Done."))
    waiting = paused_run(gateway)
    decide(gateway)
    gateway.resume(waiting["id"])
    events = [r.event_type for r in gateway.chain.records("platform")]
    for needed in (
        "loop.transition",
        "tool.call",
        "tool.result",
        "policy.decision",
        "approval.requested",
        "approval.consumed",
        "passport.sealed",
    ):
        assert needed in events, (needed, sorted(set(events)))
    assert gateway.chain.problem("platform") is None


def test_the_goal_and_tool_results_are_hashed_only_when_asked(agents: Make) -> None:
    gateway = agents(lookup(), refund(30), say("Done."), passports={"content": "hash_only"})
    run = gateway.start().json()
    replay = gateway.passport(run["id"])["replay"]
    assert [i["recording"] for i in replay["inputs"]] == ["hash_only"]
    assert {o["recording"] for o in replay["outputs"]} == {"hash_only"}
    assert GOAL not in gateway.row(run["id"]).body


# ----------------------------------------------------------------------- one trace


def test_a_run_is_one_trace_across_a_resume(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Done."))
    waiting = paused_run(gateway)
    decide(gateway)
    run = gateway.resume(waiting["id"]).json()
    spans = [s for s in gateway.spans.get_finished_spans() if s.name != APPROVAL_SPAN]
    assert {f"{s.context.trace_id:032x}" for s in spans} == {run["trace_id"]}
    names = {s.name for s in spans}
    assert {
        "invoke_agent refunds",
        "chat assistant",
        "chat assistant-upstream",
        "execute_tool lookup_order",
        "execute_tool issue_refund",
    } <= names
    # A model call is a step of the loop, not a trace of its own.
    by_id = {s.context.span_id: s for s in spans}
    for call in (s for s in spans if s.name == "chat assistant"):
        assert call.parent is not None and by_id[call.parent.span_id].name == "keelgate.loop.plan"
    assert gateway.passport(run["id"])["replay"]["trace_id"] == run["trace_id"]


def test_spans_hold_no_goal_answer_arguments_or_key(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Refunded 120 for Robin."))
    waiting = paused_run(gateway)
    decide(gateway)
    gateway.resume(waiting["id"])
    text = all_text_of(gateway)
    for private in (GOAL, "Refunded 120", "A-1002", "Robin", PROVIDER_KEY, CLIENT_KEY):
        assert private not in text, private


# --------------------------------------------------------------------- who may do what


def test_there_is_no_way_to_approve_over_http(agents: Make) -> None:
    gateway = agents(lookup(), refund(120))
    waiting = paused_run(gateway)
    approval_id = waiting["approval"]["id"]
    for path in (
        f"/v1/agent-runs/{waiting['id']}/approve",
        f"/v1/agent-runs/{waiting['id']}/approvals/{approval_id}",
        f"/v1/approvals/{approval_id}/approve",
        f"/v1/approvals/{approval_id}",
    ):
        for method in ("POST", "PUT", "PATCH", "GET"):
            assert gateway.call(method, path, {"decision": "approve"}).status_code in (404, 405)
    assert gateway.get(waiting["id"]).json()["approval"]["status"] == "PENDING"


def test_a_key_runs_only_the_agents_it_lists(agents: Make) -> None:
    gateway = agents()
    plain = "test-plain-key-" + "d" * 30
    for key in (plain,):
        response = gateway.start(key=key)
        assert (response.status_code, response.json()["error"]["code"]) == (404, "agent_not_found")
    unknown = gateway.call("POST", "/v1/agent-runs", {"agent": "nobody", "goal": GOAL})
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "agent_not_found")
    assert gateway.start(key="wrong").status_code == 401
    assert gateway.call("POST", "/v1/agent-runs", {}, key=None).status_code == 401


def test_another_team_cannot_see_resume_or_read_a_run(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Done."))
    waiting = paused_run(gateway)
    other = "test-other-key-cccccccccccccccccccccccccccc"  # pragma: allowlist secret
    probes = [
        gateway.get(waiting["id"], key=other),
        gateway.resume(waiting["id"], key=other),
        gateway.call("GET", f"/v1/agent-runs/{waiting['id']}/passport", key=other),
    ]
    for response in probes:
        assert (response.status_code, response.json()["error"]["code"]) == (404, "run_not_found")
    # A key of the same team, which may run the agent, sees the run.
    assert gateway.get(waiting["id"]).status_code == 200


def test_the_passport_of_a_run_can_be_read_by_its_team(agents: Make) -> None:
    gateway = agents(lookup(), refund(30), say("Done."))
    run = gateway.start().json()
    response = gateway.call("GET", f"/v1/agent-runs/{run['id']}/passport")
    assert response.status_code == 200
    assert response.json()["header"]["run_id"] == run["id"]
    assert response.json() == gateway.passport(run["id"])


def test_a_run_id_that_is_not_one_is_not_found(agents: Make) -> None:
    gateway = agents()
    for path in ("not-a-run", "0" * 31, "../" + "a" * 32, "A" * 32):
        response = gateway.call("GET", f"/v1/agent-runs/{path}")
        assert response.status_code == 404, path
    unknown = gateway.get("0" * 32)
    assert (unknown.status_code, unknown.json()["error"]["code"]) == (404, "run_not_found")


# --------------------------------------------------------------------------- the body


@pytest.mark.parametrize(
    "body",
    [
        {"goal": GOAL},
        {"agent": 3, "goal": GOAL},
        {"agent": "refunds", "goal": GOAL, "tools": ["issue_refund"]},
        {"agent": "refunds", "goal": GOAL, "capabilities": ["x:y"]},
        {"agent": "refunds"},
        {"agent": "refunds", "goal": ""},
        {"agent": "refunds", "goal": "   "},
        {"agent": "refunds", "goal": 4},
        {"agent": "refunds", "goal": "x" * 20_001},
        {"agent": "refunds", "goal": GOAL, "as_of": "2026-10-05T14:30:00"},
        {"agent": "refunds", "goal": GOAL, "as_of": "yesterday"},
        {"agent": "refunds", "goal": GOAL, "as_of": 5},
    ],
)
def test_a_body_that_does_not_fit_is_refused_before_anything_runs(
    agents: Make, body: dict[str, Any]
) -> None:
    gateway = agents()
    response = gateway.call("POST", "/v1/agent-runs", body)
    assert (response.status_code, response.json()["error"]["code"]) == (400, "invalid_request")
    assert SqliteStore(gateway.database).passport_list(10) == []
    assert gateway.requests == []


def test_a_goal_that_holds_a_key_is_refused(agents: Make) -> None:
    gateway = agents()
    for goal in (f"Use {PROVIDER_KEY} to refund A-1002", f"sk-{'a' * 40} refunds"):
        response = gateway.start(goal)
        assert response.status_code == 400
        assert PROVIDER_KEY not in response.text and goal not in response.text
    assert gateway.requests == []


def test_a_resume_takes_an_empty_body_and_a_finished_run_cannot_be_resumed(agents: Make) -> None:
    gateway = agents(lookup(), refund(30), say("Done."))
    run = gateway.start().json()
    wrong = gateway.call("POST", f"/v1/agent-runs/{run['id']}/resume", {"stop": {}})
    assert wrong.status_code == 400
    ended = gateway.resume(run["id"])
    assert (ended.status_code, ended.json()["error"]["code"]) == (409, "run_finished")


def test_as_of_is_kept_and_hides_what_was_published_later(agents: Make) -> None:
    gateway = agents(lookup(), say("I could not find the order."))
    before_the_orders = "2026-09-01T00:00:00+00:00"
    run = gateway.start(as_of=before_the_orders).json()
    assert run["status"] == "completed"
    knew = gateway.passport(run["id"])["knew"]
    assert knew["as_of"] == before_the_orders
    # The order was published on 1 October. The loop was offered it, and left it out.
    assert [s["use"] for s in knew["context_sources"]] == ["offered"]
    rejected = [r for r in gateway.chain.records("platform") if r.event_type == "context.rejected"]
    assert len(rejected) == 1
    assert "Robin" not in json.dumps(gateway.requests)


# ------------------------------------------------------- budgets and failures


def priced(**extra: Any) -> dict[str, Any]:
    price = {
        "provider": "up",
        "model": "assistant-upstream",
        "input_usd_per_million": 2.0,
        "output_usd_per_million": 4.0,
    }
    return {"prices": [price], **extra}


def test_model_calls_of_a_run_are_charged_to_the_budgets_of_its_key(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Done."), **priced())
    waiting = paused_run(gateway)
    decide(gateway)
    run = gateway.resume(waiting["id"]).json()
    costs = [gateway.passport(run["id"], n)["stopped"]["cost_microusd"] for n in (1, 2)]
    # Each call used 50 tokens in and 20 out, or 10 out for the last: 100+80, 100+80, 100+40.
    assert costs == [360, 140]
    spent = SqliteStore(gateway.database).spent(
        ScopeKind.ROUTE, "assistant", Period.TOTAL, time.time()
    )
    assert spent == sum(costs)
    assert (
        SqliteStore(gateway.database).spent(ScopeKind.TEAM, "platform", Period.TOTAL, time.time())
        == spent
    )


def test_a_run_stops_when_a_hard_budget_has_no_room_and_can_be_resumed(agents: Make) -> None:
    budget = {"name": "small", "route": "assistant", "period": "total", "limit_usd": 0.5}
    expensive = priced(prices=[{**priced()["prices"][0], "input_usd_per_million": 1_000_000.0}])
    gateway = agents(lookup(), say("Done."), budgets=[budget], **expensive)
    run = gateway.start().json()
    assert (run["status"], run["stop_reason"], run["resumable"]) == ("failed", "error", True)
    passport = gateway.passport(run["id"])
    assert passport["stopped"]["detail"] == "budget_exceeded"
    assert passport["stopped"]["attempts_made"] == 0
    assert gateway.requests == []  # the provider was never asked
    assert "budget_exceeded" in run_text(gateway, run["id"])


def run_text(gateway: AgentGateway, run_id: str) -> str:
    return gateway.row(run_id).body + gateway.get(run_id).text


def test_a_provider_failure_stops_the_run_without_its_text_in_the_record(agents: Make) -> None:
    words = "PROVIDER-WORDS-" + "q" * 20
    failure = httpx.Response(500, json={"error": {"message": words, "code": words}})
    gateway = agents(failure)
    run = gateway.start().json()
    assert (run["status"], run["stop_reason"]) == ("failed", "error")
    detail = gateway.passport(run["id"])["stopped"]["detail"]
    assert re.fullmatch(r"[a-z_]+", detail), detail
    assert words not in run_text(gateway, run["id"])
    assert words not in all_text_of(gateway)


def test_an_answer_that_cannot_be_read_stops_the_run(agents: Make) -> None:
    gateway = agents({"id": "x", "choices": []})
    run = gateway.start().json()
    assert (run["status"], run["stop_reason"]) == ("failed", "error")
    assert gateway.passport(run["id"])["stopped"]["detail"] == "unreadable_answer"


def test_a_model_that_asks_for_a_tool_with_broken_arguments_is_told_and_goes_on(
    agents: Make,
) -> None:
    broken = tool_call("issue_refund", {"order_id": "A-1002", "amount": "lots", "refund_id": "r"})
    gateway = agents(broken, say("Sorry, that did not work."))
    run = gateway.start().json()
    assert run["status"] == "completed"
    (decision,) = gateway.passport(run["id"])["replay"]["policy_decisions"]
    assert (decision["status"], decision["error_code"]) == ("ERROR", "invalid_arguments")


def test_a_key_in_a_tool_call_reaches_no_passport_span_or_response(agents: Make) -> None:
    echoed = tool_call("lookup_order", {"order_id": PROVIDER_KEY})
    gateway = agents(echoed, say("No such order."))
    run = gateway.start().json()
    for place in (gateway.row(run["id"]).body, json.dumps(run), all_text_of(gateway)):
        assert PROVIDER_KEY not in place


# ------------------------------------------------------- two calls at once, and going away


def wait_for(condition: Callable[[], bool]) -> Any:
    async def poll() -> None:
        for _ in range(500):
            if condition():
                return
            await asyncio.sleep(0.01)
        raise AssertionError("gave up waiting")

    return poll()


def test_a_run_that_is_being_worked_on_cannot_be_started_again(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Done."))
    waiting = paused_run(gateway)
    decide(gateway)
    path = f"/v1/agent-runs/{waiting['id']}"

    async def scenario() -> tuple[httpx.Response, httpx.Response, httpx.Response]:
        gateway.hold = asyncio.Event()
        asked = len(gateway.requests)
        first = asyncio.create_task(gateway.acall("POST", f"{path}/resume", {}))
        await wait_for(lambda: len(gateway.requests) > asked)
        second = await gateway.acall("POST", f"{path}/resume", {})
        meanwhile = await gateway.acall("GET", path)
        gateway.hold.set()
        return second, meanwhile, await first

    second, meanwhile, first = asyncio.run(scenario())
    assert (second.status_code, second.json()["error"]["code"]) == (409, "run_busy")
    assert meanwhile.json()["status"] == "running"
    assert meanwhile.json()["resumable"] is False
    assert first.json()["status"] == "completed"


def test_a_run_goes_on_when_the_caller_goes_away(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Done."))
    waiting = paused_run(gateway)
    decide(gateway)
    path = f"/v1/agent-runs/{waiting['id']}"

    async def scenario() -> None:
        gateway.hold = asyncio.Event()
        asked = len(gateway.requests)
        caller = asyncio.create_task(gateway.acall("POST", f"{path}/resume", {}))
        await wait_for(lambda: len(gateway.requests) > asked)
        caller.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await caller
        gateway.hold.set()
        await wait_for(lambda: gateway.row(waiting["id"]).status != "incomplete")

    asyncio.run(scenario())
    assert gateway.get(waiting["id"]).json()["status"] == "completed"
    assert gateway.row(waiting["id"]).status == "completed"
    assert problems(gateway.row(waiting["id"]), gateway.chain) == []


def test_a_run_whose_passport_cannot_be_started_does_not_start(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = agents()

    def locked(_store: SqliteStore, _row: PassportRow) -> None:
        raise StoreError("the database is locked")

    monkeypatch.setattr(SqliteStore, "passport_start", locked)
    response = gateway.start()
    assert (response.status_code, response.json()["error"]["code"]) == (503, "store_unavailable")
    assert gateway.requests == []


# --------------------------------------------------------------------- tool cost

PRICED_TOOLS = '''
import importlib.util
from pathlib import Path

from keelgate.tools import SideEffect, ToolRegistry, tool
from pydantic import BaseModel

CALLS = Path({calls!r})
EXAMPLE = Path({example!r})


class Nothing(BaseModel):
    n: int = 0


class Done(BaseModel):
    ok: bool


@tool(capability="orders:read", side_effect=SideEffect.READ, cost_estimate=60.0)
def check_stock(args: Nothing) -> Done:
    """Check stock. It costs 60 units."""
    with CALLS.open("a", encoding="utf-8") as handle:
        handle.write(f"{{args.n}}\\n")
    return Done(ok=True)


def build_tools() -> ToolRegistry:
    spec = importlib.util.spec_from_file_location("refunds_example_tools", EXAMPLE / "tools.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    registry = module.build_tools()
    registry.register(check_stock)
    return registry
'''


def test_the_tool_cost_limit_is_for_the_whole_run_and_not_for_each_resume(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    from agents import EXAMPLE  # noqa: PLC0415

    calls = tmp_path / "calls.txt"
    tools = tmp_path / "priced_tools.py"
    tools.write_text(PRICED_TOOLS.format(calls=str(calls), example=str(EXAMPLE)), encoding="utf-8")
    agent_list = agent_config(tmp_path)["agents"]
    agent_list[0]["tools"] = f"{tools}:build_tools"
    agent_list[0]["grant"] = {"max_cost": 100}
    gateway = AgentGateway(
        write_config,
        tmp_path,
        [
            tool_call("check_stock", {"n": 1}, call_id="stock_1"),
            refund(120),
            tool_call("check_stock", {"n": 2}, call_id="stock_2"),
            say("I could not check the stock again."),
        ],
        agents=agent_list,
    )
    try:
        waiting = paused_run(gateway)
        decide(gateway)
        done = gateway.resume(waiting["id"]).json()
        assert (done["status"], done["revision"]) == ("completed", 2)
        # The first start spent 60 of the run's 100. The resume could spend only 40, so the
        # second call, which costs 60, was refused and did not run.
        assert calls.read_text(encoding="utf-8").split() == ["1"]
        first = gateway.passport(waiting["id"], 1)["allowed"]["grant"]
        second = gateway.passport(waiting["id"], 2)["allowed"]["grant"]
        assert (first["max_cost"], first["spent_before"], first["run_max_cost"]) == (100, 0, 100)
        assert (second["max_cost"], second["spent_before"], second["run_max_cost"]) == (
            40,
            60,
            100,
        )
    finally:
        gateway.close()
        activate(None)


def test_the_tool_cost_of_every_earlier_start_is_counted(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    from agents import EXAMPLE  # noqa: PLC0415

    calls = tmp_path / "calls.txt"
    tools = tmp_path / "priced_tools.py"
    tools.write_text(PRICED_TOOLS.format(calls=str(calls), example=str(EXAMPLE)), encoding="utf-8")
    agent_list = agent_config(tmp_path)["agents"]
    agent_list[0]["tools"] = f"{tools}:build_tools"
    agent_list[0]["grant"] = {"max_cost": 200}
    agent_list[0].setdefault("stop", {})["max_iterations"] = 20
    gateway = AgentGateway(
        write_config,
        tmp_path,
        [
            tool_call("check_stock", {"n": 1}, call_id="stock_1"),
            refund(120),
            tool_call("check_stock", {"n": 2}, call_id="stock_2"),
            refund(130, refund_id="r-2"),
            tool_call("check_stock", {"n": 3}, call_id="stock_3"),
            tool_call("check_stock", {"n": 4}, call_id="stock_4"),
            say("Done."),
        ],
        agents=agent_list,
    )
    try:
        waiting = paused_run(gateway)
        # Rejected, so that the second refund of the same order also waits for a person.
        decide(gateway, approve=False)
        assert gateway.resume(waiting["id"]).json()["stop_reason"] == "approval_pending"
        decide(gateway)
        assert gateway.resume(waiting["id"]).json()["status"] == "completed"
        # 60 in each of the first two starts; the third may spend 80, so one more call runs.
        assert calls.read_text(encoding="utf-8").split() == ["1", "2", "3"]
        third = gateway.passport(waiting["id"], 3)["allowed"]["grant"]
        assert (third["max_cost"], third["spent_before"]) == (80, 120)
    finally:
        gateway.close()
        activate(None)


def test_a_run_whose_earlier_record_cannot_be_read_is_not_resumed(agents: Make) -> None:
    import sqlite3  # noqa: PLC0415

    gateway = agents(lookup(), refund(120), say("Refunded."))
    waiting = paused_run(gateway)
    decide(gateway)
    with contextlib.closing(sqlite3.connect(gateway.database)) as db:
        db.execute("UPDATE passports SET body = 'not json' WHERE run_id = ?", (waiting["id"],))
        db.commit()
    response = gateway.resume(waiting["id"])
    assert response.status_code == 500
    assert response.json()["error"]["code"] == "run_record_unreadable"
    assert len(gateway.requests) == 2


# ------------------------------------------------- an action closed by a decision


def expire(gateway: AgentGateway, approval_id: str) -> None:
    """Move a request's expiry into the past, as if nobody decided it in time."""
    import sqlite3  # noqa: PLC0415

    past = "2000-01-01T00:00:00+00:00"
    with contextlib.closing(sqlite3.connect(gateway.agents_dir / "approvals.sqlite")) as db:
        (body,) = db.execute(
            "SELECT body FROM approvals WHERE request_id = ?", (approval_id,)
        ).fetchone()
        data = json.loads(body)
        data["expires_at"] = past
        db.execute(
            "UPDATE approvals SET body = ?, expires_at = ? WHERE request_id = ?",
            (json.dumps(data), past, approval_id),
        )
        db.commit()


def closed_actions(gateway: AgentGateway) -> list[Any]:
    return [r for r in gateway.chain.records("platform") if r.event_type == "agent.action.closed"]


def test_an_action_that_a_rejection_closes_is_written_to_the_audit_chain(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("The refund was not approved."))
    waiting = paused_run(gateway)
    approval_id, _ = decide(gateway, approve=False)
    assert closed_actions(gateway) == []
    gateway.resume(waiting["id"])
    (record,) = closed_actions(gateway)
    assert record.actor == "sanvaya"
    assert record.payload == {
        "run_id": waiting["id"],
        "trace_id": waiting["trace_id"],
        "revision": 2,
        "tool": "issue_refund",
        "approval_id": approval_id,
        "decision": "REJECTED",
        "result": "the action was closed without running",
    } | {"action_id": record.payload["action_id"]}
    assert gateway.chain.problem("platform") is None


def test_a_resume_while_the_approval_is_still_pending_writes_nothing(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("The refund was not approved."))
    waiting = paused_run(gateway)
    again = gateway.resume(waiting["id"]).json()
    assert again["stop_reason"] == "approval_pending"
    assert closed_actions(gateway) == []
    decide(gateway, approve=False)
    gateway.resume(waiting["id"])
    assert len(closed_actions(gateway)) == 1


def test_a_record_is_written_only_when_the_loop_closed_the_action(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A rejection that arrives after the loop saw the approval as pending is not a closure."""
    from sanvaya.harness import service  # noqa: PLC0415

    gateway = agents(lookup(), refund(120), say("The refund was not approved."))
    waiting = paused_run(gateway)
    real = service.AgentRuns._write_closed

    def reject_late(self: Any, *args: Any) -> None:
        # The loop has stopped, still waiting; only now does a person reject the request.
        if not closed_actions(gateway) and not getattr(reject_late, "done", False):
            reject_late.done = True  # type: ignore[attr-defined]
            decide(gateway, approve=False)
        real(self, *args)

    monkeypatch.setattr(service.AgentRuns, "_write_closed", reject_late)
    again = gateway.resume(waiting["id"]).json()
    assert again["stop_reason"] == "approval_pending"
    assert closed_actions(gateway) == []
    gateway.resume(waiting["id"])
    assert len(closed_actions(gateway)) == 1


def test_an_expired_request_is_written_as_closed(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("The request expired."))
    waiting = paused_run(gateway)
    expire(gateway, waiting["approval"]["id"])
    gateway.resume(waiting["id"])
    (record,) = closed_actions(gateway)
    assert record.payload["decision"] == "EXPIRED"


def test_a_closure_that_a_failure_left_out_is_written_by_the_next_resume(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    from sanvaya.harness import service  # noqa: PLC0415

    gateway = agents(
        lookup(),
        refund(120),
        refund(150, refund_id="r-2"),
        say("Refunded 150 instead."),
    )
    waiting = paused_run(gateway)
    first_id, _ = decide(gateway, approve=False)
    real = service.AgentRuns._write_closed
    calls: list[int] = []

    def fail_once(self: Any, *args: Any) -> None:
        calls.append(1)
        if len(calls) == 1:
            raise OSError("the audit file could not be written")
        real(self, *args)

    monkeypatch.setattr(service.AgentRuns, "_write_closed", fail_once)
    second = gateway.resume(waiting["id"]).json()
    assert second["stop_reason"] == "approval_pending"  # the second refund waits in turn
    assert closed_actions(gateway) == []
    decide(gateway)
    done = gateway.resume(waiting["id"]).json()
    assert done["status"] == "completed"
    (record,) = closed_actions(gateway)
    assert (record.payload["approval_id"], record.payload["revision"]) == (first_id, 3)


def test_an_approved_action_is_not_written_as_closed(agents: Make) -> None:
    gateway = agents(lookup(), refund(120), say("Refunded 120 on A-1002."))
    waiting = paused_run(gateway)
    decide(gateway)
    gateway.resume(waiting["id"])
    assert closed_actions(gateway) == []


# ------------------------------------------------------------------ the verifier


def test_the_verifier_is_a_model_call_and_its_verdicts_are_recorded(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    accept = say(json.dumps({"decision": "ACCEPT", "reasons": ["fine"], "flags": []}))
    agent_list = agent_config(tmp_path)["agents"]
    agent_list[0]["verifier_route"] = "assistant"
    gateway = AgentGateway(
        write_config, tmp_path, [say("Nothing to refund."), accept], agents=agent_list
    )
    try:
        run = gateway.start().json()
        assert run["status"] == "completed"
        stopped = gateway.passport(run["id"])["stopped"]
        assert stopped["verifier"] == {"provider": "up", "model": "assistant-upstream"}
        assert stopped["verifier_verdicts"] == ["1: ACCEPT"]
        roles = [c["role"] for c in gateway.passport(run["id"])["knew"]["model_calls"]]
        assert roles == ["planner", "verifier"]
    finally:
        gateway.close()
        activate(None)


def _roles_of_a_run_with_a_lookup_first(
    write_config: WriteConfig, tmp_path: Path, verifier_runs: str | None
) -> tuple[list[str], list[str]]:
    accept = say(json.dumps({"decision": "ACCEPT", "reasons": ["fine"], "flags": []}))
    agent_list = agent_config(tmp_path)["agents"]
    agent_list[0]["verifier_route"] = "assistant"
    if verifier_runs is not None:
        agent_list[0]["verifier_runs"] = verifier_runs
    answers = [lookup(), accept, say("Nothing is owed."), accept]
    if verifier_runs == "final_answer":
        answers = [lookup(), say("Nothing is owed."), accept]
    gateway = AgentGateway(write_config, tmp_path, answers, agents=agent_list)
    try:
        run = gateway.start().json()
        assert (run["status"], run["final_answer"]) == ("completed", "Nothing is owed.")
        passport = gateway.passport(run["id"])
        roles = [c["role"] for c in passport["knew"]["model_calls"]]
        return roles, passport["stopped"]["verifier_verdicts"]
    finally:
        gateway.close()
        activate(None)


def test_the_verifier_runs_after_every_step_unless_told_otherwise(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    roles, verdicts = _roles_of_a_run_with_a_lookup_first(write_config, tmp_path, None)
    assert roles == ["planner", "verifier", "planner", "verifier"]
    assert verdicts == ["1: ACCEPT", "2: ACCEPT"]


def test_the_verifier_can_be_limited_to_a_proposed_answer(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    roles, verdicts = _roles_of_a_run_with_a_lookup_first(write_config, tmp_path, "final_answer")
    assert roles == ["planner", "planner", "verifier"]
    # The step with no answer is let through without a model call, and the Passport says so.
    assert verdicts == ["1: ACCEPT (not checked)", "2: ACCEPT"]


def test_a_proposed_answer_is_still_checked_and_can_be_turned_back(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    reject = say(json.dumps({"decision": "REJECT", "reasons": ["no evidence"], "flags": []}))
    accept = say(json.dumps({"decision": "ACCEPT", "reasons": ["fine"], "flags": []}))
    agent_list = agent_config(tmp_path)["agents"]
    agent_list[0]["verifier_route"] = "assistant"
    agent_list[0]["verifier_runs"] = "final_answer"
    gateway = AgentGateway(
        write_config,
        tmp_path,
        [say("A first answer."), reject, say("A better answer."), accept],
        agents=agent_list,
    )
    try:
        run = gateway.start().json()
        assert (run["status"], run["final_answer"]) == ("completed", "A better answer.")
        assert gateway.passport(run["id"])["stopped"]["verifier_verdicts"] == [
            "1: REJECT",
            "2: ACCEPT",
        ]
    finally:
        gateway.close()
        activate(None)


# ------------------------------------------------ findings of the review of 2026-12-02

FREEZE = """package freeze

import rego.v1

default decision := {"effect": "ALLOW", "reasons": ["no freeze"], "approval_tier": null}

decision := {
	"effect": "DENY",
	"reasons": ["a change freeze is in force"],
	"approval_tier": null,
} if {
\tinput.context.as_of >= "2020-01-01"
}
"""


def test_a_caller_cannot_use_as_of_to_step_around_a_rule_about_the_date(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    pack = tmp_path / "freeze"
    pack.mkdir()
    (pack / "freeze.rego").write_text(FREEZE, encoding="utf-8")
    agent_list = agent_config(tmp_path)["agents"]
    agent_list[0]["policy"]["pack"] = str(pack)
    agent_list[0]["policy"]["query"] = "data.freeze.decision"
    gateway = AgentGateway(
        write_config,
        tmp_path,
        [refund(10), say("Refused."), refund(10, refund_id="r-2"), say("Refused.")],
        agents=agent_list,
    )
    try:
        for extra in ({}, {"as_of": "1999-01-01T00:00:00+00:00"}):
            run = gateway.start(**extra).json()
            decisions = gateway.passport(run["id"])["replay"]["policy_decisions"]
            (decision,) = (d for d in decisions if d["tool"] == "issue_refund")
            assert (decision["effect"], decision["status"]) == ("DENY", "DENIED"), extra
    finally:
        gateway.close()
        activate(None)


def test_a_key_that_may_not_use_the_agents_route_may_not_run_the_agent(agents: Make) -> None:
    routes = [
        {"model": "assistant", "targets": [{"provider": "up", "model": "m"}], "retries": 0},
        {"model": "fast", "targets": [{"provider": "up", "model": "m"}], "retries": 0},
    ]
    only_fast = client_key_entry(agents=["refunds"], routes=["fast"])
    gateway = agents(say("hi"), routes=routes, client_keys=[only_fast])
    refused = gateway.start()
    assert (refused.status_code, refused.json()["error"]["code"]) == (404, "agent_not_found")
    both = client_key_entry(agents=["refunds"], routes=["fast", "assistant"])
    allowed = agents(say("done."), routes=routes, client_keys=[both]).start()
    assert (allowed.status_code, allowed.json()["status"]) == (200, "completed")


def test_a_key_in_a_tool_name_or_call_id_is_removed_from_the_passport(agents: Make) -> None:
    echoed = tool_call(f"tool_{PROVIDER_KEY}", {}, call_id=f"call_{PROVIDER_KEY}")
    gateway = agents(echoed, say("That tool does not exist."))
    run = gateway.start().json()
    assert PROVIDER_KEY not in gateway.row(run["id"]).body


def _many_refunds(order: str, amount: float, count: int) -> dict[str, Any]:
    answer = tool_call("issue_refund", {"order_id": order, "amount": amount, "refund_id": "r0"})
    calls = [
        {
            "id": f"call_r{n}",
            "type": "function",
            "function": {
                "name": "issue_refund",
                "arguments": json.dumps(
                    {"order_id": order, "amount": amount, "refund_id": f"r{n}"}
                ),
            },
        }
        for n in range(count)
    ]
    answer["choices"][0]["message"]["tool_calls"] = calls
    return answer


def _paper_refunds() -> list[dict[str, object]]:
    import sys  # noqa: PLC0415

    return [
        refund
        for name, module in sys.modules.items()
        if name.startswith("sanvaya_agent_")
        for refund in getattr(module, "PAPER_REFUNDS", [])
    ]


def test_refunds_that_add_up_to_more_than_the_order_are_not_issued(agents: Make) -> None:
    # Twenty refunds of 50 against an order of 40. Each would pass if judged alone.
    gateway = agents(lookup("A-1001"), _many_refunds("A-1001", 50, 20), say("done"))
    run = gateway.start().json()
    assert run["status"] != "failed", run
    assert sum(float(str(r["amount"])) for r in _paper_refunds()) == 0


def test_small_refunds_that_add_up_past_the_limit_ask_a_person(agents: Make) -> None:
    # Order A-1002 is 180. Each refund of 50 is within the automatic limit of 50, but the second
    # brings the order to 100, which is above it, so a person must decide.
    gateway = agents(lookup(), _many_refunds("A-1002", 50, 3), say("done"))
    run = gateway.start().json()
    paid = sum(float(str(r["amount"])) for r in _paper_refunds())
    assert paid <= 50, paid
    assert run["stop_reason"] == "approval_pending", run
