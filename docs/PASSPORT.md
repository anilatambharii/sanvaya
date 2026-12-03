# Agent Passport

An Agent Passport is one record of one request or agent run. It is built to answer four
questions: **What was it allowed to do? What did it know? Why did it stop? Can it be replayed?**

**Built today:** Passports for chat and embeddings requests (`kind: request`) and for
[agent runs](AGENTS.md) (`kind: agent_run`, see [below](#agent-runs)). The format is version `0`.
It can still change before v0.1 is released. Its shape is in
[a JSON Schema](../schemas/agent_passport.v0.json).

## When one is written

With a [`store`](CONFIG.md#store) set, Sanvaya writes a Passport for every request it accepts:
one with a valid client key (if keys are set), a valid body and a route that key may use. That
includes cache hits, budget refusals, provider errors and cancelled requests. A request refused
before that point gets no Passport. Without a store there are no Passports.

The answer carries the run id in `x-sanvaya-run-id`, on errors too.

1. **Before any work,** Sanvaya saves a record marked `incomplete`. **If it cannot, the request is
   refused** with 503 `store_unavailable`, and no provider is called.
2. When the request ends, the record is completed **once** and never changed again by Sanvaya.
3. Its hash is added to the [audit chain](#checking-a-passport).

If the server stops without warning, the record stays `incomplete`. If saving the end of the
record fails, you still get the provider's answer, the record stays `incomplete` and the server
logs it.

## What is in it

| Section | Content for a request |
|---|---|
| `header` | Run id, kind, team, client key **name**, times, status (`incomplete`, `completed`, `failed`, or `paused` for an agent run that can go on), revision and where the audit chain holds its hash |
| `allowed` | Route, targets in order, retry and time limits, cache setting, the budgets that applied and the [exposure approval](CONFIG.md#exposure-approval), if one was in force |
| `knew` | Each call that reached for a model: its role (`request`), attempt, provider, model and a hash of the messages (or embedding input) **as your application sent them** |
| `stopped` | Stop reason and error code, finish reasons, number of attempts, tokens, cost from your prices and whether usage was reported or estimated |
| `replay` | Whether it can be replayed (**no**, for a request) and why, the trace id, the request, a hash of the answer and every attempt with its outcome and time |

A field with nothing to report holds an empty list or `"not applicable"`. It is never left out.

| `stopped.reason` | Meaning |
|---|---|
| `completed` | An answer was received. For a stream, it reached `[DONE]` |
| `cache_hit` | Answered from the cache. No provider was called |
| `budget_exceeded` | A hard budget had no room |
| `refused` | Sanvaya refused before calling a provider, for example a field the provider cannot take |
| `provider_error` | No target gave an answer |
| `stream_broken` | A stream failed after it started |
| `interrupted` | A stream ended before it was complete, usually because the client left |
| `cancelled` | The request was cancelled before an answer |
| `internal_error` | A fault in Sanvaya. Only the kind of error is kept |
| `unfinished` | The record is `incomplete` |

For a request, the fields that only an agent run fills are empty or `"not applicable"`:
`header.agent`, `allowed.grant`, `tools`, `policy` and `execution_mode`, `knew.as_of` and
`context_sources`, `stopped.iterations`, `planner`, `verifier` and `verifier_verdicts`, and
`replay.policy_decisions` and `approvals`.

Some fields are **reserved for planned features** and are always empty or `"not applicable"`,
for runs too: `header.parent_run_id`; `allowed.guardrails`; `knew.memory` and `transformations`;
and `replay.guardrail_results`. **Sanvaya has no guardrail checks, managed memory or prompt
optimisation today.**

## What is kept of your data

By default a Passport keeps **a redacted copy of each request**, and a SHA-256 hash of the
original. **Answers are never copied.** Only a hash of each answer is kept. For a stream, the hash
covers the data of every event the provider sent.

```yaml
passports:
  content: hash_only   # or: redacted (default)
```

With `hash_only`, no part of a request is copied.

Redaction removes the keys Sanvaya was given (provider keys, client keys and telemetry header
values) wherever they appear exactly as written. A value shorter than 8 characters, such as the
placeholder key `none` for a local model server, is not searched for. It also removes text that matches patterns for
common API keys, tokens and private keys, email addresses, US social security numbers, some phone
number formats, IBANs and card numbers.

**Redaction misses things.** Names, addresses, health details, passwords, unfamiliar key
formats, numbers sent as numbers, and anything encoded (such as Base64 images) get through. A key
that is split, encoded or altered is not found. **Treat the database as holding personal and
secret data.** If that is not acceptable, use `hash_only`.

A hash is not a secret-keeper. Someone with the database can test a guess: if they can guess a
whole request, the hash confirms it.

A request over 256 KiB, or nested more than 64 levels, is hashed and not copied
(`recording: not_kept`).

**Sanvaya does not delete Passports,** and has no way to erase one person's data from them. The
database grows with use.

## Reading Passports

```bash
sanvaya passport list --config sanvaya.yaml            # the newest 20; --limit changes that
sanvaya passport show <run-id> --config sanvaya.yaml
sanvaya passport verify <run-id> --config sanvaya.yaml
sanvaya passport replay <run-id> --config sanvaya.yaml  # an agent run, from its checkpoints
```

`show` and `verify` take `--revision N` for a run that was resumed. The default is the newest.

`verify` also checks the team, route, start time and stop reason that `list` shows against the
sealed record, because those columns are stored beside it. `replay` compares each tool call's
argument hash and the answer hash with the newest Passport. **The checkpoints that `replay` reads
are not sealed**, so `verify` does not cover them, and `replay` is only as good as that
comparison.

These read the files directly and need no keys. Anyone who can read the database can read every
team's Passports. A key can also read the Passport of its own team's run at `GET /v1/agent-runs/{id}/passport`.

## Agent runs

An agent run writes one revision for each start and each resume. **A revision describes that start
or resume**: its model calls, tool calls, policy decisions and approvals. What the run knew and
how far it got are as of its end. Earlier revisions are kept and never changed.

| Section | Content for an agent run |
|---|---|
| `header` | `kind: agent_run`, the agent, and `paused` when the run stopped and can go on |
| `allowed` | The route and its targets, the grant's **claims** (never its token; they include `max_cost` for this start or resume, `run_max_cost` and `spent_before`), each tool with its side effect and a hash of its input schema, the policy engine and a hash of the policy, `execution_mode: paper`, and the budgets |
| `knew` | `as_of`; each item of context with its origin, trust (`untrusted` for outside text), date and hash, as `offered` to the loop and, separately, `sent` in a prompt; each model call with its role (`planner` or `verifier`) |
| `stopped` | Keelgate's stop reason (`goal_reached`, `approval_pending`, `token_budget`, `error` and so on), a detail such as `budget_exceeded` for an `error`, steps taken, the verifier's verdicts, the model that last answered each role, and tokens and cost of this revision |
| `replay` | Whether the run can be replayed, and what a replay shows; the trace id; the goal; each tool result (a hash, a redacted copy, and `truncated` if Keelgate's checkpoint kept only part of it); a hash of the final answer; each policy decision with its reasons; each approval with who decided, when, and the tier |

`status` is `completed` when the goal was reached, `paused` when the run stopped at a limit or
waits for a person, and `failed` after an error or too many rejections by the verifier.

The goal and each tool result are copied redacted, or only hashed with `hash_only`, like a request.
**The run's checkpoints are not redacted** (see
[what is kept](AGENTS.md#what-is-kept-and-where)).

An item can be `offered` and not `sent`. The loop leaves out what is dated after `as_of` or
does not fit the context size, so the two are recorded apart.

An approval shows as `PENDING` in the revision where the run stopped for it. In the revision after
it, it shows as `CONSUMED` (approved and used) or `REJECTED`.

## Checking a Passport

Each finished Passport's hash is added to a **hash-chained audit log** (Keelgate's `AuditLog`), in
a second file. It is `<sqlite_path>.audit` unless `store.audit_path` says otherwise. There is one
chain for each team, and one named `no-team` for a server with no client keys. A run's loop
steps, tool calls and approvals are in the same chain as its Passports.

`passport verify` checks that the record fits the format, that it matches the hash in the chain
and that the team's chain holds together.

**What this proves is limited.** It finds a record or a chain entry that was edited. It does
**not** find:

- entries removed from the **end** of a chain, together with their records;
- a record that was deleted, since nothing lists what should exist;
- changes by someone who can write both files and builds a new chain.

To narrow the first gap, copy the audit file, or a chain's newest sequence number and hash, to a
place the server cannot write to. Sanvaya has no command for that today. Passports are not signed.

If the chain cannot be written when a request ends, the Passport is saved with
`header.audit: "not applicable"`, and the server logs it. `verify` reports it.
