"""Live checks of the Anthropic adapter and of agent runs, against the real Anthropic API.

This is a script and not a pytest file, so no ordinary test run or CI job ever calls it. **It
spends real money**, a few cents. It refuses to start unless you ask for it:

    SANVAYA_LIVE=1 SANVAYA_LIVE_SECRETS=/path/to/secrets.yaml
    uv run python tests/live/anthropic_live.py

The secrets file is a YAML mapping with the entry ``anthropic_key``. The key is read by Sanvaya from
that file, and by this script only to look for it in what Sanvaya wrote. It is never printed.

It starts Sanvaya on this machine only (127.0.0.1), with a hard budget on each route as a limit on
what a mistake can cost, runs the checks, and writes a report without any key in it.
"""

import json
import os
import sqlite3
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

ROOT = Path(__file__).parents[2]
EXAMPLE = ROOT / "examples" / "agents" / "refunds"
PORT = 18480
BASE = f"http://127.0.0.1:{PORT}"

# Models and what they cost, in dollars for each million tokens, from Anthropic's price list.
MODELS = {"haiku": "claude-haiku-5-5", "sonnet": "claude-sonnet-5-5"}
PRICES = {"claude-haiku-5-5": (0.10, 0.50), "claude-sonnet-5-5": (2.00, 10.00)}
# What a mistake may cost, for each route. A hard budget is not an exact cap.
LIMIT_USD = 0.50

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
    key: str
    work: Path
    config: Path
    results: list[Result] = field(default_factory=list)
    run_ids: list[str] = field(default_factory=list)

    def check(self, name: str, test: Callable[[], str]) -> None:
        started = time.monotonic()
        try:
            detail, ok = test(), True
        except Exception as error:
            detail, ok = f"{type(error).__name__}: {error}"[:400], False
        self.results.append(Result(name, ok, detail, round(time.monotonic() - started, 2)))
        sys.stdout.write(f"{'PASS' if ok else 'FAIL'}  {name}: {detail[:200]}\n")


def write_config(work: Path, secrets: Path, agent_model: str) -> Path:
    config = {
        "version": 0,
        "server": {"host": "127.0.0.1", "port": PORT},
        "secrets_file": str(secrets),
        "providers": {
            "claude": {
                "type": "anthropic",
                "api_key": {"file_key": "anthropic_key"},
                "default_max_tokens": 1024,
            }
        },
        "routes": [
            {"model": "haiku", "targets": [{"provider": "claude", "model": MODELS["haiku"]}]},
            {"model": "sonnet", "targets": [{"provider": "claude", "model": MODELS["sonnet"]}]},
            {"model": "bad", "targets": [{"provider": "claude", "model": "claude-no-such-model"}]},
            {"model": "assistant", "targets": [{"provider": "claude", "model": agent_model}]},
        ],
        "store": {"sqlite_path": str(work / "live.db")},
        "prices": [
            {
                "provider": "claude",
                "model": model,
                "input_usd_per_million": prices[0],
                "output_usd_per_million": prices[1],
            }
            for model, prices in PRICES.items()
        ],
        "budgets": [
            {"name": f"{route}-live", "route": route, "period": "total", "limit_usd": LIMIT_USD}
            for route in ("haiku", "sonnet", "assistant")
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
                "stop": {"max_iterations": 6, "max_tokens": 20000},
                "approval_ttl_seconds": 3600,
            }
        ],
    }
    path = work / "sanvaya.yaml"
    path.write_text(yaml.safe_dump(config, sort_keys=False), encoding="utf-8")
    return path


def chat(client: httpx.Client, model: str, **body: Any) -> httpx.Response:
    return client.post("/v1/chat/completions", json={"model": model, **body})


