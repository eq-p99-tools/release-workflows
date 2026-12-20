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
        for app, tag in (("launcher", "v0.1.0-rc.2"), ("ma", "v1.2.3"), ("proxy", "v2.0.0-rc.1"),
                         ("ninjalooter", "v2.0.0-rc.1"), ("ninjalooter", "v10.0.1")):
            env = environment(app, tag)
            self.assertEqual(r.identity(env)[2], tag)
            for key, value in [("GITHUB_REF", "refs/heads/main"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
                               ("GITHUB_REF_PROTECTED", "false"), ("GITHUB_REPOSITORY", "different/fork")]:
                with self.assertRaises(ValueError):
                    r.identity(dict(env, **{key: value}))
        for app, tag in (("launcher", "v01.2.3"), ("launcher", "v1.0.0-rc1"),
                         ("proxy", "v1.2.3"), ("ma", "v1.2.3-beta"), ("ma", "v1.2.3\n"),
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

    def test_ma_draft_describes_only_the_windows_inventory(self):
        tag = "v0.2.0"
        env = environment("ma", tag)
        env["GITHUB_RUN_ID"] = "42"
        with tempfile.TemporaryDirectory() as tmp, contextlib.chdir(tmp), patch.dict(r.os.environ, env), \
                patch.object(r, "check_remote"), patch.object(r, "verify_file") as verify, \
                patch.object(r.subprocess, "check_output", side_effect=RuntimeError("stop before upload")) as post:
            dest = Path("reviewed/files")
            dest.mkdir(parents=True)
            for name in r.inventory("ma", tag)["windows-x64"]:
                (dest / name).write_bytes(b"fixture")
            with self.assertRaisesRegex(RuntimeError, "stop before upload"):
                r.release("ma", tag, SHA)
            self.assertEqual(verify.call_count, 5)
            body = json.loads(post.call_args.kwargs["input"])
            self.assertTrue(body["draft"])
            self.assertFalse(body["prerelease"])
            self.assertEqual(body["name"], "Marginal Advantage v0.2.0")
            self.assertIn("Windows x64", body["body"])
            self.assertIn("macOS and Linux are unsupported", body["body"])
            self.assertIn("/tree/" + SHA, body["body"])
            self.assertIn("/actions/runs/42", body["body"])

    def test_ninja_draft_requires_provenance_before_post(self):
        tag = "v2.0.0-rc.1"
        env = environment("ninjalooter", tag)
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
            verify.reset_mock(side_effect=True)
            with self.assertRaisesRegex(RuntimeError, "stop before upload"):
                r.release("ninjalooter", tag, SHA)
            self.assertEqual([c.args for c in verify.call_args_list],
                             [(binaries / (stem + ".exe"), SHA)] + [(dest / f, SHA) for f in files])
            self.assertIn("repos/eq-p99-tools/ninjalooter/releases", post.call_args.args[0])
            body = json.loads(post.call_args.kwargs["input"])
            self.assertTrue(body["draft"] and body["prerelease"])
            self.assertEqual((body["tag_name"], body["target_commitish"]), (tag, SHA))

    def test_packages(self):
        for app in r.PROJECTS:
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
                                    for member in ["LICENSE", "README.md", "THIRD-PARTY-NOTICES.md", "DEPENDENCIES.txt"]:
                                        z.writestr(member, "notice")
                                    z.writestr("SOURCE_COMMIT", SHA + "\n")
                                    z.writestr("eq-launcher.exe", b"MZ")
                                elif app == "ninjalooter":
                                    z.writestr("ninjalooter-2.0.0.exe", b"MZ")
                                else:
                                    z.writestr("P99LoginProxy-2.0.0.exe", b"MZ")
                        elif f.endswith("AppImage"):
                            p.write_bytes(b"\x7fELF\x02\x01\x01\x00AI\x02")
                        elif f == "SHA256SUMS":
                            p.write_bytes("".join(f"{r.digest(root/x)}  {x}\n" for x in files[:-1]).encode())
                        elif f == "SOURCE_COMMIT":
                            p.write_bytes((SHA + "\n").encode())
                        else:
                            p.write_bytes(b"package")
                def prepare(n):
                    r.prepare(app, "v2.0.0", SHA, d / "in", d / ("files" + n), d / ("bin" + n))
                prepare("1")
                sums = (d / "files1/SHA256SUMS").read_text().splitlines()
                self.assertEqual(len(sums), 4 if app == "ma" else 3)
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
                if app == "ma":
                    (root / files[0]).write_bytes(b"substitution")
                    with self.assertRaisesRegex(ValueError, "Checksum"):
                        prepare("3")
                (root / files[0]).unlink()
                with self.assertRaisesRegex(ValueError, "Unexpected"):
                    prepare("4")
