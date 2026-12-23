"""Release checks run on GitHub-hosted Ubuntu with Python 3.12."""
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
import zipfile

PROJECTS = {
    "launcher": ("eq-launcher", "main", "package-*"),
    "ma": ("eq-client", "main", "ma-release"),
    "proxy": ("p99-login-proxy", "main", "*-release"),
    "ninjalooter": ("ninjalooter", "rust", "*-release"),
}
DESKTOP_PREFIXES = {"proxy": "P99LoginProxy", "ninjalooter": "ninjalooter"}
MA_PACKAGES = (("x86_64-pc-windows-msvc", "exe"), ("x86_64-unknown-linux-gnu", "AppImage"))
N = r"(?:0|[1-9][0-9]*)"
VERSION = rf"v{N}\.{N}\.{N}"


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
    app = env["APP"]
    repo, branch, pattern = PROJECTS[app]
    tag = env["GITHUB_REF_NAME"]
    sha = env["GITHUB_SHA"]
    check(env["GITHUB_REPOSITORY"] == "eq-p99-tools/" + repo, "Wrong caller")
    check(env["GITHUB_EVENT_NAME"] == "push" and env["GITHUB_REF"] == "refs/tags/" + tag,
          "Only tag pushes are accepted")
    check(env["GITHUB_REF_PROTECTED"] == "true", "Protect version tags before releasing")
    check(re.fullmatch(r"[0-9a-f]{40}", sha), "Invalid source revision")
    stable_or_rc = VERSION + rf"(?:-rc\.{N})?"
    patterns = {"launcher": stable_or_rc, "ma": stable_or_rc,
                "ninjalooter": rf"v(?:[2-9]|[1-9][0-9]+)\.{N}\.{N}(?:-rc\.{N})?",
                "proxy": rf"v2\.{N}\.{N}(?:-(?:[A-Za-z-]+|{N})(?:\.(?:[A-Za-z-]+|{N}))*)?"}
    check(re.fullmatch(patterns[app], tag), "Unsupported release version")
    return app, branch, tag, sha, pattern


def check_remote(tag, sha):
    check(api("commits/" + tag)["sha"] == sha, "Tag target changed")
    releases = json.loads(run("gh", "api", "--paginate", "--slurp",
                              "repos/" + os.environ["GITHUB_REPOSITORY"] + "/releases?per_page=100"))
    check(not any(r["tag_name"] == tag for page in releases for r in page), "Release already exists")


def ninja_branch(default):
    # The Python tree on master must never qualify as the Rust release branch.
    check(default in {"master", "rust", "main"}, "Unknown NinjaLooter branch policy")
    return "main" if default == "main" else "rust"


def validate():
    app, branch, tag, sha, pattern = identity(os.environ)
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    check(event.get("created") is True and event.get("deleted") is False, "Expected tag creation")
    git = ["git", "-C", "source"]
    check(run(*git, "rev-parse", "HEAD") == sha == run(*git, "rev-parse", "refs/tags/" + tag + "^{commit}"),
          "Checked out source differs from tag")
    if app == "ninjalooter":
        branch = ninja_branch(api("")["default_branch"])
    run(*git, "merge-base", "--is-ancestor", sha, "refs/remotes/origin/" + branch)
    if app != "proxy":
        manifest = tomllib.loads(Path("source/Cargo.toml").read_text())
        check(tag == "v" + manifest["workspace"]["package"]["version"], "Cargo version mismatch")
    if app == "ma":
        client = tomllib.loads(Path("source/apps/eq-client/Cargo.toml").read_text())
        check(client["package"]["version"]["workspace"] is True, "Client must use workspace version")
    if app == "ninjalooter":
        desktop = tomllib.loads(Path("source/src-tauri/Cargo.toml").read_text())["package"]
        check(desktop["name"] == "ninjalooter" and desktop["version"] == {"workspace": True},
              "NinjaLooter must use the workspace version")
    check_remote(tag, sha)
    ci = ""
    if app == "launcher":
        runs = api("actions/workflows/ci.yml/runs?branch=main&event=push&head_sha=" + sha)["workflow_runs"]
        check(runs and runs[0]["head_sha"] == sha and runs[0]["conclusion"] == "success",
              "Tag a commit with successful main CI")
        ci = str(int(runs[0]["id"]))
    output(source=sha, tag=tag, version=tag[1:], ci=ci, pattern=pattern)


