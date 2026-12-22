# Desktop release workflows

These workflows build a reviewable chain from a protected version tag to an
unpublished GitHub release. Launcher and MA Client own their native builds.
Proxy and NinjaLooter share the Tauri release workflow.
The shared code checks the tag, verifies package layouts, signs Mac disk
images, attests downloads and checks the bytes on GitHub. Publication is a
separate maintainer decision. No workflow in this repository creates a tag.

| Caller | App key | Version rule | Required branch history |
| --- | --- | --- | --- |
| eq-launcher | launcher | vX.Y.Z or vX.Y.Z-rc.N | main, successful push CI |
| eq-client | ma | vX.Y.Z | main, workspace version |
| p99-login-proxy | proxy | v2.Y.Z with optional prerelease | main, caller stamps version |
| ninjalooter | ninjalooter | vX.Y.Z or vX.Y.Z-rc.N, major 2 or later | rust during the Python migration, then main |

## Platform selection

Windows and Linux are required. Each app passes the boolean
`include-macos: ${{ vars.ENABLE_MACOS == 'true' }}` to its release workflow.
Set the **repository** Actions variable `ENABLE_MACOS` to `true` to restore
that app's macOS checks, packaging, signing and notarization. Leave it unset
to omit the Mac jobs. This repository uses its own variable for native tests.
Both attestation and draft creation reject unexpected or missing packages.
A failed or cancelled Mac build never becomes a two-platform release.

### Tauri apps

Proxy and NinjaLooter pin [tauri-release.yml](.github/workflows/tauri-release.yml)
from a tag-only caller. Pass `app` (`proxy` or `ninjalooter`) and
`include-macos`. Grant contents write, actions read, attestations write
and id-token write to that call. Each job narrows its own permissions.
The caller's protected environments hold its signing credentials.
The signing jobs check out only this repository at the workflow revision.
No caller source, cache, or app build runs on a signing runner.

The shared workflow uses npm and the pinned Rust toolchain file for Proxy,
and pnpm with stable Rust for NinjaLooter. The proxy keeps WebView2 validation
and version stamping. NinjaLooter uses the checked-in workspace version. The caller owns the tag filter,
version, app tests, packaging scripts and platform setting.

### EQ Launcher

Use `app: launcher` for both reusable workflows. The Windows build must
check the executable's `--version` output against the tag and source commit
before signing. Package only the signed `eq-launcher.exe` at the root of
`eq-launcher-vX.Y.Z-windows-x64.zip` in the `package-Windows` artifact.
The draft workflow generates a separate `SOURCE_COMMIT` from the validated
revision and attests it alongside the downloads and extracted executable.

### Marginal Advantage

