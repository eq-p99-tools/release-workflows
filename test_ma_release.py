"""Offline checks for the Marginal Advantage inventories."""
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest.mock import patch

import release as r

TAG = "v0.2.0"
SHA = "a" * 40
EXE = "eq-client-v0.2.0-x86_64-pc-windows-msvc.exe"
IMAGE = "eq-client-v0.2.0-x86_64-unknown-linux-gnu.AppImage"
DMG = "eq-client-v0.2.0-universal-apple-darwin.dmg"
META = "eq-client-release.json"
FILES = [EXE, IMAGE, "LICENSE", "THIRD-PARTY-NOTICES.md", "SOURCE_COMMIT", META, "SHA256SUMS"]
INPUT = Path("inputs/ma-release")
DEST = Path("reviewed/files")


def checksums(folder, names):
    data = "".join(f"{hashlib.sha256((folder / name).read_bytes()).hexdigest()}  {name}\n" for name in names)
    (folder / "SHA256SUMS").write_bytes(data.encode())


def write_meta(doc, files=FILES):
    (INPUT / META).write_bytes((json.dumps(doc, indent=2) + "\n").encode())
    checksums(INPUT, files[:-1])


def fixture(tag=TAG):
    files = [name.replace(TAG, tag) for name in FILES]
    INPUT.mkdir(parents=True)
    (INPUT / "LICENSE").write_bytes(b"license")
    (INPUT / "THIRD-PARTY-NOTICES.md").write_bytes(b"notices")
    (INPUT / "SOURCE_COMMIT").write_bytes((SHA + "\n").encode())
    assets = []
    for name, target, fmt, data in [
        (files[0], "x86_64-pc-windows-msvc", "exe", b"MZwindows"),
        (files[1], "x86_64-unknown-linux-gnu", "appimage", b"\x7fELF\x02\x01\x01\x00AI\x02linux"),
    ]:
        (INPUT / name).write_bytes(data)
        digest = hashlib.sha256(data).hexdigest()
        assets.append({"target": target, "triples": [target], "format": fmt, "name": name,
                       "size": len(data), "sha256": digest,
                       "executable": {"path": name, "size": len(data), "sha256": digest}})
    write_meta({"schema": 1, "product": "eq-client", "version": tag[1:], "tag": tag,
                "commit": SHA, "run_id": "42", "assets": assets}, files)
    return files


class MaTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(contextlib.chdir(temp))
        env = dict(os.environ, GITHUB_REPOSITORY="eq-p99-tools/eq-client", GITHUB_RUN_ID="42",
                   GH_TOKEN="mock", INCLUDE_MACOS="false", MA_MAC_RECORD_SHA256="", GITHUB_STEP_SUMMARY="summary")
        self.enterContext(patch.object(os, "environ", env))
        Path("reviewed").mkdir()

    def test_receipt_must_agree_with_platform_selection(self):
        for enabled, receipt in [("true", ""), ("false", "a" * 64)]:
            with patch.dict(os.environ, INCLUDE_MACOS=enabled, MA_MAC_RECORD_SHA256=receipt):
                with self.assertRaisesRegex(ValueError, "Mac receipt"):
                    r.inventory("ma", TAG)

    def test_inventory(self):
        fixture()
        self.assertEqual(r.PROJECTS["ma"][2], "ma-release")
        self.assertEqual(r.inventory("ma", TAG), {"ma-release": FILES})
        r.prepare("ma", TAG, SHA, INPUT.parent, DEST, Path("reviewed/binaries"))
        for f in FILES:
            self.assertEqual((INPUT / f).read_bytes(), (DEST / f).read_bytes())

    def reject(self, error):
        with tempfile.TemporaryDirectory() as work, self.assertRaisesRegex(ValueError, error):
            r.prepare("ma", TAG, SHA, INPUT.parent, Path(work) / "out", Path(work) / "bin")

    def test_exact_files_source_and_checksums(self):
        fixture()
        extra = INPUT / "mac.dmg"
        extra.write_bytes(b"extra")
        self.reject("Unexpected")
        extra.unlink()
        for name in FILES:
            with self.subTest(missing=name):
                path = INPUT / name
                data = path.read_bytes()
                path.unlink()
                self.reject("missing")
                path.write_bytes(data)
        sums = INPUT / "SHA256SUMS"
        sums.write_bytes(b"".join(reversed(sums.read_bytes().splitlines(keepends=True))))
        self.reject("Checksum")
        (INPUT / "SOURCE_COMMIT").write_bytes(b"b" * 40 + b"\n")
        checksums(INPUT, FILES[:-1])
        self.reject("Wrong revision")
        INPUT.rename("inputs/windows-x64")
        self.reject("Wrong input artifacts")

    def test_requires_real_run_id_and_expected_binary_headers(self):
        fixture()
        with patch.dict(os.environ, GITHUB_RUN_ID="042"):
            self.reject("Invalid release run")
        for name, reason in ((IMAGE, "Invalid AppImage"), (EXE, "Invalid Windows")):
            path = INPUT / name
            initial = path.read_bytes()
            path.write_bytes(b"invalid")
            checksums(INPUT, FILES[:-1])
            self.reject(reason)
            path.write_bytes(initial)

    def test_metadata_binds_both_final_executables(self):
        fixture()
        for name in (EXE, IMAGE):
            with self.subTest(name=name):
                path = INPUT / name
                data = path.read_bytes()
                path.write_bytes(data[:-1] + b"!")
                self.reject("Checksum")
                checksums(INPUT, FILES[:-1])
                self.reject("metadata")
                path.write_bytes(data)
                checksums(INPUT, FILES[:-1])

    def test_bad_metadata_with_fresh_sums(self):
        fixture()
        valid = (INPUT / META).read_bytes()
        for key, value in [
            ("schema", True), ("product", "launcher"), ("version", "0.1.0"), ("tag", "v0.2.1"),
            ("commit", "b" * 40), ("run_id", "43"), ("run_id", 42), ("extra", "x"),
            ("assets", []), ("assets.0.target", "universal-apple-darwin"), ("assets.0.triples", []),
            ("assets.1.name", "../file"), ("assets.1.format", "exe"), ("assets.0.size", 1),
            ("assets.0.sha256", SHA), ("assets.0.executable.path", "../x"),
            ("assets.1.executable.size", 0), ("assets.1.executable.sha256", "a" * 64),
        ]:
            with self.subTest(key=key, value=value):
                doc = json.loads(valid)
                obj = doc
                *parents, leaf = key.split(".")
                for parent in parents:
                    obj = obj[int(parent) if parent.isdigit() else parent]
                obj[leaf] = value
                write_meta(doc)
                self.reject("metadata")
        (INPUT / META).write_bytes(valid.replace(b'{', b'{"schema":1,', 1))
        checksums(INPUT, FILES[:-1])
        self.reject("metadata")

    def with_mac(self):
        fixture()
        doc = json.loads((INPUT / META).read_bytes())
        (INPUT / DMG).write_bytes(b"signed and stapled")
        dmg = {"target": "universal-apple-darwin",
               "triples": ["aarch64-apple-darwin", "x86_64-apple-darwin"],
               "format": "dmg", "name": DMG, "size": (INPUT / DMG).stat().st_size,
               "sha256": r.digest(INPUT / DMG)}
        exe = {"path": "Marginal Advantage.app/Contents/MacOS/eq-client",
               "size": 234, "sha256": "a" * 64}
        receipt = {"commit": SHA, "package": dmg, "executable": exe}
        pin = hashlib.sha256((json.dumps(receipt, indent=2) + "\n").encode()).hexdigest()
        self.enterContext(patch.dict(os.environ, INCLUDE_MACOS="true", MA_MAC_RECORD_SHA256=pin))
        doc["assets"].append({**dmg, "executable": exe})
        files = [EXE, IMAGE, DMG, *FILES[2:]]
        write_meta(doc)
        checksums(INPUT, files[:-1])
        return files

    def test_universal_draft_requires_all_eight_attestations(self):
        self.check_draft(self.with_mac())

    def test_universal_package_and_inner_binary_are_bound_to_native_receipt(self):
        files = self.with_mac()
        with patch.dict(os.environ, MA_MAC_RECORD_SHA256="b" * 64):
            self.reject("receipt")
        with patch.dict(os.environ, MA_MAC_RECORD_SHA256=""):
            self.reject("Unexpected")
        initial = (INPUT / META).read_bytes()
        for key, value in [("size", True), ("size", 235), ("sha256", "f" * 64),
                           ("path", "elsewhere")]:
            with self.subTest(field=key, value=value):
                doc = json.loads(initial)
                doc["assets"][2]["executable"][key] = value
                write_meta(doc)
                checksums(INPUT, files[:-1])
                self.reject("executable|receipt|metadata")
        (INPUT / DMG).write_bytes(b"replacement")
        doc = json.loads(initial)
        doc["assets"][2].update(size=11, sha256=r.digest(INPUT / DMG))
        write_meta(doc)
        checksums(INPUT, files[:-1])
        self.reject("receipt")
        (INPUT / DMG).unlink()
        self.reject("missing")

    def test_draft_rechecks_run_and_attests_all_seven_before_post(self):
        fixture()
        self.check_draft(FILES)

    def test_ma_rc_is_a_prerelease_draft_with_versioned_assets(self):
        tag = "v0.1.2-rc.1"
        self.check_draft(fixture(tag), tag=tag, prerelease=True)

    def check_draft(self, files, *, tag=TAG, prerelease=False):
        r.prepare("ma", tag, SHA, INPUT.parent, DEST, Path("reviewed/binaries"))
        with patch.object(r, "check_remote"), patch.object(r, "verify_file") as verify, \
                patch.object(r.subprocess, "check_output") as post, \
                patch.object(r.http.client, "HTTPSConnection") as connection, patch.object(r, "api") as api:
            with patch.dict(os.environ, GITHUB_RUN_ID="43"), self.assertRaisesRegex(ValueError, "metadata"):
                r.release("ma", tag, SHA)
            verify.assert_not_called()
            verify.side_effect = [None] * (len(files) - 1) + [ValueError("unattested")]
            with self.assertRaisesRegex(ValueError, "unattested"):
                r.release("ma", tag, SHA)
            post.assert_not_called()
            verify.reset_mock(side_effect=True)
            notes = Path("notes/release-notes.json")
            notes.parent.mkdir()
            notes.write_text(json.dumps(dict(repository=os.environ["GITHUB_REPOSITORY"], source=SHA, tag=tag, previous="", text="- Example.")))
            os.environ["NOTES_SHA256"] = r.digest(notes)
            item = {"id": 1, "draft": True, "tag_name": tag, "prerelease": prerelease, "html_url": "mock",
                    "assets": [{"name": f, "digest": "sha256:" + r.digest(DEST / f), "state": "uploaded"}
                               for f in files]}
            def create(*args, **kwargs):
                submitted = json.loads(kwargs["input"])
                item.update(name=submitted["name"], body=submitted["body"])
                return json.dumps(item).encode()
            post.side_effect = create
            api.side_effect = [item, {"sha": SHA}]
            def response(name):
                stream = io.BytesIO(json.dumps({"name": name}).encode())
                stream.status = 201
                return stream
            connection.return_value.getresponse.side_effect = [response(f) for f in files]
            r.release("ma", tag, SHA)
            self.assertEqual([c.args for c in verify.call_args_list], [(DEST / f, SHA) for f in files])
            body = json.loads(post.call_args.kwargs["input"])
            self.assertTrue(body["draft"])
            self.assertIs(body["prerelease"], prerelease)
            self.assertEqual(body["name"], f"Marginal Advantage {tag}")
            if DMG in files:
                self.assertIn("universal macOS", body["body"])
                self.assertNotIn("No macOS", body["body"])
                self.assertIn("remain unsupported", body["body"])
            else:
                self.assertEqual(
                    body["body"],
                    "- Example.\n\nThis release includes the Windows x64 client and a Linux x86_64 AppImage. "
                    "**Linux and macOS remain unsupported** during development. "
                    "No macOS package is included.\n\n"
                    f"[Source](https://github.com/eq-p99-tools/eq-client/tree/{SHA}) \u00b7 "
                    "[Build and provenance](https://github.com/eq-p99-tools/eq-client/actions/runs/42)",
                )
            uploads = {c.args[1].split("?name=")[1]: c.args[3]["Content-Type"]
                       for c in connection.return_value.request.call_args_list}
            self.assertEqual(set(uploads), set(files))
            self.assertEqual(uploads[META], "application/json")
            self.assertEqual(uploads[IMAGE.replace(TAG, tag)], "application/vnd.appimage")
            if DMG in files:
                self.assertEqual(uploads[DMG], "application/x-apple-diskimage")
            self.assertEqual(uploads[EXE.replace(TAG, tag)], "application/octet-stream")

    @unittest.skipUnless(os.environ.get("EQ_CLIENT_CHECKOUT"), "needs a trusted local eq-client checkout")
    def test_real_stage_command(self):
        root = Path(os.environ["EQ_CLIENT_CHECKOUT"])
        self.assertTrue(root.is_absolute())
        sha = r.run("git", "-C", str(root), "rev-parse", "HEAD")
        version = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))["workspace"]["package"]["version"]
        tag = "v" + version
        win, linux = Path("windows"), Path("linux")
        win.mkdir()
        linux.mkdir()
        exe, image = EXE.replace(TAG, tag), IMAGE.replace(TAG, tag)
        (win / exe).write_bytes(b"MZfixture")
        (linux / image).write_bytes(b"\x7fELF\x02\x01\x01\x00AI\x02")
        for f in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
            (win / f).write_bytes((root / f).read_bytes())
        (win / "SOURCE_COMMIT").write_bytes((sha + "\n").encode())
        checksums(win, [exe, "LICENSE", "THIRD-PARTY-NOTICES.md", "SOURCE_COMMIT"])
        INPUT.parent.mkdir()
        subprocess.run([sys.executable, "-I", "-B", str(root / "contrib/release_metadata.py"), "stage",
                        "--windows", win, "--linux", linux, "--output", INPUT, "--tag", tag, "--source", sha,
                        "--run-id", "42", "--windows-sha256", r.digest(win / exe),
                        "--linux-sha256", r.digest(linux / image)], check=True, timeout=30)
        r.prepare("ma", tag, sha, INPUT.parent, DEST, Path("reviewed/binaries"))
        self.assertEqual(sorted(f.name for f in DEST.iterdir()), sorted(f.replace(TAG, tag) for f in FILES))
