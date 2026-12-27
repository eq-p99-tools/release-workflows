"""Offline checks with invented applications. Callers test their own inputs."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
import zipfile

import release as r

SHA = "a" * 40
TAG = "v2.1.0-rc.6"
EXE, IMAGE = b"MZwindows", b"\x7fELF\x02\x01\x01\x00AI\x02linux"
DEST, BINARIES = Path("reviewed/files"), Path("reviewed/binaries")
# One caller zips its executable and leaves the records to the shared workflow.
ZIPPED = dict(FILES="demo-{version}.zip\ndemo-{version}.AppImage\n\n", EXECUTABLE="demo-{version}.exe")
# Another stages its own notices, metadata and records with plain downloads.
STAGED = dict(FILES="tool-{tag}.exe\ntool-{tag}.AppImage\nLICENSE\nSOURCE_COMMIT\ntool.json\nSHA256SUMS")


def environment(tag=TAG, **inputs):
    return {"GITHUB_SHA": SHA, "GITHUB_REF": "refs/tags/" + tag, "GITHUB_REF_NAME": tag,
            "GITHUB_EVENT_NAME": "push", "GITHUB_REF_PROTECTED": "true", "GITHUB_REPOSITORY": "someone/demo",
            "GITHUB_RUN_ID": "42", "GITHUB_OUTPUT": "output", "GH_TOKEN": "mock", "GITHUB_STEP_SUMMARY": "summary",
            "TITLE": "{version}", "VERSION_MANIFEST": "Cargo.toml", **inputs}


def sums(folder, names):
    return "".join(f"{hashlib.sha256((folder / n).read_bytes()).hexdigest()}  {n}\n" for n in names).encode()


def zip_file(path, members):
    path.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(path, "w") as archive:
        for name, data in members:
            archive.writestr(name, data)


class Workspace(unittest.TestCase):
    def setUp(self):
        self.enterContext(contextlib.chdir(self.enterContext(tempfile.TemporaryDirectory())))
        Path("reviewed").mkdir()

    def use(self, tag=TAG, **inputs):
        self.enterContext(patch.dict(os.environ, environment(tag, **inputs), clear=True))

    def zipped(self):
        self.use(**ZIPPED)
        zip_file(Path("inputs/windows/demo-2.1.0-rc.6.zip"), [("demo-2.1.0-rc.6.exe", EXE)])
        Path("inputs/linux").mkdir()
        Path("inputs/linux/demo-2.1.0-rc.6.AppImage").write_bytes(IMAGE)

    def staged(self):
        self.use(**STAGED)
        folder = Path("inputs")
        folder.mkdir()
        for name, data in [(f"tool-{TAG}.exe", EXE), (f"tool-{TAG}.AppImage", IMAGE), ("LICENSE", b"text"),
                           ("SOURCE_COMMIT", (SHA + "\n").encode()), ("tool.json", b"{}")]:
            (folder / name).write_bytes(data)
        self.names, _ = r.packages(TAG)
        (folder / "SHA256SUMS").write_bytes(sums(folder, self.names[:-1]))
        return folder

    def reject(self, error):
        with tempfile.TemporaryDirectory() as work, self.assertRaisesRegex(ValueError, error):
            r.prepare(TAG, SHA, Path("inputs"), Path(work) / "out", Path(work) / "bin")


class ValidateTests(Workspace):
    def test_refs(self):
        for tag in ("v0.1.0", "v1.2.3", "v10.0.1", "v0.1.2-rc.1", "v2.0.0-rc.10"):
            env = environment(tag)
            self.assertEqual(r.identity(env), (tag, SHA))
            for key, value in [("GITHUB_REF", "refs/heads/main"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
                               ("GITHUB_REF_PROTECTED", "false"), ("GITHUB_SHA", "main")]:
                with self.assertRaises(ValueError):
                    r.identity(dict(env, **{key: value}))
        for tag in ("1.2.3", "v1.2", "v01.2.3", "v1.2.3-beta", "v1.2.3-beta.1", "v1.2.3-rc1",
                    "v1.2.3-rc.01", "v1.2.3-rc.1+local", "v1.2.3\n"):
            with self.subTest(tag=tag), self.assertRaises(ValueError):
                r.identity(environment(tag))

    def source(self, **files):
        for name, text in files.items():
            path = Path("source", *name.split("__")).with_suffix(".toml")
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text)

    def validate(self, runs=(), **inputs):
        Path("event").write_text('{"created":true,"deleted":false}')
        def api(path):
            self.calls.append(path)
            return {"workflow_runs": list(runs)} if path else {"default_branch": "trunk"}
        self.calls = []
        env = environment(GITHUB_EVENT_PATH="event", **inputs)
        with patch.dict(os.environ, env, clear=True), patch.object(r, "check_remote"), \
                patch.object(r, "api", api), patch.object(r, "run", return_value=SHA) as run, \
                patch.object(r, "output") as output:
            r.validate()
        run.assert_called_with("git", "-C", "source", "merge-base", "--is-ancestor", SHA,
                               "refs/remotes/origin/" + (inputs.get("BRANCH") or "trunk"))
        return output.call_args.kwargs

    def test_branch_defaults_to_the_callers_own(self):
        self.source(Cargo='[workspace.package]\nversion="2.1.0-rc.6"')
        expected = dict(source=SHA, tag=TAG, version="2.1.0-rc.6", ci="")
        self.assertEqual(self.validate(BRANCH=""), expected)
        self.assertEqual(self.validate(BRANCH="next"), expected)
        self.assertEqual(self.calls, [])

    def test_version_follows_the_named_manifest(self):
        self.source(Cargo='[workspace.package]\nversion="2.1.0-rc.6"',
                    app__Cargo='[package]\nname="demo"\nversion.workspace=true',
                    old__Cargo='[package]\nname="old"\nversion="2.1.0"')
        self.validate(VERSION_MANIFEST="app/Cargo.toml")
        for manifest, error in [("old/Cargo.toml", "Cargo version"), ("../Cargo.toml", "outside"), ("", "Name a")]:
            with self.subTest(manifest=manifest), self.assertRaisesRegex(ValueError, error):
                self.validate(VERSION_MANIFEST=manifest)
        self.source(Cargo='[package]\nname="demo"\nversion="2.1.0"')
        with self.assertRaisesRegex(ValueError, "Cargo version"):
            self.validate()
        self.validate(VERSION_MANIFEST="none")

    def test_required_ci_run(self):
        self.source(Cargo='[package]\nversion="2.1.0-rc.6"')
        good = {"id": 43, "head_sha": SHA, "conclusion": "success"}
        self.assertEqual(self.validate([good], CI_WORKFLOW="ci.yml", BRANCH="next/2")["ci"], "43")
        self.assertEqual(self.calls, [f"actions/workflows/ci.yml/runs?branch=next%2F2&event=push&head_sha={SHA}"])
        for runs in ([], [dict(good, conclusion="failure"), good], [dict(good, head_sha="b" * 40)]):
            with self.assertRaisesRegex(ValueError, "successful ci.yml"):
                self.validate(runs, CI_WORKFLOW="ci.yml")

    def test_unchanged_ref_and_draft(self):
        self.use()
        with patch.object(r, "api", return_value={"sha": "b" * 40}):
            with self.assertRaisesRegex(ValueError, "target"):
                r.check_remote("v1.0.0", SHA)
        with patch.object(r, "api", return_value={"sha": SHA}), \
                patch.object(r, "run", return_value='[[],[{"tag_name":"v1.0.0"}]]'):
            with self.assertRaisesRegex(ValueError, "already"):
                r.check_remote("v1.0.0", SHA)


class PackageTests(Workspace):
    def test_file_list(self):
        for files, exe, error in [("", "", "distinct"), ("a.exe\na.exe", "", "distinct"), ("../a.exe", "", "name"),
                                  ("a b.exe", "", "name"), ("{other}.exe", "", "name"), ("a.zip", "", "executable"),
                                  ("a.exe", "a.exe", "executable"), ("a.zip\nb.zip", "a.exe", "executable")]:
            with self.subTest(files=files, exe=exe), patch.dict(os.environ, FILES=files, EXECUTABLE=exe):
                with self.assertRaisesRegex(ValueError, error):
                    r.packages(TAG)

    def test_records_are_generated_in_the_callers_order(self):
        self.zipped()
        r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
        names = ["demo-2.1.0-rc.6.zip", "demo-2.1.0-rc.6.AppImage"]
        self.assertEqual((DEST / "SHA256SUMS").read_bytes(), sums(DEST, names))
        self.assertEqual({p.name for p in DEST.iterdir()}, {*names, "SHA256SUMS"})
        self.assertEqual((BINARIES / "demo-2.1.0-rc.6.exe").read_bytes(), EXE)
        for name in names:
            source, = Path("inputs").rglob(name)
            self.assertEqual((DEST / name).read_bytes(), source.read_bytes())

    def test_source_commit_can_be_added_outside_the_checksums(self):
        self.zipped()
        os.environ["SOURCE_COMMIT_FILE"] = "true"
        r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
        self.assertEqual((DEST / "SOURCE_COMMIT").read_text(), SHA + "\n")
        self.assertNotIn("SOURCE_COMMIT", (DEST / "SHA256SUMS").read_text())

    def test_exact_artifacts(self):
        self.zipped()
        extra = Path("inputs/macos/demo-2.1.0-rc.6.dmg")
        extra.parent.mkdir()
        extra.write_bytes(b"dmg")
        self.reject("Unexpected or missing")
        with patch.dict(os.environ, FILES=ZIPPED["FILES"] + "demo-{version}.dmg"):
            r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
            self.assertEqual(len((DEST / "SHA256SUMS").read_text().splitlines()), 3)
            extra.unlink()
            self.reject("Unexpected or missing")
        image = Path("inputs/linux/demo-2.1.0-rc.6.AppImage")
        copy = Path("inputs/macos", image.name)
        copy.write_bytes(b"other")
        self.reject("same file")
        copy.unlink()
        copy.symlink_to(image.resolve())
        self.reject("link")
        copy.unlink()
        image.write_bytes(b"invalid")
        self.reject("Invalid AppImage")

    def test_zip_holds_only_the_named_executable(self):
        self.zipped()
        package, = Path("inputs").rglob("*.zip")
        exe = "demo-2.1.0-rc.6.exe"
        for members in ([(exe, EXE), ("extra.txt", b"x")], [("folder/" + exe, EXE)], [("demo.exe", EXE)]):
            zip_file(package, members)
            self.reject("Unexpected ZIP")
        zip_file(package, [(exe, b"script")])
        self.reject("Invalid Windows")

    def test_supplied_records_must_match(self):
        folder = self.staged()
        r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
        for name in self.names:
            self.assertEqual((DEST / name).read_bytes(), (folder / name).read_bytes())
        self.assertEqual(list(BINARIES.iterdir()), [])
        for name in self.names:
            with self.subTest(name=name):
                path = folder / name
                data = path.read_bytes()
                path.unlink()
                self.reject("missing")
                path.write_bytes(data + b"!")
                self.reject("Checksum")
                path.write_bytes(data)
        record = folder / "SHA256SUMS"
        record.write_bytes(b"".join(reversed(record.read_bytes().splitlines(keepends=True))))
        self.reject("Checksum")
        for name, data, error in [("SOURCE_COMMIT", b"b" * 40 + b"\n", "Wrong revision"),
                                  (self.names[0], b"script", "Invalid Windows"), ("LICENSE", b"", "Invalid file")]:
            path = folder / name
            initial = path.read_bytes()
            path.write_bytes(data)
            record.write_bytes(sums(folder, self.names[:-1]))
            self.reject(error)
            path.write_bytes(initial)


class DraftTests(Workspace):
    def notes(self, previous=""):
        path = Path("notes/release-notes.json")
        path.parent.mkdir()
        path.write_text(json.dumps(dict(repository="someone/demo", source=SHA, tag=TAG, previous=previous,
                                        text="## Features\n\n- Added.")))
        os.environ["NOTES_SHA256"] = r.digest(path)

    def draft(self, files, attested):
        with patch.object(r, "check_remote"), patch.object(r, "verify_file") as verify, \
                patch.object(r.subprocess, "check_output") as post, \
                patch.object(r.http.client, "HTTPSConnection") as connection, patch.object(r, "api") as api:
            verify.side_effect = [None] * (len(attested) - 1) + [ValueError("unattested")]
            with self.assertRaisesRegex(ValueError, "unattested"):
                r.release(TAG, SHA)
            verify.reset_mock(side_effect=True)
            with patch.dict(os.environ, NOTES_SHA256="0" * 64), self.assertRaisesRegex(ValueError, "notes digest"):
                r.release(TAG, SHA)
            post.assert_not_called()
            verify.reset_mock()
            item = {"id": 1, "html_url": "mock", "assets": [
                {"name": f, "digest": "sha256:" + r.digest(DEST / f), "state": "uploaded"} for f in files]}
            def create(*args, **kwargs):
                item.update(json.loads(kwargs["input"]))
                return json.dumps(item).encode()
            post.side_effect = create
            api.side_effect = [item, {"sha": SHA}]
            def response(name):
                stream = io.BytesIO(json.dumps({"name": name}).encode())
                stream.status = 201
                return stream
            connection.return_value.getresponse.side_effect = [response(f) for f in files]
            r.release(TAG, SHA)
            self.assertEqual([c.args for c in verify.call_args_list], [(p, SHA) for p in attested])
            self.assertIn("repos/someone/demo/releases", post.call_args.args[0])
            body = json.loads(post.call_args.kwargs["input"])
            self.assertEqual((body["tag_name"], body["target_commitish"]), (TAG, SHA))
            self.assertIs(body["draft"], True)
            self.assertIs(body["prerelease"], True)
            self.assertFalse(body["generate_release_notes"])
            uploads = [(c.args[1].split("?name=")[1], c.args[3]["Content-Type"])
                       for c in connection.return_value.request.call_args_list]
            self.assertEqual([name for name, _ in uploads], files)
            return body, dict(uploads)

    def test_zipped_release_with_every_link(self):
        self.zipped()
        os.environ.update(SOURCE_COMMIT_FILE="true", TITLE="Demo {tag}", CI_RUN="43", VERIFY_GUIDE="docs/verify.md")
        r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
        self.notes(previous="v2.1.0-rc.5")
        files = ["demo-2.1.0-rc.6.zip", "demo-2.1.0-rc.6.AppImage", "SHA256SUMS", "SOURCE_COMMIT"]
        body, types = self.draft(files, [BINARIES / "demo-2.1.0-rc.6.exe"] + [DEST / f for f in files])
        self.assertEqual(body["name"], "Demo " + TAG)
        base = "https://github.com/someone/demo"
        self.assertEqual(body["body"], f"## Features\n\n- Added.\n\n[Source]({base}/tree/{SHA})"
                         f" \u00b7 [Build and provenance]({base}/actions/runs/42)"
                         f" \u00b7 [Tests]({base}/actions/runs/43)"
                         f" \u00b7 [Verify your download]({base}/blob/{SHA}/docs/verify.md)"
                         f" \u00b7 [Full changelog]({base}/compare/v2.1.0-rc.5...{TAG})")
        self.assertEqual(types[files[0]], "application/zip")

    def test_staged_release_with_defaults(self):
        self.staged()
        r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
        self.notes()
        body, types = self.draft(self.names, [DEST / f for f in self.names])
        self.assertEqual(body["name"], "2.1.0-rc.6")
        base = "https://github.com/someone/demo"
        self.assertEqual(body["body"], f"## Features\n\n- Added.\n\n[Source]({base}/tree/{SHA})"
                         f" \u00b7 [Build and provenance]({base}/actions/runs/42)")
        self.assertEqual([types[f] for f in self.names], ["application/octet-stream", "application/vnd.appimage",
                         "text/plain", "text/plain", "application/json", "text/plain"])

    def test_announce_the_delayed_download_even_before_it_exists(self):
        self.staged()
        os.environ.update(LATE_MACOS="demo-{tag}.dmg",
                          SIGNER_REPOSITORY="shared/workflows", SIGNER_SHA="c" * 40)
        r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
        self.notes()
        body, types = self.draft(self.names, [DEST / f for f in self.names])
        self.assertIn("may arrive later", body["body"])
        self.assertNotIn(f"demo-{TAG}.dmg", types)

    def test_changed_files_are_refused_before_attestation_checks(self):
        self.staged()
        r.prepare(TAG, SHA, Path("inputs"), DEST, BINARIES)
        (DEST / "LICENSE").write_bytes(b"changed")
        with patch.object(r, "verify_file") as verify, self.assertRaisesRegex(ValueError, "Checksum"):
            r.release(TAG, SHA)
        verify.assert_not_called()

    def test_signer_is_the_running_workflow(self):
        self.use(SIGNER_REPOSITORY="shared/workflows", SIGNER_SHA="c" * 40)
        with patch.object(r.subprocess, "run") as run:
            run.return_value.returncode = 0
            r.verify_file(Path("file"), SHA)
        cmd = run.call_args.args[0]
        self.assertEqual(cmd[cmd.index("--signer-workflow") + 1], "shared/workflows/.github/workflows/draft.yml")
        self.assertEqual(cmd[cmd.index("--signer-digest") + 1], "c" * 40)
