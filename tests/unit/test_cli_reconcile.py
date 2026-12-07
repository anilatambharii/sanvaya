"""``reconcile``: a person says whether an action happened when a tool's outcome is not known."""

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from keelgate.telemetry import activate

from agents import AgentGateway, agent_config, refund, say
from sanvaya.cli import main
from sanvaya.cli.expose import os_user
from support import ENV, WriteConfig
from terminal import at_a_terminal

TEAM = ["--team", "platform"]

# A tool that changes something and then fails, so that nobody can tell whether it happened.
TOOLS = '''
from keelgate.tools import SideEffect, ToolRegistry, tool
from pydantic import BaseModel, Field


class RefundIn(BaseModel):
    order_id: str = Field(min_length=1, max_length=64)
    amount: float = Field(gt=0, allow_inf_nan=False)
    refund_id: str = Field(min_length=1, max_length=64)


class RefundOut(BaseModel):
    refund_id: str


@tool(
    capability="refunds:paper_issue",
    side_effect=SideEffect.WRITE,
    idempotency_key=lambda a: a.refund_id,
    resource=lambda a: {"order_id": a.order_id, "amount": a.amount},
)
def issue_refund(args: RefundIn) -> RefundOut:
    """Issue a refund. Here the payment system never answers."""
    raise TimeoutError("the payment system did not answer")


def build_tools() -> ToolRegistry:
    registry = ToolRegistry()
    registry.register(issue_refund)
    return registry
'''


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {**ENV, "OTHER_KEY": "o" * 40, "PLAIN_KEY": "p" * 40}.items():
        monkeypatch.setenv(name, value)


@pytest.fixture
def unsettled(write_config: WriteConfig, tmp_path: Path) -> Iterator[tuple[AgentGateway, str, str]]:
    """A run that stopped because the outcome of its refund is not known."""
    tools = tmp_path / "unsure_tools.py"
    tools.write_text(TOOLS, encoding="utf-8")
    agent_list = agent_config(tmp_path)["agents"]
    agent_list[0]["tools"] = f"{tools}:build_tools"
    gateway = AgentGateway(
        write_config,
        tmp_path,
        [refund(30), say("The refund was settled by a person.")],
        agents=agent_list,
    )
    try:
        run = gateway.start().json()
        assert (run["status"], run["stop_reason"]) == ("paused", "outcome_unknown"), run
        yield gateway, run["id"], _action_id(gateway, run["id"])
    finally:
        gateway.close()
        activate(None)


def _action_id(gateway: AgentGateway, run_id: str) -> str:
    from keelgate.loop import ActionStatus, SqliteCheckpointStore  # noqa: PLC0415

    checkpoints = SqliteCheckpointStore(gateway.agents_dir / "checkpoints.sqlite")
    try:
        state = checkpoints.load("platform", run_id)
        assert state is not None
        (action,) = [a for a in state.actions if a.status is ActionStatus.UNKNOWN]
        return action.action_id
    finally:
        checkpoints.close()


def cli(gateway: AgentGateway, *args: str) -> int:
    return main([*args, *TEAM, "--config", str(gateway.tmp_path / "sanvaya.yaml")])


def settled(gateway: AgentGateway) -> list[Any]:
    return [r for r in gateway.chain.records("platform") if r.event_type == "agent.action.settled"]


def reconciled(gateway: AgentGateway) -> list[Any]:
    return [r for r in gateway.chain.records("platform") if r.event_type == "loop.reconciled"]


