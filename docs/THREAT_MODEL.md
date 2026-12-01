# Threat model

**Status: incomplete.** It covers what is built through milestone M4, without Postgres. It is updated whenever a
milestone adds a way to attack Sanvaya. It has **not** had an independent review.

## What is built

Configuration loading, secret resolution, client authentication, TLS for incoming connections,
exposure approval, `GET /healthz`, `GET /v1/models`, chat completions and embeddings for
OpenAI, OpenAI-compatible, Anthropic and Gemini providers, spend records, budgets and an exact
cache. On disk, Sanvaya stores exposure approvals and their log. With a `store`, it also keeps a
SQLite file with spend records, budget totals and, for routes with a cache, **answers as they
are**. It does not log prompts or answers. For Claude and Gemini routes it keeps
each turn that asks for tools **in memory** for a while, including the model's text, its tool call
arguments and its reasoning data.

## What we protect

| Asset | Why it matters |
|---|---|
| Provider keys | They spend money and give access to a provider account |
| Client keys | They give access to this server |
| TLS private key | It lets someone pose as this server |
| Configuration file | It decides where provider keys are sent |
| Exposure approval | It decides whether others can reach the server |
| Kept tool turns | They can hold personal or secret data from a conversation |
| Cached answers | They can hold anything a model said, including personal or secret data |
| Spend records and budget totals | They decide whether a request may spend money, and show who used what |

Traces, Agent Passports and agent actions are not handled yet.

## Who we trust

- **Trusted:** the operator, anyone who can change `sanvaya.yaml`, the secrets file or the
  environment, the host and its administrators, a reverse proxy in `proxy` mode, and **every
  program that runs as the same user**, because it could write an exposure approval.
- **Not trusted:** the network, anyone without a valid client key, and web pages.
- **Partly trusted:** providers. They see prompts and answers. Sanvaya limits what a bad or
  broken one can do to it, but does not check what an answer says.

**Anyone who can edit the configuration can send provider keys to a server of their choice**, by
changing `base_url`. Review changes to it as you would review code.

## Threats

