"""Exercise real Git tags and the pinned Markdown renderer, without a network."""
import json
from types import SimpleNamespace
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import notes
import release


class NoteTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.git("init", "-q")
        self.git("config", "user.name", "Test")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "commit.gpgSign", "false")
        self.git("config", "tag.gpgSign", "false")
        self.write("releasenotes/notes/base-0000000000000000.yaml", "other:\n  - Already shipped.")
        self.base = self.commit("v1.9.0")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, text=True, timeout=15).strip()

    def write(self, file, text):
        path = self.root / file
        path.parent.mkdir(exist_ok=True, parents=True)
        path.write_text(text, encoding="utf-8")

    def commit(self, tag):
        self.git("add", ".")
        self.git("commit", "-qm", tag, "--allow-empty")
        self.git("tag", tag)
        return self.git("rev-parse", "HEAD")

    def test_delta_and_stable_after_archive(self):
        self.write("releasenotes/notes/rollup/older.feature-0000000000000001.yaml", "features:\n  - From before adoption.")
        self.write("releasenotes/notes/6.43-water.feature-0000000000000002.yaml", "features:\n  - Swim.\n  - Float.")
        self.write(".github/RELEASE_FOOTER.md", "## Installation\n\nOpen the app.")
        one = self.commit("v2.0.0-rc.1")
        first = notes.collect(self.root, one, "example/fifth-app", "v2.0.0-rc.1")
        self.assertEqual(first["previous"], "v1.9.0")
        self.assertEqual(first["text"], "## Features\n\n- Swim.\n- Float.\n\n## Installation\n\nOpen the app.")
        self.git("tag", "v2.0.0-rc.9")
        repeated = notes.collect(self.root, one, "example/fifth-app", "v2.0.0-rc.9")
        self.assertTrue(repeated["text"].startswith("No new"))
        self.write("releasenotes/notes/floor.fix-0000000000000003.yaml", "fixes:\n  - Stay on the floor.")
        self.commit("v2.0.0-rc.10")
        archive = self.root / "releasenotes/notes/archive"
        archive.mkdir()
        (self.root / "releasenotes/notes/floor.fix-0000000000000003.yaml").rename(archive / "floor.fix-0000000000000003.yaml")
        self.write("releasenotes/notes/roll-0000000000000004.yaml", "other:\n  - Roll **twice**.")
        last = self.commit("v2.0.0-rc.11")
        rc = notes.collect(self.root, last, "example/fifth-app", "v2.0.0-rc.11")
        self.assertEqual(rc["previous"], "v2.0.0-rc.10")
        self.assertEqual(rc["text"], "## Other changes\n\n- Roll **twice**.\n\n## Installation\n\nOpen the app.")
        head = self.commit("v2.0.0")
        stable = notes.collect(self.root, head, "example/fifth-app", "v2.0.0")
        self.assertEqual(stable["previous"], "v1.9.0")
        for text in ["From before adoption", "Stay on the floor", "Swim.", "Float.", "Roll **twice**.", "Installation"]:
            self.assertEqual(stable["text"].count(text), 1)
        self.assertNotIn("Already shipped", stable["text"])
        next_rc = self.commit("v2.0.1-rc.1")
        self.assertTrue(notes.collect(self.root, next_rc, "example/fifth-app", "v2.0.1-rc.1")["text"].startswith("No new"))

    def test_preview_uses_git_blobs_and_ignores_caller_templates(self):
        self.write("reno.yaml", "invalid")
        self.write("releasenotes/notes/foo-0000000000000005.yaml", "other:\n  - Literal {{ 2+2 }} · é")
        head = self.commit("pr")
        self.write("releasenotes/notes/foo-0000000000000005.yaml", "Uncommitted text")
        result = notes.collect(self.root, head, "example/test", pr_base=self.base)
        self.assertEqual(result["text"], "## Other changes\n\n- Literal {{ 2+2 }} · é")
        self.assertEqual(notes.collect(self.root, head, "example/test", pr_base=head)["text"], "")

    def test_preview_and_release_use_the_same_reno_parser(self):
        path = "releasenotes/notes/water-0000000000000007.yaml"
        self.write(path, "fixes:\n  - |-\n    Swim again.\n    - Keep breathing.")
        head = self.commit("v2.0.0-rc.1")
        preview = notes.collect(self.root, head, "any/project", pr_base=self.base)
        release = notes.collect(self.root, head, "any/project", "v2.0.0-rc.1")
        self.assertEqual(preview["text"], release["text"])
        self.assertEqual(preview["text"], "## Fixes\n\n- Swim again.\n  - Keep breathing.")

        archive = self.root / "releasenotes/notes/archive"
        archive.mkdir()
        (self.root / path).rename(archive / Path(path).name)
        folded = self.commit("v2.0.0-rc.2")
        self.assertFalse(notes.collect(self.root, folded, "any/project", pr_base=head)["text"])
        self.assertEqual(notes.collect(self.root, self.commit("v2.0.0-rc.3"), "any/project",
                                       "v2.0.0-rc.3")["previous"], "v2.0.0-rc.2")

    def test_bad_paths_and_collisions(self):
        self.write("releasenotes/notes/nested/bad-0000000000000006.yaml", "- Unexpected path.")
        head = self.commit("nested")
        with self.assertRaisesRegex(ValueError, "Invalid Reno"):
            notes.tree(self.root, head)
        (self.root / "releasenotes/notes/nested/bad-0000000000000006.yaml").unlink()
        self.write("releasenotes/notes/archive/base-0000000000000000.yaml", "- Collides.")
        head = self.commit("dup")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            notes.tree(self.root, head)

    def test_tag_must_match(self):
        with self.assertRaisesRegex(ValueError, "Tag does not match"):
            notes.collect(self.root, self.commit("pr"), "example/different", "v1.9.0")

    def test_promotion_same_commit_and_untrusted_config(self):
        self.write("reno.yaml", "notesdir: bad")
        self.write("releasenotes/notes/ui-0000000000000001.yaml", "features:\n  - |-\n    Change.\n    - Detail.")
        head = self.commit("v2.0.0-rc.1")
        self.git("tag", "-a", "v2.0.0", "-m", "stable")
        self.write("releasenotes/notes/reno.cache", "invalid")
        for tag in ("v2.0.0-rc.1", "v2.0.0"):
            result = notes.collect(self.root, head, "any/project", tag)
            self.assertEqual(result["text"], "## Features\n\n- Change.\n  - Detail.")
            self.assertEqual(result["previous"], "v1.9.0")

    def test_reject_invalid_sections_and_values(self):
        for bad in ({}, {"other": [False]}, {"fixes": []}, {"typo": ["Text"]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                notes.markdown([("bad.yaml", bad)])

    def test_publisher_requires_exact_source_repository_and_tag(self):
        path = self.root / "notes/release-notes.json"
        path.parent.mkdir()
        tag = "v1.9.0"
        path.write_text(json.dumps(dict(repository="example/test", source=self.base, tag=tag,
                                        previous="v1.8.0", text="- Test.")))
        with patch.object(release, "os", SimpleNamespace(environ={"NOTES_SHA256": release.digest(path)})), \
                patch.object(release, "Path", return_value=path):
            self.assertEqual(release.rendered_notes("example/test", tag, self.base), ("- Test.", "v1.8.0"))
            for args in [("example/different", tag, self.base), ("example/test", "v2.0.0", self.base), ("example/test", tag, "b"*40)]:
                with self.assertRaisesRegex(ValueError, "different source"):
                    release.rendered_notes(*args)
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "Wrong notes digest"):
                release.rendered_notes("example/test", tag, self.base)