def inventory(app, tag):
    version = tag[1:]
    flag = os.environ.get("INCLUDE_MACOS")
    check(flag in ("true", "false"), "Missing or invalid macOS selection")
    mac = flag == "true"
    check(bool(os.environ.get("MA_MAC_RECORD_SHA256")) == (app == "ma" and mac),
          "Unexpected or missing MA Mac receipt")
    if app == "launcher":
        return {f"package-{os_name}": [f"eq-launcher-{tag}-{suffix}"] for os_name, suffix in [
            ("Windows", "windows-x64.zip"), ("Linux", "linux-x64.AppImage"), ("macOS", "macos-universal.dmg")]
            if mac or os_name != "macOS"}
    if app in DESKTOP_PREFIXES:
        stem = f"{DESKTOP_PREFIXES[app]}-{version}"
        packages = {"windows-release": [stem + ".zip"], "linux-release": [stem + "-x86_64.AppImage"]}
        if mac:
            packages["macos-release"] = [stem + "-universal.dmg"]
        return packages
    check(app == "ma", "Unknown release inventory")
    packages = [f"eq-client-{tag}-{target}.{ext}" for target, ext in MA_PACKAGES]
    if mac:
        packages.append(f"eq-client-{tag}-universal-apple-darwin.dmg")
    return {"ma-release": [*packages, "LICENSE", "THIRD-PARTY-NOTICES.md", "SOURCE_COMMIT",
                           "eq-client-release.json", "SHA256SUMS"]}


def windows_exe(app, tag):
    return "eq-launcher.exe" if app == "launcher" else f"{DESKTOP_PREFIXES[app]}-{tag[1:]}.exe"


def exact(root, names):
    check({p.name for p in root.iterdir()} == set(names), "Unexpected or missing files")
    for p in root.iterdir():
        check(p.is_file() and not p.is_symlink() and p.stat().st_size, "Invalid file")


def digest(p):
    with p.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def check_appimage(path):
    with path.open("rb") as f:
        header = f.read(11)
        check(header.startswith(b"\x7fELF") and header[8:11] == b"AI\x02", "Invalid AppImage")


def check_bytes(path, expected, message):
    with path.open("rb") as f:
        check(f.read(len(expected) + 1) == expected, message)


