"""What the gateway connects to, and where its keys end up, over real loopback sockets."""

import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Iterator
from contextlib import closing
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
import yaml
from opentelemetry.proto.collector.trace.v1.trace_service_pb2 import ExportTraceServiceRequest

from loopback import Received, accept, provider_reply, serving
from support import CLIENT_KEY, PROVIDER_KEY, client_key_entry, free_ports

OTHER_KEY = "test-other-key-cccccccccccccccccccccccccccc"  # pragma: allowlist secret
TOKEN = "collector-token-dddddddddddddddddddddddddddd"  # pragma: allowlist secret
PLANTED = (PROVIDER_KEY, CLIENT_KEY, OTHER_KEY, TOKEN)
RUNNER = Path(__file__).parents[1] / "watched_gateway.py"


@dataclass
class Run:
    report: dict[str, Any]
    logs: str
    provider: Received
    collector: Received | None
    folder: Path
    trap: int


def run_gateway(folder: Path, provider: Received, collector: Received | None) -> Run:
    trap = free_ports(1)[0]  # nothing listens here
    routes = [
        {"model": "m", "targets": [{"provider": "up", "model": "stand-in"}]},
        {"model": "failing", "targets": [{"provider": "up", "model": "refuses"}]},
    ]
    routes[0]["cache"] = {"ttl_seconds": 600}
    config: dict[str, Any] = {
        "version": 0,
        "providers": {
            "up": {
                "type": "openai",
                "base_url": f"{provider.url}/v1",
                "api_key": {"env": "OPENAI_API_KEY"},
            }
        },
        "routes": routes,
        "client_keys": [
            client_key_entry(),
            {"name": "other", "team": "elsewhere", "secret": {"env": "OTHER_KEY"}},
        ],
        "store": {"sqlite_path": str(folder / "gateway.db")},
    }
    if collector is not None:
        config["telemetry"] = {
            "traces_url": f"{collector.url}/v1/traces",
            "headers": {"Authorization": {"env": "TOKEN"}},
        }
    path = folder / "sanvaya.yaml"
    path.write_text(yaml.safe_dump(config), encoding="utf-8")
    elsewhere = f"http://127.0.0.1:{trap}"
    environment = {
        **os.environ,
        "OPENAI_API_KEY": PROVIDER_KEY,
        "APP_KEY": CLIENT_KEY,
        "OTHER_KEY": OTHER_KEY,
        "TOKEN": TOKEN,
        "PROMPT": f"my keys are {' '.join(PLANTED)}",
        # None of these may send anything anywhere.
        "HTTP_PROXY": elsewhere,
        "HTTPS_PROXY": elsewhere,
        "ALL_PROXY": elsewhere,
        "NO_PROXY": "",
        "OTEL_EXPORTER_OTLP_ENDPOINT": elsewhere,
        "OTEL_EXPORTER_OTLP_TRACES_ENDPOINT": f"{elsewhere}/v1/traces",
        "OTEL_GENAI_CAPTURE_MESSAGE_CONTENT": "true",
        "OTEL_TRACES_EXPORTER": "otlp",
        "OTEL_METRICS_EXPORTER": "otlp",
        "OTEL_LOGS_EXPORTER": "otlp",
    }
    report = folder / "report.json"
    finished = subprocess.run(
        [sys.executable, str(RUNNER), str(path), str(report)],
        env=environment,
        capture_output=True,
        text=True,
        timeout=180,
        check=False,
    )
    assert finished.returncode == 0, finished.stderr[-4000:]
    return Run(
        json.loads(report.read_text("utf-8")),
        finished.stdout + finished.stderr,
        provider,
        collector,
        folder,
        trap,
    )


@pytest.fixture(scope="module")
def traced(tmp_path_factory: pytest.TempPathFactory) -> Iterator[Run]:
    # The provider puts every key but its own into everything it answers with. An answer that
    # holds the provider key is dropped (tests/unit/test_key_in_answer.py), so it cannot be echoed
    # here. The prompt still carries it. None may reach a span, log, cache row or Passport.
    echoed = " ".join(key for key in PLANTED if key != PROVIDER_KEY)
    with serving(provider_reply(echoed)) as provider, serving(accept) as collector:
        yield run_gateway(tmp_path_factory.mktemp("traced"), provider, collector)


