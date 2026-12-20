# Sign one Windows executable

A caller builds the executable without signing privileges. It uploads that file
and passes its SHA-256 through a job output. Use a fresh `windows-2025` job
with a protected `windows-signing` environment, `contents: read` and
`id-token: write`. Require the shared version-tag check and successful build.
Download the single unsigned file from the same run and verify the digest.
Do not check out or run application code in this job.

## Azure setup

Use an approved [Public Trust profile](https://learn.microsoft.com/en-us/azure/artifact-signing/quickstart).
Create a separate workload identity per repository. Grant only
[Artifact Signing Certificate Profile Signer](https://learn.microsoft.com/en-us/azure/artifact-signing/tutorial-assign-roles)
at the individual profile. Do not grant account management or subscription
access. Configure the GitHub OIDC issuer `https://token.actions.githubusercontent.com`,
audience `api://AzureADTokenExchange` and the caller repository's exact
[environment subject](https://docs.github.com/en/actions/reference/security/oidc#immutable-subject-claims).
Check the effective immutable subject setting on every repository.
Restrict the environment to protected release **tags** before granting
signing access. The subject includes the environment name and omits the ref.

Set six GitHub environment variables. No client secret, certificate or
private key is needed. Use a full reviewed commit in place of the example pin.

```yaml
- uses: eq-p99-tools/release-workflows/actions/sign-windows@FULL_REVIEWED_COMMIT
  with:
    path: ${{ runner.temp }}/unsigned/example.exe
  env:
    AZURE_CLIENT_ID: ${{ vars.AZURE_CLIENT_ID }}
    AZURE_TENANT_ID: ${{ vars.AZURE_TENANT_ID }}
    AZURE_SUBSCRIPTION_ID: ${{ vars.AZURE_SUBSCRIPTION_ID }}
    AZURE_SIGNING_ENDPOINT: ${{ vars.AZURE_SIGNING_ENDPOINT }}
    AZURE_SIGNING_ACCOUNT: ${{ vars.AZURE_SIGNING_ACCOUNT }}
    AZURE_SIGNING_PROFILE: ${{ vars.AZURE_SIGNING_PROFILE }}
```

Use the account's regional HTTPS endpoint, account name and profile name.
The action requires a single previously unsigned EXE beneath the runner's
temporary directory or workspace. It signs in place, requires a trusted
Authenticode signer and timestamp, and checks every signature with the Windows
SDK. A missing setting or failed check stops the release. Never fall back to
unsigned packaging. Smoke tests that run the signed result belong on a new
unprivileged runner. Recompute package and executable digests before signing
download metadata.

Run `pwsh -NoProfile -File actions/sign-windows/test.ps1` on Windows with the
.NET Framework compiler to exercise the preflight and rejection paths.
A real release-candidate run is required to test Azure federation and signing.