def test_an_action_with_an_unknown_outcome_is_listed(
    unsettled: tuple[AgentGateway, str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    gateway, run_id, action_id = unsettled
    assert cli(gateway, "reconcile", "list") == 0
    out = capsys.readouterr().out
    assert f"run {run_id}  action {action_id}  tool=issue_refund agent=refunds" in out


def test_a_person_can_say_that_it_happened_and_the_run_goes_on(
    unsettled: tuple[AgentGateway, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gateway, run_id, action_id = unsettled
    at_a_terminal(monkeypatch, "dana", "yes", action_id)
    assert cli(gateway, "reconcile", "settle", run_id, action_id) == 0
    assert "Settled." in capsys.readouterr().out
    (record,) = reconciled(gateway)
    assert record.actor == "dana"
    assert record.payload["executed"] is True and record.payload["action_id"] == action_id
    assert record.payload["run_id"] == run_id
    (ours,) = settled(gateway)
    assert ours.actor == "dana"
    assert ours.payload == {
        "run_id": run_id,
        "trace_id": ours.payload["trace_id"],
        "action_id": action_id,
        "tool": "issue_refund",
        "executed": True,
        "os_user": os_user(),
    }
    # Nothing is run again. The run is resumed and finishes.
    done = gateway.resume(run_id).json()
    assert (done["status"], done["final_answer"]) == (
        "completed",
        "The refund was settled by a person.",
    )
    assert gateway.chain.problem("platform") is None
    assert cli(gateway, "reconcile", "list") == 0
    assert "No action is waiting" in capsys.readouterr().out


def test_a_person_can_say_that_it_did_not_happen(
    unsettled: tuple[AgentGateway, str, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway, run_id, action_id = unsettled
    at_a_terminal(monkeypatch, "dana", "NO", action_id)
    assert cli(gateway, "reconcile", "settle", run_id, action_id) == 0
    (record,) = reconciled(gateway)
    assert record.payload["executed"] is False


@pytest.mark.parametrize(
    ("answers", "message"),
    [
        (("dana", "maybe", "ACTION"), "must be 'yes' or 'no'"),
        (("dana", "yes", "something else"), "Nothing was settled."),
        (("", "yes", "ACTION"), "a name is required"),
        (("dana", "yes"), "Nothing was settled."),
    ],
)
def test_nothing_is_settled_unless_every_question_is_answered(
    unsettled: tuple[AgentGateway, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    answers: tuple[str, ...],
    message: str,
) -> None:
    gateway, run_id, action_id = unsettled
    at_a_terminal(monkeypatch, *[action_id if a == "ACTION" else a for a in answers])
    assert cli(gateway, "reconcile", "settle", run_id, action_id) == 1
    assert message in capsys.readouterr().err
    assert reconciled(gateway) == []


def test_the_answer_is_read_back_before_the_action_id_is_asked(
    unsettled: tuple[AgentGateway, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gateway, run_id, action_id = unsettled
    at_a_terminal(monkeypatch, "dana", "no", action_id)
    assert cli(gateway, "reconcile", "settle", run_id, action_id) == 0
    assert "You said that the action did not happen. This cannot be undone." in (
        capsys.readouterr().out
    )


def test_a_run_that_changed_meanwhile_is_not_settled(
    unsettled: tuple[AgentGateway, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from keelgate.loop import Loop, StaleCheckpointError  # noqa: PLC0415

    gateway, run_id, action_id = unsettled

    async def changed(*_args: Any, **_kwargs: Any) -> None:
        raise StaleCheckpointError("the server saved the run first")

    monkeypatch.setattr(Loop, "reconcile", changed)
    at_a_terminal(monkeypatch, "dana", "yes", action_id)
    assert cli(gateway, "reconcile", "settle", run_id, action_id) == 1
    assert "the run changed meanwhile" in capsys.readouterr().err
    assert settled(gateway) == []


def test_it_cannot_be_done_without_a_terminal(
    unsettled: tuple[AgentGateway, str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    gateway, run_id, action_id = unsettled
    assert cli(gateway, "reconcile", "settle", run_id, action_id) == 1
    assert "interactive terminal" in capsys.readouterr().err
    assert reconciled(gateway) == []


def test_an_action_that_is_not_waiting_cannot_be_settled(
    unsettled: tuple[AgentGateway, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gateway, run_id, _ = unsettled
    at_a_terminal(monkeypatch, "dana", "yes", "nope")
    assert cli(gateway, "reconcile", "settle", run_id, "nope") == 1
    assert "not waiting to be settled" in capsys.readouterr().err
    assert cli(gateway, "reconcile", "settle", "no-such-run", "nope") == 1
    assert "no run" in capsys.readouterr().err
    assert reconciled(gateway) == []


def test_another_teams_runs_are_not_reachable(
    unsettled: tuple[AgentGateway, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    gateway, run_id, action_id = unsettled
    at_a_terminal(monkeypatch, "dana", "yes", action_id)
    path = str(gateway.tmp_path / "sanvaya.yaml")
    assert (
        main(["reconcile", "settle", run_id, action_id, "--team", "elsewhere", "--config", path])
        == 1
    )
    assert "no run" in capsys.readouterr().err
    assert reconciled(gateway) == []
