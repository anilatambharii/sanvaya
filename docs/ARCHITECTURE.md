# Architecture

This page describes what is built, as of milestone M7 and the later fixes in the changelog. For what is planned, see
the Planned list in the [README](../README.md). Where this page and the code disagree, the code is right, and please open an
issue.

Sanvaya is one Python process. It has no queue, no separate worker and no database server. It is
built on [Keelgate](https://github.com/anilatambharii/keelgate), which supplies the agent loop, the
tool gate, policy, approvals, grants and replay.

## The parts

| Part | Folder | What it does |
|---|---|---|
| Configuration | `config/` | Reads `sanvaya.yaml`, finds secrets without printing them, and refuses unknown settings |
| Gateway | `gateway/` | The HTTP server: `/healthz`, `/v1/models`, chat completions, embeddings and agent runs. Checks client keys. Cuts off a request that arrives too slowly and caps open connections (`timeouts.py`) |
| Exposure | `exposure/` | Keeps the server on this machine unless a person approves otherwise, in a terminal |
| Providers | `providers/` | Adapters for OpenAI, OpenAI-compatible servers, Anthropic and Gemini |
| Routing | `routing/` | Model aliases, ordered fallback, retries, time limits |
| Budgets and cache | `budgets/`, `cache/` | Spend records, budget checks and an opt-in exact-match cache |
| Store | `store/` | One SQLite file, built from SQL migration files |
| Passport and audit | `passport/`, `audit.py` | A record for each request, run start or resume, sealed into a hash-chained audit log |
| Redaction | `redaction.py` | Removes keys and personal data from records and traces |
| Telemetry | `telemetry/` | OpenTelemetry traces, sent only to a collector you configure |
| Harness | `harness/` | Agent runs: loads your tools and policy, runs Keelgate's loop, records what happened |
| Command line | `cli/` | `check`, `up`, `expose`, `approvals`, `reconcile`, `passport` |

## A request

```
client -> gateway -> client key check -> budget check -> cache -> routing -> provider
                                                                      |
                                  spend record <- answer <------------+
                                  Passport, audit log, trace
```

1. The gateway checks the client key. A key can be tied to a team, which separates budgets, cache,
   Passports and agent runs.
2. The budget check estimates cost before the call. **A hard budget is not an exact cap.**
3. A cache hit, if the route has a cache, answers without calling a provider.
4. Routing sends the request to the first provider of the alias, retrying failures that may pass and
   falling back to the next. A fallback sends your prompt to a different provider.
5. After the call, Sanvaya writes the spend record, the Passport and the trace span.

Sanvaya never marks up tokens. Cost is calculated from the prices you enter.

## An agent run

```
POST /v1/agent-runs -> Keelgate loop -> planner (a model call through the routes above)
                            |
                            +-> tool gate -> grant -> policy -> tool (your Python code)
                            |                           |
                            |              needs a person: the run stops, "approval_pending"
                            |
   sanvaya approvals approve  <- a person, at a terminal
                            |
POST /v1/agent-runs/{id}/resume -> the loop continues from its checkpoint
```

- Every model call of a run takes the same routes, retries, fallbacks and budgets as a request.
- There is no HTTP route that approves. A person decides at an interactive terminal.
- A run is one trace, even across a resume. Each start or resume gets its own Passport revision.
- `sanvaya passport replay` replays a finished run from its checkpoints. It re-runs no model and no
  policy (a known Keelgate gap, K12).

See [Agent runs](AGENTS.md).

## What is kept, and where

| Kept | Where | Redacted |
|---|---|---|
| Spend records, budget totals | the SQLite store | not applicable |
| Cached answers | the SQLite store | **No** |
| Passports and the audit log | the SQLite store | Yes, by default |
| Agent state: goals, tool arguments and results, approvals | files beside the store | **No** (Keelgate gap K10) |
| Exposure approvals and their log | files in the settings folder | not applicable |
| Traces | your collector | Yes, and without prompts or answers |

## Limits of the design

- **One server process.** Tool-use state for Claude and Gemini, and the lock on an agent run, live
  in memory.
- **SQLite only.** Postgres is planned.
- **A tool is Python code** that runs in the server process. Nothing sandboxes it, and Sanvaya
  cannot see what it changes. The configuration file is part of the trusted base.
- **Sanvaya does not know who is typing** at the approval terminal.
- **Only Anthropic has been tried against a live provider,** briefly. See [live tests](LIVE_TESTS.md).

See the [threat model](THREAT_MODEL.md) for the attacks considered.
