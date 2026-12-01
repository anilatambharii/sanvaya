"""No Compose file in this repository publishes a port beyond this machine."""

from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).parents[2]
PATTERNS = ("compose*.yaml", "compose*.yml", "docker-compose*.yaml", "docker-compose*.yml")
SKIPPED = {".venv", "node_modules", ".git", "dist", "build"}


def compose_files() -> list[Path]:
    return sorted(
        path
        for pattern in PATTERNS
        for path in ROOT.rglob(pattern)
        if not SKIPPED.intersection(path.relative_to(ROOT).parts)
    )


def reachable_beyond_loopback(document: dict[str, Any]) -> list[str]:
    """Return what in a Compose file could be reached from another machine."""
    found = []
    for name, service in document.get("services", {}).items():
        if "network_mode" in service:
            found.append(f"{name}: network_mode")
        if "extends" in service:
            found.append(f"{name}: extends, which could bring in ports that are not seen here")
        for port in service.get("ports", []):
            if isinstance(port, str) and port.startswith("127.0.0.1:"):
                continue
            if isinstance(port, dict) and port.get("host_ip") == "127.0.0.1":
                continue
            found.append(f"{name}: port {port!r}")
    if "include" in document:
        found.append("include, which could bring in ports that are not seen here")
    return found


def test_there_is_a_compose_file_to_check() -> None:
    assert ROOT / "deploy" / "compose.yaml" in compose_files()


@pytest.mark.parametrize("path", compose_files(), ids=lambda path: path.name)
def test_every_published_port_names_loopback(path: Path) -> None:
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    assert reachable_beyond_loopback(document) == []


@pytest.mark.parametrize(
    "service",
    [
        {"ports": ["4318:4318"]},
        {"ports": ["0.0.0.0:4318:4318"]},
        {"ports": ["4318"]},
        {"ports": [4318]},
        {"ports": ["127.0.0.1:1:1", "[::]:2:2"]},
        {"ports": ["192.168.1.5:80:80"]},
        {"ports": [{"target": 4318, "published": "4318"}]},
        {"ports": [{"target": 4318, "published": "4318", "host_ip": "0.0.0.0"}]},
        {"network_mode": "host"},
        {"extends": {"file": "other.yaml", "service": "x"}},
    ],
)
def test_the_check_catches_ways_of_publishing(service: dict[str, Any]) -> None:
    assert reachable_beyond_loopback({"services": {"x": service}})


def test_the_check_accepts_both_ways_of_naming_loopback() -> None:
    ports = ["127.0.0.1:4318:4318", {"target": 80, "published": "80", "host_ip": "127.0.0.1"}]
    assert reachable_beyond_loopback({"services": {"x": {"ports": ports}}}) == []
