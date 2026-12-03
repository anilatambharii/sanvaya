"""Shared fixtures. Certificates are generated per test session and never committed."""

import shutil
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from keelgate.telemetry import activate

from agents import AgentGateway
from support import Certificates, WriteConfig, base_config

OPENSSL_CONFIG = """
[req]
distinguished_name = dn
[dn]
[ca]
basicConstraints = critical, CA:TRUE
keyUsage = critical, keyCertSign, cRLSign
subjectKeyIdentifier = hash
[server]
basicConstraints = critical, CA:FALSE
keyUsage = critical, digitalSignature, keyEncipherment
extendedKeyUsage = serverAuth
subjectAltName = DNS:localhost, IP:127.0.0.1
authorityKeyIdentifier = keyid
"""


@pytest.fixture(scope="session")
def certificates(tmp_path_factory: pytest.TempPathFactory) -> Certificates:
    # Failing, not skipping: HTTPS must never go untested without anyone noticing.
    openssl = shutil.which("openssl")
    if openssl is None:
        pytest.fail("the openssl command is required to test HTTPS")
    out = tmp_path_factory.mktemp("certificates")
    (out / "openssl.cnf").write_text(OPENSSL_CONFIG, encoding="utf-8")

    def run(*args: str) -> None:
        subprocess.run([openssl, *args], cwd=out, check=True, capture_output=True)

    new_key = ("-newkey", "rsa:2048", "-nodes", "-config", "openssl.cnf")
    run("req", "-x509", *new_key, "-keyout", "ca.key", "-out", "ca.pem", "-days", "2",
        "-subj", "/CN=Test CA", "-extensions", "ca")  # fmt: skip
    run("req", *new_key, "-keyout", "server.key", "-out", "server.csr", "-subj", "/CN=localhost")
    run("x509", "-req", "-in", "server.csr", "-CA", "ca.pem", "-CAkey", "ca.key",
        "-CAcreateserial", "-days", "2", "-extfile", "openssl.cnf", "-extensions", "server",
        "-out", "server.pem")  # fmt: skip
    run("genrsa", "-out", "other.key", "2048")
    run("pkey", "-in", "server.key", "-aes256", "-passout", "pass:test", "-out", "encrypted.key")
    for name in ("server.key", "other.key", "encrypted.key"):
        (out / name).chmod(0o600)
    return Certificates(
        ca=out / "ca.pem",
        cert=out / "server.pem",
        key=out / "server.key",
        other_key=out / "other.key",
        encrypted_key=out / "encrypted.key",
    )


@pytest.fixture
def write_config(tmp_path: Path) -> WriteConfig:
    def write(data: dict[str, Any] | None = None, **overrides: Any) -> Path:
        path = tmp_path / "sanvaya.yaml"
        content = {**(base_config() if data is None else data), **overrides}
        path.write_text(yaml.safe_dump(content), encoding="utf-8")
        return path

    return write


@pytest.fixture
def agents(write_config: WriteConfig, tmp_path: Path) -> Iterator[Callable[..., AgentGateway]]:
    """Make gateways over the refunds example agent. Each is shut down after the test."""
    made: list[AgentGateway] = []

    def make(*answers: Any, **config: Any) -> AgentGateway:
        gateway = AgentGateway(write_config, tmp_path, list(answers), **config)
        made.append(gateway)
        return gateway

    yield make
    for gateway in made:
        gateway.close()
    activate(None)  # Keelgate keeps one tracing setup for the process


@pytest.fixture
def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port: int = sock.getsockname()[1]
    return port


@pytest.fixture(autouse=True)
def no_refunds_carry_over() -> Iterator[None]:
    """The refunds example keeps its paper refunds in a list that lives as long as the module.

    The example's policy adds them up for an order, so one test's refunds must not count in
    the next test.
    """
    yield
    for name, module in list(sys.modules.items()):
        refunds = getattr(module, "PAPER_REFUNDS", None)
        if name.startswith("sanvaya_agent_") and isinstance(refunds, list):
            refunds.clear()
