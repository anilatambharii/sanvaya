"""``sanvaya check`` and ``sanvaya up``."""

from pathlib import Path

import pytest

from sanvaya import __version__
from sanvaya.cli import main
from support import CLIENT_KEY, ENV, PROVIDER_KEY, WriteConfig, client_key_entry


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> None:
    for name, value in ENV.items():
        monkeypatch.setenv(name, value)


def assert_no_secrets(text: str) -> None:
    assert PROVIDER_KEY not in text
    assert CLIENT_KEY not in text


def test_check_reports_without_printing_keys(
    env: None, write_config: WriteConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_config(client_keys=[client_key_entry()])
    assert main(["check", "--config", str(path)]) == 0
    output = capsys.readouterr()
    assert "provider:    openai (openai), key: found" in output.out
    assert "route:       fast" in output.out
    assert "client keys: 1" in output.out
    assert "does not show that they work" in output.out
    assert_no_secrets(output.out + output.err)


def test_check_reports_a_provider_without_a_key(
    write_config: WriteConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    provider = {"type": "openai_compatible", "base_url": "http://localhost:1234/v1"}
    path = write_config(
        providers={"local": provider},
        routes=[{"model": "m", "targets": [{"provider": "local", "model": "x"}]}],
    )
    assert main(["check", "--config", str(path)]) == 0
    assert "key: none configured" in capsys.readouterr().out


@pytest.mark.parametrize("command", ["check", "up"])
def test_problems_exit_with_1(
    command: str,
    env: None,
    monkeypatch: pytest.MonkeyPatch,
    write_config: WriteConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("OPENAI_API_KEY")
    path = write_config(client_keys=[client_key_entry()])
    assert main([command, "--config", str(path)]) == 1
    output = capsys.readouterr()
    assert "error: providers.openai.api_key" in output.err
    assert_no_secrets(output.out + output.err)


def test_up_refuses_an_unprotected_remote_bind(
    env: None, write_config: WriteConfig, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_config(server={"host": "0.0.0.0"}, client_keys=[client_key_entry()])
    assert main(["up", "--config", str(path)]) == 1
    assert "needs server.tls.mode" in capsys.readouterr().err


@pytest.mark.parametrize(("started", "code"), [(True, 0), (False, 1)])
def test_up_runs_the_server(
    started: bool,
    code: int,
    env: None,
    monkeypatch: pytest.MonkeyPatch,
    write_config: WriteConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FakeServer:
        exposure = None
        stop_reason = None

        def __init__(self) -> None:
            self.started = False

        def run(self) -> None:
            self.started = started

    monkeypatch.setattr("sanvaya.cli.commands.build_server", lambda *_: FakeServer())
    assert main(["up", "--config", str(write_config())]) == code
    output = capsys.readouterr()
    assert "listening on http://127.0.0.1:8080" in output.err
    assert "warning: no client keys" in output.err
    assert_no_secrets(output.out + output.err)


def test_ctrl_c_stops_up_quietly(
    env: None,
    monkeypatch: pytest.MonkeyPatch,
    write_config: WriteConfig,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FakeServer:
        exposure = None
        stop_reason = None
        started = True

        def run(self) -> None:
            raise KeyboardInterrupt

    monkeypatch.setattr("sanvaya.cli.commands.build_server", lambda *_: FakeServer())
    assert main(["up", "--config", str(write_config())]) == 0
    output = capsys.readouterr()
    assert "stopped." in output.err
    assert "Traceback" not in output.err


def test_default_config_path(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.chdir(tmp_path)
    assert main(["check"]) == 1
    assert "sanvaya.yaml" in capsys.readouterr().err


def test_version(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--version"])
    assert caught.value.code == 0
    assert __version__ in capsys.readouterr().out
