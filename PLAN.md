# Sanvaya v0.1 plan (M0)

Status: **approved on 2026-11-29**, with every recommendation in section 1, the dependencies in
section 9, the transport security rules in section 7 and the launch checklist in section 11.

**Amended and approved on 2026-11-30:** decisions D11 to D15, the exposure approval rules in
section 7, extra Passport fields, gap K15 and the planned work in section 10.

Keelgate was reviewed at `v0.3.2` (commit `fcec3a2`, 2026-11-29), which is the latest version on
PyPI. The first pass used commit `cfd72f3`. Between the two, `src/`, `policies/` and the API contract
did not change. The changes are image and deployment fixes (0.3.1) and a local demo runner for
Keelgate Cloud (0.3.2, in `ee/` and `deploy/`). Sanvaya uses nothing from Keelgate's `ee/`. This
review covered the README, `pyproject.toml`, the API and integration contracts, the security model's
known gaps, and the loop, tool gateway, capability, policy, LLM and telemetry sources. Memory, evals
and approvals were only searched, not reviewed in depth. Keelgate's tests were not run.

## 1. Decisions needed before M1

All recommendations below are approved.

| # | Question | Recommendation |
|---|---|---|
| D1 | Keelgate's `ToolGateway` accepts only `paper` and `simulation` execution modes, for every tool, `READ` included. Sanvaya agent runs inherit this. | Accept it. State in the README that v0.1 agent runs are paper/simulation only. Do not label real side effects as paper. The mode is a label that trusted harness code declares; it does not sandbox a tool body, so Keelgate cannot detect a tool that changes a real system. Keelgate lists "no live execution path" under "Guarantees that outlive any version" (`docs/versioning.md`), where breaking one counts as a security bug and a version bump does not cover it. Real execution therefore needs a deliberate change to that guarantee, with its own design and security review. The model gateway is not affected, and tools that a client app runs itself after a chat completion do not pass through Keelgate. |
| D2 | Does a plain chat or embeddings request get an Agent Passport, or only an agent run? | Both, marked `kind: request` or `kind: agent_run`. M5 requires Passports before agent runs exist (M6). |
| D3 | A Passport asks for recorded inputs and tool outputs, which can contain PII or secrets. | The Passport holds redacted content plus a SHA-256 of each original. Redaction is pattern-based and will miss things. A config switch `passport.content: redacted \| hash_only` (default `redacted`). Exact replay uses the local Keelgate checkpoint store, which is **not** redacted; `SECURITY.md` says so. |
| D4 | M2 asks for chat and embeddings on all four adapter types. As far as I know, Anthropic has no embeddings API (I will re-check its docs in M2). | The Anthropic adapter returns a clear "unsupported operation" error for embeddings, and M2 acceptance is read that way. |
| D5 | How are agent runs exposed? Chat Completions has no fields for run state, approvals or resume. | A separate API under `/v1/agent-runs` (section 5). The path leaves out the product name, so a rename does not break clients. |
| D6 | Postgres: Keelgate's durable stores for checkpoints, approvals and idempotency do not all have a native Postgres version. | In v0.1, Postgres covers Sanvaya's own tables (spend, cache, Passports, run index) and, through `PostgresAuditStore`, the audit chain. Agent state stays in SQLite, so agent runs need a single instance. **Changed by D24:** Postgres is planned after v0.1. |
| D7 | Dependencies. | Approve the list in section 9, including the licence question about `psycopg`. `psycopg` is not added in v0.1 (D24). |
| D8 | How do milestones reach review? | **Settled:** one branch and one pull request per milestone. I never merge them. I never tag without asking. |
| D9 | At which levels do budgets apply? | Key, team, route and agent, enforced by one instance. A team can stand for a workstream. Org-wide hierarchies and budgets shared across instances are not in v0.1. |
| D10 | What does v0.1 claim about offline and packaging? | v0.1 is one Python process, installed as a package. It makes no network calls except to configured providers, the configured OTLP endpoint, the optional database and whatever operator tool code does. A test covers Sanvaya's own calls. A single binary and packaged air-gapped install are **planned** and not claimed. |
| D11 | New requirement: nothing is reachable from a public network or the internet unless a person approves it. | Sanvaya cannot tell what is reachable from the internet, so anything beyond this machine needs approval. Version 1 is confirmation typed in a terminal, built in M1. It does not stop a program running as the same user. Signed approvals are planned next. |
| D12 | How big is v0.1 now? | The approved M2 to M7, plus exposure approval and the Passport field shapes. The OpenAI Responses and Anthropic Messages APIs come first after v0.1, because some coding agents need them. |
| D13 | May Sanvaya optimise automatically? | Measuring may be automatic, and so may provider prompt caching once tested. Anything else new that changes what the model sees, or which model answers, needs a person's approval before first use. Automatic rollback is allowed. Fallbacks and the exact cache are set up by the operator, which counts as approval. |
| D14 | May memory hold personal data? | Not until erasure is designed (K15). Docs must say so wherever memory is offered. |
| D15 | Is there an open way to test quality? | Yes. Basic eval replay is planned. Automatic optimisation depends on it. |
| D16 | Where does the model data for Claude and Gemini tool use live? | **Settled 2026-11-30:** in the gateway's memory, separated by team, limited in size and expiring, and sent back unchanged. This limits tool use on those routes to one process; a restart or expiry ends an active tool conversation with a clear error. |
| D17 | What output limit does Claude get when the client sends none? | **Settled 2026-11-30:** 16,000 tokens, configurable per provider (`default_max_tokens`). |
| D18 | May embeddings or a tool conversation fall back to another model? | **Settled 2026-11-30:** embeddings only to a target with the same model name. A tool conversation stays with the target that started it; a Claude or Gemini one has no fallback. |
| D19 | What are the retry and time defaults? | **Settled 2026-11-30:** 1 retry per target, 600 seconds per attempt, 900 seconds in total. |
| D20 | What is charged when the cost of a call is unknown? | **Settled 2026-11-30:** the whole hold for a timeout, lost connection, unreadable answer or broken stream; nothing for an error status, which can under-count. |
| D21 | May a free call pass a used-up budget? | **Settled 2026-11-30:** yes, so that a free local model can still answer. |
| D22 | What happens when the store fails? | **Settled 2026-11-30:** with a hard budget the request is refused; otherwise it goes ahead. **Narrowed in M5:** a request whose Passport cannot be started is refused first, as section 7 requires, so this applies only to failures after that. |
| D23 | What does the cache keep? | **Settled 2026-11-30:** non-streamed answers only: embeddings, and chat that finished with `stop`, from a route's first target. |
| D24 | Does v0.1 include a Postgres store? | **Settled 2026-11-30:** no. v0.1 ships with SQLite only. Postgres is planned, and the M4 acceptance was changed to match. |
| D25 | When are Passports written? | **Chosen in M5, for review:** whenever a `store` is set, for every request that passes the key, body and route checks. Without a store there are none. There is no switch to turn them off while keeping a store. |
| D26 | What does a request's Passport copy? | **Chosen in M5, for review:** the request, redacted (D3), up to 256 KiB. Of the answer only a hash, since D3 speaks of inputs and tool outputs. |
| D27 | How are traces sent? | **Chosen in M5, for review:** only to `telemetry.traces_url`, through Sanvaya's own small exporter on `httpx`, because OpenTelemetry's reads headers, certificates and plug-ins from the environment, and proxies and netrc through `requests`. A batch is sent once. |
| D28 | Who decides an approval for an agent action? | **Chosen in M6, for review:** a person at a terminal on the machine, with `sanvaya approvals approve` or `reject`. There is no HTTP route, because the caller of the run API is who the agent acts for. The name is typed and not verified, and the operating system user is recorded beside it. Keelgate's own command lets anyone name themselves as the approver, and Sanvaya does not use it. Signed approvals are planned. |
| D29 | Which keys may run which agents? | **Chosen in M6, for review:** `client_keys[].agents` lists them, and **none are allowed unless listed**. This is the reverse of `routes`, because an agent's tools can change things. A server with no client keys lets any local program run any agent, as it does for routes. Its runs belong to a team named `no-team`. |
| D30 | Where does an agent run keep its state? | **Chosen in M6, for review:** in Keelgate's own SQLite stores in a folder next to the database (`store.agents_path`): checkpoints, approvals, tool results and tool costs. The audit log is the one that Passports use. One server process, as in D6. These files hold goals, arguments and results unredacted (K10). |
| D31 | What does an agent run's Passport cover? | **Chosen in M6, for review:** one revision for each start or resume, each about that start or resume. A new status `paused` is for a run that stopped and can go on. The schema gained `knew.model_calls[].role`, `replay.approvals[].approval_id` and `tool`, and `replay.outputs[].truncated`, which flags the 16,000-character cut of K4. Version 0 is not yet published. |
| D32 | How do an agent's model calls count against budgets? | **Chosen in M6, for review, and a change from the M4 status note:** through the same route, so the budgets of the key, the team and the route count them. **Budgets for an agent as such are not built** and are planned. A run has its own stop limits. |
| D33 | Does a run end when its caller goes away? | **Chosen in M6, for review:** no. The call waits, but the run is shielded and goes on to its next stop, because stopping halfway through a tool call would leave an outcome that nobody knows. The caller can ask for it later. Two calls cannot work on one run at once. |
| D34 | May a goal hold a key? | **Chosen in M6, for review:** no. It is refused, because a run's files keep the goal as it is. |
| D35 | Is the tool cost limit for a start or for a run? | **Chosen after M6, for review:** for the run. A grant's `max_cost` is what is left of `grant.max_cost` after the earlier starts and resumes of that run, never below 0. The grant's claims in the Passport show `max_cost`, `run_max_cost` and `spent_before`. A tool that costs nothing still runs when nothing is left. The count is read from the tool cost file and the earlier Passport revisions. |
| D36 | When is a model verifier asked? | **Chosen after M6, for review:** a setting `verifier_runs`, `every_step` (the default, as before) or `final_answer`. With `final_answer`, a step in which the model proposed no answer is let through without a model call, and the Passport records that verdict as accepted with the reason "the verifier was not asked". An answer is always checked. It needs a `verifier_route`. |
| D37 | How is a closed or unknown action settled? | **Chosen after M6, for review:** a person at a terminal, as for approvals. `sanvaya reconcile settle` asks for a name, whether the action happened, and the action id, and calls Keelgate's `Loop.reconcile`, which writes `loop.reconciled` to the audit chain. It loads no operator code and runs no tool. Separately, when a run resumes and the loop closes an action that a person rejected or let expire, Sanvaya writes `agent.action.closed` to the audit chain with the run, action, tool, approval and decision. A settled action is not a Passport revision of its own; the next revision shows the approvals, and the chain shows the settlement. |

