"""Release checks run on GitHub-hosted Ubuntu with Python 3.12.

Every rule here applies to any calling repository. Names, branches and package
lists come from the caller's workflow inputs. Never add an application here.
"""
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time
import tomllib
from urllib.parse import quote
import zipfile

N = r"(?:0|[1-9][0-9]*)"
VERSION = rf"v{N}\.{N}\.{N}(?:-rc\.{N})?"
SUMS, SOURCE = "SHA256SUMS", "SOURCE_COMMIT"
MAC_SUMS = "SHA256SUMS-macos"


def check(condition, message):
    if not condition:
        raise ValueError(message)


def output(**values):
    with open(os.environ["GITHUB_OUTPUT"], "a", encoding="utf-8") as f:
        for key, value in values.items():
            check("\n" not in str(value), "Invalid output")
            print(f"{key}={value}", file=f)


def run(*cmd):
    return subprocess.check_output(cmd, text=True, timeout=90).strip()


def api(path):
    endpoint = "repos/" + os.environ["GITHUB_REPOSITORY"]
    return json.loads(run("gh", "api", endpoint + ("/" + path if path else "")))


def identity(env):
    tag, sha = env["GITHUB_REF_NAME"], env["GITHUB_SHA"]
    check(env["GITHUB_EVENT_NAME"] == "push" and env["GITHUB_REF"] == "refs/tags/" + tag,
          "Only tag pushes are accepted")
    check(env["GITHUB_REF_PROTECTED"] == "true", "Protect version tags before releasing")
    check(re.fullmatch(r"[0-9a-f]{40}", sha), "Invalid source revision")
    check(re.fullmatch(VERSION, tag), "Expected a vX.Y.Z or vX.Y.Z-rc.N tag")
    return tag, sha


def check_remote(tag, sha):
    check(api("commits/" + tag)["sha"] == sha, "Tag target changed")
    releases = json.loads(run("gh", "api", "--paginate", "--slurp",
                              "repos/" + os.environ["GITHUB_REPOSITORY"] + "/releases?per_page=100"))
    check(not any(r["tag_name"] == tag for page in releases for r in page), "Release already exists")


def cargo_version(root, manifest):
    """Read a package's version, following Cargo's workspace inheritance."""
    path = root / manifest
    check(path.resolve().is_relative_to(root.resolve()), "Manifest is outside the source")
    doc = tomllib.loads(path.read_text(encoding="utf-8"))
    version = doc["package"].get("version") if "package" in doc else {"workspace": True}
    if version == {"workspace": True}:
        workspace = tomllib.loads((root / "Cargo.toml").read_text(encoding="utf-8"))
        version = workspace["workspace"]["package"]["version"]
    return version


def validate():
    env = os.environ
    tag, sha = identity(env)
    event = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_bytes())
    check(event.get("created") is True and event.get("deleted") is False, "Expected tag creation")
    git = ["git", "-C", "source"]
    check(run(*git, "rev-parse", "HEAD") == sha == run(*git, "rev-parse", "refs/tags/" + tag + "^{commit}"),
          "Checked out source differs from tag")
    branch = env.get("BRANCH") or api("")["default_branch"]
    run(*git, "merge-base", "--is-ancestor", sha, "refs/remotes/origin/" + branch)
    manifest = env["VERSION_MANIFEST"]
    check(manifest, "Name a version manifest, or none when the build stamps the version")
    if manifest != "none":
        check(tag == f"v{cargo_version(Path('source'), manifest)}", "Cargo version mismatch")
    check_remote(tag, sha)
    ci = ""
    if workflow := env.get("CI_WORKFLOW"):
        runs = api(f"actions/workflows/{quote(workflow, safe='')}/runs"
                   f"?branch={quote(branch, safe='')}&event=push&head_sha={sha}")["workflow_runs"]
        check(runs and runs[0]["head_sha"] == sha and runs[0]["conclusion"] == "success",
              f"Tag a commit with a successful {workflow} push run on {branch}")
        ci = str(int(runs[0]["id"]))
    output(source=sha, tag=tag, version=tag[1:], ci=ci)


def expand(text, tag):
    return text.replace("{version}", tag[1:]).replace("{tag}", tag)


