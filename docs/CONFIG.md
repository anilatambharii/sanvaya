# Configuration

Sanvaya reads one file, `sanvaya.yaml`. Start from [the example](../examples/sanvaya.yaml). The
file describes shape and types in [a JSON Schema](../schemas/sanvaya_config.v0.json). Rules that
involve several fields are checked only by `sanvaya check`.

This page covers what is built. Budgets, caching, fallbacks, telemetry and agents are **planned**
and have no settings yet. Unknown settings are refused.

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

Relative paths start from the folder that holds `sanvaya.yaml`. `~` means your home folder.

### HTTPS

Loopback means `localhost`, `127.0.0.0/8` or `::1`. Every other value, including other host names
and `0.0.0.0`, counts as reachable by others. For those, Sanvaya needs **both** a client key and
`tls.mode` set to `builtin` or `proxy`. Otherwise it does not start.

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
key even on loopback.

**A certificate for local testing.** This makes a self-signed certificate that clients must be told
to trust. Do not use it in production. Run it in a folder outside any Git repository.

```bash
openssl req -x509 -newkey rsa:2048 -nodes -days 30 \
  -keyout server.key -out server.pem \
  -subj "/CN=localhost" -addext "subjectAltName=DNS:localhost,IP:127.0.0.1"
```

In Git Bash on Windows, put `MSYS_NO_PATHCONV=1` before the command.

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

A mapping of your own names to providers. Calls to providers are **planned** (milestone M2). Today
these settings are only validated.

| Setting | Meaning |
|---|---|
| `type` | `openai`, `anthropic`, `gemini` or `openai_compatible` |
| `api_key` | Secret reference. Required except for `openai_compatible` |
| `base_url` | Required for `openai_compatible`. No user name, password or query string |
| `allow_insecure_http` | Only for `openai_compatible`: permit `http://` to another machine |
| `ca_bundle` | PEM file with a private certificate authority |

`base_url` must use `https://` unless the host is loopback. The exception is
`allow_insecure_http: true` on one `openai_compatible` provider, for a server on a network you
trust. Prompts, answers and any key then cross that network unencrypted, and `check` says so.
There is no setting that turns off certificate checks.

## `routes`

The model names that clients ask for. `GET /v1/models` lists them.

```yaml
routes:
  - model: default
    targets:
      - provider: openai
        model: replace-with-a-model-name
```

Using more than one target for fallback is **planned** (milestone M3).
