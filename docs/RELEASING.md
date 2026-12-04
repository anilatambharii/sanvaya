# Releasing

Alpha pre-releases `0.1.0a1`, `0.1.0a2` and `0.1.0a3` are on PyPI. `v0.1.0` is not tagged. A release
is a decision by the maintainer, never an automatic step.

## When to tag v0.1.0

Only when all six gates of the launch checklist in [PLAN.md](../PLAN.md#11-launch-checklist) are
done, and the maintainer says go:

| Gate | Needs |
|---|---|
| L1 Real provider tests | Test keys for each provider the docs call supported. Untested providers are labelled untested |
| L2 Real app tests | The docs name only apps that were tried, with versions |
| L3 Clean installation | Someone who did not build Sanvaya follows the quickstart on a clean machine |
| L4 Easy installation | The steps below, done once |
| L5 Security basics | A review by someone other than the author, and private vulnerability reporting turned on |
| L6 Honest labelling | The README and release notes say alpha and list what is untested |

Until L1 to L3 and L5 are done, a tag would say more than we know. A pre-release such as
`0.1.0a1` is a reasonable earlier step, if you want people to try it. It is still a public release.

## One-time setup (a person does this)

1. **PyPI.** The name `sanvaya` was free on PyPI when last checked. Check again before relying on
   it, because it is not reserved. On pypi.org, add a *pending trusted publisher*: owner
   `anilatambharii`, repository `sanvaya`, workflow `publish.yml`, environment `pypi`.
2. **GitHub.** In the repository settings, create the environment `pypi` and add yourself as a
   required reviewer. Every real upload then waits for your approval. Untick *Allow
   administrators to bypass configured protection rules*, or an administrator can skip the
   approval. Under *Deployment branches and tags*, choose *Selected branches and tags* and add the
   rule `v*` with the type **Tag**. A rule of type *Branch* does not match a tag, and the
   deployment would be refused.
3. **Vulnerability reporting.** In the repository settings under *Security*, turn on private
   vulnerability reporting, so the link in [SECURITY.md](../SECURITY.md) works. Test it once.

No token is stored anywhere. PyPI trusts the workflow by its identity.

## Making a release

1. In a pull request, set `version` in `pyproject.toml` (for example `0.1.0`), change the
   classifier to `Development Status :: 3 - Alpha`, and move the changelog entries from
   *Unreleased* to the new version, with its date. Merge it when CI passes.
2. Tag the merge commit and push the tag. **Pushing a tag is the point of no return**: PyPI never
   lets a version be uploaded twice.

   ```bash
   git tag -s v0.1.0 -m "Sanvaya 0.1.0"
   git push origin v0.1.0
   ```

3. The workflow `Publish` builds the package, checks that the tag matches `pyproject.toml`, checks
   that the description renders, runs the wheel in a clean environment, and writes the SBOM. Then
   it waits for your approval of the `pypi` environment.
4. After you approve, it uploads to PyPI and installs the published package in a clean environment
   as a check.
5. Download the `sbom` artifact from the run and attach it to the GitHub release, with notes that
   say alpha and what is untested.

A manual run of `Publish` from the Actions tab builds and checks only. It publishes nothing, so it
is safe to try before a release.

## If the upload fails

The first release, `0.1.0a1`, failed once because Sigstore's Rekor log answered 502 while the
action signed the attestation. That is before any upload, so nothing reached PyPI. Check that the
package is not on the index, wait, and use *Re-run failed jobs*. It asks for your approval again.
Do not turn attestations off to get past an outage without deciding that on purpose.

## If the check says the version is not on the index yet

PyPI's index can lag behind an upload by a minute or more. The `verify` job tries up to 10 times,
30 seconds apart, so a few early failures in its log are normal (this happened with `0.1.0a2`).
PyPI's main JSON page can stay cached longer than the simple index. To check a release, look at
`https://pypi.org/pypi/sanvaya/<version>/json` or the simple index, not only the main page.

## The SBOM

`sanvaya-sbom.cdx.json` lists the locked runtime dependencies in the CycloneDX 1.5 format. `uv`
writes it from `uv.lock`. It does not list development tools or the operating system, and it is
not signed.
