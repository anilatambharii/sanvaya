# Changelog

Sanvaya is alpha. Changes can break between 0.x releases.

## Unreleased

Fixes from an independent review of the agent-run changes in `0.1.0a1`:

- An `agent.action.closed` audit record is written only for an action that the loop's saved
  checkpoints show it closed after a rejection or expiry, and once. Before, it was decided from
  the approval's status after the run, so it could be written for an action that was still
  waiting, or twice, and was lost if the resume failed. One that a failure leaves out is now
  written by the next start or resume.
- `sanvaya reconcile settle` adds an `agent.action.settled` audit record with the typed name and
  the operating system user, which Keelgate's `loop.reconciled` record does not hold. It repeats
  the answer before asking for the action id, and settles nothing if the run changed meanwhile.
- A step that `verifier_runs: final_answer` let through unchecked is shown in the Passport as
  `ACCEPT (not checked)`, so it no longer looks like a real check.
- A resume whose earlier Passport cannot be read is refused with `run_record_unreadable`, and
  nothing runs.

## 0.1.0a7 - 2026-12-04 (pre-release)

Published to PyPI on 2026-12-04 by trusted publishing from the tag `v0.1.0a7` (unsigned).

Upgrading: nothing in an exposure approval changed, so an approval made with `0.1.0a6` still holds.

- **`sanvaya models check`** asks each provider for its list of models and names the models in
  your configuration that are not in it, so that a withdrawn or mistyped model is found before a
  request fails. It contacts the providers and sends each its key, so it is separate from `check`.
  Tested only against simulated providers; not tried live.

## 0.1.0a6 - 2026-12-04 (pre-release)

Published to PyPI on 2026-12-04 by trusted publishing from the tag `v0.1.0a6` (unsigned).

Upgrading: an exposure approval made with `0.1.0a5` is refused as not valid, because the new
settings are part of what it covers. Run `sanvaya expose approve` again.

- **Limits for each client.** `server.max_connections_per_address` (default 100; not applied in
  `proxy` mode) stops one address using up the connection cap. `client_keys[].max_concurrent_requests`
  (unset by default) caps one key's running requests, with a `429` beyond it.
  `server.write_timeout_seconds` (default 60) disconnects a client that stops reading its answer.
  Not limited: many addresses together, a slow but steady reader, and the rate of requests.

## 0.1.0a5 - 2026-12-03 (pre-release)

Published to PyPI on 2026-12-03 by trusted publishing from the tag `v0.1.0a5` (unsigned).

Upgrading: an exposure approval made with `0.1.0a4` is refused as not valid, because the new
`max_connections` setting is part of what it covers. Run `sanvaya expose approve` again.

- **Open connections are capped** by `server.max_connections` (default 1000). One more gets a
  `503` and is closed. The cap is shared by all clients.
- **A provider answer, or a stream event, that holds the provider key is dropped**, not passed on,
  in the exact form and four encodings. A long error message is cut before it is searched.
- **Revoking** records the approval's id even if the file would be refused when read. On Linux and
  macOS, an approval file or folder owned by another user is refused.

## 0.1.0a4 - 2026-12-03 (pre-release)

Published to PyPI on 2026-12-03 by trusted publishing from the tag `v0.1.0a4` (unsigned).

Upgrading: an exposure approval made with `0.1.0a3` is refused as not valid, because the new
settings below are part of what it covers. Run `sanvaya expose approve` again.

- **A request that arrives too slowly is cut off with a `408`.** The request line and headers must
  arrive within `server.header_timeout_seconds` (default 20), and the body within
  `server.body_timeout_seconds` (default 120). This applies before any key is checked. Before this,
  a client that sent half a request could hold a connection open for ever. Not limited: the number
  of connections, and a client that does not read its response. See
  [the threat model](docs/THREAT_MODEL.md), T12.

## 0.1.0a3 - 2026-12-03 (pre-release)

Published to PyPI on 2026-12-03 by trusted publishing from the tag `v0.1.0a3` (unsigned).

Changes since `0.1.0a2`, from a fourth AI review (one fresh agent as an outside reviewer; **still not
a review by someone other than the author**) and from live tests.

Upgrading: an exposure approval made with `0.1.0a2` is refused as not valid. Run
`sanvaya expose approve` again.

