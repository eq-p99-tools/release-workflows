"""Exercise real Git tags and the pinned Markdown renderer, without a network."""
import json
import os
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
        self.write("changelog.d/README.md", "Instructions")
        self.write("changelog.d/base.md", "- Already shipped.")
        self.base = self.commit("v1.9.0")

    def git(self, *args):
        return subprocess.check_output(["git", *args], cwd=self.root, stderr=subprocess.PIPE,
                                       text=True, timeout=15).strip()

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
        self.write("changelog.d/rollup/older.feature.md", "- From before adoption.")
        self.write("changelog.d/6.43-water.feature.md", "- Swim.\n- Float.")
        self.write(".github/RELEASE_FOOTER.md", "## Installation\n\nOpen the app.")
        one = self.commit("v2.0.0-rc.1")
        first = notes.collect(self.root, one, "launcher", "v2.0.0-rc.1")
        self.assertEqual(first["previous"], "v1.9.0")
        self.assertEqual(first["text"], "## Features\n\n- Swim.\n- Float.\n\n## Installation\n\nOpen the app.")
        self.git("tag", "v2.0.0-rc.9")
        self.write("changelog.d/floor.fix.md", "- Stay on the floor.")
        self.commit("v2.0.0-rc.10")
        archive = self.root / "changelog.d/archive"
        archive.mkdir()
        (self.root / "changelog.d/floor.fix.md").rename(archive / "floor.fix.md")
        self.write("changelog.d/roll.md", "Roll **twice**.")
        last = self.commit("v2.0.0-rc.11")
        rc = notes.collect(self.root, last, "launcher", "v2.0.0-rc.11")
        self.assertEqual(rc["previous"], "v2.0.0-rc.10")
        self.assertEqual(rc["text"], "## Other changes\n\n- Roll **twice**.\n\n## Installation\n\nOpen the app.")
        head = self.commit("v2.0.0")
        stable = notes.collect(self.root, head, "launcher", "v2.0.0")
        self.assertEqual(stable["previous"], "v1.9.0")
        for text in ["From before adoption", "Stay on the floor", "Swim.", "Float.", "Roll **twice**.", "Installation"]:
            self.assertEqual(stable["text"].count(text), 1)
        self.assertNotIn("Already shipped", stable["text"])
        next_rc = self.commit("v2.0.1-rc.1")
        self.assertTrue(notes.collect(self.root, next_rc, "launcher", "v2.0.1-rc.1")["text"].startswith("No new"))

    def test_preview_uses_git_blobs_and_ignores_caller_templates(self):
        self.write("towncrier.toml", "invalid")
        self.write("changelog.d/foo.md", "- Literal {{ 2+2 }} · é")
        head = self.commit("pr")
        self.write("changelog.d/foo.md", "Uncommitted text")
        result = notes.collect(self.root, head, "proxy", pr_base=self.base)
        self.assertEqual(result["text"], "## Other changes\n\n- Literal {{ 2+2 }} · é")
        self.assertEqual(notes.collect(self.root, head, "proxy", pr_base=head)["text"], "")

    def test_bad_paths_and_collisions(self):
        self.write("changelog.d/nested/bad.md", "- Unexpected path.")
        head = self.commit("nested")
        with self.assertRaisesRegex(ValueError, "Invalid changelog"):
            notes.tree(self.root, head)
        (self.root / "changelog.d/nested/bad.md").unlink()
        self.write("changelog.d/archive/base.md", "- Collides.")
        head = self.commit("dup")
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            notes.tree(self.root, head)
        with self.assertRaisesRegex(ValueError, "Tag does not match"):
            notes.collect(self.root, head, "ma", "v1.9.0")

    def test_publisher_requires_exact_source_app_and_tag(self):
        path = self.root / "notes/release-notes.json"
        path.parent.mkdir()
        tag = "v1.9.0"
        path.write_text(json.dumps(dict(app="proxy", source=self.base, tag=tag,
                                        previous="v1.8.0", text="- Test.")))
        with patch.dict(os.environ, NOTES_SHA256=release.digest(path)), \
                patch.object(release, "Path", return_value=path):
            self.assertEqual(release.rendered_notes("proxy", tag, self.base), ("- Test.", "v1.8.0"))
            for args in [("ma", tag, self.base), ("proxy", "v2.0.0", self.base), ("proxy", tag, "b"*40)]:
                with self.assertRaisesRegex(ValueError, "different source"):
                    release.rendered_notes(*args)
            path.write_text("{}")
            with self.assertRaisesRegex(ValueError, "Wrong notes digest"):
                release.rendered_notes("proxy", tag, self.base)