def file_name(text, tag):
    name = expand(text.strip(), tag)
    check(re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]*", name), f"Invalid release file name {name!r}")
    return name


def packages(tag):
    """The caller's files in checksum order, and the executable inside its ZIP."""
    names = [file_name(line, tag) for line in os.environ["FILES"].splitlines() if line.strip()]
    check(names and len(set(names)) == len(names), "Expected distinct release files")
    exe = os.environ.get("EXECUTABLE", "")
    check(sum(name.endswith(".zip") for name in names) == bool(exe),
          "Name the executable exactly when releasing one ZIP")
    return names, exe and file_name(exe, tag)


def generated(names):
    """Files this workflow writes unless the caller supplies them."""
    commit = os.environ.get("SOURCE_COMMIT_FILE") == "true"
    return [name for name in [SUMS] + [SOURCE] * commit if name not in names]


def exact(root, names):
    check({p.name for p in root.iterdir()} == set(names), "Unexpected or missing files")
    for p in root.iterdir():
        check(p.is_file() and not p.is_symlink() and p.stat().st_size, "Invalid file")


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_bytes(path, expected, message):
    with path.open("rb") as f:
        check(f.read(len(expected) + 1) == expected, message)


def check_format(path):
    with path.open("rb") as f:
        header = f.read(11)
    if path.suffix == ".exe":
        check(header.startswith(b"MZ"), "Invalid Windows binary")
    elif path.suffix == ".AppImage":
        check(header.startswith(b"\x7fELF") and header[8:11] == b"AI\x02", "Invalid AppImage")


def checksums(dest, names):
    return "".join(f"{digest(dest / name)}  {name}\n" for name in names if name != SUMS).encode()


def check_records(dest, names, sha):
    check_bytes(dest / SUMS, checksums(dest, names), "Checksum mismatch")
    if (dest / SOURCE).exists():
        check_bytes(dest / SOURCE, (sha + "\n").encode(), "Wrong revision")


def prepare(tag, sha, inputs, dest, binaries):
    names, exe = packages(tag)
    found = {}
    for path in inputs.rglob("*"):
        check(not path.is_symlink(), "Unexpected link")
        if not path.is_dir():
            check(path.name not in found, "Two artifacts hold the same file")
            found[path.name] = path
    check(set(found) == set(names), "Unexpected or missing files")
    dest.mkdir()
    binaries.mkdir()
    for name in names:
        shutil.copyfile(found[name], dest / name)
        check_format(dest / name)
        if name.endswith(".zip"):
            with zipfile.ZipFile(dest / name) as archive:
                check(archive.namelist() == [exe], "Unexpected ZIP contents")
                check(archive.getinfo(exe).file_size <= 512 * 1024 * 1024, "Oversize executable")
                (binaries / exe).write_bytes(archive.read(exe))
            check_format(binaries / exe)
    for name in generated(names):
        (dest / name).write_bytes(checksums(dest, names) if name == SUMS else (sha + "\n").encode())
    exact(dest, names + generated(names))
    check_records(dest, names, sha)


def verify_file(p, sha, workflow="draft"):
    for delay in [5, 15, 30, 60, 0]:
        cmd = ["gh", "attestation", "verify", str(p), "--repo", os.environ["GITHUB_REPOSITORY"],
               "--signer-workflow", os.environ["SIGNER_REPOSITORY"] + f"/.github/workflows/{workflow}.yml",
               "--signer-digest", os.environ["SIGNER_SHA"], "--source-ref", os.environ["GITHUB_REF"],
               "--source-digest", sha, "--deny-self-hosted-runners"]
        if subprocess.run(cmd, timeout=90).returncode == 0:
            return
        check(delay, "Attestation check failed")
        time.sleep(delay)


def rendered_notes(repo, tag, sha):
    path = Path("notes/release-notes.json")
    check(path.is_file() and not path.is_symlink() and path.stat().st_size <= 256000,
          "Missing or oversized notes artifact")
    data = path.read_bytes()
    check(hashlib.sha256(data).hexdigest() == os.environ.get("NOTES_SHA256"), "Wrong notes digest")
    record = json.loads(data)
    check((record["source"], record["tag"], record["repository"]) == (sha, tag, repo),
          "Release notes belong to a different source")
    previous, text = record["previous"], record["text"]
    check(not previous or re.fullmatch(VERSION, previous), "Invalid comparison tag")
    check(isinstance(text, str) and text.strip() and len(text.encode()) <= 110000, "Empty or oversized notes")
    return text, previous


