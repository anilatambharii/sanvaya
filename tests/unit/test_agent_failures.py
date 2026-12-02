"""What an agent run does when something around it goes wrong, and what extra context it keeps."""

import dataclasses
import json
import logging
import os
import sqlite3
import stat
from collections.abc import Callable
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from keelgate.approvals import ApprovalNotFoundError, ApprovalQueue
from keelgate.loop import NotReplayableError, Recording

from agents import AgentGateway, lookup, refund, say
from sanvaya.config.observability import PassportContent
from sanvaya.gateway.inference import Inference
from sanvaya.harness import AgentRuns
from sanvaya.harness.recording import RecordingGateway
from sanvaya.passport.models import Recorded
from sanvaya.redaction import Scrubber
from sanvaya.store import PassportRow, SqliteStore

Make = Callable[..., AgentGateway]
SOURCE = """
from datetime import UTC, datetime
from keelgate.context import ContextItem, ItemKind

class Notes:
    def retrieve(self, state):
        return [
            ContextItem.outside(
                ItemKind.DOCUMENT, "Refunds over 100 need a call to the customer.",
                item_id="doc:policy", published_at=datetime(2026, 1, 1, tzinfo=UTC),
                origin="docs:policy",
            ),
            ContextItem.outside(
                ItemKind.DOCUMENT, "Next year's policy: refunds are not allowed.",
                item_id="doc:future", published_at=datetime(2099, 1, 1, tzinfo=UTC),
                origin="docs:next-year",
            ),
        ]

def build():
    return Notes()
"""


def test_extra_context_is_offered_dated_and_only_what_fits_before_as_of_is_sent(
    agents: Make, tmp_path: Path
) -> None:
    source = tmp_path / "notes.py"
    source.write_text(SOURCE, "utf-8")
    config = agents().config["agents"]
    config[0]["context_sources"] = [f"{source}:build"]
    gateway = agents(say("Understood."), agents=config)
    run = gateway.start().json()
    assert run["status"] == "completed"
    sources = gateway.passport(run["id"])["knew"]["context_sources"]
    assert sorted((s["origin"], s["use"]) for s in sources) == [
        ("docs:next-year", "offered"),
        ("docs:policy", "offered"),
        ("docs:policy", "sent"),
    ]
    prompt = json.dumps(gateway.requests[0])
    assert "call to the customer" in prompt and "not allowed" not in prompt
    # It is outside text, so it reaches the model fenced and marked as data.
    assert '<untrusted id=\\"doc:policy\\"' in prompt


