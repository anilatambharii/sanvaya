# Threat model

**Status: incomplete.** It covers what is built through milestone M6. It is updated whenever a
milestone adds a way to attack Sanvaya. It has **not** had an independent review.

## What is built

Configuration loading, secret resolution, client authentication, TLS for incoming connections,
exposure approval, `GET /healthz`, `GET /v1/models`, chat completions and embeddings for
OpenAI, OpenAI-compatible, Anthropic and Gemini providers, spend records, budgets, an exact
cache, Agent Passports for requests with a hash-chained audit log, OpenTelemetry traces sent
to a configured collector, and **agent runs**: Keelgate's loop and tool gate, run through the same
routes and budgets, with approval by a person at a terminal. On disk, Sanvaya stores exposure approvals and their log. With a `store`, it also keeps a
SQLite file with spend records, budget totals and, for routes with a cache, **answers as they
are**. The same file holds a Passport for each request, with a redacted copy of the request
unless `hash_only` is set. It does not log prompts or answers. For Claude and Gemini routes it keeps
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
| Agent Passports | They hold copies of requests, and are the record of what happened |
| Audit log | It is what shows that a Passport or an approval record was not edited |
| Traces and collector token | Traces show who used which model and when. The token lets someone write to the collector |

| Agent state files | They hold goals, tool arguments, tool results and approval requests, unredacted |
| Agent tools and policy | They decide what an agent can do. They are code and rules written by the operator |

## Who we trust

- **Trusted:** the operator, anyone who can change `sanvaya.yaml`, the secrets file or the
  environment, the host and its administrators, a reverse proxy in `proxy` mode, and **every
  program that runs as the same user**, because it could write an exposure approval.