def test_the_run_did_what_it_should(traced: Run) -> None:
    assert [status for status, _ in traced.report["answers"]] == [200, 200, 200, 200, 400]
    assert traced.collector is not None
    assert traced.collector.requests, "no trace arrived"
    path, headers, _ = traced.collector.requests[0]
    assert (path, headers["authorization"]) == ("/v1/traces", TOKEN)


def connections(run: Run) -> set[str]:
    """What was connected to. Looking up the loopback address itself is not counted."""
    return set(run.report["seen"]) - {"lookup 127.0.0.1"}


def only(run: Run) -> set[str]:
    ports = [run.provider.port, *([] if run.collector is None else [run.collector.port])]
    return {f"connect 127.0.0.1:{port}" for port in ports}


def test_it_connects_only_to_what_is_configured(traced: Run) -> None:
    # Equal, not merely within: this also shows that the hook sees both connections.
    assert connections(traced) == only(traced)


def test_without_telemetry_only_the_provider_is_contacted(tmp_path: Path) -> None:
    with serving(provider_reply("fine")) as provider:
        run = run_gateway(tmp_path, provider, None)
    assert connections(run) == only(run)


def spans_of(run: Run) -> list[Any]:
    assert run.collector is not None
    return [
        span
        for _, _, body in run.collector.requests
        for resource in ExportTraceServiceRequest.FromString(body).resource_spans
        for scope in resource.scope_spans
        for span in scope.spans
    ]


def test_every_request_has_a_trace(traced: Run) -> None:
    spans = spans_of(traced)
    roots = [span for span in spans if not span.parent_span_id]
    assert len(roots) == 5
    assert len({span.trace_id for span in spans}) == 5
    # An attempt each: no answer was cached, because each one holds keys.
    assert len(spans) - len(roots) == 5


def tables(path: Path) -> dict[str, list[tuple[Any, ...]]]:
    with closing(sqlite3.connect(path)) as db:
        names = [
            row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        # The names come from the database being read, not from a request.
        return {n: db.execute(f'SELECT * FROM "{n}"').fetchall() for n in names}  # noqa: S608


def test_no_key_reaches_a_span_a_log_a_cache_row_or_a_passport(traced: Run) -> None:
    assert traced.collector is not None
    stored = tables(traced.folder / "gateway.db")
    audit = tables(traced.folder / "gateway.db.audit")
    # There is something to search: Passports, an audit chain, spans and detailed logs.
    assert len(stored["passports"]) == 5
    assert len(audit["audit_records"]) == 5
    assert spans_of(traced)
    assert "DEBUG:httpcore" in traced.logs
    # The embedding answer echoes the keys, as every answer does, so nothing was cached.
    assert stored["cache"] == []
    assert "was not cached because it appears to hold a key" in traced.logs
    places = {
        "spans": b"".join(body for _, _, body in traced.collector.requests),
        "logs": traced.logs.encode(),
        "database": repr(stored).encode(),
        "audit log": repr(audit).encode(),
        "files": b"".join(file.read_bytes() for file in traced.folder.glob("gateway.db*")),
    }
    for place, held in places.items():
        for secret in PLANTED:
            assert secret.encode() not in held, f"a key reached the {place}"
    # The prompt's other words are kept, redacted, in the Passports and nowhere else.
    assert b"my keys are [REDACTED]" in places["database"]
    assert b"my keys are" not in places["spans"] + places["audit log"]
    assert "my keys are" not in traced.logs


def test_the_provider_got_the_request_as_sent(traced: Run) -> None:
    """Redaction applies to what Sanvaya keeps, never to what it passes on."""
    first = json.loads(traced.provider.requests[0][2])
    assert first["messages"][0]["content"] == f"my keys are {' '.join(PLANTED)}"
