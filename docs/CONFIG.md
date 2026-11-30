# Configuration

Sanvaya reads one file, `sanvaya.yaml`. Start from [the example](../examples/sanvaya.yaml). The
file describes shape and types in [a JSON Schema](../schemas/sanvaya_config.v0.json). Rules that
involve several fields are checked only by `sanvaya check`.

This page covers what is built. Budgets, caching, fallbacks, retries, telemetry and agents are
**planned** and have no settings yet. Unknown settings are refused.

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

A mapping of your own names to providers. Calls work for `openai` and `openai_compatible`. The
`anthropic` and `gemini` adapters are **planned**: their settings are validated, and a request for
such a route gets an error. No adapter has been tested against a live provider.

| Setting | Meaning |
|---|---|
| `type` | `openai`, `anthropic`, `gemini` or `openai_compatible` |
| `api_key` | Secret reference. Required except for `openai_compatible` |
| `base_url` | Required for `openai_compatible`. No user name, password or query string |
| `allow_insecure_http` | Only for `openai_compatible`: permit `http://` to another machine |
| `ca_bundle` | PEM file with certificate authorities. For this provider it **replaces** the usual trusted list |

`base_url` must use `https://` unless the host is loopback. The exception is
`allow_insecure_http: true` on one `openai_compatible` provider, for a server on a network you
trust. Prompts, answers and any key then cross that network unencrypted, and `check` says so.
There is no setting that turns off certificate checks.

**How calls are made.** Redirects are not followed. `HTTP_PROXY`, `HTTPS_PROXY` and similar
variables, netrc files and `SSL_CERT_FILE` are ignored, so Sanvaya cannot yet work through an
outbound HTTP proxy. Use `ca_bundle` for a private certificate authority. Sanvaya gives up after
10 seconds without a connection, or 600 seconds without data. These times are fixed for now.

## `routes`

The model names that clients ask for. `GET /v1/models` lists them.

```yaml
routes:
  - model: default
    targets:
      - provider: openai
        model: replace-with-a-model-name
```

Only the **first** target is used today. Fallback to the others is **planned** (milestone M3).

## Requests and errors

`POST /v1/chat/completions` (with or without streaming) and `POST /v1/embeddings` use the OpenAI
shapes. Send `Content-Type: application/json`. For `openai` and `openai_compatible` providers,
Sanvaya changes only `model`, to the target's model name. It passes every other field and the
provider's answer through. Request headers are not passed on.

| Status | `error.code` | Meaning |
|---|---|---|
| 401 | `invalid_api_key` | Your Sanvaya client key is missing or wrong |
| 404 | `model_not_found` | No such model for your key |
| 400, 413, 415 | various | The request was not accepted |
| 429 | `upstream_rate_limited` | The provider's rate limit. `Retry-After` is passed on |
| other 4xx | `upstream_refused` | The provider refused the request. Its message is passed on, with its key removed |
| 502 | `upstream_auth_error` | The provider refused **Sanvaya's** key or access |
| 502 | `upstream_error`, `upstream_connection_error`, `upstream_bad_response` | The provider failed, could not be reached, or gave an unusable answer or a redirect |
| 504 | `upstream_timeout` | The provider did not answer in time |

If a stream fails after it starts, Sanvaya sends an error event with `upstream_stream_error` and
no `[DONE]`. The OpenAI Python SDK raises it as an error. A stream that ends without `[DONE]`
counts as failed, so a server that never sends it will not work.