def upload(repo, rid, p):
    types = {".zip": "application/zip", ".AppImage": "application/vnd.appimage",
             ".dmg": "application/x-apple-diskimage", ".exe": "application/octet-stream",
             ".json": "application/json"}
    name = p.name
    mime = types.get(p.suffix, "text/plain")
    conn = http.client.HTTPSConnection("uploads.github.com", timeout=300)
    try:
        with p.open("rb") as content:
            conn.request("POST", f"/repos/{repo}/releases/{rid}/assets?name={name}", content, {
                "Authorization": "Bearer " + os.environ["GH_TOKEN"],
                "User-Agent": "release-workflows",
                "Content-Length": str(p.stat().st_size), "Content-Type": mime,
            })
            response = conn.getresponse()
            check(response.status == 201, f"Upload of {name} failed ({response.status})")
            check(json.load(response)["name"] == name, "GitHub changed an asset name")
    finally:
        conn.close()


def macos_name(tag):
    name = file_name(os.environ["LATE_MACOS"], tag)
    check(name.endswith(".dmg"), "Expected a disk image")
    return name


def macos_notice(tag, sha, original):
    """Bind the opt-in to the same run, policy pin and initial asset digests across attempts."""
    dmg = macos_name(tag)
    env = os.environ
    identity = [env["GITHUB_REPOSITORY"], tag, sha, env["GITHUB_RUN_ID"],
                env["SIGNER_REPOSITORY"], env["SIGNER_SHA"], dmg, sorted(original)]
    fingerprint = hashlib.sha256(json.dumps(identity).encode()).hexdigest()
    return (f"The signed Mac download (`{dmg}`) and its checksum (`{MAC_SUMS}`) may arrive later.\n"
            f"<!-- late-macos {fingerprint} -->")


def macos_inputs(tag):
    # Reject empty or multiple IDs before the download step can expand them.
    for key in ("RELEASE_ID", "ARTIFACT_ID"):
        check(re.fullmatch(r"[1-9][0-9]*", os.environ[key]), f"Invalid {key}")
    check(re.fullmatch(r"[0-9a-f]{64}", os.environ["DMG_SHA256"]), "Invalid signing job digest")
    return macos_name(tag)


def prepare_macos(tag, root):
    dmg = macos_inputs(tag)
    exact(root, [dmg])
    sums = checksums(root, [dmg])
    check(sums == f"{os.environ['DMG_SHA256']}  {dmg}\n".encode(), "Signing job digest mismatch")
    (root / MAC_SUMS).write_bytes(sums)
    return [root / MAC_SUMS, root / dmg]


def missing_macos(tag, sha, rid, files):
    check(api("commits/" + tag)["sha"] == sha, "Tag target changed")
    item = api("releases/" + rid)
    check(str(item["id"]) == rid and item["tag_name"] == tag, "Wrong release")
    assets = {a["name"]: a for a in item["assets"]}
    check(len(assets) == len(item["assets"]), "Duplicate release assets")
    check(all(a["state"] == "uploaded" for a in assets.values()), "Incomplete release asset")
    missing = []
    for p in files:
        if (existing := assets.pop(p.name, None)) is None:
            missing.append(p)
        else:
            check(existing["size"] == p.stat().st_size and existing["digest"] == "sha256:" + digest(p),
                  f"Different bytes already present for {p.name}")
    initial = [(name, a["digest"]) for name, a in assets.items()]
    notice = macos_notice(tag, sha, initial)
    check(item["body"].replace("\r\n", "\n").rstrip().endswith("\n\n" + notice),
          "Missing or changed Mac opt-in, release identity or original assets")
    if missing:
        check(item.get("immutable") is not True, "Cannot add Mac files to an immutable release")
        check(item.get("immutable") is False, "Cannot verify release mutability")
    return missing


