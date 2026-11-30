# Configuration

Sanvaya reads one file, `sanvaya.yaml`. Start from [the example](../examples/sanvaya.yaml). The
file describes shape and types in [a JSON Schema](../schemas/sanvaya_config.v0.json). Rules that
involve several fields are checked only by `sanvaya check`.

This page covers what is built. Budgets, caching, telemetry and agents are **planned** and have no
settings yet. Unknown settings are refused.

```bash
sanvaya check --config sanvaya.yaml
sanvaya up --config sanvaya.yaml
```

`check` validates the file, finds every referenced secret and loads certificate files. It reports
all secret and file problems at once. It does not contact any provider, so it cannot show that a
provider key works. It does not check certificate expiry or host names.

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
| `tool_state.ttl_seconds` | `3600` | How long [tool conversation data](#tool-use-with-claude-and-gemini) is kept after its last use, from 60 to 86400 |
| `tool_state.max_bytes_per_team` | `16777216` (16 MiB) | How much of it each team may hold, from 1 MiB to 1 GiB |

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
- each client key's name, team and the routes it may use. Adding a route changes this for a key
  that may use every route

If any of these changes, run `approve` again. It does **not** cover provider settings, route targets
or the value of a client key.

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
be edited. Linking it to the audit chain and to Agent Passports is **planned**.

**What an approval does not prove.** It stops accidents and unattended scripts. It is **not proof
that a person acted**. A program running as your user, including an AI agent, could imitate a
terminal or write the approval file. Signed approvals with a key that such a program cannot use are
**planned**.

**What it cannot control.** Sanvaya does not see firewalls, tunnels, port forwards, a proxy added
in front of a loopback server, or container port publishing. It cannot tell whether an address is
reachable from the internet. Other programs on your machine can reach a loopback port. Code that
imports Sanvaya and changes it is outside these checks.

## `client_keys`

Keys that your applications send as `Authorization: Bearer <key>`. They are not provider keys.

| Setting | Meaning |
|---|---|
| `name` | Unique name |
| `team` | Team the key belongs to |
| `secret` | Secret reference. At least 32 characters. Use a random value, for example from `openssl rand -hex 32` |
| `routes` | Optional list of routes the key may use. Leave it out to allow all |

With no client keys, Sanvaya listens on loopback only and does not ask for a key. It then refuses
requests that name a non-loopback host, and requests from web pages on other machines. Other users
and programs on the same machine can still use it.

## `providers`

A mapping of your own names to providers. **No adapter has been tested against a live
provider.** They are tested against simulated ones, built from each provider's documentation and,
for Gemini's request shapes, its official Python SDK.

| Setting | Meaning |
|---|---|
| `type` | `openai`, `anthropic`, `gemini` or `openai_compatible` |
| `api_key` | Secret reference. Required except for `openai_compatible` |
| `base_url` | Required for `openai_compatible`. No user name, password or query string |
| `allow_insecure_http` | Only for `openai_compatible`: permit `http://` to another machine |
| `ca_bundle` | PEM file with certificate authorities. For this provider it **replaces** the usual trusted list |
| `default_max_tokens` | Only for `anthropic`. The output limit when a request sets none. Default `16000` |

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
Passports that record attempts are **planned** (milestone M5).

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
| other 4xx | `upstream_refused` | The provider refused the request. Its message is passed on, with its key removed |
| 502 | `upstream_auth_error` | The provider refused **Sanvaya's** key or access |
| 502 | `upstream_error`, `upstream_connection_error`, `upstream_bad_response` | The provider failed, could not be reached, or gave an unusable answer or a redirect |
| 504 | `upstream_timeout` | The provider did not answer in time |
| 408 | `upstream_timeout` | The provider gave up waiting for the request |

If a stream fails after it starts, Sanvaya sends an error event with `upstream_stream_error` and
no `[DONE]`. The OpenAI Python SDK raises it as an error. A stream from an OpenAI-format provider
that ends without `[DONE]` counts as failed, so a server that never sends it will not work. A
Claude or Gemini stream counts as complete only if the provider says why the answer ended.
