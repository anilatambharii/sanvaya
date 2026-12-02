# Agent Passport

An Agent Passport is one record of one request or agent run. It is built to answer four
questions: **What was it allowed to do? What did it know? Why did it stop? Can it be replayed?**

**Built today:** Passports for chat and embeddings requests (`kind: request`). Passports for agent
runs are **planned**. The format is version `0`. It can still change before v0.1 is released. Its
shape is in [a JSON Schema](../schemas/agent_passport.v0.json).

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
| `header` | Run id, kind, team, client key **name**, times, status (`incomplete`, `completed` or `failed`), revision and where the audit chain holds its hash |
| `allowed` | Route, targets in order, retry and time limits, cache setting, the budgets that applied and the [exposure approval](CONFIG.md#exposure-approval), if one was in force |
| `knew` | Each call that reached for a model: attempt, provider, model and a hash of the messages (or embedding input) **as your application sent them** |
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

Some fields are **reserved for planned features** and are always empty or `"not applicable"`
today: `header.agent` and `parent_run_id`; `allowed.grant`, `tools`, `policy`,
`execution_mode` and `guardrails`; `knew.as_of`, `context_sources`, `memory` and
`transformations`; `stopped.iterations`, `planner`, `verifier` and `verifier_verdicts`; and
`replay.policy_decisions`, `approvals` and `guardrail_results`. **Sanvaya has no guardrail checks,
managed memory or prompt optimisation today.**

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
```

These read the files directly and need no keys. Anyone who can read the database can read every
team's Passports. There is no HTTP endpoint for Passports today.

## Checking a Passport

Each finished Passport's hash is added to a **hash-chained audit log** (Keelgate's `AuditLog`), in
a second file. It is `<sqlite_path>.audit` unless `store.audit_path` says otherwise. There is one
chain for each team.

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
