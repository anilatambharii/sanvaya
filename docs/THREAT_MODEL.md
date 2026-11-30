# Threat model

**Status: incomplete.** It covers what is built through milestone M1. It is updated whenever a
milestone adds a way to attack Sanvaya. It has **not** had an independent review.

## What is built

Configuration loading, secret resolution, client authentication, TLS for incoming connections,
exposure approval, `GET /healthz` and `GET /v1/models`. Sanvaya does not yet call any provider.
The only things it stores are exposure approvals and their log.

## What we protect

| Asset | Why it matters |
|---|---|
| Provider keys | They spend money and give access to a provider account |
| Client keys | They give access to this server |
| TLS private key | It lets someone pose as this server |
| Configuration file | It decides where provider keys are sent |
| Exposure approval | It decides whether others can reach the server |

Prompts, answers, budgets, caches, traces, Agent Passports and agent actions are not handled yet.

## Who we trust

- **Trusted:** the operator, anyone who can change `sanvaya.yaml`, the secrets file or the
  environment, the host and its administrators, a reverse proxy in `proxy` mode, and **every
  program that runs as the same user**, because it could write an exposure approval.
- **Not trusted:** the network, anyone without a valid client key, and web pages.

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
| T10 | Provider traffic is read or changed | `https://` is required unless the host is loopback, with one explicit exception for self-hosted servers. No setting disables certificate checks | **Not yet exercised:** provider calls are planned for M2, which must also refuse redirects and apply `ca_bundle` |
| T11 | Forged proxy headers | Forwarded headers are ignored | The server does not record real client addresses behind a proxy |
| T12 | Denial of service | None specific | No request size, connection or rate limits |
| T13 | A bad or altered dependency | Versions and hashes are locked in `uv.lock`; CI installs from the lock | Dependencies are not independently audited. Release SBOM is planned |
| T14 | A configuration change opens the server to others without anyone deciding to | Any non-loopback host, and `proxy` mode, need an approval tied to what becomes reachable, with an expiry of at most 90 days. A running server stops when it expires or is revoked | Changes to provider settings, route targets or client key values do not need a new approval |
| T15 | An approval is forged or reused | It must be typed in a terminal, is kept outside Git repositories, is tied to the machine name and configuration path, and is checked for edits that break it. On Linux and macOS, a file others can change is refused | **A program running as the same user can forge it.** The file is not signed. Signed approvals are planned. Windows permissions are not checked. The log can be edited |
| T16 | The server is published by something Sanvaya cannot see | `approve` says so | Firewalls, tunnels, port forwards, proxies in front of a loopback server and container port publishing are outside its view |

## Not covered yet

Provider calls, prompt and answer privacy, routing, budgets, caching, telemetry, Agent Passports,
the database and agent tools. Each is added here in the milestone that builds it.