Use `app: ma` for both reusable workflows. After the Windows signing and
verification job and the **entire** Linux AppImage workflow (including all
smoke tests) succeed, run a read-only collection job in the verified source
checkout. Download that run's `windows-x64` and `linux-x64-appimage` artifacts
into separate directories. Pass the jobs' `signed-sha256` and `digest` outputs
to `contrib/release_metadata.py stage` with the validated tag, commit and
`GITHUB_RUN_ID`. See the [client staging instructions](https://github.com/eq-p99-tools/eq-client/blob/main/contrib/release-metadata.md#staging-windows-and-linux-together).

Upload the contents of the fresh output directory as a single `ma-release`
artifact. For example, a two-platform `v0.2.0` draft requires exactly these seven files.

1. `eq-client-v0.2.0-x86_64-pc-windows-msvc.exe`
2. `eq-client-v0.2.0-x86_64-unknown-linux-gnu.AppImage`
3. `LICENSE`
4. `THIRD-PARTY-NOTICES.md`
5. `SOURCE_COMMIT`
6. `eq-client-release.json`
7. `SHA256SUMS`

The shared workflow checks the first six files against the ordered,
LF-terminated checksum list. It reconstructs the exact schema 1 JSON emitted
by the client (UTF-8, two-space indentation, final LF) from the tag, source,
run ID and measured Windows and Linux downloads. For both targets the installed
executable is the download itself. All seven files receive attestations and
are verified again before draft creation. The Windows-only bootstrap release
remains unchanged. For a signed DMG see [universal releases](#universal-marginal-advantage-disk-image).

For an offline compatibility test, set `EQ_CLIENT_CHECKOUT` to the absolute
path of a trusted client checkout and run `python3 -B -m unittest -v test_ma_release`.
This invokes the real staging command on synthetic binaries without launching them.

### NinjaLooter

Use `app: ninjalooter` with the Tauri release workflow. Push a protected tag only
after the Python release and announcement triggers have been retired for Rust
tags. While the default branch is `master` or `rust`, the tagged commit must
be on `rust`. Once the default is `main`, it must be on `main`. The workspace
version must match the tag without its leading v. The `ninjalooter` package in
`src-tauri/Cargo.toml` must inherit that version.

With macOS enabled, `v2.0.0-rc.1` requires all three artifacts below.
Otherwise omit the macos-release artifact.

| Artifact | Only file |
| --- | --- |
| windows-release | `ninjalooter-2.0.0-rc.1.zip` containing only the signed `ninjalooter-2.0.0-rc.1.exe` at the root |
| linux-release | `ninjalooter-2.0.0-rc.1-x86_64.AppImage` |
| macos-release | `ninjalooter-2.0.0-rc.1-universal.dmg` |

Keep intermediate artifact names outside `*-release`. The draft workflow
generates SHA256SUMS and attests each download and the extracted executable.
Run announcements only after a maintainer publishes the reviewed draft.

## Release notes

Write the release note alongside the change. Each user-facing PR adds one
Markdown file to the app's `changelog.d/`. For example, a file named
`log-folder.feature.md` could contain this line.

> - NinjaLooter now finds the game’s logs automatically when you install it.

Use `<slug>.feature.md` for features, `<slug>.fix.md` for fixes, and
`<slug>.md` for other changes. Slugs can contain letters, digits, periods,
underscores and hyphens. Keep names unique. Describe what users can do or
what changed for them. Existing plain prose gets a bullet automatically.

Call `.github/workflows/notes.yml` from an app's pull request workflow
with the same `app` key and full policy SHA as its release. It previews
changed notes in the Actions summary. An internal PR can omit a note.
A tag push runs the renderer automatically through `draft.yml`.

* For `vX.Y.Z-rc.N`, compare with the highest lower RC number for that
  version in the tagged commit's ancestry. The first RC compares with
  the preceding stable tag. Tags count even if the draft is unpublished.
* Stable versions compare with the latest lower stable ancestor, ignoring
  every RC. Without a baseline all applicable fragments are included.
* Unchanged files are skipped. Corrections replace the earlier text.
  Keep merged fragments tracked. Moving a file to `changelog.d/archive/`
  with its original name keeps the change in the stable notes without
  repeating it in the next RC. A deleted fragment is omitted.
* When adopting mid-series, put previously announced highlights in
  `changelog.d/rollup/` for the first stable draft only. The optional
  `.github/RELEASE_FOOTER.md` holds recurring installation guidance.

The read-only job uses the pinned Towncrier dependencies and template in
`notes/`. It reads Git blobs from the checked revision without importing
app code. The draft job checks the notes artifact digest, repository app,
tag and source commit. It adds source, build and comparison links, preserves
platform guidance, and compares the resulting draft text after upload.

For local testing, install `notes/requirements.txt` with `--require-hashes`
and `--only-binary=:all:` in an isolated CPython 3.12 environment on
Linux x64. Run `python -m unittest -v test_notes` from this repository.

## Windows Authenticode

[Sign one Windows EXE](actions/sign-windows/) on a fresh Windows runner after tag
and source validation. Pin the action to the same reviewed commit as the draft
workflow. Package, checksum and attest the signed bytes. No signing is performed
in ordinary pull request or branch checks.

## Adoption for native builds

1. Protect the release tag pattern against unauthorized creation, changes and
   deletion. Trigger the caller on tag pushes only. Pin every shared reference
   to the same reviewed 40-character commit. Review dependency update PRs as a group.
2. Call `.github/workflows/validate.yml` with the app key and read access to
   contents and actions. Use the returned `source`, `tag` and `version` in build
   jobs. The source must be reachable from the selected branch.
3. Build on hosted runners with read permissions. Match the artifact directories
   and filenames in [inventory](release.py). The MA job supplies its own verified
   checksum file. For launcher and proxy, preserve the ZIP, AppImage and DMG
   order. Keep intermediate artifacts outside the release pattern.
4. On macOS use the [signing action](actions/sign-macos/action.yml) in a fresh
   job protected by the caller's `macos-signing` environment. Restrict the
   environment to protected release tags. Review the source and workflow pins
   before creating the tag. Signing starts automatically without a separate
   deployment approval. Prepare the volume and app before
   the action and run product tests afterward. The action must be the only step
   receiving the three secrets. It requires a disposable GitHub-hosted Mac.
5. Call `.github/workflows/draft.yml` with the same app key after all checks
   and builds, passing the required `include-macos` flag. Grant that call actions read, contents write, attestations write
   and id-token write. Its jobs separate provenance issuance from the release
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
For example, the proxy requests these two hardened runtime exceptions.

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

Run `python3 -B -m unittest -v` with Python 3.11 or newer to exercise each
layout, unexpected files, invalid refs and checksum substitutions offline.

### Universal Marginal Advantage disk image

For three-platform MA drafts the caller passes the SHA-256 of the exact
post-install Mac receipt as `ma-mac-record-sha256`. Both jobs then require
the universal DMG immediately after the AppImage in the checksum list.
Each job reconstructs the receipt from the measured DMG, fixed bundle path,
source and installed executable fields and checks the independent digest.
The receipt stays private to the run. All eight public files require signed
provenance before upload. Callers omitting the input retain the seven-file
inventory and cannot include a DMG.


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
Ubuntu and runs formatting, locked tests and Clippy. NinjaLooter sets
`linux-audio-xdo: 'true'` to install ALSA and libxdo too. Each caller
owns its matrix and platform checks. Use `tauri-frontend` with
`manager: npm` or `manager: pnpm` and `check: 'true'` for frontend CI.
For packaging, `dependencies-only: 'true'` on `tauri-checks` installs
the same libraries without running the workspace checks again.

### Cache ownership

Pull requests restore dependencies without saving a cache. Successful
pushes to `main` warm the launcher, MA Client and proxy caches. MA Client
also runs its full suite manually, so a dispatch on `main` may save a
cache. NinjaLooter uses `rust` during the rewrite. Update the writer
branch when it moves to `main`. Tags skip the cache. Each repository
retains its own caches under GitHub's size and inactivity limits.

Keep workspace crates, installed Cargo binaries, release outputs and
signing material out of the cache. Compare cold and warm builds on the
same OS and toolchain before expanding the cache.