def mac_package(dest, name, file_hash, sha, pin):
    # The native verifier measured the installed executable after ejecting
    # the final image. Bind its canonical receipt to this exact DMG.
    check(re.fullmatch("[0-9a-f]{64}", pin), "Invalid Mac receipt pin")
    package = {"target": "universal-apple-darwin", "triples": ["aarch64-apple-darwin", "x86_64-apple-darwin"],
               "format": "dmg", "name": name, "size": (dest / name).stat().st_size, "sha256": file_hash}
    metadata = dest / "eq-client-release.json"
    check(metadata.stat().st_size <= 16384, "Oversized client metadata")
    try:
        exe = json.loads(metadata.read_bytes())["assets"][2]["executable"]
        size, digest_hex = exe["size"], exe["sha256"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise ValueError("Invalid Mac executable metadata") from exc
    check(type(size) is int and size > 0 and isinstance(digest_hex, str)
          and re.fullmatch("[0-9a-f]{64}", digest_hex), "Invalid Mac executable")
    executable = {"path": "Marginal Advantage.app/Contents/MacOS/eq-client",
                  "size": size, "sha256": digest_hex}
    receipt = {"commit": sha, "package": package, "executable": executable}
    raw = (json.dumps(receipt, indent=2) + "\n").encode()
    check(hashlib.sha256(raw).hexdigest() == pin, "Mac receipt mismatch")
    return {**package, "executable": executable}


def check_ma(dest, tag, sha, files):
    run_id = os.environ["GITHUB_RUN_ID"]
    check(re.fullmatch(r"[1-9][0-9]*", run_id), "Invalid release run ID")
    check_bytes(dest / "SOURCE_COMMIT", (sha + "\n").encode(), "Wrong revision")
    hashes = {name: digest(dest / name) for name in files if name != "SHA256SUMS"}
    sums = "".join(f"{value}  {name}\n" for name, value in hashes.items()).encode()
    check_bytes(dest / "SHA256SUMS", sums, "Checksum mismatch")
    with (dest / files[0]).open("rb") as f:
        check(f.read(2) == b"MZ", "Invalid Windows binary")
    check_appimage(dest / files[1])

    # Reconstruct the exact schema 1 record written by contrib/release_metadata.py.
    # No fields, filenames or targets from the downloaded JSON drive verification.
    assets = []
    for (target, ext), name in zip(MA_PACKAGES, files[:2], strict=True):
        measured = {"size": (dest / name).stat().st_size, "sha256": hashes[name]}
        assets.append({
            "target": target, "triples": [target], "format": ext.lower(), "name": name,
            **measured, "executable": {"path": name, **measured},
        })
    if pin := os.environ.get("MA_MAC_RECORD_SHA256"):
        assets.append(mac_package(dest, files[2], hashes[files[2]], sha, pin))
    doc = {"schema": 1, "product": "eq-client", "version": tag[1:], "tag": tag,
           "commit": sha, "run_id": run_id, "assets": assets}
    expected = (json.dumps(doc, indent=2) + "\n").encode()
    check_bytes(dest / "eq-client-release.json", expected, "Client release metadata mismatch")


def prepare(app, tag, sha, inputs, dest, binaries):
    spec = inventory(app, tag)
    check({p.name for p in inputs.iterdir()} == set(spec), "Wrong input artifacts")
    dest.mkdir()
    binaries.mkdir()
    for group, names in spec.items():
        folder = inputs / group
        check(folder.is_dir() and not folder.is_symlink(), "Invalid artifact directory")
        exact(folder, names)
        for name in names:
            shutil.copyfile(folder / name, dest / name)
    if app == "ma":
        check_ma(dest, tag, sha, spec["ma-release"])
        return
    files = [name for names in spec.values() for name in names if name != "SHA256SUMS"]
    sums = "".join(f"{digest(dest / name)}  {name}\n" for name in files).encode()
    (dest / "SHA256SUMS").write_bytes(sums)
    if app == "launcher":
        (dest / "SOURCE_COMMIT").write_bytes((sha + "\n").encode())
    exe = windows_exe(app, tag)
    with zipfile.ZipFile(dest / files[0]) as archive:
        check(archive.namelist() == [exe], "Unexpected ZIP contents")
        check(archive.getinfo(exe).file_size <= 512 * 1024 * 1024, "Oversize executable")
        data = archive.read(exe)
        check(data.startswith(b"MZ"), "Invalid Windows binary")
        (binaries / exe).write_bytes(data)
    check_appimage(dest / files[1])


def verify_file(p, sha):
    for delay in [5, 15, 30, 60, 0]:
        cmd = ["gh", "attestation", "verify", str(p), "--repo", os.environ["GITHUB_REPOSITORY"],
               "--signer-workflow", "eq-p99-tools/release-workflows/.github/workflows/draft.yml",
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
    check(not previous or re.fullmatch(VERSION + r"(?:-rc\.\d+)?", previous), "Invalid comparison tag")
    check(isinstance(text, str) and text.strip() and len(text.encode()) <= 110000, "Empty or oversized notes")
    return text, previous


def release(app, tag, sha):
    repo = os.environ["GITHUB_REPOSITORY"]
    spec = inventory(app, tag)
    dest, binaries = Path("reviewed/files"), Path("reviewed/binaries")
    files = [name for group in spec.values() for name in group]
    if app != "ma":
        files.append("SHA256SUMS")
        if app == "launcher":
            files.append("SOURCE_COMMIT")
        exact(binaries, [windows_exe(app, tag)])
        verify_file(next(binaries.iterdir()), sha)
    exact(dest, files)
    if app == "ma":
        check_ma(dest, tag, sha, files)
    for name in files:
        verify_file(dest / name, sha)
    check_remote(tag, sha)
    base = "https://github.com/" + repo
    build = base + "/actions/runs/" + os.environ["GITHUB_RUN_ID"]
    title = {"launcher": "EQ Launcher " + tag, "ma": "Marginal Advantage " + tag, "proxy": tag[1:],
             "ninjalooter": tag[1:]}[app]
    notes = f"[Source]({base}/tree/{sha}) \u00b7 [Build and provenance]({build})"
    if app == "ma" and os.environ.get("MA_MAC_RECORD_SHA256"):
        notes = ("This release includes the Windows x64 client, a Linux x86_64 AppImage and a "
                 "universal macOS disk image for Apple Silicon and Intel. "
                 "**Linux and macOS remain unsupported** during development.\n\n" + notes)
    elif app == "ma":
        notes = ("This release includes the Windows x64 client and a Linux x86_64 AppImage. "
                 "**Linux and macOS remain unsupported** during development. "
                 "No macOS package is included.\n\n" + notes)
    text, previous = rendered_notes(repo, tag, sha)
    if app == "launcher":
        ci = str(int(os.environ["CI_RUN"]))
        notes += (f" · [Tests]({base}/actions/runs/{ci})"
                  f" · [Verify your download]({base}/blob/{sha}/.github/RELEASE.md)")
    if previous:
        notes += f" · [Full changelog]({base}/compare/{previous}...{tag})"
    notes = text + "\n\n" + notes
    prerelease = "-" in tag
    body = {"tag_name": tag, "name": title, "target_commitish": sha, "draft": True,
            "prerelease": prerelease, "body": notes, "generate_release_notes": False}
    created = json.loads(subprocess.check_output(
        ["gh", "api", "--method", "POST", "repos/" + repo + "/releases", "--input", "-"],
        input=json.dumps(body).encode(), timeout=90))
    check(created["draft"] and created["tag_name"] == tag, "Unexpected release")
    rid = str(int(created["id"]))
    types = {".zip": "application/zip", ".AppImage": "application/vnd.appimage",
             ".dmg": "application/x-apple-diskimage", ".exe": "application/octet-stream",
             ".json": "application/json"}
    for name in files:
        p = dest / name
        mime = types.get(p.suffix, "text/plain")
        conn = http.client.HTTPSConnection("uploads.github.com", timeout=300)
        try:
            with p.open("rb") as content:
                conn.request("POST", f"/repos/{repo}/releases/{rid}/assets?name={name}", content, {
                    "Authorization": "Bearer " + os.environ["GH_TOKEN"],
                    "User-Agent": "eq-p99-tools-release-workflows",
                    "Content-Length": str(p.stat().st_size), "Content-Type": mime,
                })
                response = conn.getresponse()
                check(response.status == 201, f"Upload of {name} failed ({response.status})")
                check(json.load(response)["name"] == name, "GitHub changed an asset name")
        finally:
            conn.close()
    item = api("releases/" + rid)
    check(item["draft"] and item["tag_name"] == tag and item["prerelease"] == prerelease, "Draft metadata mismatch")
    check(item["name"] == title and item["body"].replace("\r\n", "\n") == notes,
          "Draft release notes mismatch")
    check(api("commits/" + tag)["sha"] == sha, "Published source reference changed")
    check(sorted(a["name"] for a in item["assets"]) == sorted(files), "Unexpected hosted files")
    for a in item["assets"]:
        p = dest / a["name"]
        check(a["state"] == "uploaded" and a["digest"] == "sha256:" + digest(p), "Hosted digest mismatch")
    with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
        print(f"Verified unpublished [draft {tag}]({item['html_url']}) from {sha}.", file=out)


if __name__ == "__main__":
    app, _, tag, sha, _ = identity(os.environ)
    mode = sys.argv[1]
    if mode == "validate":
        validate()
    elif mode == "prepare":
        Path("reviewed").mkdir()
        prepare(app, tag, sha, Path("inputs"), Path("reviewed/files"), Path("reviewed/binaries"))
    elif mode == "draft":
        release(app, tag, sha)
    else:
        raise SystemExit("Unknown release stage")
