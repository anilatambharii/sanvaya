# Changelog

Sanvaya is alpha. Changes can break between 0.x releases.

## 0.1.0a1 (pre-release; not released until the tag is pushed)

Nothing has been released yet. This is the first pre-release. It is not tagged, and the package is not on PyPI, until a person pushes the tag and approves the upload.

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
