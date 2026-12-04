# Status: what can be said about Sanvaya today

This page is for anyone who writes about Sanvaya: the website, posts, talks, a README elsewhere.
It lists what is true now and what is not, each with where to check it. Dates are 2026-12-03 unless
shown. If you change a claim, change it here first, and only claim more once the evidence is here.

## What it is

Sanvaya is an open-source (Apache-2.0) AI platform layer from Ambharii Labs. It is a server that
sits between your applications and AI providers, with your own provider keys. The
[README](../README.md) lists what it does and what is
planned.

## Release

- **Version:** `0.1.0a7`, an alpha pre-release on PyPI (`pip install --pre sanvaya`). `0.1.0a1`
  to `0.1.0a6` were published earlier, on 2026-12-03 and 2026-12-04. All seven were published from a Git tag by trusted publishing,
  with no token stored anywhere, and a person approved each upload. The tags are unsigned.
- **Alpha means:** changes can break between 0.x releases, and it is **not for production**.
- Release steps and what a failed upload looks like: [RELEASING.md](RELEASING.md).

## What has been tried

| Area | Evidence | Limits |
|---|---|---|
| Automated tests | 1174 passed, 3 skipped on 2026-12-04 (Windows, Python 3.13, in about 3 minutes); 1050 passed on a clean clone on 2026-12-02; CI runs on Linux and Windows | Almost all use **simulated** providers |
| Anthropic, live | 14 of 14 checks, Haiku 5.5 and Sonnet 5.5, 2026-12-02 | A few cents; one day |
| Gemini, live | 14 of 14 checks, `gemini-3.5-flash-lite`, free-tier key, 2026-12-03 | The first run failed on a withdrawn model, our choice; one day |
| Local Ollama through `openai_compatible`, live | 8 of 8 checks, 2026-12-03 | One server and a tiny model; no agent runs |
| OpenAI itself | **Not tried live** | |
| Real apps and IDEs | **Not tried**, none is named | The OpenAI Python SDK was tried against simulated providers |
| Approving and resuming an agent run with a live model | **Not tried** | Tested only with a simulated model |

Details and what each check showed: [LIVE_TESTS.md](LIVE_TESTS.md).

## Security

- A [threat model](THREAT_MODEL.md) lists each risk, what is done about it and what is not.
- **Four reviews so far, all by AI agents, none independent.** No person other than the author has
  reviewed the code. Do not say "audited", "reviewed" or "secure" without that qualifier.
- Private vulnerability reporting is on: see [SECURITY.md](../SECURITY.md).
- **Largest known gap:** no rate limit, and many addresses together can still fill the server. A
  client that sends a request too slowly is cut off with a `408` (20 seconds for headers, 120 for
  the body), open connections are capped (1000 in all, 100 for each address, except behind a
  proxy), a client that stops reading is dropped after 60 seconds, and a client key may cap its
  running requests. All are settable. The time limits, the connection caps and the write limit are
  tested with real sockets on loopback only; the per-key cap is tested with a fake application, not
  over a network. Put a proxy with limits in front of any server others can reach.
- A provider answer or stream event that holds the provider key, as it is or URL-encoded, JSON-escaped
  or in base64, is dropped with the error `upstream_leaked_key`. A key altered in other ways (reversed,
  split, hexadecimal) is passed on. Tested against simulated providers only. See
  [the threat model](THREAT_MODEL.md), T17.
- The missing read timeout was rated Medium by the fourth AI review and was fixed afterwards, by the
  author, with real-socket tests on loopback. The gap had already been listed as open in the third
  review. See [the threat model](THREAT_MODEL.md), T12.
- Nothing listens beyond the local machine unless a person approves it at a terminal. That approval
  is a file; a program running as the same user could forge it (signed approvals are planned).

## Say, and do not say

| You can say | You cannot say yet |
|---|---|
| Open source, Apache-2.0, alpha | "Production ready", "enterprise ready" |
| Works with your own provider keys; keys come from environment variables or a file outside the repository | That it is "secure" or "audited" |
| Tried live against Anthropic, Gemini and a local Ollama server | That it works with OpenAI, or with any named app or IDE |
| Agent Passports record what an agent did, and `passport verify` checks them | That a Passport proves who acted: the seal is an unkeyed hash chain, not a signature |
| Exposure beyond the local machine needs a person's approval | That the approval cannot be forged by a program running as the same user |
| Never marks up tokens; prices are what you configure | Any claim to be first or unique, or any benchmark: none has been measured |

## What is planned, not built

See the Planned list in the [README](../README.md) and the "planned" markers in
[CONFIG.md](CONFIG.md): Postgres, a semantic cache, signed approvals, guardrails, and agents that
start other agents.
