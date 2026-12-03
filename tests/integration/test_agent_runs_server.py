"""An agent run, over real sockets, from the first request to its replay.

The acceptance test of agent runs: a run that reaches an approval and is resumed gives one trace
at the collector and a Passport that is valid, sealed and replays.
"""

import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from agents import EXAMPLE, GOAL, agent_config, lookup, refund, say
from fake_provider import serving as run_server
from loopback import Reply, accept
from loopback import serving as stub
from passports import VALIDATOR
from sanvaya.cli import main
from sanvaya.config import load_config, load_settings
from sanvaya.config.settings import agents_dir_of
from sanvaya.gateway import base_url, build_server
from sanvaya.harness.runtime import CHECKPOINTS
from sanvaya.store import SqliteStore
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig
from terminal import at_a_terminal


def scripted(answers: list[dict[str, Any]]) -> Any:
    def reply(_path: str, _body: bytes) -> Reply:
        return 200, "application/json", json.dumps(answers.pop(0)).encode()

    return reply


def spans_in(bodies: list[bytes]) -> list[tuple[str, str]]:
    found = []
    for body in bodies:
        for resource in ExportTraceServiceRequest.FromString(body).resource_spans:
            for scope in resource.scope_spans:
                found.extend((span.name, span.trace_id.hex()) for span in scope.spans)
    return found


def test_a_run_with_an_approval_and_a_resume_is_one_trace_and_a_passport_that_replays(
    write_config: WriteConfig, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, free_port: int
) -> None:
    answers = [lookup(), refund(120), say("Refunded 120 on A-1002.")]
    with stub(scripted(answers)) as provider, stub(accept) as collector:
        data = agent_config(tmp_path)
        data["server"] = {"port": free_port}
        data["providers"] = {"up": {"type": "openai_compatible", "base_url": f"{provider.url}/v1"}}
        data["telemetry"] = {"traces_url": f"{collector.url}/v1/traces"}
        data["agents"][0]["tools"] = f"{EXAMPLE / 'tools.py'}:build_tools"
        path = write_config(data)
        monkeypatch.setenv("OTHER_KEY", "o" * 40)
        monkeypatch.setenv("PLAIN_KEY", "p" * 40)
        for name, value in ENV.items():
            monkeypatch.setenv(name, value)
        settings = load_settings(path, {**ENV, "OTHER_KEY": "o" * 40, "PLAIN_KEY": "p" * 40})

        with (
            run_server(build_server(settings)),
            httpx.Client(
                base_url=base_url(settings),
                headers={"Authorization": f"Bearer {CLIENT_KEY}"},
                trust_env=False,
                timeout=30,
            ) as client,
        ):
            waiting = client.post("/v1/agent-runs", json={"agent": "refunds", "goal": GOAL}).json()
            assert waiting["stop_reason"] == "approval_pending", waiting
            approval_id = waiting["approval"]["id"]

            # A person decides, in a terminal, outside the server.
            at_a_terminal(monkeypatch, "dana", approval_id)
            assert (
                main(
                    [
                        "approvals",
                        "approve",
                        approval_id,
                        "--team",
                        "platform",
                        "--config",
                        str(path),
                    ]
                )
                == 0
            )

            done = client.post(f"/v1/agent-runs/{waiting['id']}/resume", json={}).json()
            assert (done["status"], done["final_answer"]) == (
                "completed",
                "Refunded 120 on A-1002.",
            )
            served = client.get(f"/v1/agent-runs/{done['id']}/passport").json()
        # The server has stopped, so the spans it was holding have been sent.
        run_id, trace_id = done["id"], done["trace_id"]
        assert trace_id == waiting["trace_id"]

        store = SqliteStore(tmp_path / "agents.db")
        for revision in (1, 2):
            row = store.passport_get(run_id, revision)
            assert row is not None
            VALIDATOR.validate(json.loads(row.body))
        assert served == json.loads(store.passport_get(run_id, 2).body)  # type: ignore[union-attr]
        for revision in ("1", "2"):
            assert (
                main(["passport", "verify", run_id, "--revision", revision, "--config", str(path)])
                == 0
            )
        assert main(["passport", "replay", run_id, "--config", str(path)]) == 0

        # The checkpoints are not sealed, so editing them is not caught by 'verify'. Replay
        # compares them with the hashes in the Passport, and must notice.
        agents = agents_dir_of(load_config(path), path.parent)
        assert agents is not None
        with closing(sqlite3.connect(agents / CHECKPOINTS)) as db, db:
            db.execute("UPDATE loop_checkpoints SET state = replace(state, '120', '9999')")
        assert main(["passport", "replay", run_id, "--config", str(path)]) == 1

        spans = spans_in([body for _path, _headers, body in collector.requests])
        # The approval command ran in this process, so its own span is exported too. In use it
        # is a separate process with no tracing.
        spans = [span for span in spans if span[0] != "keelgate.approval.approve"]
        names = [name for name, _ in spans]
        assert {trace for _, trace in spans} == {trace_id}, spans
        assert names.count("invoke_agent refunds") == 2  # the start and the resume
        assert {"chat assistant", "execute_tool issue_refund"} <= set(names)
        everything = b"".join(body for _path, _headers, body in collector.requests)
        for private in (GOAL, "Refunded 120", PROVIDER_KEY, CLIENT_KEY, "Robin"):
            assert private.encode() not in everything, private

        # The model was asked three times. It saw the order only after it had looked it up.
        assert len(provider.requests) == 3
        assert b"Robin" not in provider.requests[0][2]
        assert all(b"Robin" in body for _p, _h, body in provider.requests[1:])
