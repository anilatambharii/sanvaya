"""Live checks of the ``openai_compatible`` adapter, against a real local Ollama server.

This is a script and not a pytest file, so no ordinary test run or CI job ever calls it. It costs
nothing and sends nothing off this machine: Ollama must already be running on 127.0.0.1 with the
models pulled. It refuses to start unless you ask for it:

    SANVAYA_LIVE=1 uv run python tests/live/ollama_live.py

``SANVAYA_LIVE_MODEL`` and ``SANVAYA_LIVE_EMBEDDING_MODEL`` name the models; the defaults are
``llama3.2:1b`` and ``all-minilm``. There is no key. It starts Sanvaya on this machine only
(127.0.0.1) and writes a report. A very small model can fail a check by answering badly, so a
failed check is read before it is blamed on Sanvaya.
"""

import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import yaml

PORT = 18482
BASE = f"http://127.0.0.1:{PORT}"
OLLAMA = os.environ.get("SANVAYA_LIVE_OLLAMA", "http://127.0.0.1:11434/v1")
MODEL = os.environ.get("SANVAYA_LIVE_MODEL", "llama3.2:1b")
EMBEDDING_MODEL = os.environ.get("SANVAYA_LIVE_EMBEDDING_MODEL", "all-minilm")

WEATHER_TOOL = {
    "type": "function",
    "function": {
        "name": "get_weather",
        "description": "Get the weather of a city.",
        "parameters": {
            "type": "object",
            "properties": {"city": {"type": "string"}},
            "required": ["city"],
        },
    },
}


@dataclass
class Result:
    name: str
    ok: bool
    detail: str
    seconds: float


@dataclass
class Run:
    work: Path
    results: list[Result] = field(default_factory=list)

    def check(self, name: str, test: Callable[[], str]) -> None:
        started = time.monotonic()
        try:
            detail, ok = test(), True
        except Exception as error:
            detail, ok = f"{type(error).__name__}: {error}"[:400], False
        self.results.append(Result(name, ok, detail, round(time.monotonic() - started, 2)))
        sys.stdout.write(f"{'PASS' if ok else 'FAIL'}  {name}: {detail[:200]}\n")


def write_config(work: Path) -> Path:
    config = {
        "version": 0,
        "server": {"host": "127.0.0.1", "port": PORT},
        "providers": {"local": {"type": "openai_compatible", "base_url": OLLAMA}},
        "routes": [
            {"model": "small", "targets": [{"provider": "local", "model": MODEL}]},
            {"model": "bad", "targets": [{"provider": "local", "model": "no-such-model"}]},
            {"model": "embed", "targets": [{"provider": "local", "model": EMBEDDING_MODEL}]},
        ],
        "store": {"sqlite_path": str(work / "live.db")},
    }
    path = work / "sanvaya.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def chat(client: httpx.Client, model: str, **body: Any) -> httpx.Response:
    return client.post("/v1/chat/completions", json={"model": model, **body})


def main() -> int:
    if os.environ.get("SANVAYA_LIVE") != "1":
        sys.stdout.write("Set SANVAYA_LIVE=1 to run this against the local Ollama server.\n")
        return 2
    work = Path(tempfile.mkdtemp(prefix="sanvaya-live-"))
    run = Run(work=work)
    config = write_config(work)
    log = (work / "server.log").open("wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "sanvaya", "up", "--config", str(config)],
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=work,
    )
    try:
        with httpx.Client(base_url=BASE, timeout=300) as client:
            for _ in range(60):
                try:
                    if client.get("/healthz").status_code == 200:
                        break
                except httpx.HTTPError:
                    time.sleep(0.5)
            else:
                sys.stdout.write("The server did not start. See server.log in the work folder.\n")
                return 1
            checks(run, client)
    finally:
        server.terminate()
        server.wait(timeout=20)
        log.close()
    report(run)
    return 0 if all(result.ok for result in run.results) else 1


