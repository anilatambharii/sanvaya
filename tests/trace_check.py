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
        except (OSError, ValueError) as exc:  # not ready yet
            result, why = None, type(exc).__name__
        else:
            why = "nothing yet"
        if result:
            return result
        if time.monotonic() > deadline:
            raise SystemExit(f"gave up waiting for {what} ({why})")
        time.sleep(1)


def traced_spans(run_id: str) -> list[dict[str, Any]] | None:
    _, body = call(f"{JAEGER}/api/traces?service=sanvaya&limit=100")
    for trace in json.loads(body)["data"]:
        for span in trace["spans"]:
            tags = {tag["key"]: tag["value"] for tag in span["tags"]}
            # The root and the attempt can arrive in different batches.
            if tags.get("sanvaya.run_id") == run_id and len(trace["spans"]) >= 2:
                return list(trace["spans"])
    return None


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
        until("Jaeger", lambda: call(f"{JAEGER}/api/services"))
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
            spans = until("the trace in Jaeger", lambda: traced_spans(run_id))
        finally:
            server.terminate()
            server.wait(timeout=30)
        names = sorted(span["operationName"] for span in spans)
        if names != ["chat m", "chat stand-in"]:
            raise SystemExit(f"unexpected spans in Jaeger: {names}")
        subprocess.run(
            [*sanvaya, "passport", "verify", run_id, "--config", str(config)], check=True
        )
    sys.stdout.write(f"OK: Jaeger has the trace of run {run_id}, with spans {names}\n")


if __name__ == "__main__":
    main()
