"""``sanvaya passport``, and what reaches the audit chain about exposure."""

import asyncio
import json
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any

import httpx
import pytest

from mocked_gateway import QUESTION, json_answer
from passports import VALIDATOR, Recording, completion
from sanvaya.audit import SERVER_TENANT, AuditChain
from sanvaya.cli import main
from sanvaya.config import ConfigError, load_settings
from sanvaya.exposure import ApprovalStore, ExposureError, ExposureGuard, surface_of
from sanvaya.gateway import build_server, create_app
from sanvaya.store import SqliteStore, StoreError
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig, client_key_entry
from terminal import at_a_terminal


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SANVAYA_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def recorded(write_config: WriteConfig, tmp_path: Path) -> tuple[Recording, str, str]:
    """A configuration whose gateway has handled one request."""
    recording = Recording(write_config, tmp_path)
    question = {"role": "user", "content": "colour \x1b[31m red"}
    recording.gateway.answers.append(json_answer(completion()))
    run_id = recording.gateway.chat(question).headers["x-sanvaya-run-id"]
    return recording, str(tmp_path / "sanvaya.yaml"), run_id


def test_list_show_verify(
    recorded: tuple[Recording, str, str],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _, config, run_id = recorded
    for name in ENV:
        monkeypatch.delenv(name)  # reading Passports needs no keys

    assert main(["passport", "list", "--config", config]) == 0
    listed = capsys.readouterr().out
    assert run_id in listed
    assert "completed" in listed
    assert "team=platform route=m" in listed

    assert main(["passport", "show", run_id, "--config", config]) == 0
    shown = capsys.readouterr().out
    VALIDATOR.validate(json.loads(shown))
    assert "\x1b" not in shown  # text from a request cannot steer the terminal
    assert "\\u001b[31m" in shown

    assert main(["passport", "verify", run_id, "--config", config]) == 0
    verified = capsys.readouterr().out
    assert "matches its entry in the audit chain" in verified
    assert "cannot show that nothing was removed" in verified


def test_verify_fails_on_an_edited_record(
    recorded: tuple[Recording, str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    recording, config, run_id = recorded
    with closing(sqlite3.connect(recording.path)) as db, db:
        db.execute("UPDATE passports SET body = replace(body, 'completed', 'cancelled')")
        db.execute("UPDATE passports SET status = 'cancelled'")
    assert main(["passport", "verify", run_id, "--config", config]) == 1
    assert "error:" in capsys.readouterr().err


@pytest.mark.parametrize(
    "column",
    ["team = 'someone-else'", "route = 'evil'", "started_at = 1", "stop_reason = 'error'"],
)
def test_verify_fails_when_a_column_that_list_and_replay_trust_was_changed(
    column: str, recorded: tuple[Recording, str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    recording, config, run_id = recorded
    with closing(sqlite3.connect(recording.path)) as db, db:
        db.execute(f"UPDATE passports SET {column}")  # noqa: S608 - fixed test values
    assert main(["passport", "verify", run_id, "--config", config]) == 1
    assert "columns differ from the record" in capsys.readouterr().err


@pytest.mark.parametrize(
    "body",
    [
        '{"a":' * 5000 + "1" + "}" * 5000,
        '{"passport_version":"0","x":' + "[" * 200 + "1" + "]" * 200 + "}",
        '{"n":' + "9" * 5000 + "}",
    ],
    ids=["deep-object", "deep-array", "huge-integer"],
)
def test_a_hostile_record_is_reported_and_does_not_crash_show_or_verify(
    body: str, recorded: tuple[Recording, str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    recording, config, run_id = recorded
    with closing(sqlite3.connect(recording.path)) as db, db:
        db.execute("UPDATE passports SET body = ?", (body,))
    # Showing JSON that is merely odd is not an error. It must not crash.
    assert main(["passport", "show", run_id, "--config", config]) in (0, 1)
    capsys.readouterr()
    assert main(["passport", "verify", run_id, "--config", config]) == 1
    assert "error:" in capsys.readouterr().err


def test_limit(recorded: tuple[Recording, str, str], capsys: pytest.CaptureFixture[str]) -> None:
    recording, config, first = recorded
    recording.gateway.answers.append(json_answer(completion()))
    second = recording.gateway.chat().headers["x-sanvaya-run-id"]
    assert main(["passport", "list", "--limit", "1", "--config", config]) == 0
    listed = capsys.readouterr().out
    assert second in listed
    assert first not in listed


@pytest.mark.parametrize("limit", ["0", "-1", "many", "10001"])
def test_a_bad_limit_is_refused(limit: str) -> None:
    with pytest.raises(SystemExit):
        main(["passport", "list", "--limit", limit])


def test_what_is_missing_is_said(
    write_config: WriteConfig, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert main(["passport", "list", "--config", str(write_config())]) == 1
    assert "no 'store'" in capsys.readouterr().err

    config = str(write_config(store={"sqlite_path": "s.db"}))
    assert main(["passport", "list", "--config", config]) == 1
    assert "no database yet" in capsys.readouterr().err
    assert not (tmp_path / "s.db").exists()  # reading creates nothing

    SqliteStore(tmp_path / "s.db").open()
    assert main(["passport", "list", "--config", config]) == 0
    assert "No Passports yet." in capsys.readouterr().out
    assert main(["passport", "show", "abc", "--config", config]) == 1
    assert "no Passport has the run id 'abc'" in capsys.readouterr().err


def test_a_database_from_before_passports(
    write_config: WriteConfig, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    sqlite3.connect(tmp_path / "s.db").close()
    config = str(write_config(store={"sqlite_path": "s.db"}))
    assert main(["passport", "list", "--config", config]) == 1
    assert "since the last upgrade?" in capsys.readouterr().err


def test_verify_needs_the_audit_log(
    recorded: tuple[Recording, str, str], capsys: pytest.CaptureFixture[str]
) -> None:
    recording, config, run_id = recorded
    recording.chain.path.unlink()
    assert main(["passport", "verify", run_id, "--config", config]) == 1
    assert "no audit log" in capsys.readouterr().err
    assert not recording.chain.path.exists()


def test_the_audit_log_must_be_its_own_file_outside_any_repository(
    write_config: WriteConfig, tmp_path: Path
) -> None:
    same = write_config(store={"sqlite_path": "s.db", "audit_path": "s.db"})
    with pytest.raises(ConfigError) as caught:
        load_settings(same, ENV)
    assert "must not be the same file" in "\n".join(caught.value.problems)

    (tmp_path / "repo" / ".git").mkdir(parents=True)
    inside = write_config(store={"sqlite_path": "s.db", "audit_path": "repo/a.db"})
    with pytest.raises(ConfigError) as caught:
        load_settings(inside, ENV)
    assert "store.audit_path: must be outside any Git" in "\n".join(caught.value.problems)

    (tmp_path / "folder").mkdir()
    folder = write_config(store={"sqlite_path": "s.db", "audit_path": "folder"})
    with pytest.raises(ConfigError) as caught:
        load_settings(folder, ENV)
    assert "store.audit_path: is a directory" in "\n".join(caught.value.problems)


def test_a_server_whose_audit_log_cannot_be_used_does_not_start(
    write_config: WriteConfig, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    (tmp_path / "s.audit").write_bytes(b"this is not a database, and long enough to be read")
    path = write_config(store={"sqlite_path": "s.db", "audit_path": "s.audit"})
    with pytest.raises(StoreError, match="the audit log failed"):
        create_app(load_settings(path, ENV))
    assert main(["up", "--config", str(path)]) == 1
    assert "error: store: the audit log failed" in capsys.readouterr().err


# ---------------------------------------------------------------- exposure


@pytest.fixture
def exposed(write_config: WriteConfig, tmp_path: Path) -> str:
    return str(
        write_config(
            server={"tls": {"mode": "proxy"}},
            client_keys=[client_key_entry()],
            store={"sqlite_path": str(tmp_path / "s.db")},
        )
    )


def chained(tmp_path: Path) -> list[tuple[str, str, dict[str, Any]]]:
    records = AuditChain(tmp_path / "s.db.audit").records(SERVER_TENANT)
    return [(r.event_type, r.actor, r.payload) for r in records]


def approve(config: str, monkeypatch: pytest.MonkeyPatch) -> int:
    at_a_terminal(monkeypatch, "A Person", "demo", "8h", "127.0.0.1:8080")
    return main(["expose", "approve", "--config", config])


def test_approval_and_revocation_reach_the_chain(
    exposed: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert approve(exposed, monkeypatch) == 0
    assert main(["expose", "revoke", "--config", exposed]) == 0
    (approved, revoked) = chained(tmp_path)
    assert approved[:2] == ("exposure.approved", "A Person")
    assert approved[2]["method"] == "interactive"
    assert approved[2]["approved_by"] == "A Person"
    assert revoked[0] == "exposure.revoked"
    assert revoked[2]["approval_id"] == approved[2]["approval_id"]
    assert AuditChain(tmp_path / "s.db.audit").problem(SERVER_TENANT) is None
    assert PROVIDER_KEY not in json.dumps([approved, revoked])


def test_no_approval_without_the_chain(
    exposed: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.setattr(AuditChain, "append", _fail)
    assert approve(exposed, monkeypatch) == 1
    assert "the audit chain cannot be written" in capsys.readouterr().err
    assert main(["expose", "status", "--config", exposed]) == 1


def _fail(*_: Any, **__: Any) -> None:
    raise StoreError("the audit log failed")


def test_an_approval_that_cannot_be_saved_is_noted_as_such(
    exposed: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse(*_: Any) -> None:
        raise ExposureError("the approval could not be saved")

    monkeypatch.setattr(ApprovalStore, "save", refuse)
    assert approve(exposed, monkeypatch) == 1
    assert [event for event, _, _ in chained(tmp_path)] == [
        "exposure.approved",
        "exposure.approval_not_saved",
    ]


def test_both_failing_still_ends_cleanly(
    exposed: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls: list[str] = []

    def once(_: AuditChain, __: str, event: str, *___: Any) -> None:
        calls.append(event)
        if len(calls) > 1:
            raise StoreError("the audit log failed")

    def refuse(*_: Any) -> None:
        raise ExposureError("the approval could not be saved")

    monkeypatch.setattr(AuditChain, "append", once)
    monkeypatch.setattr(ApprovalStore, "save", refuse)
    assert approve(exposed, monkeypatch) == 1
    errors = capsys.readouterr().err
    assert "an approval that was not saved" in errors
    assert "error: the approval could not be saved" in errors


@pytest.mark.parametrize("broken", ["config", "chain"])
def test_revoking_works_when_the_chain_cannot_be_written(
    exposed: str,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    broken: str,
) -> None:
    assert approve(exposed, monkeypatch) == 0
    if broken == "config":
        Path(exposed).write_text("not: a config", encoding="utf-8")
    else:
        monkeypatch.setattr(AuditChain, "append", _fail)
    capsys.readouterr()
    assert main(["expose", "revoke", "--config", exposed]) == 0
    output = capsys.readouterr()
    assert "Revoked" in output.out
    assert "the revocation is not in the audit chain" in output.err


def test_passports_carry_the_approval(
    exposed: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert approve(exposed, monkeypatch) == 0
    settings = load_settings(Path(exposed), ENV)
    approvals = ApprovalStore.from_environment(
        {"SANVAYA_STATE_DIR": str(tmp_path / "state")}, Path(exposed)
    )
    guard = ExposureGuard(approvals, surface_of(settings))
    app = create_app(
        settings,
        guard,
        transport=lambda _: httpx.MockTransport(lambda _: json_answer(completion())),
    )

    async def send() -> httpx.Response:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://gateway") as client:
            body = {"model": "fast", "messages": [QUESTION]}
            headers = {"Authorization": f"Bearer {CLIENT_KEY}"}
            return await client.post("/v1/chat/completions", json=body, headers=headers)

    assert asyncio.run(send()).status_code == 200
    (row,) = SqliteStore(tmp_path / "s.db").passport_list(10)
    passport = json.loads(row.body)
    VALIDATOR.validate(passport)
    assert passport["allowed"]["exposure"] == {
        "approval_id": guard.approval.approval_id,
        "method": "interactive",
        "approved_by": "A Person",
        "approved_at": guard.approval.approved_at.isoformat(),
        "expires_at": guard.approval.expires_at.isoformat(),
    }


def test_the_server_records_its_approval_in_the_chain(
    exposed: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert approve(exposed, monkeypatch) == 0
    monkeypatch.setattr("sanvaya.gateway.server.Server.run", lambda self: None)
    main(["up", "--config", exposed])
    events = chained(tmp_path)
    assert [event for event, _, _ in events] == ["exposure.approved", "exposure.server_started"]
    assert events[1][2]["approval_id"] == events[0][2]["approval_id"]


def test_a_stop_is_recorded_even_if_the_chain_then_fails(
    exposed: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    assert approve(exposed, monkeypatch) == 0
    store = ApprovalStore.from_environment(
        {"SANVAYA_STATE_DIR": str(tmp_path / "state")}, Path(exposed)
    )
    server = build_server(load_settings(Path(exposed), ENV), store)
    assert server.exposure is not None
    server._log_stop(server.exposure, "the approval expired")
    assert chained(tmp_path)[-1][0] == "exposure.server_stopped"
    assert chained(tmp_path)[-1][2]["detail"] == "the approval expired"
    monkeypatch.setattr(AuditChain, "append", _fail)
    server._log_stop(server.exposure, "the approval expired")
    assert "the audit chain could not be written" in caplog.text
