import contextlib
import json
import tempfile
import unittest
from unittest.mock import patch
from pathlib import Path
import zipfile
import release as r

SHA = "a" * 40


def environment(app, tag):
    return dict(APP=app, GITHUB_SHA=SHA, GITHUB_REF="refs/tags/" + tag,
                GITHUB_REF_NAME=tag, GITHUB_EVENT_NAME="push", GITHUB_REF_PROTECTED="true",
                GITHUB_REPOSITORY="eq-p99-tools/" + r.PROJECTS[app][0])


class ReleaseTests(unittest.TestCase):
    def test_native_proxy_history(self):
        app, branch, *_ = r.identity(environment("proxy", "v2.0.1"))
        self.assertEqual((app, branch), ("proxy", "main"))

    def test_refs(self):
        for app, tag in (("launcher", "v0.1.0-rc.2"), ("ma", "v1.2.3"), ("ma", "v0.1.2-rc.1"),
                         ("proxy", "v2.0.0-rc.1"),
                         ("ninjalooter", "v2.0.0-rc.1"), ("ninjalooter", "v10.0.1")):
            env = environment(app, tag)
            self.assertEqual(r.identity(env)[2], tag)
            for key, value in [("GITHUB_REF", "refs/heads/main"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
                               ("GITHUB_REF_PROTECTED", "false"), ("GITHUB_REPOSITORY", "different/fork")]:
                with self.assertRaises(ValueError):
                    r.identity(dict(env, **{key: value}))
        for app, tag in (("launcher", "v01.2.3"), ("launcher", "v1.0.0-rc1"),
                         ("proxy", "v1.2.3"), ("ma", "v1.2.3-beta"), ("ma", "v1.2.3-rc.01"),
                         ("ma", "v1.2.3-rc1"), ("ma", "v1.2.3-rc.1+local"), ("ma", "v1.2.3\n"),
                         ("ninjalooter", "v1.18.5"), ("ninjalooter", "v2.0.0-rc1"),
                         ("ninjalooter", "v2.0.0-rc.01"), ("ninjalooter", "v2.0.0-beta")):
            with self.assertRaises(ValueError):
                r.identity(environment(app, tag))

    def test_ninja_release_source(self):
        env = environment("ninjalooter", "v2.0.0-rc.1")
        env["GITHUB_EVENT_PATH"] = "event"
        docs = {"event": b'{"created":true,"deleted":false}',
                "source/Cargo.toml": b'[workspace.package]\nversion="2.0.0-rc.1"',
                "source/src-tauri/Cargo.toml": b'[package]\nname="ninjalooter"\nversion.workspace=true'}
        def read(p):
            return docs[p.as_posix()]
        with patch.dict(r.os.environ, env), patch.object(Path, "read_bytes", read), \
                patch.object(Path, "read_text", lambda p: read(p).decode()), \
                patch.object(r, "check_remote"), patch.object(r, "output"), \
                patch.object(r, "run", return_value=SHA) as run, patch.object(r, "api") as api:
            for default, branch in (("master", "rust"), ("rust", "rust"), ("main", "main")):
                api.return_value = {"default_branch": default}
                r.validate()
                run.assert_called_with("git", "-C", "source", "merge-base", "--is-ancestor",
                                       SHA, "refs/remotes/origin/" + branch)
            api.return_value = {"default_branch": "python"}
            with self.assertRaisesRegex(ValueError, "branch policy"):
                r.validate()
            api.return_value = {"default_branch": "rust"}
            docs["source/src-tauri/Cargo.toml"] = b'[package]\nname="ninjalooter"\nversion="2.0.0-rc.1"'
            with self.assertRaisesRegex(ValueError, "workspace version"):
                r.validate()
            docs["source/Cargo.toml"] = b'[workspace.package]\nversion="2.0.0"'
            with self.assertRaisesRegex(ValueError, "Cargo version mismatch"):
                r.validate()

    def test_unchanged_ref_and_draft(self):
        with patch.object(r, "api", return_value={"sha": "b" * 40}):
            with self.assertRaisesRegex(ValueError, "target"):
                r.check_remote("v1.0.0", SHA)
        with patch.object(r, "api", return_value={"sha": SHA}), patch.dict(r.os.environ, GITHUB_REPOSITORY="x"), \
                patch.object(r, "run", return_value='[[],[{"tag_name":"v1.0.0"}]]'):
            with self.assertRaisesRegex(ValueError, "already"):
                r.check_remote("v1.0.0", SHA)

    def test_ninja_draft_requires_provenance_before_post(self):
        tag = "v2.0.0-rc.1"
        env = environment("ninjalooter", tag)
        env["INCLUDE_MACOS"] = "true"
        env["GITHUB_RUN_ID"] = "42"
        stem = "ninjalooter-2.0.0-rc.1"
        files = [stem + ext for ext in (".zip", "-x86_64.AppImage", "-universal.dmg")] + ["SHA256SUMS"]
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), patch.dict(r.os.environ, env), \
                patch.object(r, "check_remote"), patch.object(r, "verify_file") as verify, \
                patch.object(r.subprocess, "check_output", side_effect=RuntimeError("stop before upload")) as post:
            dest, binaries = Path("reviewed/files"), Path("reviewed/binaries")
            dest.mkdir(parents=True)
            binaries.mkdir()
            for f in files:
                (dest / f).write_bytes(b"fixture")
            (binaries / (stem + ".exe")).write_bytes(b"MZ")
            verify.side_effect = ValueError("unattested")
            with self.assertRaisesRegex(ValueError, "unattested"):
                r.release("ninjalooter", tag, SHA)
            post.assert_not_called()
            verify.side_effect = None
            notes = Path("notes/release-notes.json")
            notes.parent.mkdir()
            with self.assertRaisesRegex(ValueError, "Missing or oversized"):
                r.release("ninjalooter", tag, SHA)
            notes.write_text(json.dumps(dict(repository=r.os.environ["GITHUB_REPOSITORY"], source=SHA, tag=tag,
                                             previous="", text="## Features\n\n- Test.")))
            with self.assertRaisesRegex(ValueError, "Wrong notes digest"):
                r.release("ninjalooter", tag, SHA)
            post.assert_not_called()
            r.os.environ["NOTES_SHA256"] = r.digest(notes)
            verify.reset_mock(side_effect=True)
            with self.assertRaisesRegex(RuntimeError, "stop before upload"):
                r.release("ninjalooter", tag, SHA)
            self.assertEqual([c.args for c in verify.call_args_list],
                             [(binaries / (stem + ".exe"), SHA)] + [(dest / f, SHA) for f in files])
            self.assertIn("repos/eq-p99-tools/ninjalooter/releases", post.call_args.args[0])
            body = json.loads(post.call_args.kwargs["input"])
            self.assertTrue(body["draft"] and body["prerelease"])
            self.assertEqual(body["name"], "2.0.0-rc.1")
            self.assertFalse(body["generate_release_notes"])
            base = "https://github.com/eq-p99-tools/ninjalooter"
            self.assertEqual(body["body"], "## Features\n\n- Test.\n\n"
                             f"[Source]({base}/tree/{SHA}) \u00b7 [Build and provenance]({base}/actions/runs/42)")
            self.assertEqual((body["tag_name"], body["target_commitish"]), (tag, SHA))

    def test_launcher_and_proxy_use_exact_preview_and_links(self):
        tag = "v2.1.0-rc.6"
        for app in ("launcher", "proxy"):
            env = dict(environment(app, tag), INCLUDE_MACOS="false", GITHUB_RUN_ID="44", CI_RUN="43")
            with self.subTest(app=app), tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), \
                    patch.dict(r.os.environ, env), patch.object(r, "check_remote"), \
                    patch.object(r, "verify_file"), patch.object(r.subprocess, "check_output",
                    side_effect=RuntimeError("stop before upload")) as post:
                dest = Path("reviewed/files")
                dest.mkdir(parents=True)
                binaries = Path("reviewed/binaries")
                binaries.mkdir()
                (binaries / r.windows_exe(app, tag)).write_bytes(b"MZ")
                for files in r.inventory(app, tag).values():
                    for name in files:
                        (dest / name).write_bytes(b"fixture")
                (dest / "SHA256SUMS").write_bytes(b"fixture")
                if app == "launcher":
                    (dest / "SOURCE_COMMIT").write_bytes(b"fixture")
                notes = Path("notes/release-notes.json")
                notes.parent.mkdir()
                notes.write_text(json.dumps(dict(repository=r.os.environ["GITHUB_REPOSITORY"], source=SHA, tag=tag,
                                                 previous="v2.1.0-rc.5", text="## Features\n\n- Added.")))
                r.os.environ["NOTES_SHA256"] = r.digest(notes)
                with self.assertRaisesRegex(RuntimeError, "stop before upload"):
                    r.release(app, tag, SHA)
                payload = json.loads(post.call_args.kwargs["input"])
                self.assertFalse(payload["generate_release_notes"])
                base = "https://github.com/" + env["GITHUB_REPOSITORY"]
                expected = (f"## Features\n\n- Added.\n\n[Source]({base}/tree/{SHA})"
                            f" · [Build and provenance]({base}/actions/runs/44)")
                if app == "launcher":
                    expected += (f" · [Tests]({base}/actions/runs/43)"
                                 f" · [Verify your download]({base}/blob/{SHA}/.github/RELEASE.md)")
                self.assertEqual(payload["body"], expected + f" · [Full changelog]({base}/compare/v2.1.0-rc.5...{tag})")

    def test_explicit_platforms(self):
        for value in ("", "0", "no"):
            with patch.dict(r.os.environ, INCLUDE_MACOS=value):
                with self.assertRaisesRegex(ValueError, "macOS selection"):
                    r.inventory("proxy", "v2.0.0")

    @patch.dict(r.os.environ, INCLUDE_MACOS="true")
    def test_packages(self):
        for app in r.PROJECTS.keys() - {"ma"}:
            with self.subTest(app=app), tempfile.TemporaryDirectory() as temp:
                d = Path(temp)
                spec = r.inventory(app, "v2.0.0")
                for name, files in spec.items():
                    root = d / "in" / name
                    root.mkdir(parents=True)
                    for f in files:
                        p = root / f
                        if f.endswith(".zip"):
                            with zipfile.ZipFile(p, "w") as z:
                                if app == "launcher":
                                    z.writestr("eq-launcher.exe", b"MZ")
                                elif app == "ninjalooter":
                                    z.writestr("ninjalooter-2.0.0.exe", b"MZ")
                                else:
                                    z.writestr("P99LoginProxy-2.0.0.exe", b"MZ")
                        elif f.endswith("AppImage"):
                            p.write_bytes(b"\x7fELF\x02\x01\x01\x00AI\x02")
                        else:
                            p.write_bytes(b"package")
                def prepare(n):
                    r.prepare(app, "v2.0.0", SHA, d / "in", d / ("files" + n), d / ("bin" + n))
                prepare("1")
                sums = (d / "files1/SHA256SUMS").read_text().splitlines()
                self.assertEqual(len(sums), 3)
                mac_folder, = [d / "in" / k for k, names in spec.items() if names[0].endswith(".dmg")]
                with patch.dict(r.os.environ, INCLUDE_MACOS="false"):
                    with self.assertRaisesRegex(ValueError, "Wrong input artifacts"):
                        prepare("extra")
                    mac_folder.rename(d / "mac")
                    prepare("pair")
                    self.assertEqual((d / "filespair/SHA256SUMS").read_text().splitlines(), sums[:2])
                    self.assertFalse(list((d / "filespair").glob("*.dmg")))
                with self.assertRaisesRegex(ValueError, "Wrong input artifacts"):
                    prepare("missing")
                (d / "mac").rename(mac_folder)
                if app == "launcher":
                    self.assertEqual((d / "files1/SOURCE_COMMIT").read_bytes(), (SHA + "\n").encode())
                    self.assertEqual((d / "bin1/eq-launcher.exe").read_bytes(), b"MZ")
                    package = d / "in/package-Windows/eq-launcher-v2.0.0-windows-x64.zip"
                    self.assertEqual((d / "files1" / package.name).read_bytes(), package.read_bytes())
                    with zipfile.ZipFile(package, "a") as archive:
                        archive.writestr("SOURCE_COMMIT", SHA + "\n")
                    with self.assertRaisesRegex(ValueError, "Unexpected ZIP"):
                        prepare("extra")
                    with zipfile.ZipFile(package, "w") as archive:
                        archive.writestr("folder/eq-launcher.exe", b"MZ")
                    with self.assertRaisesRegex(ValueError, "Unexpected ZIP"):
                        prepare("nested")
                if app == "proxy":
                    self.assertEqual([line[66:] for line in sums], ["P99LoginProxy-2.0.0.zip",
                        "P99LoginProxy-2.0.0-x86_64.AppImage", "P99LoginProxy-2.0.0-universal.dmg"])
                if app == "ninjalooter":
                    self.assertEqual([line[66:] for line in sums], ["ninjalooter-2.0.0.zip",
                        "ninjalooter-2.0.0-x86_64.AppImage", "ninjalooter-2.0.0-universal.dmg"])
                    self.assertEqual((d / "bin1/ninjalooter-2.0.0.exe").read_bytes(), b"MZ")
                    package = d / "in/windows-release/ninjalooter-2.0.0.zip"
                    with zipfile.ZipFile(package, "a") as archive:
                        archive.writestr("extra.exe", b"MZ")
                    with self.assertRaisesRegex(ValueError, "Unexpected ZIP"):
                        prepare("extra")
                (root / "unexpected").write_bytes(b"extra")
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    prepare("2")
                (root / "unexpected").unlink()
                (root / files[0]).unlink()
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    prepare("4")