## 2. Architecture

One Python process: FastAPI app, thin `httpx` provider adapters, Keelgate as a library.

```
 OpenAI SDK / apps / IDEs               agent callers
          |                                   |
  /v1/chat/completions                 /v1/agent-runs
  /v1/embeddings, /v1/models                  |
          |                          harness: Keelgate Loop
          v                          + ToolGateway (grant, policy, approval, audit)
  auth (Sanvaya client key -> team)           |
          |<------- model calls (LLMClient) --+
  routing: alias -> targets
  cache lookup (opt-in per route)
  budget reserve
  provider attempt(s): timeout, retry, fallback
  budget settle, cache write
          |
  telemetry (one trace)  +  passport (one record)  +  store (SQLite)
```

Principles:

- **One model path.** Agent model calls go through the same routing, budget and telemetry code as
  HTTP requests, using a Sanvaya class that implements Keelgate's `LLMClient` protocol.
- **Observe Keelgate through its public seams.** Sanvaya wraps the objects it passes into `Loop`
  (planner, context sources, tool caller, LLM client). It does not patch or import private modules.
- **Callers get no authority.** An HTTP caller names a configured agent and a goal. Tools,
  capabilities, policy pack, limits and policy context come from operator configuration and code.

### Architecture spine: the ten agent engineering disciplines

`docs/ARCHITECTURE.md` is organised by these ten. Where Sanvaya has code for one, the module is named
after it. A discipline with no Sanvaya code gets no empty module. "Keelgate has it" does not mean
Sanvaya v0.1 exposes it.

