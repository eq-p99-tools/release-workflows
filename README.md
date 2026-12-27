# Desktop release workflows

These workflows build a reviewable chain from a protected version tag to an
unpublished GitHub release. The shared code checks the tag, verifies the exact
file list, signs Windows executables and Mac disk images, attests downloads and
checks the bytes on GitHub. Publication is a separate maintainer decision.
No workflow in this repository creates a tag.

Nothing here knows which applications use it. Names, branches, file lists and
exceptions belong in the caller's workflow, so a new application or a changed
package needs no change in this repository. Add an input only for a choice
that any caller could make, and never a check for a particular repository.

Before you send a change, read [AGENTS.md](AGENTS.md), also if a coding agent writes
it for you.

## Rules for every caller

* A release starts from the push of a protected `vX.Y.Z` or `vX.Y.Z-rc.N` tag.
  A candidate becomes a prerelease. Narrow the versions further with the
  caller's own tag filter, such as `v2.*`.
* The tagged commit must be on `branch`, or on the caller's default branch
  when that input is empty.
* The version in `version-manifest` must match the tag. The default is the
  root `Cargo.toml`. Workspace inheritance is followed. Pass `none` only when
  the build stamps the version from the tag.
* `ci-workflow` optionally names a workflow file, such as `ci.yml`, whose
  latest push run for that commit on the branch must have succeeded.

These inputs exist on both [validate.yml](.github/workflows/validate.yml) and
[draft.yml](.github/workflows/draft.yml). Pass the same values to both.

## Draft inputs

Call `draft.yml` after every build listed in `files` has succeeded.

| Input | Meaning |
| --- | --- |
| `files` | Every release file in checksum order, one name per line |
| `executable` | The only file inside the Windows ZIP. Required exactly when `files` lists a ZIP |
| `artifacts` | Name or pattern of the workflow artifacts to collect, `*-release` by default |
| `title` | Release title, the version by default |
| `source-commit-file` | Add a `SOURCE_COMMIT` file with the tagged revision |
| `late-macos` | Optional name of a signed DMG to add later, empty by default |
| `verify-guide` | Path in the caller to download verification instructions, linked from the notes |

`{tag}` and `{version}` (the tag without its v) are replaced in `files`,
`executable`, `late-macos` and `title`. For example, a caller that builds its own packages
and includes a Mac disk image only when enabled can use this job.

```yaml
draft:
  needs: [validate, package]
  permissions:
    contents: write
    actions: read
    id-token: write
    attestations: write
  uses: eq-p99-tools/release-workflows/.github/workflows/draft.yml@FULL_COMMIT_SHA
  with:
    title: Example {tag}
    executable: example.exe
    files: |
      example-{tag}-windows-x64.zip
      example-{tag}-linux-x64.AppImage
      ${{ vars.ENABLE_MACOS == 'true' && 'example-{tag}-macos-universal.dmg' || '' }}
```

The artifacts must hold exactly the listed files. Blank lines are ignored.
Keep intermediate artifact names outside the `artifacts` pattern.

* A ZIP must contain only `executable` at its root. The extracted executable
  is attested along with the ZIP.
* `SHA256SUMS` is generated in the order of `files`. When the caller lists
  its own, it must cover every other listed file in that order.
* A `SOURCE_COMMIT` supplied by the caller must hold the tagged revision.
  A generated one is attested but left out of the checksums.
* Any other file, such as a license or the caller's own metadata, is released
  and attested as is. The caller checks its contents before uploading it.

Put recurring notes about supported platforms in the caller's
`.github/RELEASE_FOOTER.md`.

## Platform selection

An optional platform is the caller's choice. Pass a boolean such as
`include-macos: ${{ vars.ENABLE_MACOS == 'true' }}` to the Tauri workflow, or
add the file to `files` with the same condition as above. Make the draft job
require success from each enabled build. A failed or cancelled build then
never becomes a smaller release. This repository uses its own `ENABLE_MACOS`
variable for native tests.

### Optional later Mac download

For independent schedules, reserve the Mac file through `late-macos` on
`draft.yml`. Keep the Mac job out of the draft and collection dependencies
and its artifact outside their download patterns. Leave the DMG out of
`files`, the initial metadata and `SHA256SUMS`. For example, replace the
conditional DMG line above with this input alongside `files`.

```yaml
late-macos: ${{ vars.ENABLE_MACOS == 'true' && 'example-{tag}-macos-universal.dmg' || '' }}
```

Run the Mac job only when enabled. After successful testing, signing,
notarization and verification, upload **only** the final DMG. Export the
upload's artifact ID as `artifact-id` and the final file's lowercase SHA-256
as `sha256` from that job. Gate the following separate job on success, using
the same workflow commit as the draft.

```yaml
add-macos:
  needs: [validate, draft, macos]
  if: success() && vars.ENABLE_MACOS == 'true'
  permissions:
    contents: write
    actions: read
    id-token: write
    attestations: write
  uses: eq-p99-tools/release-workflows/.github/workflows/late-macos.yml@FULL_COMMIT_SHA
  with:
    release-id: ${{ needs.draft.outputs.release-id }}
    artifact-id: ${{ needs.macos.outputs.artifact-id }}
    dmg: example-{tag}-macos-universal.dmg
    sha256: ${{ needs.macos.outputs.sha256 }}
```