def main() -> int:
    if os.environ.get("SANVAYA_LIVE") != "1":
        sys.stdout.write("This spends real money. Set SANVAYA_LIVE=1 to run it.\n")
        return 2
    secrets = Path(os.environ.get("SANVAYA_LIVE_SECRETS", ""))
    if not secrets.is_file():
        sys.stdout.write("SANVAYA_LIVE_SECRETS must name the secrets file.\n")
        return 2
    key = str(yaml.safe_load(secrets.read_text(encoding="utf-8"))["anthropic_key"])
    agent_model = MODELS[os.environ.get("SANVAYA_LIVE_AGENT", "haiku")]
    work = Path(tempfile.mkdtemp(prefix="sanvaya-live-"))
    run = Run(key=key, work=work, config=write_config(work, secrets, agent_model))
    log = (work / "server.log").open("wb")
    server = subprocess.Popen(
        [sys.executable, "-m", "sanvaya", "up", "--config", str(run.config)],
        stdout=log,
        stderr=subprocess.STDOUT,
        cwd=work,
    )
    try:
        with httpx.Client(base_url=BASE, timeout=120) as client:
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
    leak_checks(run)
    report(run)
    return 0 if all(result.ok for result in run.results) else 1


def checks(run: Run, client: httpx.Client) -> None:  # noqa: PLR0915
    def models() -> str:
        names = {m["id"] for m in client.get("/v1/models").json()["data"]}
        assert {"haiku", "sonnet", "assistant"} <= names, names
        return f"aliases: {sorted(names)}"

    def plain() -> str:
        reply = chat(client, "haiku", messages=[{"role": "user", "content": "Say: pong"}])
        assert reply.status_code == 200, (reply.status_code, reply.text[:200])
        body = reply.json()
        text = body["choices"][0]["message"]["content"]
        usage = body["usage"]
        assert text and usage["prompt_tokens"] > 0 and usage["completion_tokens"] > 0, body
        used = f"{usage['prompt_tokens']} in {usage['completion_tokens']} out"
        return f"{len(text)} characters, usage {used}"

    def system_and_options() -> str:
        reply = chat(
            client,
            "haiku",
            messages=[
                {"role": "system", "content": "Answer with one word only."},
                {"role": "user", "content": "What colour is a clear daytime sky?"},
            ],
            max_tokens=20,
            stop=["END"],
        )
        assert reply.status_code == 200, (reply.status_code, reply.text[:200])
        return f"finish_reason {reply.json()['choices'][0]['finish_reason']}"

    def temperature_is_refused() -> str:
        # Sanvaya refuses 'temperature' for Claude before sending it, as docs/CONFIG.md says.
        # That Anthropic itself refuses it is not tested here.
        reply = chat(
            client,
            "haiku",
            messages=[{"role": "user", "content": "hi"}],
            temperature=0,
        )
        assert reply.status_code == 400, reply.status_code
        assert "temperature" in reply.json()["error"]["message"], reply.text[:200]
        return "refused by Sanvaya with status 400"

    def streaming() -> str:
        chunks, done, usage, pieces = 0, False, None, []
        with client.stream(
            "POST",
            "/v1/chat/completions",
            json={
                "model": "haiku",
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
        assert run.key not in reply.text, "the key is in an error"
        return f"status {reply.status_code}, code {reply.json()['error'].get('code')}"

    def tools() -> str:
        messages: list[dict[str, Any]] = [
            {"role": "user", "content": "What is the weather in Paris? Use the tool."}
        ]
        first = chat(client, "haiku", messages=messages, tools=[WEATHER_TOOL], max_tokens=200)
        assert first.status_code == 200, (first.status_code, first.text[:200])
        message = first.json()["choices"][0]["message"]
        calls = message.get("tool_calls") or []
        assert calls and calls[0]["function"]["name"] == "get_weather", message
        messages += [
            message,
            {"role": "tool", "tool_call_id": calls[0]["id"], "content": '{"temp_c": 18}'},
        ]
        second = chat(client, "haiku", messages=messages, tools=[WEATHER_TOOL], max_tokens=200)
        assert second.status_code == 200, (second.status_code, second.text[:200])
        text = second.json()["choices"][0]["message"]["content"]
        assert text and "18" in text, text
        return "a tool call, then an answer that uses the result"

    def embeddings() -> str:
        reply = client.post("/v1/embeddings", json={"model": "haiku", "input": "hello"})
        assert reply.status_code >= 400, reply.status_code
        return f"refused with status {reply.status_code}: Anthropic has no embeddings"

    def agent(goal: str, want: set[str]) -> dict[str, Any]:
        reply = client.post("/v1/agent-runs", json={"agent": "refunds", "goal": goal}, timeout=300)
        assert reply.status_code == 200, (reply.status_code, reply.text[:300])
        view: dict[str, Any] = reply.json()
        run.run_ids.append(view["id"])
        assert view["status"] in want, view
        return view

    def agent_done() -> str:
        view = agent(
            "Look up order A-1001, then issue a refund of its full total. Use refund_id r-live-1.",
            {"completed"},
        )
        return f"{view['status']}, {view['iteration']} steps, run {view['id'][:8]}"

    def agent_waits() -> str:
        view = agent(
            "Look up order A-1002, then refund its full total. Use refund_id r-live-2.",
            {"paused", "incomplete"},
        )
        assert view["stop_reason"] == "approval_pending", view
        return f"{view['status']} for {view['stop_reason']}, run {view['id'][:8]}"

    run.check("models are listed", models)
    run.check("chat, without streaming, reports usage", plain)
    run.check("system message and options are accepted", system_and_options)
    run.check("temperature is refused for Claude, as documented", temperature_is_refused)
    run.check("chat, streaming, reports usage", streaming)
    run.check("an unknown alias is refused", unknown_alias)
    run.check("a provider error is mapped and holds no key", provider_error)
    run.check("tool calls and results", tools)
    run.check("embeddings are refused, as Anthropic has none", embeddings)
    run.check("agent run finishes without a person", agent_done)
    run.check("agent run stops for an approval", agent_waits)


def leak_checks(run: Run) -> None:
    def spend_matches() -> str:
        with sqlite3.connect(run.work / "live.db") as db:
            rows = db.execute(
                "SELECT model, SUM(input_tokens), SUM(output_tokens), SUM(cost_microusd), COUNT(*) "
                "FROM spend GROUP BY model"
            ).fetchall()
        assert rows, "no spend was recorded"
        total = sum(row[3] or 0 for row in rows) / 1_000_000
        return f"recorded: {[(r[0], r[4], r[1], r[2]) for r in rows]}, about ${total:.4f}"

    def no_key_anywhere() -> str:
        needle = run.key.encode()
        scanned = 0
        for path in run.work.rglob("*"):
            if path.is_file():
                scanned += 1
                assert needle not in path.read_bytes(), f"the key is in {path.name}"
        return f"{scanned} files of this run hold no copy of the key"

    def verify_and_replay() -> str:
        notes = []
        for run_id in run.run_ids:
            done = subprocess.run(
                [sys.executable, "-m", "sanvaya", "passport", "verify", run_id,
                 "--config", str(run.config)],
                capture_output=True, text=True, timeout=120, check=False,
            )  # fmt: skip
            assert done.returncode == 0, done.stdout[-300:] + done.stderr[-300:]
            notes.append(f"{run_id[:8]} verified")
        # Only the run that finished can be replayed.
        replayed = subprocess.run(
            [
                sys.executable,
                "-m",
                "sanvaya",
                "passport",
                "replay",
                run.run_ids[0],
                "--config",
                str(run.config),
            ],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        assert replayed.returncode == 0, replayed.stdout[-300:] + replayed.stderr[-300:]
        notes.append(f"{run.run_ids[0][:8]} replayed")
        return ", ".join(notes)

    run.check("spend was recorded for the calls", spend_matches)
    run.check("no copy of the key in anything this run wrote", no_key_anywhere)
    run.check("Passports of the agent runs verify", verify_and_replay)


def report(run: Run) -> None:
    out = {
        "date": time.strftime("%Y-%m-%d"),
        "models": MODELS,
        "agent_route_model": "see config",
        "results": [vars(r) for r in run.results],
        "run_ids": run.run_ids,
        "work_folder": str(run.work),
    }
    path = run.work / "report.json"
    path.write_text(json.dumps(out, indent=2), encoding="utf-8")
    passed = sum(r.ok for r in run.results)
    sys.stdout.write(f"\n{passed} of {len(run.results)} passed. Report: {path}\n")


if __name__ == "__main__":
    raise SystemExit(main())