| # | Discipline | Sanvaya modules | In v0.1 | Planned or missing |
|---|---|---|---|---|
| 1 | Harness engineering | `providers/`, `harness/` | One interface per model provider; the model is chosen by config | |
| 2 | Loop engineering | `harness/loop.py` | Keelgate loop: token and dollar budgets, max iterations, timeout, checkpoints, verifier rejections | Confidence-threshold stop (K13) |
| 3 | Context engineering | `harness/context.py` | `as_of`, context token budget, Keelgate compaction, dated sources, all recorded | |
| 4 | Tool design | `harness/tools.py` | Typed registry, side-effect classes, schema-checked arguments | MCP gateway through Sanvaya (Keelgate has a provisional MCP adapter) |
| 5 | Memory architecture | `harness/context.py` | An agent can supply memory through a context source; what it offers is recorded | Sanvaya-managed memory. Keelgate has four memory tiers; I have not verified its poisoning defences |
| 6 | Orchestration patterns | `harness/loop.py` | One planner and an optional separate verifier | Specialists, A2A and durable workflows (Keelgate has provisional A2A and Temporal adapters) |
| 7 | Guardrails and permissions | `harness/guardrails.py`, `telemetry/`, `passport/` | Scoped grants, policy as code, gates outside the model, PII redaction in traces and Passports | Redaction or content filtering of model traffic |
| 8 | Evals for agents | none | Software tests only, which are not agent evals | Unit, trajectory, outcome, red-team and online evals through Sanvaya (Keelgate has an eval package) |
| 9 | Human in the loop | `harness/approvals.py` | Keelgate approval queue, evidence bundle, CLI, resume; decisions recorded in the Passport | Overrides logged as eval labels (K14) |
| 10 | Observability and tracing | `telemetry/`, `passport/` | One trace per run, pinned GenAI conventions, replay from recorded data | |

The gateway, routing, budget and cache modules serve the model path under discipline 1.

### Request rules

- A cache hit makes no provider call and reserves no budget. It still produces a trace and a Passport.
- Streaming can retry or fall back only **before** the first byte is sent to the client. After that,
  an upstream failure ends the stream with an error.
- Retries and fallbacks apply to timeouts, connection errors, 408, 429 and 5xx. Authentication
  errors and other 4xx are returned at once. Every attempt is recorded.
- OpenAI and OpenAI-compatible targets pass request fields through. Anthropic and Gemini support a
  documented subset (v0.1: text, tool calling, common sampling fields, streaming). An unsupported
  field or content type gets a 400. It is never silently dropped.
- Only Chat Completions is OpenAI-compatible in v0.1. The OpenAI Responses API and the Anthropic
  Messages API as an *inbound* protocol are **planned**. A client that requires either cannot use
  Sanvaya v0.1.

## 3. Modules and layout

This follows Keelgate: `src/` layout, hatchling, `uv`, `mypy --strict`, `ruff`, Conventional Commits.

| Path under `src/sanvaya/` | Responsibility |
|---|---|
| `config/` | `sanvaya.yaml` models (Pydantic, unknown keys refused), loader, secret references |
| `gateway/` | App factory, authentication, OpenAI-shaped schemas and errors, SSE, request pipeline |
| `providers/` | `base.py` (protocol, normalised types and errors), `openai.py` (also OpenAI-compatible), `anthropic.py`, `gemini.py`, `chat_format.py` (what translated routes accept), `toolstate.py` |
| `routing/` | Alias resolution, attempt plan, timeouts, retries with backoff and jitter, fallback |
| `budgets/` | Price table, token and cost accounting, reserve/settle, soft and hard limits |
| `cache/` | Canonical request key, TTL, exact-match lookup |
| `telemetry/` | Setup over Keelgate `instrument()`, span helpers, extra redaction patterns |
| `passport/` | Models, builder, redaction, schema export |
| `harness/` | Agent definitions, `LLMClient` bridge, recording wrappers, run service |
| `store/` | `Store` protocol, SQLite backend, SQL migrations and runner. A Postgres backend is planned |
| `cli/` | `sanvaya up`, `check`, `expose`, `passport` and `approvals` (`argparse`, as Keelgate does) |

At the repository root: `schemas/agent_passport.v0.json` and `schemas/sanvaya_config.v0.json`
(generated from the models and checked for drift by a test), `examples/`, `tests/`, `docs/`
(including `docs/adr/`), and `.github/workflows/`.

## 4. Keelgate APIs to reuse

Each symbol below was checked against `docs/api-contract.md`. `*` marks **provisional** symbols,
which may change in a minor release. Pin: `keelgate[otlp]>=0.3.3,<0.4`.

