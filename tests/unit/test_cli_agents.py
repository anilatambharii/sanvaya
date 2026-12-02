"""The commands for agent runs: ``approvals``, ``passport replay`` and what ``check`` shows."""

import json
import re
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from keelgate.approvals import ApprovalQueue, SqliteApprovalStore

from agents import EXAMPLE, AgentGateway, agent_config, lookup, refund, say
from sanvaya.cli import main
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig
from terminal import at_a_terminal

TEAM = ["--team", "platform"]
Make = Callable[..., AgentGateway]


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in {**ENV, "OTHER_KEY": "o" * 40, "PLAIN_KEY": "p" * 40}.items():
        monkeypatch.setenv(name, value)


def cli(gateway: AgentGateway, *args: str, team: bool = False) -> int:
    path = str(gateway.tmp_path / "sanvaya.yaml")
    return main([*args, *(TEAM if team else []), "--config", path])


def waiting(gateway: AgentGateway) -> tuple[dict[str, Any], str]:
    run: dict[str, Any] = gateway.start().json()
    return run, run["approval"]["id"]


def state_of(gateway: AgentGateway, approval_id: str) -> str:
    store = SqliteApprovalStore(gateway.agents_dir / "approvals.sqlite")
    try:
        return ApprovalQueue(store=store).get("platform", approval_id).status.value
    finally:
        store.close()


# -------------------------------------------------------------------------- check and up


