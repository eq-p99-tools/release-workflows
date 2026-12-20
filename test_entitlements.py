"""Use an ad hoc identity on macOS so CI needs no release credentials."""
import importlib.util
import json
import plistlib
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

SCRIPT = Path(__file__).parent / "actions/sign-macos/entitlements.py"
spec = importlib.util.spec_from_file_location("entitlements", SCRIPT)
ent = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ent)
PROXY = ["com.apple.security.cs.allow-jit", "com.apple.security.cs.allow-unsigned-executable-memory"]


class EntitlementTests(unittest.TestCase):
    def test_default_and_explicit(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "app.plist"
            for raw in ("", "[]", "{}"):
                ent.write_request(path, ent.requested(raw))
                self.assertFalse(path.exists())
            ent.write_request(path, ent.requested(json.dumps(PROXY)))
            self.assertEqual(plistlib.loads(path.read_bytes()), dict.fromkeys(PROXY, True))

    def test_other_callers_choose_their_own_permissions(self):
        values = {"org.example.groups": ["a", "b"], "org.example.flag": False, "org.example.value": 12}
        self.assertEqual(ent.requested(json.dumps(values)), values)
        self.assertEqual(ent.requested('["org.example.other"]'), {"org.example.other": True})

    def test_malformed_or_ambiguous(self):
        for value in ('true', '[""]', '["x","x"]', '[42]', '[" name"]', '{"x":1,"x":2}',
                      '{"x":null}', '{"x":NaN}', 'not JSON'):
            with self.subTest(value=value), self.assertRaises((ValueError, TypeError)):
                ent.requested(value)

    def test_signature_must_match_exactly(self):
        with patch.object(ent.subprocess, "check_output") as dump:
            dump.return_value = b""
            ent.verify("test.app", "arm64", {})
            with self.assertRaises(ValueError):
                ent.verify("test.app", "arm64", {"example": True})
            for value in ({"example": 1}, {"example": True, "extra": True}, {"example": False}):
                dump.return_value = plistlib.dumps(value)
                with self.assertRaises(ValueError):
                    ent.verify("test.app", "x86_64", {"example": True})

    @unittest.skipUnless(sys.platform == "darwin", "requires Apple codesign")
    def test_universal_signed_app(self):
        with tempfile.TemporaryDirectory() as d:
            app = Path(d) / "Fixture.app"
            binary = app / "Contents/MacOS/Fixture"
            binary.parent.mkdir(parents=True)
            (app / "Contents/Info.plist").write_bytes(plistlib.dumps({
                "CFBundleIdentifier": "org.example.fixture", "CFBundleExecutable": "Fixture",
                "CFBundlePackageType": "APPL", "CFBundleVersion": "1",
            }))
            source = Path(d) / "main.c"
            source.write_text("int main(void) { return 0; }\n")
            subprocess.run(["clang", "-arch", "arm64", "-arch", "x86_64", str(source),
                            "-o", str(binary)], check=True)
            for i, names in enumerate([[], PROXY, []]):
                plist = Path(d) / f"{i}.plist"
                expected = ent.requested(json.dumps(names))
                ent.write_request(plist, expected)
                args = ["--entitlements", str(plist)] if plist.exists() else []
                subprocess.run(["codesign", "--force", "--sign", "-", "--timestamp=none",
                                "--options", "runtime", *args, str(app)], check=True)
                subprocess.run(["codesign", "--verify", "--strict", "--all-architectures", str(app)], check=True)
                for arch in ("arm64", "x86_64"):
                    ent.verify(app, arch, expected)
                    with self.assertRaises(ValueError):
                        ent.verify(app, arch, {"org.example.unexpected": True})
