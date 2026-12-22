"""Render only tracked release notes. Run in the read-only job, never in the publisher."""
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

POLICY = Path(__file__).resolve().parent / "notes"
APPS = {"launcher": "eq-launcher", "ma": "eq-client",
        "proxy": "p99-login-proxy", "ninjalooter": "ninjalooter"}
FOOTER = ".github/RELEASE_FOOTER.md"
TAG = re.compile(r"v(\d+)\.(\d+)\.(\d+)(?:-(?:rc\.(\d+)|[A-Za-z0-9.-]+))?")
FRAGMENT = re.compile(r"changelog\.d/(?:(archive|rollup)/)?([A-Za-z0-9][A-Za-z0-9_.-]*\.md)")


def require(value, message):
    if not value:
        raise ValueError(message)


def git(root, *args, data=None):
    return subprocess.check_output(["git", "-C", str(root), *args], input=data, timeout=90)


def previous(root, head, tag):
    """RCs compare with the preceding RC in this series. Stable ignores every preview."""
    current = TAG.fullmatch(tag)
    require(current, "Invalid release tag")
    version = tuple(map(int, current.groups()[:3]))
    rc = current[4]
    stable, candidates = {}, {}
    for candidate in git(root, "tag", "--merged", head, "--list", "v*").decode().splitlines():
        match = TAG.fullmatch(candidate)
        if not match:
            continue
        parts = tuple(map(int, match.groups()[:3]))
        if "-" not in candidate and parts < version:
            stable[parts] = candidate
        elif rc and match[4] and parts == version and int(match[4]) < int(rc):
            candidates[int(match[4])] = candidate
    choices = candidates or stable
    return choices[max(choices)] if choices else ""


def tree(root, ref):
    entries = {}
    if not ref:
        return entries
    listing = git(root, "ls-tree", "-r", "-l", "-z", ref, "--", "changelog.d", FOOTER)
    for entry in listing.split(b"\0"):
        if not entry:
            continue
        fields, path = entry.decode("utf-8").split("\t", 1)
        if path == "changelog.d/README.md":
            continue
        mode, kind, blob, size = fields.split()
        require(mode == "100644" and kind == "blob" and int(size) <= 32768,
                "Expected a regular Markdown file up to 32 KiB")
        if path == FOOTER:
            key = path
        else:
            match = FRAGMENT.fullmatch(path)
            require(match, "Invalid changelog.d path")
            # Folding MA's log moves a file without making it a new change.
            key = ("rollup/" if match[1] == "rollup" else "") + match[2]
        require(key not in entries, "Duplicate changelog fragment name")
        entries[key] = blob
    return entries


def read_blobs(root, entries):
    if not entries:
        return {}
    require(len(entries) <= 1000, "Too many release notes")
    query = "".join(blob + "\n" for blob in entries.values()).encode()
    stream = io.BytesIO(git(root, "cat-file", "--batch", data=query))
    result = {}
    for name, expected in entries.items():
        blob, kind, size = stream.readline().decode().split()
        require(kind == "blob" and blob == expected, "Unexpected Git object")
        text = stream.read(int(size)).decode("utf-8-sig").replace("\r\n", "\n").strip()
        require(stream.read(1) == b"\n" and text and "\x00" not in text, "Empty or invalid note")
        result[name] = text
    return result


def render(entries, app, version):
    if not entries:
        return ""
    # Only the pinned policy supplies Jinja, configuration and tool arguments.
    with tempfile.TemporaryDirectory() as directory:
        tmp = Path(directory)
        for file in ("template.md", "towncrier.toml"):
            shutil.copyfile(POLICY / file, tmp / file)
        fragments = tmp / "fragments"
        fragments.mkdir()
        for i, (name, text) in enumerate(sorted(entries.items()), start=1):
            category = next((k for k in ("feature", "fix") if name.endswith(f".{k}.md")), "change")
            if not text.startswith(("- ", "* ")):
                text = "- " + text
            (fragments / f"{i}.{category}.md").write_text(text + "\n", encoding="utf-8")
        result = subprocess.run(
            [sys.executable, "-I", "-X", "utf8", "-m", "towncrier", "build", "--draft",
             "--name", APPS[app], "--version", version, "--config", "towncrier.toml"],
            cwd=tmp, capture_output=True, timeout=60, check=True)
        body = result.stdout.decode("utf-8").replace("\r\n", "\n").strip()
        require(body, "Empty Towncrier output")
        return body


def collect(root, head, app, tag="", pr_base=""):
    require(re.fullmatch("[0-9a-f]{40}", head), "Invalid source")
    if pr_base:
        require(re.fullmatch("[0-9a-f]{40}", pr_base), "Invalid comparison commit")
        baseline, prior = pr_base, ""
    else:
        require(git(root, "rev-parse", f"refs/tags/{tag}^{{commit}}").decode().strip() == head,
                "Tag does not match source")
        prior = previous(root, head, tag)
        baseline = "refs/tags/" + prior if prior else ""
    current, old = tree(root, head), tree(root, baseline)
    selected = {k: oid for k, oid in current.items()
                if (old.get(k) != oid or (not pr_base and k == FOOTER))
                and (not k.startswith("rollup/") or "-" not in tag)}
    entries = read_blobs(root, selected)
    footer = entries.pop(FOOTER, "")
    body = render(entries, app, tag[1:] or "preview")
    if not body and not pr_base:
        body = "No new user-facing changes were recorded for this release."
    text = "\n\n".join(part for part in (body, footer) if part)
    require(len(text.encode()) <= 110000, "Release notes exceed the review limit")
    return dict(source=head, tag=tag, app=app, previous=prior, text=text)


def main():
    root = Path("source")
    app, head = os.environ["APP"], os.environ["GITHUB_SHA"]
    require(os.environ["GITHUB_REPOSITORY"] == "eq-p99-tools/" + APPS[app], "Wrong caller")
    require(git(root, "rev-parse", "HEAD").decode().strip() == head, "Wrong checkout")
    event = os.environ["GITHUB_EVENT_NAME"]
    if event == "pull_request":
        base = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())["pull_request"]["base"]["sha"]
        record = collect(root, head, app, pr_base=base)
    else:
        require(event == "push" and os.environ["GITHUB_REF_TYPE"] == "tag", "Expected PR or tag")
        record = collect(root, head, app, tag=os.environ["GITHUB_REF_NAME"])
        data = json.dumps(record, ensure_ascii=False, sort_keys=True).encode()
        Path("release-notes.json").write_bytes(data)
        with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as out:
            print("digest=" + hashlib.sha256(data).hexdigest(), file=out)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a", encoding="utf-8") as summary:
        print("# Release notes preview\n", file=summary)
        print(record["text"] or "No new notes. Add a changelog.d fragment for user-facing changes.",
              file=summary)


if __name__ == "__main__":
    main()