def attach_macos(tag, sha, root):
    files = prepare_macos(tag, root)
    for p in files:
        verify_file(p, sha, "late-macos")
    rid = os.environ["RELEASE_ID"]
    # The checksum goes first. Recheck identity and all bytes after each POST.
    missing = missing_macos(tag, sha, rid, files)
    for p in files:
        if p in missing:
            upload(os.environ["GITHUB_REPOSITORY"], rid, p)
            missing = missing_macos(tag, sha, rid, files)
            check(p not in missing, f"Missing hosted file {p.name}")
    check(not missing, "Missing Mac files")


def release(tag, sha):
    repo = os.environ["GITHUB_REPOSITORY"]
    dest, binaries = Path("reviewed/files"), Path("reviewed/binaries")
    names, exe = packages(tag)
    files = names + generated(names)
    if os.environ.get("LATE_MACOS"):
        macos_name(tag)
        check(not any(n.lower().endswith(".dmg") or n.lower() == MAC_SUMS.lower() for n in files),
              "Mac download and checksum names are reserved")
    if exe:
        exact(binaries, [exe])
        verify_file(binaries / exe, sha)
    exact(dest, files)
    check_records(dest, names, sha)
    for name in files:
        verify_file(dest / name, sha)
    check_remote(tag, sha)
    base = "https://github.com/" + repo
    build = base + "/actions/runs/" + os.environ["GITHUB_RUN_ID"]
    title = expand(os.environ["TITLE"], tag).strip()
    check(title and title.isprintable(), "Invalid release title")
    notes = f"[Source]({base}/tree/{sha}) \u00b7 [Build and provenance]({build})"
    text, previous = rendered_notes(repo, tag, sha)
    if ci := os.environ.get("CI_RUN"):
        notes += f" \u00b7 [Tests]({base}/actions/runs/{int(ci)})"
    if guide := os.environ.get("VERIFY_GUIDE"):
        notes += f" \u00b7 [Verify your download]({base}/blob/{sha}/{quote(guide)})"
    if previous:
        notes += f" \u00b7 [Full changelog]({base}/compare/{previous}...{tag})"
    notes = text + "\n\n" + notes
    if os.environ.get("LATE_MACOS"):
        original = [(name, "sha256:" + digest(dest / name)) for name in files]
        notes += "\n\n" + macos_notice(tag, sha, original)
    prerelease = "-" in tag
    body = {"tag_name": tag, "name": title, "target_commitish": sha, "draft": True,
            "prerelease": prerelease, "body": notes, "generate_release_notes": False}
    created = json.loads(subprocess.check_output(
        ["gh", "api", "--method", "POST", "repos/" + repo + "/releases", "--input", "-"],
        input=json.dumps(body).encode(), timeout=90))
    check(created["draft"] and created["tag_name"] == tag, "Unexpected release")
    rid = str(int(created["id"]))
    for name in files:
        upload(repo, rid, dest / name)
    item = api("releases/" + rid)
    check(item["draft"] and item["tag_name"] == tag and item["prerelease"] == prerelease, "Draft metadata mismatch")
    check(item["name"] == title and item["body"].replace("\r\n", "\n") == notes,
          "Draft release notes mismatch")
    check(api("commits/" + tag)["sha"] == sha, "Published source reference changed")
    check(sorted(a["name"] for a in item["assets"]) == sorted(files), "Unexpected hosted files")
    for a in item["assets"]:
        p = dest / a["name"]
        check(a["state"] == "uploaded" and a["digest"] == "sha256:" + digest(p), "Hosted digest mismatch")
    output(release_id=rid)
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(f"Verified unpublished [draft {tag}]({item['html_url']}) from {sha}.", file=out)


if __name__ == "__main__":
    tag, sha = identity(os.environ)
    mode = sys.argv[1]
    if mode == "validate":
        validate()
    elif mode == "prepare":
        Path("reviewed").mkdir()
        prepare(tag, sha, Path("inputs"), Path("reviewed/files"), Path("reviewed/binaries"))
    elif mode == "macos-inputs":
        macos_inputs(tag)
    elif mode == "macos-prepare":
        prepare_macos(tag, Path("signed"))
    elif mode == "macos-attach":
        attach_macos(tag, sha, Path("signed"))
    elif mode == "draft":
        release(tag, sha)
    else:
        raise SystemExit("Unknown release stage")
