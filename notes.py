"""Render Reno notes as GitHub Markdown in a read-only job."""
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import textwrap

from reno import config, loader
import yaml

FOOTER = ".github/RELEASE_FOOTER.md"
SECTIONS = {"features": "Features", "fixes": "Fixes", "other": "Other changes"}
VERSION = r"v\d+\.\d+\.\d+"
NOTE = re.compile(r"releasenotes/notes/(?:archive/|rollup/)?[A-Za-z0-9][A-Za-z0-9_.-]*-([0-9a-f]{16})\.yaml")


def require(value, message):
    if not value:
        raise ValueError(message)


def git(root, *args):
    return subprocess.check_output(["git", "-C", root, *args], timeout=90).decode("utf-8")


def tree(root, ref):
    files, ids = {}, set()
    for entry in git(root, "ls-tree", "-rlz", ref, "--", "releasenotes/notes", FOOTER).split("\0"):
        if not entry:
            continue
        fields, path = entry.split("\t", 1)
        mode, kind, blob, size = fields.split()
        require(mode == "100644" and kind == "blob" and int(size) <= 32768,
                "Expected a regular file up to 32 KiB")
        if path != FOOTER:
            match = NOTE.fullmatch(path)
            require(match, f"Invalid Reno filename: {path}")
            require(match[1] not in ids, f"Duplicate Reno ID: {path}")
            ids.add(match[1])
        files[path] = blob
    return files


def tagged(root, tag, files):
    # Match stable tags and this series only. An abandoned preview must
    # never become the boundary for the next version's first RC.
    series, _, suffix = tag.partition("-")
    # A stable promotion may tag the very same commit after an RC.
    stable = rf"(?!{re.escape(series)}$){VERSION}" if suffix else VERSION
    pattern = rf"^(?:{stable}|{re.escape(series)}-rc\.\d+|{re.escape(tag)})$"
    # Load defaults outside the caller's checkout, ignoring its config and cache.
    conf = config.Config(str(Path(__file__).resolve().parent))
    conf.reporoot = str(root.resolve())
    conf.override(branch=tag, stop_at_branch_base=False, release_tag_re=pattern,
                  pre_release_tag_re=r"(?P<pre_release>-rc\.\d+)$",
                  collapse_pre_releases=not suffix, encoding="utf-8")
    with loader.Loader(conf, ignore_cache=True) as notes:
        for filename, sha in notes[tag] if tag in notes.versions else ():
            path = Path(filename).as_posix()
            require(path in files, "Unexpected note outside the tagged tree")
            if not (suffix and "/rollup/" in path):
                yield path, notes.parse_note_file(filename, sha)


def markdown(entries):
    groups = {key: [] for key in SECTIONS}
    for path, note in entries:
        require(isinstance(note, dict) and note and note.keys() <= SECTIONS.keys(),
                f"Expected features, fixes or other in {path}")
        for section, items in note.items():
            require(isinstance(items, list) and items, f"Expected a list in {path}")
            for item in items:
                require(isinstance(item, str) and item.strip(), f"Expected text in {path}")
                groups[section].append("- " + textwrap.indent(item.strip(), "  ").lstrip())
    return "\n\n".join("## " + SECTIONS[key] + "\n\n" + "\n".join(lines)
                       for key, lines in groups.items() if lines)


def collect(root, head, repository, tag="", pr_base=""):
    require(re.fullmatch("[0-9a-f]{40}", head), "Invalid source")
    files = tree(root, head)
    footer = files.pop(FOOTER, "")
    previous = ""
    if pr_base:
        require(re.fullmatch("[0-9a-f]{40}", pr_base), "Invalid comparison commit")
        old = tree(root, pr_base)
        if footer == old.get(FOOTER):
            footer = ""
        preview = ((path, yaml.safe_load(git(root, "cat-file", "blob", blob)))
                   for path, blob in files.items()
                   if blob not in (old.get(path), old.get(path.replace("/archive/", "/"))))
        body = markdown(preview)
    else:
        require(re.fullmatch(VERSION + r"(?:-[A-Za-z0-9.-]+)?", tag), "Invalid tag")
        require(git(root, "rev-parse", f"refs/tags/{tag}^{{commit}}").strip() == head,
                "Tag does not match source")
        require(not git(root, "branch", "--list", tag), "Branch shadows tag")
        # Reno omits empty releases. Include them in GitHub's comparison link.
        tags = git(root, "tag", "--merged", head, "--sort=-version:refname", "--list", "v*").splitlines()
        rc = re.fullmatch(r"(.*)-rc\.(\d+)", tag)
        previous = next((t for t in tags if rc and re.fullmatch(re.escape(rc[1]) + r"-rc\.\d+", t)
                         and int(t.split(".")[-1]) < int(rc[2])), "")
        previous = previous or next((t for t in tags if t != tag.split("-")[0] and re.fullmatch(VERSION, t)), "")
        # Two RC tags on one commit have no changes between them.
        same = previous and git(root, "rev-parse", f"refs/tags/{previous}^{{commit}}").strip() == head
        body = "" if same else markdown(tagged(root, tag, files))
        body = body or "No new user-facing changes were recorded for this release."
    if footer:
        body = (body + "\n\n" + git(root, "cat-file", "blob", footer).strip()).strip()
    require(len(body.encode()) <= 110000, "Release notes exceed the review limit")
    return dict(source=head, tag=tag, repository=repository, previous=previous, text=body)


def main():
    root = Path("source")
    repo, head = os.environ["GITHUB_REPOSITORY"], os.environ["GITHUB_SHA"]
    require(git(root, "rev-parse", "HEAD").strip() == head, "Wrong checkout")
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "pull_request":
        base = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())["pull_request"]["base"]["sha"]
        record = collect(root, head, repo, pr_base=base)
    else:
        require(event == "push" and os.environ["GITHUB_REF_TYPE"] == "tag", "Expected PR or tag")
        record = collect(root, head, repo, tag=os.environ["GITHUB_REF_NAME"])
        data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
        Path("release-notes.json").write_bytes(data)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("digest=" + hashlib.sha256(data).hexdigest(), file=out)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print("# Release notes preview\n", file=summary)
        print(record["text"] or "No new notes. Add a Reno note for user-facing changes.", file=summary)


if __name__ == "__main__":
    main()