def test_a_failure_inside_the_server_is_recorded_without_its_text_and_frees_the_run(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = agents(lookup(), refund(30), say("Done."))

    async def broken(*_args: Any, **_kwargs: Any) -> Any:
        raise RuntimeError("words that must stay out of the record")

    monkeypatch.setattr(Inference, "agent_chat", broken)
    with pytest.raises(RuntimeError):
        gateway.start()
    (row,) = _rows(gateway)
    body = json.loads(row.body)
    assert (row.status, row.stop_reason) == ("failed", "internal_error")
    assert body["stopped"]["detail"] == "RuntimeError"
    assert "words that must stay out" not in row.body
    monkeypatch.undo()
    # Nothing is left half-held: another run starts and finishes.
    assert gateway.start().json()["status"] == "completed"


def _rows(gateway: AgentGateway) -> list[PassportRow]:
    return SqliteStore(gateway.database).passport_list(10)


def test_a_run_still_answers_when_its_approvals_cannot_be_read_for_the_passport(
    agents: Make, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    gateway = agents(lookup(), refund(30), say("Done."))

    def unreadable(*_args: Any, **_kwargs: Any) -> Any:
        raise OSError("disk trouble")

    monkeypatch.setattr(AgentRuns, "_decisions", staticmethod(unreadable))
    with caplog.at_level(logging.ERROR):
        run = gateway.start().json()
    assert run["status"] == "completed"
    replay = gateway.passport(run["id"])["replay"]
    assert replay["replayable"] is False and "could not be made" in replay["reason"]
    assert "could not be read" in caplog.text


def test_a_run_that_cannot_be_replayed_says_why(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refused(_self: Recording) -> None:
        raise NotReplayableError("step 2: a tool has no recorded result")

    monkeypatch.setattr(Recording, "check_replayable", refused)
    gateway = agents(lookup(), refund(30), say("Done."))
    run = gateway.start().json()
    replay = gateway.passport(run["id"])["replay"]
    assert replay["replayable"] is False
    assert replay["reason"].startswith("not replayable: step 2")


def test_a_request_that_cannot_be_read_is_not_shown_to_the_caller(
    agents: Make, monkeypatch: pytest.MonkeyPatch
) -> None:
    gateway = agents(lookup(), refund(120))
    run = gateway.start().json()
    assert run["approval"] is not None

    def gone(_self: ApprovalQueue, *_args: Any) -> Any:
        raise ApprovalNotFoundError("no such approval request")

    monkeypatch.setattr(ApprovalQueue, "get", gone)
    shown = gateway.get(run["id"]).json()
    assert (shown["status"], shown["approval"]) == ("paused", None)


def test_a_run_that_was_cut_off_is_shown_as_interrupted_and_can_be_resumed(
    agents: Make,
) -> None:
    gateway = agents(lookup(), refund(30), say("Done."))
    run = gateway.start().json()
    path = gateway.agents_dir / "checkpoints.sqlite"
    with closing(sqlite3.connect(path)) as db:
        seq, state = db.execute(
            "SELECT seq, state FROM loop_checkpoints ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        cut = json.loads(state)
        cut.update(stop_reason=None, phase="plan", final_answer=None, checkpoint_seq=seq + 1)
        db.execute(
            "INSERT INTO loop_checkpoints VALUES (?, ?, ?, ?)",
            ("platform", run["id"], seq + 1, json.dumps(cut)),
        )
        db.commit()
    shown = gateway.get(run["id"]).json()
    assert (shown["status"], shown["stop_reason"], shown["resumable"]) == (
        "interrupted",
        None,
        True,
    )


def test_a_passport_that_is_missing_is_not_found(agents: Make) -> None:
    gateway = agents(lookup(), refund(30), say("Done."))
    run = gateway.start().json()
    with closing(sqlite3.connect(gateway.database)) as db:
        db.execute("DELETE FROM passports")
        db.commit()
    response = gateway.call("GET", f"/v1/agent-runs/{run['id']}/passport")
    assert (response.status_code, response.json()["error"]["code"]) == (404, "run_not_found")


def test_agent_runs_cannot_be_built_without_the_files_they_continue_from(
    agents: Make,
) -> None:
    gateway = agents()
    without = dataclasses.replace(gateway.settings, agents_dir=None)
    with pytest.raises(ValueError, match="need a store"):
        AgentRuns.from_settings(
            without,
            inference=None,  # type: ignore[arg-type]
            passports=None,  # type: ignore[arg-type]
            tracing=None,  # type: ignore[arg-type]
            scrubber=Scrubber(),
            meter=None,  # type: ignore[arg-type]
            exposure=lambda: "not applicable",
        )


def test_a_tool_result_that_cannot_be_written_out_is_noted_as_not_kept() -> None:
    class Unwritable:
        def model_dump_json(self) -> str:
            raise ValueError("cannot")

    outcome = SimpleNamespace(call_id="c1", output=SimpleNamespace(unwrap_untrusted=Unwritable))
    gate = RecordingGateway(None, None, Scrubber(), PassportContent.REDACTED)  # type: ignore[arg-type]
    noted = gate._output_of("a_tool", outcome)  # type: ignore[arg-type]
    assert isinstance(noted, Recorded) and noted.recording == "not_kept"
    assert noted.sha256 == "not applicable"


@pytest.mark.skipif(os.name == "nt", reason="POSIX file permissions")
def test_the_files_a_run_continues_from_can_be_read_by_their_owner_only(agents: Make) -> None:
    gateway = agents()
    assert stat.S_IMODE(gateway.agents_dir.stat().st_mode) == 0o700
    for name in ("checkpoints", "approvals", "idempotency", "tool_costs"):
        mode = stat.S_IMODE((gateway.agents_dir / f"{name}.sqlite").stat().st_mode)
        assert mode == 0o600, name
