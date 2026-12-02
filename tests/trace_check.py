"""Check that a request's trace arrives in Jaeger. CI runs this after starting Compose.

    docker compose -f deploy/compose.yaml up -d
    uv run python tests/trace_check.py

A stand-in model provider answers, so no model or key is needed. Sanvaya itself runs as
``sanvaya up`` does for a user, and its Passport for the request is then verified.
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

from loopback import provider_reply, serving
from support import free_ports

COLLECTOR = os.environ.get("CHECK_COLLECTOR_URL", "http://127.0.0.1:4318/v1/traces")
JAEGER = os.environ.get("CHECK_JAEGER_URL", "http://127.0.0.1:16686")
WAIT_SECONDS = 90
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


def run_ids_of(spans: list[dict[str, Any]]) -> list[str]:
    return [
        attribute["value"]["stringValue"]
        for span in spans
        for attribute in span.get("attributes", [])
        if attribute["key"] == "sanvaya.run_id"
    ]


def main() -> None:
    with serving(provider_reply("hello")) as provider, tempfile.TemporaryDirectory() as folder:
        port = free_ports(1)[0]
        config = Path(folder) / "sanvaya.yaml"
        config.write_text(
            yaml.safe_dump(
                {
                    "version": 0,
                    "server": {"port": port},
                    "providers": {
                        "up": {"type": "openai_compatible", "base_url": f"{provider.url}/v1"}
                    },
                    "routes": [
                        {"model": "m", "targets": [{"provider": "up", "model": "stand-in"}]}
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
        finally:
            server.terminate()
            server.wait(timeout=30)
        names = sorted(span["name"] for span in spans)
        if names != ["chat m", "chat stand-in"]:
            raise SystemExit(f"unexpected spans in Jaeger: {names}")
        if run_ids_of(spans) != [run_id]:
            raise SystemExit("the trace does not name the run")
        subprocess.run([*sanvaya, "passport", "verify", run_id, *reading], check=True)
    sys.stdout.write(f"OK: Jaeger has the trace of run {run_id}, with spans {names}\n")


if __name__ == "__main__":
    main()
