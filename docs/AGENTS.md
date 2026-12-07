# Agent runs

An agent run is a task that a model works on in steps, with tools, until it is done, stops at a
limit, or needs a person. Sanvaya runs agents with Keelgate's loop. A caller names a configured
agent and a goal. Everything else, the tools, the rules, the limits and who decides, comes from
your settings.

**Alpha. Tried live with Claude Haiku 5.5 and Sonnet 5.5 (2026-12-02) and with Gemini
`gemini-3.5-flash-lite` (2026-12-03)**: with each, two runs, one that finished and one that
stopped for an approval. No other model has been tried, and an agent run was not tried with a
small local model. The approval and resume steps have been tried only with a simulated model. See [live tests](LIVE_TESTS.md).

**Paper and simulation only.** Keelgate's tool gate refuses any other execution mode, and Sanvaya
does not change that. The mode is a label that trusted code sets. It does not sandbox a tool: a tool
is Python code, and it does what its code does. Only tools that run through the gate are governed.
Sanvaya cannot see what a tool really changes. Do not give an agent a tool that changes a real
system.

## What is built, and what is not

Built: one agent loop (plan, act, observe, verify) with token, dollar, time and step limits;
tools declared with their side effects; a policy in Rego that allows, refuses or asks a person;
approval by a person at a terminal, then resume; model calls through your routes, with their
retries, fallback and budgets; one trace for a whole run; an [Agent Passport](PASSPORT.md) for each
start or resume; replay.

**Planned, not built:** budgets for an agent as such (agent runs count against the budgets of the
key, team and route); runs in the background and streamed events; specialist agents and agents
that start others; managed memory; guardrail checks of requests and answers; approval over HTTP or
by signed approval; real execution.

## A run, step by step

1. `POST /v1/agent-runs` with an agent and a goal. The call waits until the run stops.
2. Sanvaya saves a Passport marked `incomplete`. If it cannot, nothing runs.
3. The loop asks the model what to do. The model proposes tool calls. **A proposal is only a
   proposal.** Each one goes to Keelgate's tool gate, which checks the grant, the capability, the
   arguments, the policy and, if the policy asks, an approval. Tool output is outside text. It
   reaches the model fenced and labelled untrusted.
4. After every step the loop saves a checkpoint, so a run can continue from where it stopped.
5. The run ends when the goal is reached, a limit is reached, or an action needs a person.

A run that stops for a reason other than success can be resumed: `POST /v1/agent-runs/{id}/resume`.

## Settings

```yaml
store:
  sqlite_path: ~/.sanvaya/sanvaya.db   # agent runs need a store
  # agents_path: ~/.sanvaya/sanvaya.db.agents

client_keys:
  - name: support-app
    team: support
    secret: {env: SUPPORT_APP_KEY}
    agents: [refunds]        # none unless listed

agents:
  - name: refunds
    route: assistant
    tools: ./tools.py:build_tools
    capabilities: [orders:read, refunds:paper_issue]
    policy:
      pack: ./policy
      query: data.sanvaya_example.refunds.decision
      limits: {auto_refund_limit: 50, max_refund: 500}
    stop: {max_iterations: 6, max_tokens: 20000}
```

