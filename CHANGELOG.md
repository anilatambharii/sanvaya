# Changelog

Sanvaya is alpha. Changes can break between 0.x releases.

## Unreleased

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

See [PLAN.md](PLAN.md) for what is planned and not built, and the launch checklist that must be met
before v0.1 is announced.