- An exposure approval now also covers the `store`, `prices`, `budgets`, `passports` and
  `telemetry` settings, the secrets file name, and where each client key's secret is read from.
  Before, removing a hard budget or zeroing a price left an approval valid.
- The approve prompt shows control characters in route and agent names as `\xNN`, and warns about
  `builtin` and `proxy` modes.
- Documentation: `docs/CONFIG.md` now says what an approval covers, and that approvals also go into
  the audit chain when a store is set.
- Live tests, with scripts under `tests/live/`: Gemini (14 of 14 checks, free-tier key) and a local
  Ollama server through `openai_compatible` (8 of 8). See [live tests](docs/LIVE_TESTS.md). OpenAI
  itself is not live-tested.

## 0.1.0a2 - 2026-12-03 (pre-release)

Published to PyPI on 2026-12-03 by trusted publishing from the tag `v0.1.0a2` (unsigned).

Fixes from a second review by five AI agents, and from a clean-environment run by the project
owner. **This is still not a review by someone other than the author**, and only Anthropic has been
tried against a live provider. See [the threat model](docs/THREAT_MODEL.md) for what was found, what
was fixed and what is not.

Upgrading: an exposure approval made with `0.1.0a1` is refused as not valid. Run
`sanvaya expose approve` again.

Security and correctness:

- A provider's `Retry-After` is passed to the client only if it is a number of seconds or a date.
- A number such as `1e999` in a request gets a 400 and no spend, not a 500 that was charged as a call.
- `max_tokens`, `max_completion_tokens` and `n` must be whole numbers. A float or string was
  forwarded, but counted by the budget hold as the default.
- `check` refuses a `base_url` with spaces, control characters or a `..` segment.
- A client that leaves mid-request is not logged as a server error, and a path with a trailing
  slash is no longer redirected to the `Host` header.
- `passport verify` checks the team, route, start time and stop reason against the sealed record,
  and a hostile stored record no longer crashes `show` or `verify`. `passport replay` compares each
  tool call's argument hash and the answer hash with the Passport.
- The refunds example policy adds up an order's refunds, so many small refunds cannot get around
  its limits.

Also in this version:

- An exposure approval now also covers each provider, each route, the request size limit and every
  setting of an agent (its tools, policy, grant, limits and context sources), and the approval
  prompt lists agents and what is covered. An approval made before this change is refused as not
  valid, so approve again. A revoked approval cannot be put back from a copy of its file.
- `sanvaya check` now gives the line of a bad key and, for a misspelt key, a suggestion such as
  `did you mean 'routes'?`. No value from the file is shown.
- Provider error text hides the provider key when it is URL-encoded, JSON-escaped or in base64,
  and hides any run of 12 or more of its characters (T17).
- `sanvaya up` stops quietly on Ctrl+C.

## 0.1.0a1 - 2026-12-03 (pre-release)

This is the first pre-release, published to PyPI by trusted publishing. It is alpha: only Anthropic was tried against a live provider, and no independent person has reviewed the code. The tag is unsigned.

Built so far, each in its own pull request. On 2026-12-02 chat, streaming, tool use and agent runs
were tried live against Anthropic, and nothing else. See [live tests](docs/LIVE_TESTS.md).

- **M1:** project skeleton, configuration (`sanvaya check`), a local-only server, HTTPS, client
  keys and exposure approval typed in a terminal.
- **M2:** chat completions and embeddings for OpenAI, OpenAI-compatible servers, Anthropic and
  Gemini.
- **M3:** model aliases with ordered fallback, retries and time limits.
- **M4:** spend records, budgets and an opt-in exact-match cache, in SQLite.
- **M5:** Agent Passports for requests, a hash-chained audit log, OpenTelemetry traces, and
  redaction of keys and personal data in records and traces.
- **M6:** agent runs through Keelgate's loop and tool gate, approval by a person at a terminal, and
  a Passport for each start or resume that can be replayed.
- **After M6:** a run's tool cost limit covers the whole run, rejections and expiries reach the
  audit chain, `sanvaya reconcile` lets a person settle an action of unknown outcome at a
  terminal, and `verifier_runs` limits a model verifier to a proposed answer.
- **M7:** the security policy, architecture notes and release workflow.

The README lists what is planned and not built. `v0.1.0` has not been announced.