def test_check_lists_each_agent_with_its_tools_and_says_what_it_runs_in(
    agents: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents()
    assert cli(gateway, "check") == 0
    out = capsys.readouterr().out
    assert "agent:       refunds -> route assistant, tools: issue_refund (WRITE)" in out
    assert "lookup_order (READ)" in out
    assert "paper and simulation only" in out
    assert PROVIDER_KEY not in out and CLIENT_KEY not in out


def test_an_agent_that_cannot_be_loaded_stops_check_and_up(
    agents: Make, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = agents().config
    data["agents"][0]["tools"] = str(tmp_path / "gone.py") + ":build"
    (tmp_path / "sanvaya.yaml").write_text(yaml.safe_dump(data), "utf-8")
    for command in ("check", "up"):
        assert main([command, "--config", str(tmp_path / "sanvaya.yaml")]) == 1
        assert "error: agents:" in capsys.readouterr().err


# ------------------------------------------------------------------------ approvals


def test_what_is_waiting_can_be_listed_and_shown(
    agents: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents(lookup(), refund(120, text="Refund the difference."))
    run, approval_id = waiting(gateway)
    capsys.readouterr()
    assert cli(gateway, "approvals", "list", team=True) == 0
    listed = capsys.readouterr().out
    assert approval_id in listed and "issue_refund" in listed and "ONE_CLICK" in listed
    assert cli(gateway, "approvals", "show", approval_id, team=True) == 0
    shown = capsys.readouterr().out
    assert f"run {run['id']}" in shown
    assert '"amount": 120' in shown and "Refund the difference." in shown
    assert "above the limit that needs no approval" in shown


def test_text_from_the_model_cannot_drive_the_terminal(
    agents: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    attack = "\x1b[2J\x1b]0;owned\x07\x9b31m approve me"
    gateway = agents(lookup(), refund(120, text=attack))
    _, approval_id = waiting(gateway)
    capsys.readouterr()
    cli(gateway, "approvals", "show", approval_id, team=True)
    shown = capsys.readouterr().out
    assert not re.search(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]", shown.replace("\n", ""))
    assert "approve me" in shown


def test_an_approval_is_given_at_a_terminal_and_the_run_can_then_continue(
    agents: Make, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents(lookup(), refund(120), say("Refunded."))
    run, approval_id = waiting(gateway)
    at_a_terminal(monkeypatch, "dana", approval_id)
    assert cli(gateway, "approvals", "approve", approval_id, team=True) == 0
    assert "Approved" in capsys.readouterr().out
    assert state_of(gateway, approval_id) == "APPROVED"
    assert gateway.resume(run["id"]).json()["status"] == "completed"
    decided = [r for r in gateway.chain.records("platform") if r.event_type == "approval.decided"]
    assert len(decided) == 1 and decided[0].actor == "dana"
    assert gateway.chain.problem("platform") is None
    (approval,) = gateway.passport(run["id"], 2)["replay"]["approvals"]
    assert (approval["approver"], approval["decision"]) == ("dana", "CONSUMED")


def test_a_long_name_with_control_characters_is_cut_and_cleaned(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = agents(lookup(), refund(120), say("Done."))
    run, approval_id = waiting(gateway)
    at_a_terminal(monkeypatch, "\x1b[31m" + "d" * 300, approval_id)
    assert cli(gateway, "approvals", "approve", approval_id, team=True) == 0
    gateway.resume(run["id"])
    (approval,) = gateway.passport(run["id"], 2)["replay"]["approvals"]
    assert approval["approver"] == "[31m" + "d" * 124


def test_a_rejection_is_given_at_a_terminal_and_the_action_never_runs(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = agents(lookup(), refund(120), say("Not refunded."))
    run, approval_id = waiting(gateway)
    at_a_terminal(monkeypatch, "dana", approval_id)
    assert cli(gateway, "approvals", "reject", approval_id, team=True) == 0
    assert state_of(gateway, approval_id) == "REJECTED"
    assert gateway.resume(run["id"]).json()["final_answer"] == "Not refunded."


def test_nothing_is_decided_without_a_terminal(
    agents: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents(lookup(), refund(120))
    _, approval_id = waiting(gateway)
    for verb in ("approve", "reject"):
        assert cli(gateway, "approvals", verb, approval_id, team=True) == 1
        assert "interactive terminal" in capsys.readouterr().err
    assert state_of(gateway, approval_id) == "PENDING"


@pytest.mark.parametrize(
    "answers", [("dana", "not-the-id"), ("", "ID"), ("dana", ""), ("dana",)], ids=str
)
def test_nothing_is_decided_unless_the_answers_are_complete_and_right(
    agents: Make, monkeypatch: pytest.MonkeyPatch, answers: tuple[str, ...]
) -> None:
    gateway = agents(lookup(), refund(120))
    _, approval_id = waiting(gateway)
    typed = tuple(approval_id if a == "ID" else a for a in answers)
    at_a_terminal(monkeypatch, *typed)
    assert cli(gateway, "approvals", "approve", approval_id, team=True) == 1
    assert state_of(gateway, approval_id) == "PENDING"


def test_a_request_that_needs_a_signoff_needs_its_code(
    agents: Make,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    strict = tmp_path / "strict"
    strict.mkdir()
    rego = (EXAMPLE / "policy" / "refunds.rego").read_text("utf-8")
    (strict / "refunds.rego").write_text(rego.replace("ONE_CLICK", "EXPLICIT_SIGNOFF"), "utf-8")
    config = agents().config["agents"]
    config[0]["policy"]["pack"] = str(strict)
    gateway = agents(lookup(), refund(120), agents=config)
    _, approval_id = waiting(gateway)
    store = SqliteApprovalStore(gateway.agents_dir / "approvals.sqlite")
    code = ApprovalQueue(store=store).get("platform", approval_id).signoff_code
    store.close()

    at_a_terminal(monkeypatch, "dana", approval_id, "00000000")
    assert cli(gateway, "approvals", "approve", approval_id, team=True) == 1
    assert "approval_signoff_invalid" in capsys.readouterr().err
    assert state_of(gateway, approval_id) == "PENDING"

    at_a_terminal(monkeypatch, "dana", approval_id, code)
    assert cli(gateway, "approvals", "approve", approval_id, team=True) == 0
    assert state_of(gateway, approval_id) == "APPROVED"


def test_the_team_must_be_named_when_there_are_client_keys(
    agents: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents(lookup(), refund(120))
    waiting(gateway)
    assert cli(gateway, "approvals", "list") == 1
    assert "--team" in capsys.readouterr().err


def test_another_team_sees_nothing_of_a_request(
    agents: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents(lookup(), refund(120))
    _, approval_id = waiting(gateway)
    capsys.readouterr()
    path = str(gateway.tmp_path / "sanvaya.yaml")
    assert main(["approvals", "list", "--team", "elsewhere", "--config", path]) == 0
    assert "Nothing is waiting" in capsys.readouterr().out
    assert main(["approvals", "show", approval_id, "--team", "elsewhere", "--config", path]) == 1
    assert "no such approval request" in capsys.readouterr().err


def test_without_any_request_there_is_nothing_to_read(
    write_config: WriteConfig, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    data = agent_config(tmp_path)
    path = str(write_config(data))
    assert main(["approvals", "list", "--team", "platform", "--config", path]) == 1
    assert "no agent run has asked" in capsys.readouterr().err
    data["agents"], data["client_keys"] = [], []
    path = str(write_config(data))
    assert main(["approvals", "list", "--team", "platform", "--config", path]) == 1
    assert "no agents in the configuration" in capsys.readouterr().err


# --------------------------------------------------------------------------- passports


def test_passports_of_a_resumed_run_can_be_listed_shown_verified_and_replayed(
    agents: Make, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents(lookup(), refund(120), say("Refunded 120."))
    run, approval_id = waiting(gateway)
    at_a_terminal(monkeypatch, "dana", approval_id)
    cli(gateway, "approvals", "approve", approval_id, team=True)
    gateway.resume(run["id"])
    capsys.readouterr()

    assert cli(gateway, "passport", "list") == 0
    listed = capsys.readouterr().out
    assert f"{run['id']}  r1 paused" in listed and f"{run['id']}  r2 completed" in listed

    assert cli(gateway, "passport", "show", run["id"], "--revision", "1") == 0
    assert json.loads(capsys.readouterr().out)["header"]["revision"] == 1
    assert cli(gateway, "passport", "show", run["id"]) == 0
    assert json.loads(capsys.readouterr().out)["header"]["revision"] == 2
    assert cli(gateway, "passport", "show", run["id"], "--revision", "9") == 1
    assert "revision 9" in capsys.readouterr().err

    for revision in ("1", "2"):
        assert cli(gateway, "passport", "verify", run["id"], "--revision", revision) == 0
    assert "OK. The record matches" in capsys.readouterr().out

    assert cli(gateway, "passport", "replay", run["id"]) == 0
    assert "The replay matches the run" in capsys.readouterr().out


def test_a_run_that_is_still_waiting_cannot_be_replayed(
    agents: Make, capsys: pytest.CaptureFixture[str]
) -> None:
    gateway = agents(lookup(), refund(120))
    run, _ = waiting(gateway)
    capsys.readouterr()
    assert cli(gateway, "passport", "replay", run["id"]) == 1
    assert "not replayable" in capsys.readouterr().err