A queued job leaves the download pending. A failed test or signature leaves a
failed job for review. Neither path adds a file or delays the initial draft.
Check runner allocation and the Mac job logs to distinguish them. Keep the
signed artifact and every input needed to retry that job for at least
30 days. Use **Re-run failed jobs** on the original tag run. A fresh draft
attempt will refuse an existing release.

The `release-id` output identifies the verified draft even after a person
publishes it. Preserve the final notice and its HTML comment when reviewing
the release. They bind the reserved name, repository, source, tag, shared
pin, run ID and original asset digests. The late job verifies this binding
and the tag target, then adds only `SHA256SUMS-macos` and the DMG. Each
upload is checked on GitHub. A retry accepts identical files and adds a
missing companion. A conflicting or incomplete asset requires review. No
existing asset, text or publication state is changed. If publishing locks
the release, wait for the Mac files before publishing. Immutable releases
cannot accept missing assets.

## Tauri apps

Pin [tauri-release.yml](.github/workflows/tauri-release.yml) from a tag-only
caller. Grant contents write, actions read, attestations write and id-token
write to that call. Each job narrows its own permissions. It checks, builds,
signs and drafts with these files, where `binary` is `example`.

| Artifact | Only file |
| --- | --- |
| windows-release | `example-2.0.0-rc.1.zip` containing only the signed `example-2.0.0-rc.1.exe` at the root |
| linux-release | `example-2.0.0-rc.1-x86_64.AppImage` |
| macos-release | `example-2.0.0-rc.1-universal.dmg`, with `include-macos` |

```yaml
jobs:
  release:
    uses: eq-p99-tools/release-workflows/.github/workflows/tauri-release.yml@FULL_COMMIT_SHA
    permissions:
      contents: write
      actions: read
      id-token: write
      attestations: write
    with:
      binary: example
      bundle-name: Example
      bundle-id: org.example.app
      package-manager: npm
      include-macos: ${{ vars.ENABLE_MACOS == 'true' }}
```

The remaining inputs are optional and described in the workflow. The caller
provides `scripts/build-appimage.sh`. By default `src-tauri/Cargo.toml` must
match the tag. With `stamp-version` the caller's
`scripts/stamp-release-version.mjs` sets the version from `RELEASE_VERSION`
instead. The caller's protected environments hold its signing credentials.
The signing jobs check out only this repository at the workflow revision.
No caller source, cache, or app build runs on a signing runner.

## Release notes

Call `.github/workflows/notes.yml` from a pull request workflow with
`contents: read` and the same pinned revision as the release workflow.
It takes no inputs. GitHub supplies the repository and commit. The Actions
summary previews the PR's new and changed notes. Internal changes can skip
a note. Tag pushes invoke the job through `draft.yml`.

Run `reno new log-folder` in the app repository. Keep the generated name
in `releasenotes/notes/` and replace the template with the relevant sections.
Each section is a list of Markdown strings. Use `features`, `fixes` and
`other`. The renderer adds the headings and bullets.

```yaml
features:
  - "Choose a different folder for your logs."
```

* Keep notes in Git. Each new change gets a new file and unique Reno ID.
  Reno tracks a note by ID across edits and moves to `notes/archive/`.
* Each `vX.Y.Z-rc.N` includes changes since the prior RC in that series,
  starting at the preceding stable release. The stable tag combines the
  series using Reno's prerelease grouping. Tags count even for drafts.
* To adopt mid-series, keep highlights from earlier candidates in
  `releasenotes/notes/rollup/` for the first stable draft only. The optional
  `.github/RELEASE_FOOTER.md` holds recurring installation guidance.

The read-only job uses Git to identify added or edited files in a PR.
Reno groups tagged notes by version and parses both previews and releases.
The job ignores caller config and caches and formats the result as GitHub
Markdown. The publisher verifies the
artifact digest, repository, tag and commit before adding download and
provenance links. It checks the resulting draft text after upload.

Install `notes/requirements.txt` with `--require-hashes --only-binary=:all:`
in a CPython 3.12 virtual environment on Linux or Windows x64.
Run `python -m unittest -v test_notes` from this repository.

## Windows Authenticode

[Sign one Windows EXE](actions/sign-windows/) on a fresh Windows runner after tag
and source validation. Pin the action to the same reviewed commit as the draft
workflow. Package, checksum and attest the signed bytes. No signing is performed
in ordinary pull request or branch checks.

## Adoption for native builds

1. Protect the release tag pattern against unauthorized creation, changes and
   deletion. Trigger the caller on tag pushes only. Pin every shared reference
   to the same reviewed 40-character commit. Review dependency update PRs as a group.
2. Call `.github/workflows/validate.yml` with read access to contents and
   actions. Use the returned `source`, `tag` and `version` in build jobs.
