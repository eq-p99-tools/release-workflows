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
        for app, tag in (("launcher", "v0.1.0-rc.2"), ("ma", "v1.2.3"), ("proxy", "v2.0.0-rc.1")):
            env = environment(app, tag)
            self.assertEqual(r.identity(env)[2], tag)
            for key, value in [("GITHUB_REF", "refs/heads/main"), ("GITHUB_EVENT_NAME", "workflow_dispatch"),
                               ("GITHUB_REF_PROTECTED", "false"), ("GITHUB_REPOSITORY", "different/fork")]:
                with self.assertRaises(ValueError):
                    r.identity(dict(env, **{key: value}))
        for app, tag in (("launcher", "v01.2.3"), ("launcher", "v1.0.0-rc1"),
                         ("proxy", "v1.2.3"), ("ma", "v1.2.3-beta"), ("ma", "v1.2.3\n")):
            with self.assertRaises(ValueError):
                r.identity(environment(app, tag))

    def test_unchanged_ref_and_draft(self):
        with patch.object(r, "api", return_value={"sha": "b" * 40}):
            with self.assertRaisesRegex(ValueError, "target"):
                r.check_remote("v1.0.0", SHA)
        with patch.object(r, "api", return_value={"sha": SHA}), patch.dict(r.os.environ, GITHUB_REPOSITORY="x"), \
                patch.object(r, "run", return_value='[[],[{"tag_name":"v1.0.0"}]]'):
            with self.assertRaisesRegex(ValueError, "already"):
                r.check_remote("v1.0.0", SHA)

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
