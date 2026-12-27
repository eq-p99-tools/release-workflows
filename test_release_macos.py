"""A delayed Mac build can only extend its own verified release."""
import copy
import hashlib
import json
import os
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch

import yaml

import release as r
import test_release as t

VERIFY = r.verify_file
TEMPLATE = "demo-{tag}.dmg"
DMG, SUMS = f"demo-{t.TAG}.dmg", "SHA256SUMS-macos"
DATA = b"final signed image fixture"
HASH = hashlib.sha256(DATA).hexdigest()


def asset(name, data):
    return dict(name=name, state="uploaded", size=len(data),
                digest="sha256:" + hashlib.sha256(data).hexdigest())


class LateMacTests(t.Workspace):
    def setUp(self):
        super().setUp()
        self.staged()
        r.prepare(t.TAG, t.SHA, Path("inputs"), t.DEST, t.BINARIES)
        t.DraftTests.notes(self)
        os.environ.update(LATE_MACOS=TEMPLATE,
                          SIGNER_REPOSITORY="shared/workflows", SIGNER_SHA="b" * 40,
                          RELEASE_ID="71", ARTIFACT_ID="12", DMG_SHA256=HASH)
        self.enterContext(patch.object(r, "check_remote"))
        self.enterContext(patch.object(r.http.client, "HTTPSConnection", side_effect=AssertionError("network")))
        self.verify = self.enterContext(patch.object(r, "verify_file"))
        self.post = self.enterContext(patch.object(r.subprocess, "check_output", side_effect=self.create))
        self.enterContext(patch.object(r, "api", side_effect=self.api))
        self.upload = self.enterContext(patch.object(r, "upload", side_effect=self.store))
        self.item = None

    def create(self, cmd, *, input, timeout):
        self.assertIsNone(self.item)
        self.item = dict(json.loads(input), id=71, html_url="mock", immutable=False, assets=[])
        return json.dumps(self.item).encode()

    def api(self, path):
        if path == "commits/" + t.TAG:
            return {"sha": t.SHA}
        self.assertEqual(path, "releases/71")
        return copy.deepcopy(self.item)

    def store(self, repo, rid, path):
        self.assertEqual((repo, rid), ("someone/demo", "71"))
        self.assertNotIn(path.name, [a["name"] for a in self.item["assets"]])
        self.item["assets"].append(asset(path.name, path.read_bytes()))

    def draft(self):
        r.release(t.TAG, t.SHA)
        self.assertEqual(Path("output").read_text(), "release_id=71\n")
        self.upload.reset_mock()
        self.verify.reset_mock()
        root = Path("signed")
        root.mkdir()
        (root / DMG).write_bytes(DATA)
        return root

    def test_notice_and_raw_signed_file_are_opt_in(self):
        root = self.draft()
        self.assertIn("may arrive later", self.item["body"])
        self.assertIn(DMG, self.item["body"])
        self.assertIn(SUMS, self.item["body"])
        self.assertEqual([a["name"] for a in self.item["assets"]], self.names)
        r.prepare_macos(t.TAG, root)
        self.assertEqual((root / SUMS).read_bytes(), f"{HASH}  {DMG}\n".encode())
        self.upload.assert_not_called()

    def test_draft_and_published_on_another_attempt_are_append_only(self):
        self.draft()
        original = copy.deepcopy(self.item)
        os.environ["GITHUB_RUN_ATTEMPT"] = "2"
        for draft in (True, False):
            with self.subTest(draft=draft):
                self.item = copy.deepcopy(original)
                self.item["draft"] = draft
                self.upload.reset_mock()
                self.verify.reset_mock()
                r.attach_macos(t.TAG, t.SHA, Path("signed"))
                self.assertEqual([c.args for c in self.verify.call_args_list],
                                 [(Path("signed", n), t.SHA, "late-macos") for n in (SUMS, DMG)])
                expected = dict(original, draft=draft, assets=original["assets"] + [
                    asset(SUMS, f"{HASH}  {DMG}\n".encode()), asset(DMG, DATA)])
                self.assertEqual(self.item, expected)
                # Each attempt downloads a fresh signed-only artifact.
                Path("signed", SUMS).unlink()
                r.attach_macos(t.TAG, t.SHA, Path("signed"))
                self.assertEqual(self.item, expected)
                self.assertEqual(self.upload.call_count, 2)
                Path("signed", SUMS).unlink()
        self.post.assert_called_once()

    def test_conflicts_fail_before_writing_even_a_missing_companion(self):
        root = self.draft()
        for existing in [asset(DMG, b"other"), asset(SUMS, b"other"),
                         dict(asset(DMG, DATA), state="starter"), asset(DMG.upper(), DATA)]:
            with self.subTest(existing=existing), self.assertRaises(ValueError):
                self.item["assets"].append(existing)
                r.attach_macos(t.TAG, t.SHA, root)
            self.upload.assert_not_called()
            self.item["assets"].pop()
            (root / SUMS).unlink()
        self.item["assets"].append(asset(DMG, DATA))
        r.attach_macos(t.TAG, t.SHA, root)
        self.assertEqual([c.args[2].name for c in self.upload.call_args_list], [SUMS])

    def test_same_id_requires_same_tag_run_source_policy_and_original_assets(self):
        root = self.draft()
        original = copy.deepcopy(self.item)
        for changes, env, err in [
            ({"immutable": True, "draft": False}, {}, "immutable"),
            ({"immutable": None}, {}, "mutability"),
            ({"id": 73}, {}, "release"),
            ({"tag_name": "v5.2.0"}, {}, "release"),
            ({"body": "other"}, {}, "opt-in"),
            ({"assets": []}, {}, "opt-in"),
            ({"assets": [dict(a, digest="other") for a in original["assets"]]}, {}, "opt-in"),
            ({"assets": original["assets"] * 2}, {}, "Duplicate"),
            ({"assets": [asset("extra", DATA)] + original["assets"]}, {}, "opt-in"),
            ({}, {"GITHUB_RUN_ID": "43"}, "opt-in"),
            ({}, {"SIGNER_SHA": "c" * 40}, "opt-in"),
        ]:
            self.item = dict(original, **changes)
            with self.subTest(changes=changes, env=env), patch.dict(os.environ, env), \
                    self.assertRaisesRegex(ValueError, err):
                r.attach_macos(t.TAG, t.SHA, root)
            self.upload.assert_not_called()
            (root / SUMS).unlink()
        with patch.object(r, "api", return_value={"sha": "f" * 40}), self.assertRaisesRegex(ValueError, "changed"):
            r.attach_macos(t.TAG, t.SHA, root)
        self.upload.assert_not_called()

    def test_refuse_missing_extra_wrong_or_unattested(self):
        root = self.draft()
        (root / DMG).rename(root / "other.dmg")
        with self.assertRaisesRegex(ValueError, "missing"):
            r.attach_macos(t.TAG, t.SHA, root)
        (root / DMG).write_bytes(DATA)
        with self.assertRaisesRegex(ValueError, "Unexpected"):
            r.attach_macos(t.TAG, t.SHA, root)
        (root / "other.dmg").unlink()
        (root / DMG).write_bytes(DATA + b"!")
        with self.assertRaisesRegex(ValueError, "digest"):
            r.attach_macos(t.TAG, t.SHA, root)
        (root / DMG).write_bytes(DATA)
        self.verify.side_effect = [None, ValueError("unattested")]
        with self.assertRaisesRegex(ValueError, "unattested"):
            r.attach_macos(t.TAG, t.SHA, root)
        self.upload.assert_not_called()

    def test_only_one_artifact_and_only_a_digest_from_the_signer(self):
        r.macos_inputs(t.TAG)
        for key, bad in [("ARTIFACT_ID", "1,2"), ("ARTIFACT_ID", ""), ("RELEASE_ID", "../1"),
                         ("DMG_SHA256", ""), ("DMG_SHA256", "0" * 63), ("LATE_MACOS", "")]:
            with self.subTest(key=key), patch.dict(os.environ, {key: bad}), self.assertRaises(ValueError):
                r.macos_inputs(t.TAG)

    def test_no_receipt_no_download_for_failure_or_nonstart(self):
        for missing in ({"ARTIFACT_ID": "", "DMG_SHA256": ""}, {"DMG_SHA256": ""}):
            with self.subTest(missing=missing), patch.dict(os.environ, missing), self.assertRaises(ValueError):
                r.attach_macos(t.TAG, t.SHA, Path("absent"))
        self.verify.assert_not_called()
        self.upload.assert_not_called()

    def test_interruption_and_bad_hosted_bytes(self):
        root = self.draft()
        def interrupt(repo, rid, path):
            self.store(repo, rid, path)
            if path.name == SUMS:
                raise TimeoutError
        self.upload.side_effect = interrupt
        with self.assertRaises(TimeoutError):
            r.attach_macos(t.TAG, t.SHA, root)
        self.assertEqual(self.item["assets"][-1]["name"], SUMS)
        (root / SUMS).unlink()
        self.upload.side_effect = lambda repo, rid, p: self.item["assets"].append(asset(p.name, b"changed"))
        with self.assertRaisesRegex(ValueError, "Different bytes"):
            r.attach_macos(t.TAG, t.SHA, root)
        self.assertEqual([c.args[2].name for c in self.upload.call_args_list], [SUMS, DMG])

    def test_late_signer_uses_its_own_workflow(self):
        self.draft()
        self.verify.side_effect = VERIFY
        with patch.object(r.subprocess, "run") as run:
            run.return_value.returncode = 0
            r.attach_macos(t.TAG, t.SHA, Path("signed"))
        self.assertEqual(run.call_count, 2)
        for call in run.call_args_list:
            cmd = call.args[0]
            self.assertEqual(cmd[cmd.index("--signer-workflow") + 1],
                             "shared/workflows/.github/workflows/late-macos.yml")
            self.assertEqual(cmd[cmd.index("--signer-digest") + 1], "b" * 40)
            self.assertEqual(cmd[cmd.index("--source-digest") + 1], t.SHA)
            self.assertIn("--deny-self-hosted-runners", cmd)

    def test_no_ambiguous_mac_release(self):
        for bad in ("x.exe", "../x.dmg", "x.dmg\ny.dmg"):
            with patch.dict(os.environ, LATE_MACOS=bad), self.assertRaises(ValueError):
                r.release(t.TAG, t.SHA)
        for reserved in ("also.dmg", SUMS, SUMS.upper()):
            with patch.dict(os.environ, FILES=os.environ["FILES"] + "\n" + reserved), \
                    self.assertRaisesRegex(ValueError, "reserved"):
                r.release(t.TAG, t.SHA)
        self.post.assert_not_called()