| Package | Symbols | Use in Sanvaya |
|---|---|---|
| `keelgate.loop` | `Loop`, `LoopResult`, `LoopState`, `StopConditions`, `StopReason`, `LLMPlanner`, `Planner`, `PlanRequest`, `Plan`, `Verifier`, `ContextSource`, `CheckpointStore`, `SqliteCheckpointStore`, `Recording*`, `replay*`, `find_run*` | Run and resume agents; replay a recorded run |
| `keelgate.tools` | `tool`, `SideEffect`, `ToolRegistry`, `ToolGateway`, `CallContext`, `ToolOutcome`, `SqliteIdempotencyStore*` | The only way a tool executes. `ToolOutcome.policy` gives the engine and policy version for the Passport |
| `keelgate.capabilities` | `GrantSigner`, `GrantVerifier`, `issue_grant`, `CapabilityGrant`, `SqliteBudgetLedger*`, `SqliteRevocationList*` | Issue a short-lived grant per run from config; record its claims, never its token |
| `keelgate.policy` | `PolicyEngine`, `PolicyContext`, `PolicyDecision`, `RegoEngine`, `OpaHttpEngine`, `pack_path` | Operator-selected policy pack |
| `keelgate.approvals` | `ApprovalQueue` and the `keelgate-approvals` CLI | Human approval, then resume |
| `keelgate.audit` | `AuditLog`, `SqliteAuditStore`, `EventType`, `verify_chain` | Loop and tool audit. Sanvaya also appends each Passport's hash, so a later edit is detectable within the limits of the chain |
| `keelgate.context` | `ContextItem`, `ApproxTokenCounter`, `TokenCounter` | Dated sources; input estimate for budget reservation |
| `keelgate.llm` | `LLMClient`, `LLMRequest`, `LLMResponse`, `LLMError`, `LLMRateLimitError`, `LLMAuthError`, `Message`, `ToolCall`, `ToolSchema`, `Usage`, `Role`, `FinishReason` | The bridge from the loop to Sanvaya routing |
| `keelgate.telemetry` | `instrument`, `span`, `set_attributes`, `bind_run`, `Telemetry`, `use`, `run_span*`, `Redactor*`, `attributes*` | One tracing setup for gateway and loop. Sanvaya always turns redaction on (Keelgate's default is off) |
| `keelgate.testing` | `FakeLLM`, `GovernedHarness*`, `build_governed_harness*` | Harness tests |

### Deliberately not reused

| Keelgate part | Reason |
|---|---|
| `keelgate.llm.providers` | `complete()` only: no streaming or embeddings. `LLMRequest` has no `tool_choice` or response format, and `Message.content` is text only. It also calls vendor SDKs, while Sanvaya's brief asks for thin adapters. |
| `PricingTable` | It falls back to the **longest matching prefix**. If only `gpt-4o` were priced, `gpt-4o-mini` would silently get that price. Budgets need exact matches. |
| `BudgetLedger` for money budgets | It is a per-grant float counter with reserve and release. It has no time windows, no settle-to-actual operation and no Postgres version. Sanvaya still uses it for Keelgate's per-grant tool cost. |
| `InstrumentedLLM` | Its provider name is fixed per client, but one Sanvaya call can fall back across providers. Sanvaya emits one span per upstream attempt. |

## 5. Keelgate integration

An agent is defined in `sanvaya.yaml`: model alias, capabilities, a Python import path to a
`ToolRegistry` factory, policy pack and query, stop conditions, grant lifetime and policy limits.
Optionally it also names context-source factories (including memory-backed ones) and a verifier
model alias. Loading an import path runs operator code, so the config file is part of the trusted
base.

| Endpoint | Behaviour |
|---|---|
| `POST /v1/agent-runs` | `{agent, goal, as_of?}`. Runs until the loop stops, then returns the state |
| `GET /v1/agent-runs/{id}` | State and stop reason |
| `POST /v1/agent-runs/{id}/resume` | Resume, for example after an approval |
| `GET /v1/agent-runs/{id}/passport` | The Passport |

All are scoped to the caller's team, which maps to Keelgate's `tenant_id`. v0.1 runs synchronously;
background runs and run-event streaming are planned.

The shipped `finance_basic` pack denies any `PROPOSE` or `WRITE` capability it does not know.
`READ` tools need only a grant. The example agent (`examples/agents/refunds`) uses paper-mode tools
and a small pack of its own.

## 6. Keelgate gaps

These are listed, not rebuilt. "Handling" is what Sanvaya does in v0.1.

| # | Gap | Handling in Sanvaya | Possible upstream change |
|---|---|---|---|
| K1 | Paper and simulation are the only execution modes | D1 | A separate, reviewed design for real execution |
| K2 | `LLMClient` has no streaming, embeddings, `tool_choice`, response format or non-text content | Own gateway types and adapters | Not required for the loop |
| K3 | `LoopState` keeps observations, but not other `ContextSource` items or the exact model messages | Record in the source, planner and LLM wrappers. "Offered" and "sent to the model" are recorded separately, because the context builder can drop an item | A "context built" hook |
| K4 | Stored tool output is cut at 16,000 characters. A replay is then consistent with the cut copy, not the original | The tool-caller wrapper hashes the full output; the Passport flags truncation | Configurable limit and a truncation flag |
| K5 | `Loop` takes a `ToolCaller`, but that protocol is not exported | Match its `call` signature structurally; add a test | Export it |
| K6 | An `LLMError` ends the run as `error`, so a client cannot report a budget stop as its cause | The Passport stores Keelgate's `stop_reason` plus a Sanvaya detail such as `budget_exceeded` | A typed budget error mapped to a stop reason |
| K7 | Policy audit records are keyed by `call_id`, not run id, and READ tools get no policy decision | Link calls in the tool-caller wrapper; the Passport says "grant only" for READ | Add run id to `CallContext` |
| K8 | Default `Redactor` patterns missed some key formats, for example Google `AIza` and Hugging Face `hf_`. **Fixed in Keelgate 0.3.3.** GitHub and Slack tokens, AWS temporary keys and private key blocks are still not covered | Sanvaya adds patterns for those; never put keys in span or log input in the first place | Add patterns |
| K9 | Durable stores are mostly SQLite and single-host (their G1, G4, G12) | D6, D24 | Postgres backends |
| K10 | Checkpoints hold unredacted tool output, and the audit log holds unredacted arguments (their G7) | Document it; require file permissions and disk protection | Field-level redaction |
| K11 | SQLite stores are synchronous and are called from async code | Accept in v0.1 and document it; Sanvaya's own store calls run off the event loop | Async store protocols |
| K12 | Replay does not ask a model again or re-check policy (their G21) | The Passport's `replay` section says exactly what replay proves | Policy-replay mode |
| K13 | `StopConditions` has no confidence threshold | Not offered. A verifier can reject a step, which is not the same thing | A confidence stop condition |
| K14 | I found no path that records a human override as an eval label (search only) | The Passport records the decision; eval labels are planned | A label export from approvals |
| K15 | Memory cannot be deleted: database triggers block it, and `retire` only hides a record. Working memory is scoped to a run when read, but stays on disk. I found no approval step before a write becomes visible, and no content check in the memory module (backends searched, not read in full) | D14. Sanvaya manages no memory in v0.1 | An erasure design and a hold-then-publish write step |
| K16 | In 0.3.2, the email and JWT patterns of `Redactor` took time that grows with the square of the length of ordinary text. **Fixed in Keelgate 0.3.3**, with no cap on length, so long secrets are still removed whole | Sanvaya requires 0.3.3 and adds patterns that start with fixed text. An earlier M5 draft capped repeats instead, which left long tokens and keys partly or wholly visible; it was replaced | Done |
| K17 | In 0.3.2, `SqliteAuditStore` left its connection open if setting up failed, for example on a damaged file. **Fixed in Keelgate 0.3.3.** Other Keelgate stores not checked by Sanvaya | Sanvaya also checks the file with its own connection first | Done |
| K18 | When a person rejects a request, or it expires, the loop closes the action itself on a resume, with no call to the tool gate, so the gate's records and spans show nothing of it | Sanvaya notes the approvals that a run was waiting for when it resumes, and the Passport lists them. **Built after M6 (D37):** each action that a rejection or expiry closes is also written to the audit chain as `agent.action.closed`. The gate's own spans still show nothing of it | A record of the decision from the loop |
| K19 | A grant's tool cost is counted for that grant only, and each start or resume gets a new grant | **Built after M6 (D35):** `grant.max_cost` is the limit for the whole run. Each start or resume gets what the earlier ones left, and the Passport records it | None |
| K20 | `Loop.reconcile` settles an action whose outcome is unknown, but Sanvaya has no command that calls it, so such a run waits for a person with no tool to use | **Built after M6 (D37):** `sanvaya reconcile list` and `reconcile settle`, run by a person at a terminal. It loads no operator code | None |
| K21 | A model verifier runs for every step and not only at the end, so it adds a model call to each | **Built after M6 (D36):** the setting `verifier_runs`. `every_step` is the default and keeps the old behaviour. `final_answer` asks only when an answer is proposed | None |

Keelgate also says of itself: "Do not point a production workload at this." Sanvaya v0.1 will be
labelled alpha.

## 7. Design of the Sanvaya parts

### Authentication

Clients use Sanvaya keys, never provider keys. Config names each key, its team, its allowed routes
and where its value comes from (an environment variable or a secrets file outside the repository).
Keys are compared by their hashes in constant time. Since M5 their values are also kept in memory, only so that they can be removed from anything written down or sent to a collector. The server binds to `127.0.0.1` by
default and refuses to listen on another address without at least one client key. While no client
key is configured, it also refuses requests whose `Host` header is not a loopback name (DNS
rebinding) and requests whose `Origin` header names a web page from another machine, so a web page
cannot use it.

### Transport security (HTTPS)

Inbound, plain HTTP is for loopback use. To listen on any other address, Sanvaya needs a client key
**and** one of these, or it refuses to start:

- **Built-in TLS:** config points to a certificate and a private key file, both outside the
  repository, and Sanvaya serves HTTPS only. This uses Uvicorn's TLS support, so it adds no
  dependency. Changing the certificate needs a restart.
- **TLS proxy:** the operator sets `server.tls.mode: proxy` to state that a reverse proxy ends TLS.
  Sanvaya cannot verify that the proxy exists or that the network behind it is private. It logs a
  warning at start-up, and `SECURITY.md` says the plain port must be reachable only by the proxy.
  This mode needs a client key even on a loopback address, because a proxy on the same machine can
  publish that port.

Built-in TLS accepts TLS 1.2 or later. An encrypted private key file is not supported in v0.1.

Outbound, provider, OTLP and OPA URLs must use `https://` unless the host is loopback. A trusted
private-network server, such as a local model server or the Compose collector, needs an explicit
`allow_insecure_http: true` on that one endpoint, and `sanvaya check` reports each use. Hosted
provider types (OpenAI, Anthropic, Gemini) cannot set it. When Postgres
is built (planned), a non-local connection must verify the server certificate unless the same kind
of explicit exception is set. HTTPS certificate verification has no off switch. A private certificate authority is supported
through a CA bundle setting. Redirects from a provider are not followed.

Sanvaya does not issue or renew certificates. Client certificates (mutual TLS) are planned.

### Exposure approval (added 2026-11-30)

A non-loopback bind, or `proxy` mode, also needs an approval. `sanvaya expose approve` shows what
would become reachable and asks a person to confirm it in an interactive terminal, with a name, a
reason and an expiry of at most 90 days. Nothing answers or skips the questions. The approval is
tied to the machine name, host, port, TLS mode, certificate and each client key's name, team and
routes. A running server stops when it expires or is revoked. Approvals live outside any Git
repository and are logged to a local file. The record has a `method` field so that signed approvals
can be added.

This guards against accidents. It is not proof of a person, and it does not control firewalls,
tunnels, proxies or container port publishing. Everything Sanvaya ships must listen on loopback: in
the M5 Compose file, every published port names `127.0.0.1`. The same rule will apply to any later
dashboard, MCP server or agent endpoint. A policy rule for agent tools that open ports, tunnels,
public storage or DNS records is planned; it can only cover tools that go through the tool gate.

### Cost and budgets

- The price table is in config, matched exactly on provider and model, in USD per million tokens,
  with an optional cached-input price. Sanvaya ships no built-in prices. Example prices are placeholders.
- Each adapter normalises provider usage fields, including how cached tokens are counted.
- Money is stored as integers (millionths of a dollar).
- Budgets apply per key, team, route and agent (D9), over a UTC day, UTC month or total. All that
  apply must pass. Spend records carry all four, so usage can be totalled by any of them.
- Cost is computed from the operator's configured prices. Sanvaya adds no markup.
- Before a call, Sanvaya atomically reserves an estimate (estimated input plus the maximum output),
  then settles to actual usage. Reservations expire, so a crash does not hold budget for ever.
- A hard limit is **not an exact cap**: input tokens are estimated, so actual cost can exceed a
  reservation. The docs say so.
- A model with no price, under a hard budget, is refused. A local model needs an explicit price of 0.
- If a provider returns no usage (possible with some OpenAI-compatible servers), the reservation is
  charged and marked `usage_source: estimated`.
- Hard limit: HTTP 429, OpenAI-shaped error, code `budget_exceeded`, with a header asking SDKs not
  to retry (an OpenAI SDK contract test will check that it is honoured). Soft limit: the request
  continues with a warning header and span event.

### Cache

Off unless a route enables it. The key is a SHA-256 of the canonical request, resolved route and
model, the config values that change the upstream request, and the **team**. Including the team is
stricter than the brief: it stops one team receiving another's cached answer. API keys are never part
of the key or the value. Cached responses are stored unredacted until they expire. Embeddings may be
cached; semantic cache is planned.

### Telemetry

OTLP/HTTP through Keelgate's `instrument()`. One trace per request or agent run, with a child span
per upstream attempt. Keelgate takes GenAI attribute names from
`opentelemetry-semantic-conventions`; its lockfile has `0.66b2` with SDK `1.45.2`. Sanvaya pins that
package exactly and documents the version. Upstream marks these conventions as in development.
Prompt and response capture stays off by default. Redaction is always on.

### Agent Passport

The schema is versioned (`passport_version: "0"`). The four questions are the four main top-level
sections. Besides them there are only the version and a small `header`.

| Top level | Question | Content |
|---|---|---|
| `header` | | run id, kind, team, key name, agent, timestamps, status, revision, audit-chain reference |
| `allowed` | What was it allowed to do? | route and targets, grant claims, tools with side effect and schema hash, policy engines and versions, budgets, execution mode |
| `knew` | What did it know, and as of when? | `as_of`; context sources, memory-backed ones included, with origin, trust, `published_at` and hash, marked offered or sent; model calls with provider, model and message hash |
| `stopped` | Why did it stop? | stop reason, detail, iterations, limits, tokens, cost, usage source, planner and verifier identity, verifier verdicts |
| `replay` | Can you replay it? | whether it can be replayed and why not; `trace_id`; recorded inputs and tool outputs (per D3); hashes; truncation flags; provider attempts with outcome and latency; policy decisions; human approval decisions with approver, time and tier. Eval results are planned and the schema holds none in v0 |

A field with nothing to report is an empty list or an explicit "not applicable", never left out.

**Fields reserved before the schema is published (D12).** They are part of v0 so that later work
does not need a new shape. v0.1 fills in only `allowed.exposure`; the others are empty or "not
applicable".

| Field | Content |
|---|---|
| `header.parent_run_id` | The run that started this one |
| `allowed.exposure` | Approval id, method, approver, approval and expiry times, or "not applicable" |
| `allowed.guardrails` | Each check configured: name, version and where it runs (input, retrieved context, tool call, output, memory write) |
| `knew.memory` | Each managed memory item: record id, version, scope, tier, and offered or sent |
| `knew.transformations` | Each optimisation that changed model input or model choice: name, version, hashes before and after, and who approved it |
| `replay.guardrail_results` | Each result: check, version, where it ran and the action taken |

A `kind: request` Passport is not replayable through Keelgate and says so. A started record is written
before any work, so a crash leaves an `incomplete` Passport and no silent hole. If that first write
fails, the request is refused. A resumed run adds a new revision; old revisions are kept.

## 8. Milestones

Project rules for every milestone: built and planned work are always kept apart; no invented
benchmarks, users or features; no claim that Sanvaya is first or unique. Docs use plain English,
short sentences, no hype words, straight quotes, regular hyphens and no em dashes. The product name
is kept in package metadata and one constant, and runtime strings come from that constant. A rename
would still have to change the package directory, the CLI command and the config file name.

Each milestone is one branch and one pull request, which I do not merge. It is done when lint, format check, `mypy --strict` and tests pass in CI
(Python 3.11 and 3.12, Linux, plus one Windows job). I report and stop after each.

| M | Build | Accepted when |
|---|---|---|
| M0 | This plan | You approve it |
| M1 | Packaging, CI, secret scanning, config models and schema, `sanvaya up`, `check` and `expose` | `/healthz` and `/v1/models` work from config; `check` prints no key material; tests show a non-loopback bind is refused without a client key and a TLS mode, built-in TLS serves HTTPS, and insecure outbound URLs are refused without their exception; a non-loopback bind or proxy mode is refused without an approval, the approval cannot be given without a terminal, and a running server stops when it expires or is revoked |
| M2 | Provider protocol, four adapters, client auth, chat (both modes), embeddings | Mocked-provider tests pass for each adapter (embeddings per D4); the unmodified OpenAI SDK passes contract tests against a running server, over loopback HTTP and over HTTPS with a test certificate authority; adapters reject an untrusted certificate and do not follow redirects |
| M3 | Aliases, fallbacks, timeouts, retries | Fault-injection tests cover timeout, 429, 5xx, non-retryable errors and failure mid-stream |
| M4 | Store, migrations, budgets, cache | Concurrent requests cannot reserve past a hard limit (SQLite; Postgres removed by D24); tests cover expiry, settle, team isolation in the cache |
| M5 | Telemetry, Passport, `sanvaya passport`, Compose with an OTel Collector and Jaeger | Every request writes a schema-valid Passport; a CI job finds the trace in Jaeger; tests show planted keys reach no span, log, cache row or Passport; a test shows Sanvaya itself connects only to configured endpoints (D10); a test fails if a Compose port is published without `127.0.0.1`; Passports carry the exposure approval, and approvals and revocations reach the audit chain |
| M6 | Harness, run API, example agent | An end-to-end run, including an approval and resume, gives one trace and a valid Passport that replays |
| M7 | README, `ARCHITECTURE`, `CONFIG`, `SECURITY`, `PASSPORT`, `THREAT_MODEL`, CHANGELOG, release workflow with SBOM and PyPI publishing | The quickstart works from a clean environment; the workflow builds the package and SBOM; the launch checklist (section 11) is filled in. I tag `v0.1.0` only when you say so |

Tests use mocked providers, so they show conformance to my reading of each provider's wire format,
not to the live services. Opt-in live smoke tests will exist. Until someone runs them with real
keys, the docs will say live providers are unverified.

**M2 status (2026-11-30).** Built: the provider interface, all four adapter types, chat (both
modes) and embeddings (an unsupported-operation error for Anthropic, per D4). The M2 acceptance
tests pass with **simulated** providers. Anthropic was later tried live (see the L1 note). What the build settled:

- Tool use needs model data that Chat Completions has no standard field for: Claude's thinking
  blocks ([thinking](https://platform.claude.com/docs/en/build-with-claude/thinking)) and Gemini's
  thought signatures
  ([thought signatures](https://ai.google.dev/gemini-api/docs/generate-content/thought-signatures);
  checked through search results of this page, not by reading it directly). See D16.
- A Claude thinking block is also tied to the conversation before it. So only the current tool
  conversation is replayed from the kept turns; all older thinking is left out together, which the
  check allows. This follows Anthropic's reference material and is **not tested live**.
- Anthropic API version `2026-10-21` rejects `temperature`, `top_p` and `top_k`
  ([migration guide](https://platform.claude.com/docs/en/api/migration-2026-10-21)). Under the
  rule in section 2, such a request gets a 400. The "common sampling fields" there reach Gemini
  and OpenAI-format providers only.
- D4 is confirmed: "Anthropic does not offer its own embedding model"
  ([embeddings](https://platform.claude.com/docs/en/build-with-claude/embeddings)).
- Google labels `generateContent` legacy and has a newer Interactions API. Search results of its
  documentation say `generateContent` remains fully supported. Using the Interactions API is not
  planned yet.

**M3 status (2026-11-30).** Built: ordered targets behind a route alias, retries with growing,
randomised waits that honour `Retry-After`, per-attempt and total time limits, and fallback under
the rules in section 2. The acceptance tests inject timeouts, 429, 5xx, errors that must not be
retried and failures mid-stream, with mocked providers and over real loopback sockets. Settled
while building, beyond section 2: see D18 and D19. "Every attempt is recorded" is met by a log
line for each failed attempt; traces and Passports add the durable record in M5. Testing over a
real server showed that FastAPI's `@app.middleware` hides a client's disconnect, so retries went
on for a client that had gone. The two request checks are now plain ASGI middleware.

**M4 status (2026-11-30).** Built: the SQLite store with a migration runner, configured prices,
spend records, hard and soft budgets for key, team and route, reservations that expire, and the
exact cache. The acceptance tests cover concurrent reservations (including a check that they fail
if the check and the hold are separated), expiry, settling and team isolation. **Postgres is not
built** and was moved out of v0.1 (D24). Differences from this plan: input is estimated as bytes
divided by 3 rather than with Keelgate's `ApproxTokenCounter` (four characters a token), which
would have added Keelgate as a dependency early and counts fewer tokens for some scripts; streams
are not cached; budgets for agents wait for agent runs in M6 (**changed in M6: see D32**).

**M5 status (2026-11-30).** Built: traces through Keelgate's `instrument()`, Agent Passports for
gateway requests with a JSON Schema, the hash-chained audit log (approvals included),
`sanvaya passport list`, `show` and `verify`, and the Compose file. Differences from this plan:
traces use Sanvaya's own exporter (D27); redaction uses Keelgate's patterns with a few more added (K8, K16). Found while
testing and fixed: since M2, a request with half of a surrogate pair got a 500; it now gets a
400. The connection test (D10) watches Python's socket calls, so it would not see a connection
made by compiled code. The Jaeger check needs Docker, so it runs in CI only.

**M6 status (2026-12-01).** Built: agent runs through Keelgate's loop and tool gate, with
`POST /v1/agent-runs`, `GET /v1/agent-runs/{id}`, `POST .../resume` and `GET .../passport`;
approval by a person at a terminal (D28); settings for agents; a Passport revision for each start
or resume with the fields that were reserved (D31); one trace across a resume; `sanvaya passport
replay`; and the example agent. The acceptance test runs it over real sockets: a run with an
approval and a resume is one trace at a collector and gives two sealed revisions, and its replay
matches. CI also looks for that trace in Jaeger. **No live model has been tried.** Differences
from this plan: budgets for an agent as such are not built (D32), and a model verifier is a route
and not a model name. Found while testing and fixed: a rejected approval never reached a Passport,
because the loop settles it without the tool gate (K18). Not built: runs in the background,
streamed run events.

**After M6 (2026-12-01).** Built: the tool cost limit for a whole run (D35, K19), the `verifier_runs` setting (D36, K21), `sanvaya reconcile` (D37, K20) and the audit record of an action that a decision closed (D37, K18). All four are tested with simulated models and tools, and none has been tried with a live model.

**M7 status (2026-12-02).** Built: `SECURITY.md`, `CHANGELOG.md`, `docs/ARCHITECTURE.md`,
`docs/RELEASING.md`, a README that links them, and `.github/workflows/publish.yml`. The workflow
runs on a `v*` tag or by hand. It checks that the tag matches the version, builds, runs
`twine check`, runs the wheel in a clean environment, writes a CycloneDX SBOM with `uv export` (no
new dependency), and publishes only after a person approves the `pypi` environment. A manual run
publishes nothing. Checked here: the wheel builds, `twine check --strict` passes, and
`sanvaya check` and `sanvaya up` work from the wheel in a clean environment, with `/healthz` and
`/v1/models` answering. **Not checked:** the publish job itself, which needs the PyPI setup in
[docs/RELEASING.md](docs/RELEASING.md). `sanvaya` was not on PyPI on 2026-12-02, which does not
reserve it. **None of the launch gates in section 11 is done.** No tag has been made.
*(That was true on 2026-12-02. On 2026-12-03 the PyPI setup was done and three alpha pre-releases were published; see the status table in section 11.)*

**Local limits:** this machine has Python 3.11.0 and `uv`, but no Docker, OPA or `make` on the path.
Collector and Jaeger checks can only run in CI unless you install Docker.

## 9. Dependencies to approve

Ranges in `pyproject.toml` with exact versions in a committed `uv.lock`, as Keelgate does. Versions
marked "KG" are the ones in Keelgate's lockfile. Licences are from my general knowledge; M1 verifies
them against package metadata, and I will come back to you if any differs.

| Runtime | KG version | Licence | Why |
|---|---|---|---|
| `keelgate[otlp]` | 0.3.3 | Apache-2.0 | Harness, tracing, OTLP export |
| `fastapi` | 0.142.2 | MIT | HTTP API |
| `uvicorn` | 0.54.0 | BSD-3-Clause | Server |
| `httpx` | 0.28.1 | BSD-3-Clause | Provider adapters |
| `pydantic` | 2.13.5 | MIT | Models and config |
| `pyyaml` | 6.0.3 | MIT | Read `sanvaya.yaml` (`safe_load` only) |
| `opentelemetry-sdk` | 1.45.2 | Apache-2.0 | Imported directly |
| `opentelemetry-semantic-conventions` | 0.66b2 | Apache-2.0 | Pinned exactly |
| Optional extra `postgres`: `psycopg[binary,pool]` | 3.3.6 | **LGPL-3.0** | Postgres store; also what Keelgate's `PostgresAuditStore` uses |

**Not added: Postgres is planned after v0.1 (D24).** The notes below are kept for that work.

`psycopg` is copyleft (LGPL). It would be an optional extra and not bundled in Sanvaya's wheel. An
alternative driver such as `asyncpg` would not serve Keelgate's `PostgresAuditStore`.
**Recommendation: use `psycopg` as an optional extra.**

Development and CI only: `pytest`, `pytest-cov`, `hypothesis`, `mypy`, `ruff`, `pre-commit`,
`detect-secrets`, `openai` (contract tests only), `jsonschema` (schema validation tests),
`types-pyyaml`, `cyclonedx-bom` (SBOM; not in Keelgate's lockfile). CI also uses gitleaks, as
Keelgate does. No LiteLLM or similar proxy library, and no vendor SDK at runtime from Sanvaya's own
dependencies.

## 10. Out of scope for v0.1 (all planned)

**First after v0.1:** the OpenAI Responses API and the inbound Anthropic Messages API. The order of
the rest is not decided.

**Added 2026-11-30:** a Postgres store (D24); signed exposure approvals; managed shared memory with scopes, a
hold-then-publish write step and, once designed, erasure; a guardrail pipeline; token usage reports
and optimisation under D13; basic eval replay (D15); an MCP gateway; linked multi-agent runs; and
views for different roles.

Self-healing actions; online evals and a judge library; compliance packs; IDE extensions; dashboard
UI; managed cloud; SSO and RBAC; semantic cache; OpenAI Responses API; inbound Anthropic Messages
API; real (non-paper) agent execution; background agent runs; multi-instance agent runs; a
published container image.

No employer or client code, data, architecture or names are used.

## 11. Launch checklist

All six must be done before v0.1 is announced. None is done yet.

| # | Gate | Done when | Needs from the maintainer |
|---|---|---|---|
| L1 | Real provider tests | Every provider the docs call supported has passed live tests for chat, streaming, errors and reported usage, and embeddings where it offers them. The date and models are recorded. An untested provider is labelled untested | Test keys; the tests may cost money |
| L2 | Real app tests | The docs name only apps and IDEs that were actually tested, with their versions | Access to any app that needs an account |
| L3 | Clean installation | Someone who did not build Sanvaya follows the five-minute quickstart on a clean machine, and the problems they find are fixed | A tester |
| L4 | Easy installation | The package name is confirmed available, and the release is published to PyPI by trusted publishing | PyPI setup, and a go-ahead at release time |
| L5 | Security basics | `docs/THREAT_MODEL.md` is complete; a review by someone other than the author is done and serious findings are fixed; `SECURITY.md` gives a private way to report vulnerabilities that has been checked | A reviewer, and turning on private vulnerability reporting |
| L6 | Honest labelling | The README and release notes say alpha and list what is untested, unsupported or planned | |

**Status of the gates (2026-12-03). L4 is met. L1 and L5 were closed by the project owner's decision, not by meeting their criteria. L2 is not done, L3 was accepted as it stands, and L6 is checked before each release.** This is what exists, and what is still needed.

| # | What exists now | What is still needed |
|---|---|---|
| L1 | Anthropic: 14 live checks passed (Haiku 5.5, Sonnet 5.5). Gemini: 14 live checks passed on 2026-12-03 (`gemini-3.5-flash-lite`, free-tier key). Ollama (`openai_compatible`): 8 live checks passed on 2026-12-03. Everything else uses simulated providers | Live tests of OpenAI itself and of other compatible servers, a live approve-and-resume at a terminal for both; rate limits, retries, fallback and failing streams against a live service |
| L2 | The docs name only the OpenAI Python SDK 3.60.0, tried against simulated providers. No app or IDE is named | Real apps and IDEs tried, if the docs are to name any |
| L3 | On 2026-12-02 the project owner followed the README on a fresh clone (Windows, Python 3.13) and read the docs. Startup, both endpoints, the broken-config message, the localhost-only bind and the full test run (1050 passed, 3 skipped, about 10 minutes) all worked. It found four gaps, fixed in #11: Ctrl+C printed a traceback, the README lacked the Windows `curl.exe` note and the bind check, and it did not say the tests need `openssl`. Still open: `check` errors have no line number or did-you-mean hint. The owner reported no problems with the docs. Before that, a fresh AI agent did a similar read from a wheel. **Neither run was independent: the owner follows the project closely, and was on the same machine type** | One person who has not followed the project, on their own machine |
| L4 | `sanvaya 0.1.0a1` was published to PyPI on 2026-12-03 by trusted publishing, from the tag `v0.1.0a1`, with no token stored anywhere. A person approved the `pypi` environment. The first attempt failed at Sigstore's Rekor log with a 502, before any upload, and a re-run succeeded. The `verify` job installed it from PyPI in a clean environment. The tag is unsigned (no signing key was set up) | Nothing for L4. A signed tag next time, if a signing key is set up. `0.1.0a2` to `0.1.0a6` were published the same way on 2026-12-03 and 2026-12-04 (tags `v0.1.0a2` to `v0.1.0a6`, also unsigned; `0.1.0a3` carries the fourth review's fixes, `0.1.0a4` the read time limits, `0.1.0a5` the connection cap and the key-in-answer check, and `0.1.0a6` the limits for each client) with the fixes from the second review; all three jobs passed, and PyPI's simple index and its `0.1.0a2` page listed it. Its main JSON page was briefly cached and still showed only `0.1.0a1` |
| L5 | `SECURITY.md`. **Private vulnerability reporting was turned on and its advisory form was opened by the project owner on 2026-12-03.** Four AI reviews, none independent: on 2026-12-02 one fresh agent (four problems, fixed); on 2026-12-03 five fresh agents directed by Claude on the owner's instruction, covering provider keys, access and exposure, the Anthropic and Gemini translation, Passports and agent runs, and hands-on attacks on a running server. Their findings were reproduced and fixed with tests in three pull requests, and are listed in `docs/THREAT_MODEL.md` under Reviews. The fourth review, later on 2026-12-03, was one fresh agent briefed as an outside reviewer and limited to key handling and the exposure approval. It found no way past the approval, and gaps in what the approval covered, which are fixed with tests. The owner says they read part of the code (Part B of the review steps); which files was not recorded. **None of this is a review by someone other than the author** | A person other than the author reading at least the key handling and the exposure approval, and approving and resuming a run with a live model; the remaining gaps listed in the threat model (no limit for each client, same-user approval forgery; the read timeout, connection cap, key-in-answer check and the other small fixes were made after the fourth review and are unreviewed) are known and not fixed |
| L6 | README, release notes and `docs/LIVE_TESTS.md` say alpha and list what is untested, unsupported or planned | A check of the README and notes again just before release |

**Owner's decision, 2026-12-03: L1 and L5 are closed for the alpha line.** The project owner said to mark them done. They were **closed by that decision and not by meeting the criteria above**, and the reasons for each are kept here so that nobody reads "done" as more than it is:

- **L1:** the criteria ask that every provider the docs call supported has passed live tests. OpenAI itself has not (it needs a paid key), and a live approve-and-resume at a terminal has not been tried. The docs still say both, and the README banner still says OpenAI is untested.
- **L5:** the criteria ask for a review by someone other than the author. None has been done. Four AI reviews were. The docs still say that nobody other than the author has reviewed the code, and [docs/REVIEW_BRIEF.md](docs/REVIEW_BRIEF.md) stays ready for any outside reviewer.
- **Clean-up:** the Gemini and Anthropic test keys were deleted or revoked, and the files that held them were removed, by the owner (checked 2026-12-03).

No public claim changes with this decision: [docs/STATUS.md](docs/STATUS.md) still lists what cannot be said.

**L1 note (2026-12-02).** Anthropic passed 14 live checks with Claude Haiku 5.5 and Sonnet 5.5, with
the script `tests/live/anthropic_live.py`. They are recorded in [docs/LIVE_TESTS.md](docs/LIVE_TESTS.md),
with what was not tried. **L1 is still open:** OpenAI, OpenAI-compatible servers and Gemini are
untested, and so are rate limits, retries and fallback, and a failing stream against a live service.

The threat model starts in M1 and is updated in every milestone that adds an attack surface.
