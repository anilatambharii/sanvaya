"""``sanvaya expose``, and what ``check`` and ``up`` say about exposure."""

import io
from datetime import timedelta
from pathlib import Path

import pytest

from sanvaya.cli import expose, main
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig, client_key_entry
from terminal import at_a_terminal


@pytest.fixture(autouse=True)
def environment(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)
    monkeypatch.setenv("SANVAYA_STATE_DIR", str(tmp_path / "state"))


@pytest.fixture
def config(write_config: WriteConfig) -> str:
    return str(write_config(server={"tls": {"mode": "proxy"}}, client_keys=[client_key_entry()]))


def run(*args: str, config: str) -> int:
    return main([*args, "--config", config])


def test_up_refuses_and_says_how_to_approve(
    config: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("up", config=config) == 1
    errors = capsys.readouterr().err
    assert "there is no approval" in errors
    assert "sanvaya expose approve" in errors
    assert "listening on" not in errors


def test_check_and_status_report_a_missing_approval(
    config: str, capsys: pytest.CaptureFixture[str]
) -> None:
    assert run("check", config=config) == 0
    assert "exposure:    NOT approved (there is no approval)" in capsys.readouterr().out
    assert run("expose", "status", config=config) == 1
    assert "NOT approved" in capsys.readouterr().out


def test_approve_needs_a_terminal(
    config: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("sys.stdin", io.StringIO("name\nreason\n1h\n127.0.0.1:8080\n"))
    assert run("expose", "approve", config=config) == 1
    assert "interactive terminal" in capsys.readouterr().err
    assert run("expose", "status", config=config) == 1


@pytest.mark.parametrize("flag", ["--yes", "-y", "--force", "--non-interactive", "--approve"])
def test_there_is_no_flag_that_skips_the_questions(flag: str, config: str) -> None:
    with pytest.raises(SystemExit):
        main(["expose", "approve", "--config", config, flag])


def test_approve_status_revoke(
    config: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    at_a_terminal(monkeypatch, "A Person", "demo", "8h", "127.0.0.1:8080")
    assert run("expose", "approve", config=config) == 0
    shown = capsys.readouterr()
    assert "listens on:  127.0.0.1:8080" in shown.out
    assert "client key:  app (team platform), routes: fast, smart" in shown.out
    assert "does not see firewalls, tunnels" in shown.out
    assert PROVIDER_KEY not in shown.out + shown.err
    assert CLIENT_KEY not in shown.out + shown.err

    assert run("expose", "status", config=config) == 0
    assert "approved by A Person until" in capsys.readouterr().out

    assert run("expose", "revoke", config=config) == 0
    assert "Revoked" in capsys.readouterr().out
    assert run("expose", "status", config=config) == 1
    assert run("expose", "revoke", config=config) == 0
    assert "no approval to revoke" in capsys.readouterr().out


@pytest.mark.parametrize(
    "answers",
    [
        ("", "reason", "8h", "127.0.0.1:8080"),
        ("name", "", "8h", "127.0.0.1:8080"),
        ("name", "reason", "forever", "127.0.0.1:8080"),
        ("name", "reason", "91d", "127.0.0.1:8080"),
        ("name", "reason", "8h", "yes"),
        ("name", "reason", "8h"),  # end of input
        (),
    ],
)
def test_incomplete_or_wrong_answers_approve_nothing(
    answers: tuple[str, ...], config: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    at_a_terminal(monkeypatch, *answers)
    assert run("expose", "approve", config=config) == 1
    assert run("expose", "status", config=config) == 1


def test_a_local_configuration_needs_no_approval(
    write_config: WriteConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    local = str(write_config())
    for action in ("approve", "status"):
        assert run("expose", action, config=local) == 0
        assert "No approval is needed" in capsys.readouterr().out
    assert run("check", config=local) == 0
    assert "exposure:    this machine only" in capsys.readouterr().out


def test_revoke_works_with_a_broken_configuration(
    config: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    at_a_terminal(monkeypatch, "name", "reason", "1h", "127.0.0.1:8080")
    assert run("expose", "approve", config=config) == 0
    Path(config).write_text("not: [valid", encoding="utf-8")
    assert run("expose", "revoke", config=config) == 0
    assert "Revoked" in capsys.readouterr().out


def test_a_state_dir_in_a_repository_is_reported(
    config: str,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    (tmp_path / "repo" / ".git").mkdir(parents=True)
    monkeypatch.setenv("SANVAYA_STATE_DIR", str(tmp_path / "repo"))
    at_a_terminal(monkeypatch, "name", "reason", "1h", "127.0.0.1:8080")
    assert run("expose", "approve", config=config) == 1
    assert "outside any Git repository" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("8h", timedelta(hours=8)),
        (" 90d ", timedelta(days=90)),
        ("2161h", None),
        ("0h", None),
        ("1w", None),
        ("-1d", None),
        ("", None),
    ],
)
def test_parse_lifetime(text: str, expected: timedelta | None) -> None:
    assert expose.parse_lifetime(text) == expected


@pytest.mark.parametrize("error", [OSError, KeyError])
def test_os_user_may_be_unknown(error: type[Exception], monkeypatch: pytest.MonkeyPatch) -> None:
    def fail() -> str:
        raise error

    monkeypatch.setattr("getpass.getuser", fail)
    assert expose.os_user() == "unknown"


def test_control_characters_in_a_name_cannot_act_in_the_prompt() -> None:
    hostile = "fast" + chr(27) + "[2K" + chr(13) + "x" + chr(7)
    assert expose.plain(hostile) == "fast\\x1b[2K\\x0dx\\x07"
    assert expose.plain("plain-name_1") == "plain-name_1"


def test_the_prompt_warns_about_proxy_mode_and_what_is_covered(
    config: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    at_a_terminal(monkeypatch, "A Person", "demo", "8h", "no")
    run("expose", "approve", config=config)
    shown = capsys.readouterr().out
    assert "proxy mode" in shown and "does not cover that proxy" in shown
    assert "store, prices, budgets, Passport mode and telemetry" in shown