class WorkflowTests(TestCase):
    def test_optional_draft_output_and_signer_receipts(self):
        root = Path(__file__).parent / ".github/workflows"
        draft = yaml.load((root / "draft.yml").read_text(), Loader=yaml.BaseLoader)
        late = yaml.load((root / "late-macos.yml").read_text(), Loader=yaml.BaseLoader)
        call = draft["on"]["workflow_call"]
        self.assertEqual(call["inputs"]["late-macos"]["default"], "")
        self.assertEqual(call["outputs"]["release-id"]["value"], "${{ jobs.draft.outputs.release-id }}")
        job = draft["jobs"]["draft"]
        self.assertEqual(job["outputs"]["release-id"], "${{ steps.create.outputs.release_id }}")
        create, = (step for step in job["steps"] if step.get("id") == "create")
        self.assertEqual(create["env"]["LATE_MACOS"], "${{ inputs.late-macos }}")

        inputs = late["on"]["workflow_call"]["inputs"]
        self.assertEqual(set(inputs), {"dmg", "release-id", "artifact-id", "sha256"})
        self.assertTrue(all(spec["required"] == "true" for spec in inputs.values()))
        attest, attach = late["jobs"]["attest"], late["jobs"]["attach"]
        self.assertEqual(attach["needs"], "attest")
        self.assertEqual(late["env"], {"ARTIFACT_ID": "${{ inputs.artifact-id }}",
                                       "RELEASE_ID": "${{ inputs.release-id }}",
                                       "LATE_MACOS": "${{ inputs.dmg }}",
                                       "DMG_SHA256": "${{ inputs.sha256 }}"})
        self.assertNotIn("if", attach)
        self.assertEqual(attest["permissions"]["contents"], "read")
        self.assertEqual(attach["permissions"], {"contents": "write", "actions": "read", "attestations": "read"})
        for job in (attest, attach):
            download, = (s for s in job["steps"] if s.get("uses", "").startswith("actions/download-artifact@"))
            self.assertEqual(download["with"], {"artifact-ids": "${{ inputs.artifact-id }}",
                                                "merge-multiple": "true", "path": "signed"})
        self.assertEqual([s["run"] for s in attest["steps"] if "run" in s],
                         ["python3 -I policy/release.py macos-inputs", "python3 -I policy/release.py macos-prepare"])
        self.assertEqual(attest["steps"][-1]["with"]["subject-path"], "signed/*")
        self.assertEqual(attach["steps"][-1]["run"], "python3 -I policy/release.py macos-attach")
