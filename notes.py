"""Preview Reno notes and pass the tagged Markdown to the draft publisher."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess

from reno import config, loader

FOOTER = ".github/RELEASE_FOOTER.md"
SECTIONS = {"features": "Features", "fixes": "Fixes", "other": "Other changes"}
NOTE = re.compile(r"releasenotes/notes/(?:archive/|rollup/)?[A-Za-z0-9][\w.-]*-([0-9a-f]{16})\.yaml", re.ASCII)
STABLE = r"v\d+\.\d+\.\d+"


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], timeout=90).decode("utf-8").rstrip("\n")


def tree(root, head):
    """Reject symlinks, oversized files and ID collisions before Reno reads the notes."""
    files, ids = set(), set()
    for entry in git(root, "ls-tree", "-rl", head, "--", "releasenotes/notes", FOOTER).splitlines():
        mode, _, _, size, path = entry.split(maxsplit=4)
        if mode != "100644" or int(size) > 32768:
            raise ValueError(f"Expected a regular file up to 32 KiB: {path}")
        if path != FOOTER:
            match = NOTE.fullmatch(path)
            if not match:
                raise ValueError(f"Invalid Reno filename: {path}")
            if match[1] in ids:
                raise ValueError(f"Duplicate Reno ID: {path}")
            ids.add(match[1])
        files.add(path)
    return files


def markdown(entries):
    groups = {key: [] for key in SECTIONS}
    for path, note in entries:
        if not note or not note.keys() <= groups.keys():
            raise ValueError(f"Expected features, fixes or other in {path}")
        for key, items in note.items():
            if not isinstance(items, list) or not items or not all(isinstance(s, str) and s.strip() for s in items):
                raise ValueError(f"Expected a list of text entries in {path}")
            groups[key].extend("- " + s.strip().replace("\n", "\n  ") for s in items)
    return "\n\n".join(f"## {SECTIONS[key]}\n\n" + "\n".join(lines) for key, lines in groups.items() if lines)


def comparison(root, tag):
    """Reno omits empty releases, which still count for GitHub's comparison link."""
    tags = git(root, "tag", "--merged", "HEAD", "--sort=-v:refname", "--list", "v*").splitlines()
    series = re.escape(tag.split("-")[0])
    pattern = rf"{series}-rc\.\d+|{STABLE}" if "-rc." in tag else STABLE
    older = tags[tags.index(tag) + 1:]
    return next((t for t in older if t != tag.split("-")[0] and re.fullmatch(pattern, t)), "")


def collect(root, head, repository, tag="", pr_base=""):
    if not (tag or pr_base) or git(root, "rev-parse", "HEAD") != head:
        raise ValueError("Wrong checkout")
    files = tree(root, head)
    conf = config.Config(str(Path(__file__).parent))  # Ignore caller configuration.
    conf.reporoot = str(root.resolve())
    conf.override(stop_at_branch_base=False, encoding="utf-8")
    previous = ""
    if tag:
        if git(root, "rev-parse", f"refs/tags/{tag}^{{commit}}") != head or git(root, "branch", "--list", tag):
            raise ValueError("Tag does not match source or is shadowed by a branch")
        previous = comparison(root, tag)
        # Limit Reno to this series so a later promotion cannot change a rerun.
        series = re.escape(tag) + (r"(?:-rc\.\d+)?" if "-" not in tag else "")
        conf.override(branch=tag, release_tag_re=rf"^({series}|{re.escape(previous)})$",
                      pre_release_tag_re=r"(?P<pre_release>-rc\.\d+)$", collapse_pre_releases="-" not in tag)
        if previous and git(root, "rev-parse", f"refs/tags/{previous}^{{commit}}") == head:
            files &= {FOOTER}
    else:
        # Preview additions and edits, skipping unchanged moves into archive/.
        diff = git(root, "diff", "-M100%", "--diff-filter=AM", "--name-only", pr_base, head, "--",
                   "releasenotes/notes", FOOTER)
        files.intersection_update(diff.splitlines())

    body = ""
    paths = files - {FOOTER}
    if paths:
        with loader.Loader(conf, ignore_cache=True) as notes:
            if tag:
                paths &= {Path(p).as_posix() for p, _ in notes[tag]} if tag in notes.versions else set()
            body = markdown((p, notes.parse_note_file(p, head)) for p in sorted(paths)
                            if not ("-" in tag and "/rollup/" in p))
    if tag and not body:
        body = "No new user-facing changes were recorded for this release."
    if FOOTER in files:
        body = (body + "\n\n" + git(root, "show", f"{head}:{FOOTER}")).strip()
    if len(body.encode()) > 110000:
        raise ValueError("Release notes exceed the review limit")
    return dict(source=head, tag=tag, repository=repository, previous=previous, text=body)


if __name__ == "__main__":
    env = os.environ
    record = collect(Path("source"), env["GITHUB_SHA"], env["GITHUB_REPOSITORY"], env["TAG"], env["PR_BASE"])
    if record["tag"]:
        data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
        Path("release-notes.json").write_bytes(data)
        with open(env["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("digest=" + hashlib.sha256(data).hexdigest(), file=out)
    with open(env["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print("# Release notes preview\n", file=summary)
        print(record["text"] or "No new notes. Add a Reno note for user-facing changes.", file=summary)