3. Build on hosted runners with read permissions. Check that each executable
   reports the tag and source before signing it. Upload the final files under
   the names passed to the draft job.
4. On macOS use the [signing action](actions/sign-macos/action.yml) in a fresh
   job protected by the caller's `macos-signing` environment. Restrict the
   environment to protected release tags. Review the source and workflow pins
   before creating the tag. Signing starts automatically without a separate
   deployment approval. Prepare the volume and app before
   the action and run product tests afterward. The action must be the only step
   receiving the three secrets. It requires a disposable GitHub-hosted Mac.
5. Call `.github/workflows/draft.yml` with the [draft inputs](#draft-inputs)
   after all checks and builds. Grant that call actions read, contents write,
   attestations write and id-token write. Its jobs separate provenance issuance from the release
   writer. The writer verifies every attestation before uploading a new draft.
   It refuses existing releases. Inspect a partial draft after any failed upload.
6. Review the draft and verify the downloads before publication. Preserve the
   exact tested assets. Use a fresh tag if a source correction is needed.

## Signing inputs

Pass the prepared absolute volume directory, top-level app path, volume name,
new absolute DMG output path and expected Apple Team ID as action inputs.
Use the environment variables `APPLE_TEAM_ID` (for the expected-team-id input),
`APPLE_API_KEY_ID` and `APPLE_API_ISSUER_ID`. Supply the step with secrets
`MACOS_CERTIFICATE_P12_BASE64`, `MACOS_CERTIFICATE_PASSWORD` and
`APPLE_API_KEY_P8_BASE64`. Never cache the signing folder or place credentials
in the staging tree. The action checks Apple acceptance, staples the ticket
and verifies Gatekeeper before exposing the final DMG.

### Application entitlements

Omit the optional `entitlements` input to request no exceptions. To enable
boolean entitlements, put a JSON array of names under `with` in the caller.
For example, an app that needs JIT can request two hardened runtime exceptions.

```yaml
with:
  entitlements: |
    [
      "com.apple.security.cs.allow-jit",
      "com.apple.security.cs.allow-unsigned-executable-memory"
    ]
```

For explicit values, use a JSON object such as
`entitlements: '{"com.apple.security.application-groups":["group.example.shared"]}'`.
Keys are chosen by the caller. Review them with the tagged code. Apple may
require separate authorization or provisioning for particular capabilities.
The action generates a temporary plist and verifies every signed architecture
against the exact request. Only the top-level app receives these entitlements.
The disk image and nested libraries are signed separately.

## Verification

Use a current GitHub CLI. Set REPO to the caller's full name, TAG to the
reviewed version tag, SOURCE to its commit, WORKFLOW_SHA to the shared pin
and FILE to a downloaded file. Each Windows executable is also independently
attested, including the EXE extracted from a ZIP.

```bash
gh attestation verify "$FILE" --repo "$REPO" \
  --signer-workflow eq-p99-tools/release-workflows/.github/workflows/draft.yml \
  --signer-digest "$WORKFLOW_SHA" --source-ref "refs/tags/$TAG" \
  --source-digest "$SOURCE" --deny-self-hosted-runners
```

For a late Mac download, verify both files with `late-macos.yml` in place
of `draft.yml`, then run `sha256sum -c SHA256SUMS-macos` in their directory.

Run `python3 -B -m unittest -v` with Python 3.11 or newer to exercise each
layout, unexpected files, invalid refs and checksum substitutions offline.

## Rust CI for pull requests and development branches

Use these composite actions in ordinary checks after checking out the
caller with `persist-credentials: false`. Pin both steps to the same
reviewed commit of this repository. The release workflows build cleanly
and continue to keep signing credentials out of caches.

```yaml
- uses: eq-p99-tools/release-workflows/actions/rust-ci@FULL_COMMIT_SHA
  with:
    components: rustfmt,clippy
- uses: eq-p99-tools/release-workflows/actions/tauri-checks@FULL_COMMIT_SHA
```

The first step selects stable Rust by default. Pass `toolchain: file` to
honor `rust-toolchain.toml` or name an exact version. `components` and
`targets` accept comma-separated lists. Use `shared-key` only for jobs
that share compatible dependencies and compiler settings.

The second step is for Tauri apps. It installs WebKit dependencies on
Ubuntu and runs formatting, locked tests and Clippy. Set
`linux-audio-xdo: 'true'` to install ALSA and libxdo too. Each caller
owns its matrix and platform checks. Use `tauri-frontend` with
`manager: npm` or `manager: pnpm` and `check: 'true'` for frontend CI.
For packaging, `dependencies-only: 'true'` on `tauri-checks` installs
the same libraries without running the workspace checks again.

### Cache ownership

Pull requests restore dependencies without saving a cache. Successful pushes
and manual runs on the repository's default branch save one. Pass
`cache-branch` to `rust-ci` when development happens on another branch.
Tags skip the cache. Each repository retains its own caches under GitHub's
size and inactivity limits.

Keep workspace crates, installed Cargo binaries, release outputs and
signing material out of the cache. Compare cold and warm builds on the
same OS and toolchain before expanding the cache.
