"""Check that a request's trace arrives in Jaeger. CI runs this after starting Compose.

    docker compose -f deploy/compose.yaml up -d
    uv run python tests/trace_check.py

A stand-in model provider answers, so no model or key is needed. Sanvaya itself runs as
``sanvaya up`` does for a user. The Passport of a request is verified, and so is the one of an
agent run, which is also replayed. Both traces must be in Jaeger.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from pathlib import Path
from typing import Any

import yaml

from agents import EXAMPLE, lookup, refund, say
from loopback import Reply, provider_reply, serving
from support import free_ports

COLLECTOR = os.environ.get("CHECK_COLLECTOR_URL", "http://127.0.0.1:4318/v1/traces")
JAEGER = os.environ.get("CHECK_JAEGER_URL", "http://127.0.0.1:16686")
WAIT_SECONDS = 90
AGENT_SPANS = {
    "invoke_agent refunds",
    "chat assistant",
    "execute_tool lookup_order",
    "execute_tool issue_refund",
}
_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def call(url: str, body: bytes | None = None, kind: str = "") -> tuple[dict[str, str], bytes]:
    request = urllib.request.Request(url, data=body, headers={"Content-Type": kind} if kind else {})
    with _OPENER.open(request, timeout=10) as response:
        return {k.lower(): v for k, v in response.headers.items()}, response.read()


def until(what: str, attempt: Callable[[], Any]) -> Any:
    deadline = time.monotonic() + WAIT_SECONDS
    while True:
        try:
            result = attempt()
        except urllib.error.HTTPError as exc:  # not ready yet, or no such trace yet
            result, why = None, f"HTTP {exc.code} from {exc.url}"
        except (OSError, ValueError) as exc:
            result, why = None, type(exc).__name__
        else:
            why = "nothing yet"
        if result:
            return result
        if time.monotonic() > deadline:
            raise SystemExit(f"gave up waiting for {what} ({why})")
        time.sleep(1)


def spans_in_jaeger(trace_id: str) -> list[dict[str, Any]] | None:
    """The spans of one trace, in OTLP's JSON form, once both have arrived."""
    _, body = call(f"{JAEGER}/api/v3/traces/{trace_id}")
    spans = [
        span
        for resource in json.loads(body)["result"]["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]
    # The request's span and the attempt's can arrive in different batches.
    return spans if len(spans) >= 2 else None


def agent_spans_in_jaeger(trace_id: str) -> set[str] | None:
    """The names of the spans of one trace, once all those of an agent run have arrived."""
    names = {span["name"] for span in spans_of(trace_id)}
    return names if names >= AGENT_SPANS else None


def spans_of(trace_id: str) -> list[dict[str, Any]]:
    _, body = call(f"{JAEGER}/api/v3/traces/{trace_id}")
    return [
        span
        for resource in json.loads(body)["result"]["resourceSpans"]
        for scope in resource["scopeSpans"]
        for span in scope["spans"]
    ]


def scripted(answers: list[dict[str, Any]]) -> Callable[[str, bytes], Reply]:
    """A stand-in model that asks for a tool, issues a small refund and says it is done."""

    def reply(_path: str, _body: bytes) -> Reply:
        return 200, "application/json", json.dumps(answers.pop(0)).encode()

    return reply


def run_ids_of(spans: list[dict[str, Any]]) -> list[str]:
    return [
        attribute["value"]["stringValue"]
        for span in spans
        for attribute in span.get("attributes", [])
        if attribute["key"] == "sanvaya.run_id"
    ]


def main() -> None:
    answers = [lookup(), refund(30), say("Refunded 30 on A-1002.")]
    with (
        serving(provider_reply("hello")) as provider,
        serving(scripted(answers)) as model,
        tempfile.TemporaryDirectory() as folder,
    ):
        port = free_ports(1)[0]
        config = Path(folder) / "sanvaya.yaml"
        config.write_text(
            yaml.safe_dump(
                {
                    "version": 0,
                    "server": {"port": port},
                    "providers": {
                        "up": {"type": "openai_compatible", "base_url": f"{provider.url}/v1"},
                        "agent": {"type": "openai_compatible", "base_url": f"{model.url}/v1"},
                    },
                    "routes": [
                        {"model": "m", "targets": [{"provider": "up", "model": "stand-in"}]},
                        {"model": "assistant", "targets": [{"provider": "agent", "model": "x"}]},
                    ],
                    "agents": [
                        {
                            "name": "refunds",
                            "route": "assistant",
                            "tools": f"{EXAMPLE / 'tools.py'}:build_tools",
                            "capabilities": ["orders:read", "refunds:paper_issue"],
                            "policy": {
                                "pack": str(EXAMPLE / "policy"),
                                "query": "data.sanvaya_example.refunds.decision",
                                "limits": {"auto_refund_limit": 50, "max_refund": 500},
                            },
                        }
                    ],
                    "store": {"sqlite_path": str(Path(folder) / "check.db")},
                    "telemetry": {"traces_url": COLLECTOR},
                }
            ),
            encoding="utf-8",
        )
        # An empty export is valid OTLP, and shows that the collector is listening.
        until("the collector", lambda: call(COLLECTOR, b"", "application/x-protobuf"))
        until("Jaeger", lambda: call(f"{JAEGER}/api/v3/services"))
        sanvaya = [sys.executable, "-m", "sanvaya"]
        server = subprocess.Popen([*sanvaya, "up", "--config", str(config)])
        try:
            base = f"http://127.0.0.1:{port}"
            until("Sanvaya", lambda: call(f"{base}/healthz"))
            question = {"model": "m", "messages": [{"role": "user", "content": "hello"}]}
            headers, _ = call(
                f"{base}/v1/chat/completions", json.dumps(question).encode(), "application/json"
            )
            run_id = headers["x-sanvaya-run-id"]
            reading = ["--config", str(config)]
            shown = subprocess.run(
                [*sanvaya, "passport", "show", run_id, *reading],
                check=True,
                capture_output=True,
            )
            # The Passport names its trace. Jaeger must have that one.
            trace_id = json.loads(shown.stdout)["replay"]["trace_id"]
            spans = until("the trace in Jaeger", lambda: spans_in_jaeger(trace_id))
            # An agent run, as a person's own application would start it.
            goal = {"agent": "refunds", "goal": "Refund order A-1002 for what is owed."}
            _, started = call(
                f"{base}/v1/agent-runs", json.dumps(goal).encode(), "application/json"
            )
            agent_run = json.loads(started)
            if agent_run["status"] != "completed":
                raise SystemExit(f"the agent run did not complete: {agent_run['status']}")
            agent_names = until(
                "the agent run's trace in Jaeger",
                lambda: agent_spans_in_jaeger(agent_run["trace_id"]),
            )
        finally:
            server.terminate()
            server.wait(timeout=30)
        names = sorted(span["name"] for span in spans)
        if names != ["chat m", "chat stand-in"]:
            raise SystemExit(f"unexpected spans in Jaeger: {names}")
        if run_ids_of(spans) != [run_id]:
            raise SystemExit("the trace does not name the run")
        subprocess.run([*sanvaya, "passport", "verify", run_id, *reading], check=True)
        agent_id = agent_run["id"]
        subprocess.run([*sanvaya, "passport", "verify", agent_id, *reading], check=True)
        subprocess.run([*sanvaya, "passport", "replay", agent_id, *reading], check=True)
        agent_passport = subprocess.run(
            [*sanvaya, "passport", "show", agent_id, *reading], check=True, capture_output=True
        )
        if json.loads(agent_passport.stdout)["replay"]["trace_id"] != agent_run["trace_id"]:
            raise SystemExit("the Passport of the agent run names another trace")
    sys.stdout.write(f"OK: Jaeger has the trace of run {run_id}, with spans {names}\n")
    sys.stdout.write(
        f"OK: Jaeger has the trace of agent run {agent_id}, with spans {sorted(agent_names)}\n"
    )


if __name__ == "__main__":
    main()