| Setting | Default | Meaning |
|---|---|---|
| `name` | required | What a caller asks for |
| `route` | required | The [route](CONFIG.md#routes) that answers the agent's model calls |
| `tools` | required | `file.py:name` or `package.module:name`: a function that returns a Keelgate `ToolRegistry`. A path is read from the folder of the configuration file |
| `capabilities` | required | What the agent may be granted, as `resource:action`. A tool that needs another capability is a start-up error |
| `policy.pack` | Keelgate's `finance_basic` | A folder of `.rego` files. Without one, Keelgate's pack is used, which refuses any action that changes things and that it does not know |
| `policy.query` | `data.keelgate.finance_basic.decision` | The rule that decides. A different query needs a `pack` |
| `policy.limits` | none | Facts for the policy, such as limits. They come from here and never from the model |
| `stop.max_iterations` | `10` | Planning steps |
| `stop.max_tokens`, `max_dollars`, `timeout_seconds` | none | Limits for a run. The timeout counts active time, not time spent waiting for a person |
| `stop.max_verifier_rejections` | `3` | |
| `grant.ttl_seconds` | `3600` | How long the authority of one start or resume lasts |
| `grant.max_cost` | `100` | The most that the tools of a whole run may cost, in the cost units your tools declare. It is not money. Each start or resume gets what the earlier ones left |
| `approval_ttl_seconds` | `86400` | How long a person has to decide. After that the request counts as refused |
| `verifier_route` | none | A route whose model checks the answer. See `verifier_runs` |
| `verifier_runs` | `every_step` | `every_step` asks the verifier after each step, which is another model call each time. `final_answer` asks only when the model has proposed an answer. A step with no answer is let through without a call, and the Passport lists it as `ACCEPT (not checked)`. Needs a `verifier_route` |
| `context_sources` | none | Functions that return extra context for the model. See [context](#what-the-model-is-given) |
| `planner_max_tokens` | `1024` | The answer size asked of the model for each step |

`client_keys[].agents` names the agents a key may run. **A key with no list may run none.** This is
the reverse of `routes`, because a tool can change things. **A key's `routes` limit its agents too:**
a key may run an agent only if it may also use the agent's `route` and `verifier_route`. Otherwise
the agent looks as if it does not exist. A server with no client keys, which
only listens on this machine, lets any local program run any agent. Agent runs of such a server
belong to a team named `no-team`, so `no-team` cannot be a team name.

### Your code runs with your permissions

Loading `tools` and `context_sources` runs Python that you wrote. `sanvaya check` loads them, and
so does `sanvaya up`. A caller can never name code. Treat the configuration file like code.

## Calling the API

All of these need the key of a team that may run the agent. Runs belong to the team of the key. A
run of another team looks like one that does not exist.

```bash
curl http://127.0.0.1:8080/v1/agent-runs -H "Content-Type: application/json" \
  -d '{"agent": "refunds", "goal": "Refund order A-1002 for what the customer is owed."}'
```

The body may have `agent`, `goal` (1 to 20,000 characters) and `as_of` (a date and time with a
time zone, default: now). Nothing else is read. **A goal that holds a key is refused,** because a
run's files keep the goal as it is.

```json
{
  "id": "<the run id>",
  "object": "agent_run",
  "agent": "refunds",
  "status": "paused",
  "stop_reason": "approval_pending",
  "resumable": true,
  "final_answer": null,
  "iteration": 2,
  "revision": 1,
  "trace_id": "<the trace id>",
  "approval": {"id": "<the approval id>", "tool": "issue_refund", "tier": "ONE_CLICK",
               "status": "PENDING", "expires_at": "2026-12-02T01:21:13+00:00"}
}
```

| Request | Meaning |
|---|---|
| `POST /v1/agent-runs` | Start a run |
| `GET /v1/agent-runs/{id}` | Where it is. While it is being worked on, `status` is `running` |
| `POST /v1/agent-runs/{id}/resume` | Continue a run that stopped. Send `{}` |
| `GET /v1/agent-runs/{id}/passport` | The newest revision of its Passport |

`status` is `completed`, `paused` (it stopped and can go on: it waits for a person, or reached a
limit), `failed`, `running` or `interrupted` (the server stopped in the middle of it; it can be
resumed).

| Status | `error.code` | Meaning |
|---|---|---|
| 400 | `invalid_request` | The body does not fit |
| 404 | `agent_not_found` | No such agent, or this key may not run it |
| 404 | `run_not_found` | No such run for this team |
| 409 | `run_busy` | The run is being worked on now |
| 409 | `run_finished` | The run ended and cannot be resumed |
| 503 | `store_unavailable` | The Passport could not be started, so nothing was done |

A caller that goes away does not stop the run. It goes on to its next stop, and its Passport is
completed. Ask for it later with `GET`.

## Approvals

When the policy answers "ask a person", the action is parked and the run stops with
`approval_pending`. **There is no way to approve over HTTP.** The caller of the API is who the
agent acts for. If it could approve, an approval would mean nothing. A person does it at a
terminal on the machine, with access to the files:

```bash
sanvaya approvals list --team support --config sanvaya.yaml
sanvaya approvals show <approval-id> --team support --config sanvaya.yaml
sanvaya approvals approve <approval-id> --team support --config sanvaya.yaml   # asks you
sanvaya approvals reject  <approval-id> --team support --config sanvaya.yaml
```

`--team` is needed when the server has client keys. `show` prints what the agent asked for, its
arguments and its reason, with control characters removed, so that text from a model cannot drive
your terminal. `approve` and `reject` ask for your name and for the approval id, and need an
interactive terminal. No flag, variable or setting answers for you. A request that needs a
**signoff** also asks for a code that `show` prints, so that approving is not a blind click.

**Sanvaya does not know who is typing.** The name is whatever you enter. The name of the operating
system user is recorded beside it. Anyone who can run commands as you, or who can write the
approval file, can decide. Signed approvals are planned.

An approval is for one action with exactly these arguments, and can be used once. After it is
given, resume the run. If the request expires or is rejected, the loop closes the action as
refused, and the model is told so. Sanvaya writes each such action to the audit chain as
`agent.action.closed`, with the run, the action, the tool, the approval and the decision. It is
written only for an action that the loop's saved state shows it closed, and once. If a failure
leaves it out, the next start or resume of the run writes it. The tool
gate is not called for it, so its own records and spans show nothing.

## When the outcome of an action is not known

If a tool that changes something fails or times out, nobody can tell whether the change happened.
The loop then stops the run with `outcome_unknown`. It never retries the action by itself. Find out
in the system that the tool changes, then say so, at a terminal on the machine:

```bash
sanvaya reconcile list --team support --config sanvaya.yaml
sanvaya reconcile settle <run-id> <action-id> --team support --config sanvaya.yaml   # asks you
```

`settle` shows the tool and its arguments with control characters removed, and asks for your name,
whether the action happened (`yes` or `no`) and the action id. It needs an interactive terminal. No
flag, variable or setting answers for you, and there is no way to do it over HTTP. Sanvaya does not
know who is typing. Keelgate writes the decision to the audit chain as `loop.reconciled`, with the
name you enter, and Sanvaya adds `agent.action.settled`, with that name and the operating system
user. Before you type the action id it repeats your answer. If the run changes while you answer,
for example because the server resumed it, nothing is settled and you can look again. It loads no
tool code and runs nothing.
The action is never run again, whichever answer you give. Then resume the run. If the action has to
be tried afresh, the agent plans a new one with a new id.

## What the model is given

Each step the loop builds a prompt: a fixed instruction, your goal, and, as outside text, what the
tools returned and what `context_sources` supply. Every outside item has an origin and a date.
**An item dated after `as_of` is left out** and noted in the audit log, so a run as of an earlier
date does not see later facts. `as_of` decides only what the model is shown. **The policy always
sees the server's clock,** so a caller cannot use `as_of` to step around a rule about the date.

## Budgets and limits

The model calls of a run go through your route, so the budgets of the key, the team and the route
count them, and a hard budget stops a run with the detail `budget_exceeded`. Resume it after the
budget has room. `stop` limits apply to one run. `grant.max_cost` is the limit on the cost of tool
calls for the whole run. Each start or resume gets a grant for what the earlier ones left, and the
Passport shows `max_cost` (this grant), `run_max_cost` and `spent_before`. When nothing is left, a
tool that costs something is refused. A tool that costs nothing still runs.

## One trace

A run is one trace, from its start through every resume, with a span for each step, each model
call and attempt, and each tool call. Spans hold names, counts and outcomes, never the goal,
answers, tool arguments or tool results. Send traces to your collector with
[`telemetry`](CONFIG.md#telemetry).

## The Passport of a run

Each start or resume writes one revision, `kind: agent_run`. A revision says what happened in that
start or resume: its model calls, tool calls, policy decisions and approvals. What the run knew
and how far it got are as of its end. See [Agent Passport](PASSPORT.md#agent-runs).

```bash
sanvaya passport list --config sanvaya.yaml
sanvaya passport show <run-id> --revision 1 --config sanvaya.yaml
sanvaya passport verify <run-id> --revision 2 --config sanvaya.yaml
sanvaya passport replay <run-id> --config sanvaya.yaml
```

**What replay shows.** It runs the recorded plans, verdicts and tool results through a fresh
loop. It asks no model, runs no tool and checks no policy. It shows that the loop gives the same
result again from what was recorded. It does **not** show that a model would answer the same, or
that today's policy would decide the same.

## What is kept, and where

Besides the database, a run keeps files in `store.agents_path` (default
`<sqlite_path>.agents`): checkpoints, approvals, tool results and tool costs. The audit log is
shared with the Passports. **These files hold what the model and the tools said, unredacted**:
goals, tool arguments, tool output and the model's reasons. Keep them outside any Git repository
and on a disk that only you can read. On Linux and macOS Sanvaya creates them readable by their
owner only. Sanvaya does not delete them. Keelgate cuts a tool's output to 16,000 characters in a
checkpoint, and the Passport marks that with `truncated`.

## Try the example

[examples/agents/refunds](../examples/agents/refunds/README.md) is a small agent with a tool that
looks up an order and a tool that issues a refund, and a policy that lets small refunds go ahead,
asks a person about larger ones and refuses the largest. It adds up what an order has already been refunded, so that many small refunds cannot get around the limits. Its tools touch nothing real.

## Limits

- **Only Claude models have been tried live.** Tool calling on other providers is the part most
  likely to differ. The question to the model asks for `max_tokens`. Some newer OpenAI models want
  `max_completion_tokens` instead, which is not handled.
- A run ends when its call ends. Long runs hold a connection open. Background runs are planned.
- One server process only. Run state and approvals are files on one machine.
- A tool whose result is unknown after a crash waits for a person, who settles it with
  `sanvaya reconcile settle`.
- A tool gets only its validated arguments. It is not told the team or the key. If your tools hold
  data for more than one team, they must keep it apart themselves.
- A policy judges one call at a time unless you give it more. Any limit that is meant to cover a
  run or an order, not one call, needs the running total in the facts that the tool gives the
  policy, as the refunds example does.
- The policy is only as good as the Rego you write. An empty `limits` makes the example refuse
  every refund, which is the point.
- The checks of a grant, a policy and an approval cover tools that run through the gate. Nothing
  covers code that an agent's tool starts on its own.
