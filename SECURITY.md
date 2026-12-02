# Security Policy

Sanvaya sits between your applications and AI providers, and it holds provider keys. A
vulnerability here can leak keys or let a caller do what it should not. We would much rather hear
about it from you.

> Sanvaya is alpha. It has not had an independent security review. See the
> [threat model](docs/THREAT_MODEL.md) for what is known, and what is not covered.

## Reporting a vulnerability

**Please do not open a public issue or post exploit details.**

Use GitHub's private vulnerability reporting:
[**Report a vulnerability**](https://github.com/anilatambharii/sanvaya/security/advisories/new)
(repository, then *Security*, then *Advisories*, then *Report a vulnerability*).
If that is unavailable to you, contact the maintainer
[@anilatambharii](https://github.com/anilatambharii) and ask for a private channel before sharing
details.

Helpful reports include the version or commit, the relevant part of your configuration (with keys
removed), a minimal reproduction, and the impact you believe it has.

If the problem is in Keelgate, which Sanvaya is built on, report it in
[Keelgate](https://github.com/anilatambharii/keelgate/security/advisories/new) instead.

## What to expect

| Stage | Target |
|---|---|
| Acknowledgement | within 3 business days |
| Initial assessment | within 10 business days |
| Fix or mitigation plan | communicated with the assessment |
| Public disclosure | coordinated; by default 90 days after the report, or on a patch release, whichever is sooner |

These are targets from one maintainer, not guarantees. We will credit you in the advisory unless
you ask us not to.

## Supported versions

| Version | Supported |
|---|---|
| Latest `0.x` release | Yes |
| Older | No |

Sanvaya is pre-1.0. Fixes land on the latest release rather than on older ones.

## Scope

In scope: the Sanvaya code in this repository, its default settings, and its published packages.

Out of scope: a provider's own service, your tools and policies (an agent's tools are your code),
and a server you chose to expose to the internet. Sanvaya listens on this machine only until a
person approves otherwise.
