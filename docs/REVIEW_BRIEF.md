# Brief for an outside security reviewer

**Written for:** a security-minded engineer who has not worked on Sanvaya and is willing to read a
small part of it critically. Thank you for considering it. This page says what we ask, where to
look, what we already know and how to tell us.

## Why we ask

Sanvaya is an open-source (Apache-2.0) server that sits between applications and AI providers. It
holds provider keys, so a flaw in it can leak them. It is an alpha. **Nobody other than its author
has reviewed the code.** Four AI-agent reviews have been done, and we do not count them: they are
the author's tools. Our own launch gate (L5 in the maintainer's launch checklist) needs a person who is not
the author to read at least the key handling and the exposure approval. That person is you.

## What we ask

About half a day, no more than you can give. Read and try to break these two things:

1. **Key handling.** How provider keys and client keys are loaded, held, compared and kept out of
   logs, traces, errors, Agent Passports and the database.
2. **The exposure approval.** By default the server listens on this machine only. Listening on any
   other address, or in `proxy` mode, needs a person to approve it at a terminal. Can that be
   bypassed, forged, reused after a change it should not cover, or made to mislead the approver?

If you have time left, the threat model ([THREAT_MODEL.md](THREAT_MODEL.md)) lists everything else
we thought about. Pick what interests you. If you can only do part of one, that still helps.

## Where to look

| Area | Files (in `src/sanvaya/`) |
|---|---|
| Loading secrets | `config/secrets.py`, `config/settings.py`, `config/loader.py` |
| Client authentication | `gateway/auth.py`, `gateway/app.py` |
| Provider calls, key hiding | `providers/http.py` (`hide_key`, error handling), `providers/errors.py` |
| What may be reached, and from where | `config/network.py`, `tls.py` |
| The approval | `exposure/surface.py` (what an approval covers), `exposure/approval.py`, `exposure/store.py`, `exposure/guard.py`, `cli/expose.py` |
| Redaction in traces and Passports | `redaction.py`, `passport/` |

The approval and key code is about 1,100 lines in all. The design is explained in
[ARCHITECTURE.md](ARCHITECTURE.md), and each setting in [CONFIG.md](CONFIG.md). The exposure
section of CONFIG.md says what an approval covers and what it does not.

## Set up

You need Python 3.11 or later, [uv](https://docs.astral.sh/uv/), and `openssl` for some tests.

```bash
git clone https://github.com/anilatambharii/sanvaya.git
cd sanvaya
uv sync
uv run pytest -q          # about 3 minutes; 1125 passed and 3 skipped on 2026-12-03
uv run sanvaya check --config examples/sanvaya.yaml
```

`pip install --pre sanvaya` installs the latest alpha (`0.1.0a3`), but read the source from the
repository, which is the same code.

## Claims worth trying to break

From the threat model; each has an id there.

- **T1, T14:** no non-loopback listener starts without a valid approval, and any change that
  widens what is reachable voids the approval.
- **T15:** an approval cannot be forged, replayed, or put back after revocation, by a program that
  is not running as the approving user.
- **T3, T4:** a web page cannot use a keyless local server, and client keys cannot be guessed or
  timed.
- **T17:** a client never sees the provider key, and a provider's response cannot carry it to a
  client except in the cases listed below.
- **T31, T32:** keys and personal data do not reach logs, traces or Passports.

## Known gaps: please do not spend time on these

- **Many addresses together, a slow but steady reader, and rate limits** (T12). Slow *requests*
  are cut off, open connections are capped in all and for each address, and a client that stops
  reading is dropped, in `gateway/timeouts.py`; a key may cap its running requests in
  `gateway/keylimit.py`. That code is new and unreviewed, so you are welcome to try to get around it.
- **An approval is a plain file** (T15). A program running as the same user can forge it. Signed
  approvals are planned.
- **A provider that returns your key in a form we do not search for** (reversed, split, hex) is
  not detected. The exact key and four encodings are, and the answer is then dropped (T17).
- **Key strength is checked by length only** (T4).
- **Passports are not signed** (T33, T46). Anyone who can write the database can rebuild one.
- **Windows file permissions and owners are not checked** (T15). The POSIX owner check was only
  tested by pretending, on Windows.

If you think one of these is worse than we rate it, say so.

## Rules for testing

- Use your own machine. Do not test against anyone else's server or against a real provider.
- Use fake keys. Do not put a real provider key into any test.
- Keep servers on `127.0.0.1`. Do not expose one to a network to try an attack.
- Please do not open a public issue or post details. See below.

## What to send us

- **Findings:** through GitHub's private reporting, as [SECURITY.md](../SECURITY.md) describes
  (repository, *Security*, *Advisories*, *Report a vulnerability*). Include the commit or version,
  a minimal reproduction and the impact you believe it has. Nothing found is also a result: say
  what you tried.
- **A short statement,** which we record in the threat model so that readers can judge it:
  - which files and claims you read or tried, and which you did not;
  - how long you spent;
  - whether you have any tie to the project or its author (we will record "none" or what you say);
  - whether we may name you. You may stay anonymous, and we will say only "an outside reviewer".

We aim to acknowledge within 3 business days and to credit you in any advisory unless you ask us
not to. We cannot pay a bounty. Disclosure is coordinated, by default 90 days after the report or
on a patch release, whichever is sooner.

## What your review will and will not mean

If you cover key handling and the exposure approval, and serious findings are fixed, we may say
that gate L5 is met by an outside review of those two areas, and we will say exactly which areas.
We will not say the project is "audited" or "secure". Your review will not be described as more
than what your statement says.
