# Configuration

Sanvaya reads one file, `sanvaya.yaml`. Start from [the example](../examples/sanvaya.yaml). The
file describes shape and types in [a JSON Schema](https://github.com/anilatambharii/sanvaya/blob/main/schemas/sanvaya_config.v0.json). Rules that
involve several fields are checked only by `sanvaya check`.

This page covers what is built. [Agent runs](AGENTS.md) have their own settings, under `agents`.
Unknown settings are refused.

```bash
sanvaya check --config sanvaya.yaml
sanvaya up --config sanvaya.yaml
```

`check` validates the file, finds every referenced secret and loads certificate files. It reports
all secret and file problems at once. It does not contact any provider, so it cannot show that a
provider key works. It does not check certificate expiry or host names.

## Checking model names

```bash
sanvaya models check --config sanvaya.yaml          # add --all to list every model offered
```

`models check` asks each configured provider for its list of models and says which models in your
routes are **not in that list**. **It contacts the providers and sends each one its key**, like a
request does, so it is a command you run on purpose and `check` does not do it. It exits with 1 if
any model is missing or a list could not be fetched.

What it cannot tell you: a name that is an alias (a provider may list only dated names), a model
that exists but is left out of a short list, or whether you may use a model that is listed. A
missing model may be withdrawn, mistyped or an alias. **It has been tested only against simulated
providers, not against a live one.** It asks `GET /models` for OpenAI and compatible servers (a
server without that path is reported as a failure), `GET /v1/models` for Anthropic and
`GET /v1beta/models` for Gemini, with paging of up to 20 pages.

## Secrets

The configuration file never holds a secret. It holds a reference:

- `{env: NAME}` reads an environment variable. Names use capital letters, digits and underscores.
- `{file_key: name}` reads an entry from `secrets_file`, a YAML mapping of names to values. The
  file must be outside any Git repository.

A secret must be printable ASCII without spaces at either end.

## `server`

| Setting | Default | Meaning |
|---|---|---|
| `host` | `127.0.0.1` | Address to listen on |
| `port` | `8080` | Port |
| `tls.mode` | `off` | `off`, `builtin` or `proxy` |
| `tls.cert_file`, `tls.key_file` | none | PEM files, only for `builtin` |
| `max_request_bytes` | `10485760` (10 MiB) | Largest request body, from 1 KiB to 100 MiB |
| `header_timeout_seconds` | `20` | How long a client may take to send the request line and headers, from 1 to 300. A slower client gets a `408` and is disconnected. This applies before any key is checked |
| `body_timeout_seconds` | `120` | How long a client may take to send the whole body once the headers are in, from 1 to 3600. Raise it with `max_request_bytes` if clients on slow links send large bodies |
| `max_connections` | `1000` | Connections open at once, from 1 to 100000. One more gets a `503` and is closed |
| `max_connections_per_address` | `100` | Connections open at once from one address, from 1 to 100000, so that one client cannot use up `max_connections`. Not applied in `proxy` mode, where every connection comes from the proxy: limit them there |
| `write_timeout_seconds` | `60` | How long a client may leave its output buffer full, which means it is not reading, from 1 to 3600. After that it is disconnected |
| `tool_state.ttl_seconds` | `3600` | How long [tool conversation data](#tool-use-with-claude-and-gemini) is kept after its last use, from 60 to 86400 |
| `tool_state.max_bytes_per_team` | `16777216` (16 MiB) | How much of it each team may hold, from 1 MiB to 1 GiB |

The two read timeouts do not apply to a response, to a stream being sent, or to a connection that
is idle between requests (Uvicorn closes that after 5 seconds). The address limit counts the
address of the other end of the connection, so many clients behind one network address (or one
NAT) share a limit. Addresses are not trusted from headers. A client that reads, but very slowly,
is not limited. A proxy with its own limits is still wise for any server that others can reach.
Changing these settings changes the [exposure approval](#exposure-approval).

Relative paths start from the folder that holds `sanvaya.yaml`. `~` means your home folder.

### HTTPS

Loopback means `localhost`, `127.0.0.0/8` or `::1`. Every other value, including other host names
and `0.0.0.0`, counts as reachable by others. For those, Sanvaya needs **both** a client key and
`tls.mode` set to `builtin` or `proxy`, **and** a person's [approval](#exposure-approval).
Otherwise it does not start.

**`builtin`: Sanvaya serves HTTPS.**

```yaml
server:
  host: 0.0.0.0
  port: 8443
  tls:
    mode: builtin
    cert_file: /etc/sanvaya/tls/server.pem   # the full chain
    key_file: /etc/sanvaya/tls/server.key
client_keys:
  - name: app-one
    team: platform
    secret: {env: SANVAYA_APP_ONE_KEY}
```

- It accepts TLS 1.2 or later, and does not also serve plain HTTP.
- Both files must be outside any Git repository. An encrypted key file is not supported.
- Sanvaya does not issue or renew certificates. Restart it after you replace one.
- You can use `builtin` on loopback too.

**`proxy`: a reverse proxy ends TLS.** Sanvaya speaks plain HTTP to the proxy. It cannot check
that the proxy exists. Make sure only the proxy can reach Sanvaya's port. This mode needs a client
key and an approval even on loopback, because a proxy can publish a loopback port.

**A certificate for local testing.** This makes a self-signed certificate that clients must be told
to trust. Do not use it in production. Run it in a folder outside any Git repository.

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout server.key -out server.pem \
  -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
```

In Git Bash on Windows, put `MSYS_NO_PATHCONV=1` before the command.

## Exposure approval

A configuration file alone cannot make Sanvaya reachable from beyond your machine. A person has to
approve it first. This applies to any non-loopback `host` and to `proxy` mode.

```bash
sanvaya expose approve --config sanvaya.yaml
sanvaya expose status --config sanvaya.yaml
sanvaya expose revoke --config sanvaya.yaml
```

`approve` shows what would become reachable. It asks for your name, a reason and how long the
approval lasts (such as `8h` or `30d`, at most 90 days). Then you type the listen address to
confirm. It runs only in an interactive terminal. No flag, environment variable or setting answers
the questions or skips them. A remote shell with a terminal works.

An approval covers:

- the machine name
- `host`, `port` and `tls.mode`
- the certificate file, in `builtin` mode
- each client key's name, team, the routes it may use and the agents it may run. Adding a route
  changes this for a key that may use every route
- each agent's name, route, verifier route and capabilities, and every other setting of each agent
- every provider and route setting, and the request size limit
- the `store`, `prices`, `budgets`, `passports` and `telemetry` settings, the name of the secrets
  file, and where each client key's secret is read from (the reference, not the value)

If any of these changes, run `approve` again. It does **not** cover the value of a client key (so a
key can be rotated), the code that an agent's tools run, or the text of a policy file.

A running server checks its approval about once a second. When the approval expires or is revoked,
the server refuses new requests and shuts down. Requests already in progress get up to 5 seconds.
`up` then exits with an error. `status` exits with 1 if `up` would refuse to start. `check` reports
the approval state and still succeeds without one. `revoke` works even if the configuration is
broken.

**Where it is kept.** In `.sanvaya` in your home folder, or in the folder named by
`SANVAYA_STATE_DIR`. It must be outside any Git repository. The approval belongs to the path of the
configuration file. A service must be able to read it, so approve as the same user, or point both
at the same folder. Because the machine name is covered, a new machine or a container with a new
host name needs a new approval.

**The log.** `exposure.log` in the same folder gets a line for each approval and revocation, and for
each approved server start and each stop caused by an approval ending. It is a plain file that can
be edited. When a `store` is configured, the same events are also written to the audit chain, which
cannot be edited without a break showing. Linking them to Agent Passports is **planned**.

**What an approval does not prove.** It stops accidents and unattended scripts. It is **not proof
that a person acted**. A program running as your user, including an AI agent, could imitate a
terminal or write the approval file. Signed approvals with a key that such a program cannot use are
**planned**.

**What it cannot control.** Sanvaya does not see firewalls, tunnels, port forwards, a proxy added
in front of a loopback server, or container port publishing. It cannot tell whether an address is
reachable from the internet. Other programs on your machine can reach a loopback port. Code that
imports Sanvaya and changes it is outside these checks.

With a `store`, approvals, revocations and an approved server's starts and stops are also added
to the [audit log](PASSPORT.md#checking-a-passport). An approval that cannot be added is not
granted, and an approved server that cannot add its start does not run. Revoking always works;
if it cannot be added, `revoke` says so. Passports of requests served under an approval name
it.

## `client_keys`

Keys that your applications send as `Authorization: Bearer <key>`. They are not provider keys.

| Setting | Meaning |
|---|---|
| `name` | Unique name |
| `team` | Team the key belongs to |
| `secret` | Secret reference. At least 32 characters. Use a random value, for example from `openssl rand -hex 32` |
| `routes` | Optional list of routes the key may use. Leave it out to allow all |
| `agents` | Optional list of [agents](AGENTS.md) the key may run. **Leave it out to allow none.** This is the reverse of `routes`, because an agent's tools can change things |
| `max_concurrent_requests` | Optional, from 1 to 100000: how many requests this key may have running at once. One more gets a `429` (`too_many_concurrent_requests`) with `Retry-After: 1`. A request counts until its answer, or its stream, has been sent. Unset means no limit |

With no client keys, Sanvaya listens on loopback only and does not ask for a key. It then refuses
requests that name a non-loopback host, and requests from web pages on other machines. Other users
and programs on the same machine can still use it.

## `providers`

A mapping of your own names to providers. **Only the Anthropic adapter has been tried against a
live provider,** briefly (see [live tests](LIVE_TESTS.md)). The others are tested against simulated
ones, built from each provider's documentation and, for Gemini's request shapes, its official
Python SDK.

| Setting | Meaning |
|---|---|
| `type` | `openai`, `anthropic`, `gemini` or `openai_compatible` |
| `api_key` | Secret reference. Required except for `openai_compatible` |
| `base_url` | Required for `openai_compatible`. No user name, password or query string |
| `allow_insecure_http` | Only for `openai_compatible`: permit `http://` to another machine |
| `ca_bundle` | PEM file with certificate authorities. For this provider it **replaces** the usual trusted list |
| `default_max_tokens` | Only for `anthropic`. The output limit when a request sets none. Default `16000` |
| `stream_usage` | Default `true`. Only `openai_compatible` may set `false`. See [spend records](#spend-records) |

Claude requires an output limit on every request. A higher limit allows longer answers, which can
cost more. If an answer reaches the limit, its `finish_reason` is `length`. If a model allows less
than the default, set a lower value.

The default addresses are `https://api.openai.com/v1`, `https://api.anthropic.com/v1` and
`https://generativelanguage.googleapis.com/v1beta`. Sanvaya uses Anthropic API version
`2026-10-21` and Gemini's `generateContent` API. Google now labels that API "legacy" and has a
newer Interactions API, which Sanvaya does not use.

`base_url` must use `https://` unless the host is loopback. The exception is
`allow_insecure_http: true` on one `openai_compatible` provider, for a server on a network you
trust. Prompts, answers and any key then cross that network unencrypted, and `check` says so.
There is no setting that turns off certificate checks.

**How calls are made.** Redirects are not followed. `HTTP_PROXY`, `HTTPS_PROXY` and similar
variables, netrc files and `SSL_CERT_FILE` are ignored, so Sanvaya cannot yet work through an
outbound HTTP proxy. Use `ca_bundle` for a private certificate authority. Sanvaya gives up after
10 seconds without a connection, and drops a stream that sends nothing at all for 600 seconds.
These two times are fixed. Other time limits are set [per route](#routes).

## `routes`

The model names that clients ask for. `GET /v1/models` lists them. A name is your own alias: you
can change the provider or model behind it without changing your applications.

```yaml
routes:
  - model: default
    targets:
      - provider: openai
        model: replace-with-a-model-name
```

| Setting | Default | Meaning |
|---|---|---|
| `targets` | required | Providers and models, tried in this order. Listing more than one turns on fallback |
| `retries` | `1` | Extra attempts for **each** target, from 0 to 5 |
| `timeout_seconds` | `600` | Longest one attempt may take: the whole answer, or for a stream, its first data. Up to 3600 |
| `total_timeout_seconds` | `900` | Longest all attempts and waits may take before an answer starts. Up to 7200 |
| `cache.ttl_seconds` | no cache | Turns on the [cache](#cache) for this route, from 1 second to 30 days |

```yaml
routes:
  - model: default
    targets:
      - {provider: openai, model: replace-with-a-model-name}
      - {provider: claude, model: replace-with-a-model-name}
    retries: 1
    timeout_seconds: 60
```

With the defaults, a target that hangs holds a request for 10 minutes before the next one is
tried. Set a lower `timeout_seconds` for faster fallback, but not lower than your slowest normal
answer.

### Retries and fallback

**Only failures that may pass are retried or sent to the next target:** timeouts, connection
problems, HTTP 408, 429 and 5xx, and the same inside a stream before its first data. Everything
else is returned at once, including a refused provider key (401, 403), other 4xx errors, redirects
and answers Sanvaya cannot read. That holds for a fallback target too.

- **Waiting.** Before retrying the same target, Sanvaya waits a random time up to 0.5 seconds,
  doubling with each retry, up to 8 seconds. It never waits less than the provider's
  `Retry-After`. If that asks for more than 20 seconds, the target is not retried. Moving to the
  next target needs no wait.
- **Streams** can be retried or fall back only **before the first data reaches your client**.
  After that, a failure ends the stream with an error.
- **A target that cannot take the request** (for example Claude with `temperature`) is passed over
  when it is a fallback. If it is the **first** target, you get its 400.
- **If everything fails,** you get the last error from a provider.
- **Embeddings** fall back only to targets with the **same `model` name** as the first one.
  Vectors from different models cannot be compared, so mixing them would spoil a search index
  without any error.
- **Tool conversations stay put.** Sanvaya notes which target asked for a tool call and sends the
  next step there, even if it was a fallback. A Claude or Gemini tool conversation has **no
  fallback**, because another model would not have its data. One on an OpenAI-format target may
  fall back to another OpenAI-format target. The note is kept in memory like
  [tool data](#tool-use-with-claude-and-gemini). After a restart or expiry, a route that mixes
  providers may continue an OpenAI-format tool conversation on a different model.

**What this costs you.**

- **Data goes to every provider you list.** A fallback sends the same prompt to the next one.
  List only providers that may receive it.
- **You can be billed more than once.** A provider may have done the work before a timeout or a
  lost connection.
- **A fallback can answer differently.** The `model` field of an answer usually shows which model
  replied.
- **Retries add up.** The OpenAI Python SDK retries twice by default. With Sanvaya's retries on
  top, one call can reach providers many times. Consider `max_retries=0` in your client.
- **A client that disconnects** stops further attempts. A non-streamed call already in progress
  carries on until it ends or times out.

Each failed attempt is written to the server's standard error with the route, provider, model,
error code, status and duration. It never includes prompts, answers or keys. Traces and Agent
Passports record the attempts too, as [telemetry](#telemetry) and [Agent Passport](PASSPORT.md)
describe.

## `store`

Sanvaya keeps spend records, budget totals, cached answers and [Agent Passports](PASSPORT.md) in
a SQLite file, with an audit log in a second file. It keeps none of these unless you set
`store`. `prices`, `budgets`, `passports` and route caches need it. Postgres is **planned**.

```yaml
store:
  sqlite_path: ~/.sanvaya/sanvaya.db
```

| Setting | Default | Meaning |
|---|---|---|
| `sqlite_path` | required | The database file. It must be outside any Git repository |
| `audit_path` | `<sqlite_path>.audit` | The [audit log](PASSPORT.md#checking-a-passport), a separate file, also outside any Git repository |
| `agents_path` | `<sqlite_path>.agents` | A folder for what [agent runs](AGENTS.md#what-is-kept-and-where) continue from: checkpoints, approvals and tool results. **Unredacted.** Outside any Git repository. Only used when `agents` are set |
| `reservation_ttl_seconds` | `3600` | How long a [hold](#how-a-budget-is-checked) lasts if it is never ended, from 60 to 86400 |

`up` creates the file and its tables, and updates the tables of an older version. It refuses a
database written by a newer version. `check` does not open the database.

**Protect both files.** Cached answers are stored as they are, without redaction or encryption.
Unless you set `passports.content: hash_only`, Passports keep a redacted copy of every request,
and [redaction misses things](PASSPORT.md#what-is-kept-of-your-data). On Linux and macOS a new
file can be read by its owner only. Windows permissions are not set or checked. Use a local
disk, not a network share. Sanvaya does not delete old spend records or Passports.

**With a store, the database must work for requests to be served.** Each request's Passport is
started before anything else happens. If it cannot be written, the request is refused.

## `prices`

What each provider model costs, in US dollars per million tokens. **Sanvaya has no built-in
prices.** You enter them from your provider's price list and keep them current. Sanvaya adds
nothing to them. A price is matched on the exact provider name and model name.

```yaml
prices:
  - provider: openai
    model: replace-with-a-model-name
    input_usd_per_million: 1.00        # placeholder, not a real price
    output_usd_per_million: 2.00       # placeholder, not a real price
    cached_input_usd_per_million: 0.50 # optional; the input price if left out
    max_output_tokens: 4000            # optional; see below
```

Enter `0` for a model that costs nothing, such as one you run yourself.

### Spend records

With a `store`, every provider call that cost something, or may have, adds one row to the
`spend` table: the time, client key name, team, route, provider, model, token counts, cost in
millionths of a dollar and where the counts came from. The row holds no prompt, answer or key
value. A model without a price has its tokens recorded and no cost. There is no command or
dashboard for reports yet. You can query the table with any SQLite tool.

| What happened | Recorded |
|---|---|
| The provider answered and reported its token use | Those counts (`usage_source` = `provider`) |
| It answered without usable token counts | The whole hold (`estimated`) |
| A timeout, a lost connection, an unreadable answer, a broken stream or a client that left a stream | The whole hold, or the reported counts if a stream had sent them (`estimated` or `provider`) |
| An HTTP error status or a redirect | Nothing |
| The request never reached the provider | Nothing |

The last two rows are our reading of how providers bill. If a provider charges for a call that
ends in an error status, Sanvaya's total will be **lower** than your bill. Where the outcome is
unknown, the total is likely to be **higher**. Each retry and fallback is recorded on its own.

For a stream, Sanvaya asks the provider to report token use (`stream_options.include_usage`). If
your application did not ask, the event that carries only usage is removed. With OpenAI-format
providers, other events may then carry `"usage": null`. If an OpenAI-compatible server refuses
`stream_options`, set `stream_usage: false` on it. Its streams are then charged the whole hold.

## `budgets`

A limit on spending for one client key, one team or one route. Budgets for agents are
**planned**.

```yaml
budgets:
  - name: platform-month
    team: platform      # exactly one of: key, team, route
    period: month       # day, month or total
    limit_usd: 50
    mode: hard          # hard (default) or soft
```

Days and months are counted in UTC. Every budget that applies to a request must have room. A key
or team budget needs `client_keys`. **Every model a budget can cover needs a price**, including
fallback targets. Otherwise Sanvaya does not start.

- **`hard`:** a request without room gets 429 with code `budget_exceeded`, before any provider is
  called. The answer carries `x-should-retry: false`, which the OpenAI Python SDK obeys.
- **`soft`:** the request goes ahead. The answer carries `x-sanvaya-budget-warning` with the
  budget names, and the server logs a warning.

A call that costs nothing is allowed even when a budget is used up. A fallback target without
room is passed over, and you get the last error from a provider.

### How a budget is checked

Before each provider call, Sanvaya **holds** an estimate of its cost. Checking the budget and
making the hold happen in one database transaction, so requests arriving together cannot take the
same room. After the call, the hold is replaced by what was used.

The estimate is:

- **Input:** the size of the request in bytes, divided by 3. Embedding input sent as token numbers
  is counted exactly.
- **Output:** the request's `max_tokens` or `max_completion_tokens`, times `n`. If it sets
  neither: the `default_max_tokens` Sanvaya sends to Claude, otherwise the price's
  `max_output_tokens`, otherwise 16000.

**A hard limit is not an exact cap. Your bill can go over it.**

- The input estimate can be too low, for example for images given as links, or for text that a
  provider splits into more tokens than expected. Tokens that a provider adds itself are not
  seen.
- If a request sets no output limit, an OpenAI-format model may write more than was held. Send
  `max_tokens`, or set `max_output_tokens` to the most the model can write.
- Charges that are not per token, such as provider-side tools, are not counted. Neither are other
  price levels, such as a different service tier or a price for writing to a provider's cache.
- A hold that expires stops counting. This happens after a crash, which also means that call is
  never recorded. It can also happen to a stream that runs longer than the hold. Such a stream is
  still recorded when it ends.

The estimate can also be much **higher** than the real cost, so a nearly used budget refuses
requests that would have fitted. Setting `max_tokens` makes holds smaller. Images sent inside
the request are counted by their size in bytes, which makes very large holds.

Totals are kept by key, team and route **names**, for every day, month and in all. A budget you
add later counts what was already spent under that name, for priced models, since the store was
set up. A renamed key, team or route starts from zero. Use **one server process**. Sharing a
budget between servers is not supported.

**If the database fails** when a request arrives, the request is refused with 503
`store_unavailable`, because its [Passport](PASSPORT.md) cannot be started. If it fails after
that, a request under a hard budget is refused and any other goes ahead. If a record cannot be
saved after the provider has answered, you still get the answer, and the server logs the record
that was lost.

## Cache

A route with `cache` answers a repeated request from the store. It is off unless you set it.

```yaml
routes:
  - model: default
    targets: [{provider: openai, model: replace-with-a-model-name}]
    cache: {ttl_seconds: 3600}
```

- **Exact matches only.** The same team, route and first target, and the same request fields and
  values. The order of fields does not matter. A semantic cache is **planned**.
- **Teams never share answers.** Keys in the same team do. With no client keys, all local users
  share one cache.
- **Kept:** embeddings, and chat answers that finished with `stop`. **Not kept:** streams, tool
  calls, cut-off or filtered answers, errors, answers from a fallback target and answers over
  1 MiB.
- A hit calls no provider, records no spend and works even when a budget is used up. Its `usage`
  field is the one from the first call.
- `x-sanvaya-cache` on an answer says `hit` or `miss`.
- A repeated request gets **the same answer**, even if the model would vary it or the provider has
  since updated the model. Turn the cache on only where that is right. A client cannot ask to skip
  it.
- **Not kept either:** an answer that holds one of Sanvaya's configured keys, or text shaped like
  a common API key, token or private key. The server logs a warning. Other secrets and personal
  data in an answer **are** kept.
- There is no total size limit. Expired answers are removed when a new one is saved. To empty the
  cache, delete the rows of the `cache` table.

## `passports`

With a `store`, every accepted request gets an [Agent Passport](PASSPORT.md).

| Setting | Default | Meaning |
|---|---|---|
| `content` | `redacted` | `redacted` keeps a redacted copy of each request. `hash_only` keeps no part of it. Answers are never copied |

## `agents`

Agents that callers can ask for with `POST /v1/agent-runs`. They need a `store`, because every run
has a Passport. An agent names a route, a function that builds its tools, the capabilities it may
be granted, a policy, stop limits and how long a person has to approve. See [Agent runs](AGENTS.md)
for every setting, the API and the approval commands.

`check` and `up` load each agent's tools, policy and context sources. A tool that needs a
capability the agent does not list, a policy that does not compile, and a function that does not
return what it should are errors at start-up.

## `telemetry`

Sends one OpenTelemetry trace for each accepted request, over OTLP/HTTP. **Without this section
Sanvaya sends no trace anywhere.** It never falls back to a default address or to `OTEL_*`
environment variables for one.

```yaml
telemetry:
  traces_url: http://127.0.0.1:4318/v1/traces
  # headers:
  #   Authorization: {env: COLLECTOR_TOKEN}
```

| Setting | Default | Meaning |
|---|---|---|
| `traces_url` | required | The full address for traces, usually ending in `/v1/traces` |
| `headers` | none | Extra headers, such as a collector's token. Each value is a [secret reference](#secrets) that holds the whole header value |
| `ca_bundle` | none | A PEM file of certificate authorities to trust instead of the usual ones |
| `allow_insecure_http` | `false` | Allow `http://` to a host that is not loopback. `check` and `up` warn |
| `service_name` | `sanvaya` | The service name on each trace |
| `timeout_seconds` | `5` | Time allowed to send one batch, up to 60 |

`https://` is required unless the host is loopback. Certificates are always verified. Redirects
are not followed, and proxy variables, netrc files and `OTEL_EXPORTER_*` variables are ignored.
Other OpenTelemetry variables can still change batching and sampling, add resource labels or
switch tracing off (`OTEL_SDK_DISABLED`).

Spans are sent in the background in batches. **A batch that cannot be sent is dropped** with a
warning. Requests are not delayed or refused. Do not treat traces as a complete record; the
Passport is the record. When the server stops, it tries to send what is waiting.

Each trace has a span for the request, with the route, team, client key **name**, run id, stop
reason, tokens and cost, and a span for each attempt at a provider. Spans hold **no prompt,
answer or key**, and `OTEL_GENAI_CAPTURE_MESSAGE_CONTENT` cannot turn capture on. Everything is
also redacted before it is sent. Team names, key names, route names and model names are
visible to whoever reads your traces. A client's own `traceparent` header is ignored, and
nothing is added to calls to providers.

Attribute names that begin `gen_ai.` follow OpenTelemetry's GenAI conventions
(`opentelemetry-semantic-conventions` 0.66b2). OpenTelemetry marks them as **in development**,
so they may change.

### Looking at traces on your own machine

[`deploy/compose.yaml`](../deploy/compose.yaml) starts an OpenTelemetry Collector and Jaeger.
It needs Docker.

```bash
docker compose -f deploy/compose.yaml up -d
```

Set `traces_url` to `http://127.0.0.1:4318/v1/traces`, send a request and open
`http://127.0.0.1:16686`. Sanvaya runs on your machine, not in Compose. This is for local use:
Jaeger keeps traces in memory and neither service asks for a password. Both ports are published
on `127.0.0.1` only. How well Docker keeps such a port private depends on your Docker version
and network settings, which Sanvaya cannot check. Do not change the address.

## Requests and errors

`POST /v1/chat/completions` (with or without streaming) and `POST /v1/embeddings` use the OpenAI
shapes. Send `Content-Type: application/json`. Request headers are not passed on.

For `openai` and `openai_compatible` providers, Sanvaya changes only `model`, to the target's model
name. It passes every other field and the provider's answer through.

### Claude and Gemini routes

Sanvaya translates requests and answers. It supports only what is listed here. Anything else gets
a 400 error; it is never silently dropped. A field set to `null` counts as left out.

| | Claude | Gemini |
|---|---|---|
| Text messages, as a string or text parts | Yes | Yes |
| Images, audio, files | No | No |
| `system` and `developer` messages, **before** the conversation only | Yes | Yes |
| `stream`, `stream_options.include_usage` | Yes | Yes |
| `max_tokens`, `max_completion_tokens`, `stop` | Yes | Yes |
| Function tools, `tool_choice` | Yes | Yes |
| `parallel_tool_calls: false` | Yes | No |
| `strict` tools | Yes | No |
| `temperature`, `top_p` | **No**: Claude's API version refuses them, even at their defaults | Yes |
| `n` | Only `1` | Only `1` |
| Anything not listed, such as `response_format`, `user`, `seed`, `logprobs` | No | No |
| Embeddings | **No**: Anthropic has no embeddings API (`unsupported_operation`) | Yes |

A model may refuse something listed here, such as a forced `tool_choice`. Its error is passed on.

- **Reasoning is not shown.** Claude's thinking and Gemini's thought summaries are left out of
  answers.
- **Usage:** `prompt_tokens` includes cached input. For Gemini, `completion_tokens` includes
  reasoning tokens. If a provider reports no usage, there is no `usage` field.
- **Gemini tool results** go to Gemini as they are when they are a JSON object. Other text is sent
  as `{"output": text}`.
- **Gemini embeddings** accept text only, with `dimensions` and `encoding_format` (`float` or
  `base64`; the OpenAI Python SDK asks for `base64`).

### Tool use with Claude and Gemini

With a tool call, Claude and Gemini return model data (thinking blocks, thought signatures) that
goes back with the tool's result. The OpenAI format has no place for it. So Sanvaya **keeps the
provider's turn in memory** and sends it back unchanged. Your application does not need to store
it. Know these limits:

- It is kept **in memory only**, separated by team, and removed after `tool_state.ttl_seconds`
  without use, or sooner to stay within the team's size limit. Expired data is removed the next
  time tool data is stored or looked up, so an idle server holds it longer.
- **One server process.** A restart loses it. Two instances do not share it, so every request of a
  tool conversation must reach the same one.
- If it is gone, the request gets `tool_state_unavailable`. To go on, remove the unfinished tool
  calls and their results from your messages and ask again. The same happens if you switch to
  another model in the middle of a tool conversation.
- Return each assistant message with its text and tool calls **unchanged**. A changed one gets
  `tool_turn_changed`. The same JSON arguments written differently are fine.
- A tool conversation ends with your next user message after the model has replied to the tool
  results. Earlier turns are rebuilt from your messages, without the reasoning data. For Gemini,
  signatures on plain-text answers are not kept either, which may affect answer quality.
- **Keep the system prompt, tools and earlier messages the same** during a tool conversation.
  Claude can refuse a request whose earlier content changed.

| Status | `error.code` | Meaning |
|---|---|---|
| 401 | `invalid_api_key` | Your Sanvaya client key is missing or wrong |
| 404 | `model_not_found` | No such model for your key |
| 400, 413, 415 | various | The request was not accepted |
| 400 | `unsupported_parameter`, `unsupported_operation` | The route's provider cannot do this through Sanvaya |
| 400 | `tool_state_unavailable`, `tool_turn_changed` | See [tool use](#tool-use-with-claude-and-gemini) |
| 429 | `upstream_rate_limited` | The provider's rate limit. `Retry-After` is passed on |
| 429 | `budget_exceeded` | A hard [budget](#budgets) has no room for the request |
| 503 | `store_unavailable` | The request's Passport could not be started, or a hard budget could not be checked, so no provider was called |
| other 4xx | `upstream_refused` | The provider refused the request. Its message is passed on, with its key removed |
| 502 | `upstream_auth_error` | The provider refused **Sanvaya's** key or access |
| 502 | `upstream_error`, `upstream_connection_error`, `upstream_bad_response` | The provider failed, could not be reached, or gave an unusable answer or a redirect |
| 504 | `upstream_timeout` | The provider did not answer in time |
| 408 | `upstream_timeout` | The provider gave up waiting for the request |

If a stream fails after it starts, Sanvaya sends an error event with `upstream_stream_error` and
no `[DONE]`. The OpenAI Python SDK raises it as an error. A stream from an OpenAI-format provider
that ends without `[DONE]` counts as failed, so a server that never sends it will not work. A
Claude or Gemini stream counts as complete only if the provider says why the answer ended.