def checks(run: Run, client: httpx.Client) -> None:  # noqa: PLR0915
    def models() -> str:
        names = {m["id"] for m in client.get("/v1/models").json()["data"]}
        assert {"small", "embed"} <= names, names
        return f"aliases: {sorted(names)}"

    def plain() -> str:
        reply = chat(client, "small", messages=[{"role": "user", "content": "Say: pong"}])
        assert reply.status_code == 200, (reply.status_code, reply.text[:200])
        body = reply.json()
        text = body["choices"][0]["message"]["content"]
        usage = body["usage"]
        assert text and usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0, body
        used = f"{usage['prompt_tokens']} in {usage['completion_tokens']} out"
        return f"{len(text)} characters, usage {used}"

    def options() -> str:
        reply = chat(
            client,
            "small",
            messages=[
                {"role": "system", "content": "Answer with one word only."},
                {"role": "user", "content": "What colour is a clear daytime sky?"},
            ],
            max_tokens=20,
            temperature=0,
            stop=["END"],
        )
        assert reply.status_code == 200, (reply.status_code, reply.text[:200])
        return f"finish_reason {reply.json()['choices'][0]['finish_reason']}"

    def streaming() -> str:
        chunks, done, usage, pieces = 0, False, None, []
        with client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "small",
                "stream": True,
                "stream_options": {"include_usage": True},
                "messages": [{"role": "user", "content": "Count from 1 to 5."}],
            },
        ) as reply:
            assert reply.status_code == 200, reply.status_code
            for line in reply.iter_lines():
                if not line.startswith("data: "):
                    continue
                if line == "data: [DONE]":
                    done = True
                    continue
                chunk = json.loads(line[6:])
                chunks += 1
                usage = chunk.get("usage") or usage
                for choice in chunk.get("choices", []):
                    pieces.append(choice.get("delta", {}).get("content") or "")
        assert done and "".join(pieces).strip(), (done, chunks)
        assert usage and usage["completion_tokens"] > 0, usage
        return (
            f"{chunks} chunks, usage {usage['prompt_tokens']} in {usage['completion_tokens']} out"
        )

    def unknown_alias() -> str:
        reply = chat(client, "no-such-alias", messages=[{"role": "user", "content": "hi"}])
        assert reply.status_code in (400, 404), reply.status_code
        return f"status {reply.status_code}, code {reply.json()['error'].get('code')}"

    def provider_error() -> str:
        reply = chat(client, "bad", messages=[{"role": "user", "content": "hi"}])
        assert 400 <= reply.status_code < 600, reply.status_code
        return f"status {reply.status_code}, code {reply.json()['error'].get('code')}"

    def tools() -> str:
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": "What is the weather in Paris? Use the tool."}
        ]
        first = chat(client, "small", messages=messages, tools=[WEATHER_TOOL], max_tokens=200)
        assert first.status_code == 200, (first.status_code, first.text[:200])
        message = first.json()["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        assert calls and calls[0]["function"]["name"] == "get_weather", message
        messages += [
            message,
            {"role": "tool", "tool_call_id": calls[0]["id"], "content": '{"temp_c": 18}'},
        ]
        second = chat(client, "small", messages=messages, tools=[WEATHER_TOOL], max_tokens=200)
        assert second.status_code == 200, (second.status_code, second.text[:200])
        text = second.json()["choices"][0]["message"]["content"]
        assert text, second.text[:200]
        return "a tool call, then an answer after the result"

    def embeddings() -> str:
        reply = client.post("/v1/embeddings", json={"model": "embed", "input": ["hello", "world"]})
        assert reply.status_code == 200, (reply.status_code, reply.text[:300])
        data = reply.json()["data"]
        assert len(data) == 2 and len(data[0]["embedding"]) > 8, str(data)[:200]
        return f"2 vectors of {len(data[0]['embedding'])} numbers"

    run.check("models are listed", models)
    run.check("chat, without streaming, reports usage", plain)
    run.check("system message and options are accepted", options)
    run.check("chat, streaming, reports usage", streaming)
    run.check("an unknown alias is refused", unknown_alias)
    run.check("a provider error is mapped", provider_error)
    run.check("tool calls and results", tools)
    run.check("embeddings", embeddings)


def report(run: Run) -> None:
    out = {
        "date": time.strftime("%Y-%m-%d"),
        "models": {"chat": MODEL, "embedding": EMBEDDING_MODEL},
        "results": [vars(r) for r in run.results],
        "work_folder": str(run.work),
    }
    path = run.work / "report.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    passed = sum(r.ok for r in run.results)
    sys.stdout.write(f"\n{passed} of {len(run.results)} passed. Report: {path}\n")


if __name__ == "__main__":
    raise SystemExit(main())