| # | Threat | Defence | What remains |
|---|---|---|---|
| T1 | Others reach an unprotected server | Beyond loopback, start-up needs a client key, a TLS mode and an approval | In `proxy` mode nothing checks that a proxy exists or that only it can reach the port |
| T2 | Traffic to the server is read or changed | Built-in TLS 1.2 or later, with no plain HTTP on the same port | Loopback traffic may be unencrypted. Certificate expiry and host names are not checked at start-up. No mutual TLS |
| T3 | A web page uses a local server that has no keys | Requests with a non-loopback `Host` or `Origin` are refused | Any local program or user can still use it. Configure client keys on shared machines |
| T4 | Client keys are guessed or timed | At least 32 characters, held as SHA-256 digests, compared in constant time | Length does not prove randomness. No rate limit or lockout |
| T5 | A client key is stolen | A key can be limited to some routes | No expiry. Removing a key needs a restart |
| T6 | A client is given a provider key | Start-up refuses a client key equal to a configured provider key | Other secrets reused as client keys are not detected |
| T7 | Secrets leak through errors or output | The file holds references only. Errors do not repeat file contents or values. Secrets are hidden when printed in code. Tests plant fake secrets and look for them | An environment variable name or a settings key you type can appear in an error. A secret typed in either place could be shown |
| T8 | Secrets leak through logs | The HTTP access log is off | Error logs from libraries are not filtered |
| T9 | Secret or key files are committed or shared | Files inside a Git repository are refused. On Linux and macOS, `check` warns if others can read them | Only a `.git` folder or file above the path is detected. Windows permissions are not checked |
| T10 | Provider traffic is read, changed or redirected | `https://` is required unless the host is loopback, with one explicit exception for self-hosted servers. Certificates are always verified, redirects are not followed, and proxy variables and netrc are ignored. Tests cover an untrusted certificate and a redirect | Tested against simulated providers only |
| T11 | Forged proxy headers | Forwarded headers are ignored | The server does not record real client addresses behind a proxy |
| T12 | Denial of service | Request bodies are limited, read only after the client key is checked. One streamed event from a provider is limited to 10 MiB. A client that leaves a stream closes the provider's connection | No rate, connection or concurrency limits. Slow requests from clients are not cut off. A non-streamed provider answer has no size limit. A stream can run as long as data keeps arriving |
| T13 | A bad or altered dependency | Versions and hashes are locked in `uv.lock`; CI installs from the lock | Dependencies are not independently audited. Release SBOM is planned |
| T14 | A configuration change opens the server to others without anyone deciding to | Any non-loopback host, and `proxy` mode, need an approval tied to what becomes reachable, with an expiry of at most 90 days. A running server stops when it expires or is revoked | Changes to provider settings, route targets or client key values do not need a new approval |
| T15 | An approval is forged or reused | It must be typed in a terminal, is kept outside Git repositories, is tied to the machine name and configuration path, and is checked for edits that break it. On Linux and macOS, a file others can change is refused | **A program running as the same user can forge it.** The file is not signed. Signed approvals are planned. Windows permissions are not checked. The log can be edited |
| T16 | The server is published by something Sanvaya cannot see | `approve` says so | Firewalls, tunnels, port forwards, proxies in front of a loopback server and container port publishing are outside its view |
| T17 | A client gets the provider key, or sends its own key to the provider | Client headers are not passed on. Errors for a refused provider key are replaced. The key is removed from other provider error messages | A provider that returns the key in a **successful** answer, or altered in an error, is not detected |
| T18 | A client uses a model it should not | A key's route list is checked, and a refused route looks like one that does not exist | For OpenAI-format providers every other field passes through, so a client can use any feature of that model, including provider-side tools that cost money or reach the web |
| T19 | A web page sends a request through someone's browser | Requests must be `application/json`, plus the key or the `Host` and `Origin` checks | |
| T20 | One team reads or uses another's kept tool turn | Kept turns are separated by team, provider and model, and found by their tool call ids. A turn is used only if the client's text and calls match it | Keys of the same team share them. With no client keys, all local users share them |
| T21 | Kept tool turns leak from memory | Sanvaya keeps them in memory and does not write them to disk or log them. They expire after their last use and each team has a size limit | Not encrypted in memory. A memory dump, swap file or debugger could expose them. Expired data stays until tool data is next stored or looked up. Memory is not securely erased |
| T22 | One team pushes out another's tool turns, or fills memory | The size limit is per team, and a team only evicts its own data | A busy team can interrupt its own conversations. Total memory grows with the number of teams. The limit counts stored content, not Python's overhead |
| T23 | A translated request means something different from what the client sent | Only a listed set of fields is accepted, and others are refused. A changed tool turn is refused rather than replaced. A configured model name is encoded so that it cannot change the address called | Tested against simulated providers only |
| T24 | A prompt reaches a provider that should not see it | Fallback goes only to targets the operator listed for that route. Embeddings and Claude or Gemini tool conversations are limited further | Sanvaya has no rule about which data may go to which provider. Anyone who can edit routes can add one |
| T25 | Retries multiply cost or load on a failing provider | Only failures that may pass are retried, at most 5 times per target, within a total time. Waits grow, are spread at random and honour `Retry-After`. No new attempt starts for a client that has gone | No circuit breaker or shared back-off between requests. Budgets limit cost only where set. Client retries multiply Sanvaya's. A timed-out call may still be billed |
| T26 | Cached answers are read from the database file | The file must be outside any Git repository and, on Linux and macOS, is created readable by its owner only. Requests are not stored; they are kept as a hash inside the cache key | **Answers are not redacted or encrypted.** Windows permissions are not set or checked. Embeddings can reveal facts about their input. Expired answers stay until another answer is saved, and deleted data may remain in the file. A hash lets someone with the file test a guess at a whole request |
| T27 | One team gets another's cached answer, or a key gets an answer for a route it may not use | Cached answers are stored and looked up by team. The key's route list is checked before the cache | Keys of one team share answers. With no client keys, all local users share them |
| T28 | Spending goes past a hard budget | Budget is checked and held in one transaction before each provider call, including retries and fallbacks. Unknown outcomes are charged the whole hold. If the budget cannot be checked, the request is refused | **Not an exact cap.** The estimate can be low, some charges are not counted, error statuses are assumed free, and a crash drops its hold. A client can choose features that cost more than their tokens. See [budgets](CONFIG.md#how-a-budget-is-checked) |
| T29 | One caller uses up a shared budget so that others are refused | Budgets can be set per key | No rate limit. A request with a very large output limit holds that much while it runs |
| T30 | Spend records or totals are changed or lost | None beyond file permissions | Anyone who can write the file can reset a budget or plant a cached answer. Records are not signed or chained. A write that fails after an answer is only logged |

## Not covered yet

Guardrails on prompts and answers, telemetry, Agent Passports, Postgres and agent tools. Each is added here in the milestone that builds it.
