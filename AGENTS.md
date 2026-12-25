# Contributing to release-workflows with a coding agent

This is what a pull request needs before we merge it. It is written for coding agents and
holds for people too. Read all of it and the [README](README.md) before you write code.

In short: other repositories hand this code their release files and signing rights. It knows
none of them, trusts nothing it is given, and stops when anything is not exactly as declared.

## Before you start

- Look through the open pull requests for the same work. You need no issue: open a pull
  request.
- Callers pin a commit for releases. Their ordinary checks may follow the `v1` tag, which only a
  maintainer moves. So a merge changes nothing for them by itself, and an input you rename or
  remove breaks them when they move.

## Set up

You need Python 3.12 on Linux or Windows x64. On Linux:

```console
python3.12 -m venv ../release-tools
../release-tools/bin/python -I -m pip install --only-binary=:all: --require-hashes -r notes/requirements.txt
../release-tools/bin/python -B -m unittest -v
```

In PowerShell on Windows:

```powershell
py -3.12 -m venv ..\release-tools
..\release-tools\Scripts\python.exe -I -m pip install --only-binary=:all: --require-hashes -r notes/requirements.txt
..\release-tools\Scripts\python.exe -B -m unittest -v
```

The tests work offline. They need no secret, tag or release, and neither do you. Never create a
tag, a release or a signing request to try a change.

## Where a change goes

| Change | Place |
| --- | --- |
| Checks of the tag, the file list, checksums and the draft | `release.py` |
| Release notes and their preview | `notes.py` |
| Jobs, their order and their permissions | `.github/workflows` |
| Steps a caller uses inside its own job, and signing | `actions`, one folder for each |

Keep rules in Python, where they have tests, and let the YAML only pass values on.

## How the workflows must behave

1. **Name no application.** No name, file, branch or exception of a caller belongs in the code,
   the tests or the documents. Use invented ones, such as `example`. Add an input only for a
   choice that any caller could make, never a check for one repository.
2. **Stop when in doubt.** A missing, extra, renamed or changed file, an unexpected ref or an
   answer that can't be read ends the release. Never warn and go on, and never replace or complete
   an existing release.
3. **The bytes that were checked are the bytes that are published.** Keep the chain of digest,
   signature, attestation and checksum whole from the build to the draft.
4. **Give each job the least it needs.** Name its permissions. Only the signing step sees signing
   secrets, and no source, cache or build of a caller runs on a signing runner.
5. **Everything from outside is untrusted**: tags, inputs, file names, archives and notes. In a
   `run` block, pass them through `env`, never with `${{ }}` inside the script. Run Python with
   `-I`.
6. **Pin what you use.** Actions by full commit with the version in a comment, Python packages by
   hash in `notes/requirements.txt`. Checkouts use `persist-credentials: false`.
7. **Old callers keep working.** Give a new input a default that changes nothing. If that can't be,
   say at the top of the pull request what every caller must change together with its pin.
8. **A person publishes.** The workflows only make drafts.
9. **One general rule in one place.** Correct the rule that is wrong. Don't add a second special
   case beside a first.

## Tests

- **Prove each test.** Break the rule, see the test fail for the right reason, then restore it. A
  bug fix needs a test that fails with the old behaviour.
- For each rule, test what passes and what must be refused: one file too many, one too few, a wrong
  name, a changed byte, a tag of the wrong form.
- A change to a workflow or action that no test reaches needs a job in `ci.yml` that runs it, as the
  Rust one has, or a plain word that it was not run.
- Do not weaken, delete or skip a test to get a pass.

## Checks to run

```console
../release-tools/bin/python -B -m unittest -v
bash -n actions/sign-macos/signing.sh
pwsh -NoProfile -File actions/sign-windows/test.ps1
actionlint
```

On Windows, use the PowerShell form of the first. The third needs Windows.
[actionlint](https://github.com/rhysd/actionlint) must be 1.7.12 or newer. It does not know
`job.workflow_repository` and `job.workflow_sha` yet, and should report nothing else.
The automatic checks run all but actionlint. On a first pull request they wait for a maintainer, so
run what you can yourself.

## The pull request

Make one topic complete, with its tests and the README. Leave out unrelated clean-ups and updates of
pinned versions. Keep it a draft until the checks pass. The description is short and in plain words:

1. **What was wrong or missing**, and the cause.
2. **What changes**, and what a caller must do, or that it need do nothing.
3. **What it means for safety**: permissions, secrets, and what can now be published.
4. **Tests and checks**: what is new, what you ran, on which system, with the result.
5. **Not checked**. A real tag, signing and a draft on GitHub can't be tried in a pull request, so say
   which part of your change only they would show.

Only write what you did. "Not run" is a fine answer.

## Never commit or post

- Certificates, keys, tokens or account identifiers, also expired ones.
- Names of callers' private repositories, environments or people.
- Code copied from any other project, whatever its license. Read how it behaves, then write your own.
  Using a project as a dependency is fine.
- Your own machine's paths, or links to agent sessions and chats, also in commit messages.