- **Not trusted:** the network, anyone without a valid client key, and web pages.
- **Trusted:** the trace collector the operator configures, and whoever can read it.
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
| T4 | Client keys are guessed or timed | At least 32 characters, compared as SHA-256 digests in constant time. Their values are also held in memory, only to remove them from what is written down or sent | Length does not prove randomness. No rate limit or lockout |
| T5 | A client key is stolen | A key can be limited to some routes | No expiry. Removing a key needs a restart |
| T6 | A client is given a provider key | Start-up refuses a client key equal to a configured provider key | Other secrets reused as client keys are not detected |
| T7 | Secrets leak through errors or output | The file holds references only. Errors do not repeat file contents or values. Secrets are hidden when printed in code. Tests plant fake secrets and look for them | An environment variable name or a settings key you type can appear in an error. A secret typed in either place could be shown |
| T8 | Secrets leak through logs | The HTTP access log is off | Error logs from libraries are not filtered |
| T9 | Secret or key files are committed or shared | Files inside a Git repository are refused. On Linux and macOS, `check` warns if others can read them | Only a `.git` folder or file above the path is detected. Windows permissions are not checked |
| T10 | Provider traffic is read, changed or redirected | `https://` is required unless the host is loopback, with one explicit exception for self-hosted servers. Certificates are always verified, redirects are not followed, and proxy variables and netrc are ignored. Tests cover an untrusted certificate and a redirect | Tested against simulated providers only |
| T11 | Forged proxy headers | Forwarded headers are ignored | The server does not record real client addresses behind a proxy |
| T12 | Denial of service | Request bodies are limited, read only after the client key is checked. One streamed event from a provider is limited to 10 MiB. A client that leaves a stream closes the provider's connection | No rate, connection or concurrency limits. Slow requests from clients are not cut off. A non-streamed provider answer has no size limit. A stream can run as long as data keeps arriving |
| T13 | A bad or altered dependency | Versions and hashes are locked in `uv.lock`; CI installs from the lock | Dependencies are not independently audited. Release SBOM is planned |
| T14 | A configuration change opens the server to others without anyone deciding to | Any non-loopback host, and `proxy` mode, need an approval tied to what becomes reachable, with an expiry of at most 90 days. A running server stops when it expires or is revoked | Changes to provider settings, route targets or client key values do not need a new approval. A key's agents and each agent's route and capabilities are covered |
| T15 | An approval is forged or reused | It must be typed in a terminal, is kept outside Git repositories, is tied to the machine name and configuration path, and is checked for edits that break it. On Linux and macOS, a file others can change is refused | **A program running as the same user can forge it.** The file is not signed. Signed approvals are planned. Windows permissions are not checked. The log can be edited |
| T16 | The server is published by something Sanvaya cannot see | `approve` says so | Firewalls, tunnels, port forwards, proxies in front of a loopback server and container port publishing are outside its view |
| T17 | A client gets the provider key, or sends its own key to the provider | Client headers are not passed on. Errors for a refused provider key are replaced. The key is removed from other provider error messages, also when it is URL-encoded, JSON-escaped or in base64, and any run of 12 or more of its characters is hidden | A provider that returns the key in a **successful** answer is not detected. An error that changes the key in some other way, such as reversing it or splitting it with spaces, is not found. Only the exact key and those forms are searched for; tested against simulated providers |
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
| T31 | Personal or secret data is read from Passports | Configured keys are removed by exact value, and common key and personal data formats by pattern, before a copy is saved. Answers are not copied. `hash_only` copies nothing. The file rules in T26 apply | **Redaction misses things,** such as names, addresses, passwords, unfamiliar keys and encoded data. Not encrypted. Never deleted, and no erasure. A hash lets someone test a guess at a whole request. Anyone who can read the file sees every team's records |
| T32 | A Sanvaya key reaches a span, log, Passport or cache row, for example when a provider repeats it | Configured keys are removed from spans and Passports, and an answer that holds one, or text shaped like a key, is not cached. Spans and logs carry no prompts or answers, and logged error codes are Sanvaya's own. An end-to-end test plants every kind of configured key and searches spans, logs and both database files | A key that is split, encoded or altered is not found, and a provider key or header value shorter than 8 characters is not searched for. Logs written by libraries are not filtered. Provider error messages are still passed to the client, with that provider's key removed. The test uses simulated providers and covers the requests it makes |
| T33 | Someone changes the record of what happened | A finished Passport is not rewritten by Sanvaya, and its hash goes into a hash-chained audit log, checked by `passport verify`. Approval events go in the same log | **Removing the end of a chain with its records, deleting a record, or rebuilding both files is not detected.** Not signed, and no outside anchor. If the chain cannot be written, the record is saved unsealed and the failure only logged |
| T34 | Requests go unrecorded | With a store, a request is refused unless its starting record is saved. A crash leaves it `incomplete` | Without a store nothing is recorded. A record whose end cannot be saved stays `incomplete` although the client got the answer |
| T35 | Traces send data somewhere unintended, or are read or changed on the way | Nothing is sent without `telemetry`. One configured address, with `https://` unless loopback or an explicit exception. Certificates verified, redirects not followed, proxy, netrc and `OTEL_EXPORTER_*` variables ignored. A test records every connection of a running gateway | The test sees connections made through Python's sockets, not by compiled code. Other `OTEL_*` variables can add labels, change sampling or switch tracing off. Team, key, route and model names are in traces. Dropped batches are only logged |
| T36 | A client makes redaction use so much time that others wait | Only requests up to 256 KiB and 64 levels are copied, and the patterns take about linear time (Keelgate 0.3.3 or later). Redaction runs off the event loop. A test times long awkward inputs | Redaction still takes time, up to about half a second for the worst input tried on the development machine. A private key header with no end line hides everything after it. Hashing and parsing grow with the request size limit. No rate limit |
| T37 | The local trace tools are reached from another machine | Every published port in the Compose file names `127.0.0.1`, and a test fails otherwise | Neither tool asks for a password, so any local user can read traces. What Docker really exposes depends on its version and settings, which are not checked |
| T38 | A caller, or text a model reads, makes an agent do what it should not | A caller names only an agent and a goal. Tools, capabilities, policy and limits come from the settings. Every tool call goes through Keelgate's tool gate: grant, capability, argument check, policy and, where the policy asks, a person. Tool output is fenced and labelled as untrusted. Only paper and simulation modes pass. A key may run only the agents it lists, and only when it may also use their routes. The policy sees the server's clock, not a date that the caller names | **Text can still talk a model into an action that the policy allows**, such as a small refund. The policy is only as good as its rules and limits. A tool is Python code, and nothing sandboxes it. Only tools that go through the gate are governed. Tested with simulated models only |
| T39 | An agent's caller, or the agent, approves its own action | There is no HTTP route that decides an approval. Deciding needs an interactive terminal, and no flag, variable or setting answers for the person. An approval is for one action with exactly its arguments, is used once and expires. The requester cannot decide. Evidence from the model is shown with control characters removed, and a signoff needs a code | **Sanvaya does not know who is typing.** A program running as the same user, or anyone who can write the approval file, can decide. The name is typed, and the operating system user is recorded beside it. Approvals are not signed |
| T40 | One team sees, resumes or reads another team's run | Runs, approvals, checkpoints and audit records are kept by team. Another team's run looks like one that does not exist, for a read, a resume and a Passport | Anyone who can read the files sees every team. `passport` and `approvals` read the files directly |
| T41 | Secrets and personal data sit in an agent's files | A goal that holds a configured key, or text shaped like one, is refused. Passports and spans are redacted as in T31 and T32. The files are in a folder that only the owner can open, on Linux and macOS | **Checkpoints, approval requests and the audit log keep goals, tool arguments, tool results and the model's reasons as they are.** A tool result or a model that repeats a secret leaves it there. Not encrypted. Never deleted. Windows permissions are not set |
| T42 | Operator code does harm | Only the settings name code, and a caller never can. A tool that needs a capability the agent does not list stops start-up | **The configuration file is part of the trusted base.** Loading it runs its code, in this process, with this user's permissions, and so does a tool |
| T43 | A run repeats an action, runs twice at once, or loses its place | The plan is saved before any action runs. A write has an id, and a repeat is answered from the stored result. A second start or resume of a run that is being worked on is refused. A run goes on when its caller goes away. A result that is not known waits for a person | The lock is in one process, so there can be only one server. Sanvaya has no command yet to settle an unknown result. A tool without a safe id can do harm twice |
| T44 | An agent spends without limit | A run stops at its step, token, dollar and time limits. Its model calls count against the budgets of the key, team and route. A tool's cost counts against the grant | **No budget for an agent as such,** no limit on how many runs start, and a hard budget is not an exact cap (T28). The tool cost limit is for the whole run, counted from the earlier Passport revisions and the tool cost file, so it is only as good as those files (T41) |
| T45 | A person approves something they were misled about | They see the tool, the exact arguments, the policy's reasons and the model's own explanation as plain text | **The explanation is from the model and can mislead.** Sanvaya cannot check it. A person can still approve what they should not |
| T46 | A Passport of a run is wrong or missing parts | Each revision is written before work, sealed once and checked by `passport verify`. Tool calls, policy decisions and approvals are noted by wrappers that pass everything on unchanged | A rejection or expiry that the loop settles itself is noted from the saved state, and each such action is also written to the audit chain as `agent.action.closed`. A revision describes its own start or resume, not the whole run. Not signed. T33 applies |
| T47 | Someone says that an action happened, or did not, when it is not known | `reconcile settle` works only at a terminal, asks for a name, the answer and the action id, loads no operator code, and cannot run a tool. Keelgate records the decision in the audit chain | **Sanvaya does not know who is typing**, and nobody checks the answer against the real system. Anyone who can run commands as you can settle an action wrongly. A wrong answer can make a run skip a needed action or believe that it happened |

## Reviews

**2026-12-02, by a fresh AI agent that did not write the code. This is not an independent human review** and does not meet gate L5. It found four problems that it reproduced, and all four are fixed with tests: a caller's `as_of` reached the policy (T38); a key's `routes` did not limit its agents; a model-chosen tool name or call id was recorded in a Passport without redaction (T31); and an approval did not cover a key's agents (T14). It also read, without testing, that a provider event containing a lone carriage return could start a line of its own in the client's stream. That was confirmed and fixed. One more it noted, that provider error text was cleaned of the exact provider key only, was fixed on 2026-12-03 for URL, JSON and base64 forms and for partial copies of 12 or more characters (T17); other alterations are still not found. It did not review the Anthropic and Gemini translation, the Passport and reconcile commands, or Keelgate beyond how it separates tenants.

## Not covered yet

Guardrails on prompts and answers, managed memory, Postgres, and agents that start other agents.
Each is added here in the milestone that builds it.
