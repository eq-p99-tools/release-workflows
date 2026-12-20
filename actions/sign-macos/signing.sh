#!/bin/bash
# Trusted releases on disposable GitHub-hosted macOS runners only.
# The prepared volume is signed in place. Never run anything from it here.
set +x
set -euo pipefail
export -n MACOS_CERTIFICATE_P12_BASE64 MACOS_CERTIFICATE_PASSWORD APPLE_API_KEY_P8_BASE64
export -n APPLE_API_KEY_ID APPLE_API_ISSUER_ID
export PATH=/usr/bin:/bin:/usr/sbin:/sbin
export LC_ALL=C
unset CDPATH BASH_ENV ENV PYTHONPATH
die() { echo "sign-macos: $*" >&2; exit 1; }
[[ $# == 0 && $(uname -s) == Darwin ]] || die "Expected macOS and named inputs"
require_signing_inputs() {
    : "${RUNNER_TEMP:?Missing private runner temporary directory}"
    : "${MACOS_CERTIFICATE_P12_BASE64:?Missing Developer ID Application PKCS#12}"
    : "${MACOS_CERTIFICATE_PASSWORD:?Missing PKCS#12 password}"
    : "${APPLE_API_KEY_P8_BASE64:?Missing App Store Connect team key}"
    [[ $RUNNER_TEMP == /* && -d $RUNNER_TEMP ]] || die "Invalid RUNNER_TEMP"
    [[ ${APPLE_TEAM_ID:-} =~ ^[A-Z0-9]{10}$ ]] || die "Invalid APPLE_TEAM_ID"
    [[ ${APPLE_API_KEY_ID:-} =~ ^[A-Z0-9]{10}$ ]] || die "Invalid APPLE_API_KEY_ID"
    local uuid='^[[:xdigit:]]{8}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{4}-[[:xdigit:]]{12}$'
    [[ ${APPLE_API_ISSUER_ID:-} =~ $uuid ]] || die "Invalid APPLE_API_ISSUER_ID"
}

require_signing_inputs
: "${VOLUME_DIRECTORY:?Missing volume-directory}"
: "${APP_PATH:?Missing app-path}"
: "${VOLUME_NAME:?Missing volume-name}"
: "${OUTPUT_DMG:?Missing output-dmg}"
[[ $VOLUME_NAME =~ ^[A-Za-z0-9][A-Za-z0-9._\ -]{0,62}$ ]] || die "Invalid volume name"

# Validate before creating any files. The only external link allowed is a
# conventional Applications shortcut. Internal framework aliases must stay
# in the same framework. Never package credentials or sign links in place.
targets=$(python3 -I -B - <<'PY'
import os
from pathlib import Path
import plistlib
import re
import stat

def require(ok, reason):
    if not ok:
        raise SystemExit(reason)

def absolute(name):
    value = os.environ[name]
    p = Path(value)
    require(p.is_absolute() and p.anchor == "/" and ".." not in p.parts
            and value == str(p) and value.isprintable(), "Invalid absolute path")
    return p

def directory(path):
    require(path.is_dir() and path.resolve(strict=True) == path and path.parent != path,
            "Expected an existing directory without links")

def regular(path):
    meta = path.lstat()
    require(stat.S_ISREG(meta.st_mode) and meta.st_nlink == 1,
            "Expected a regular file without links")

volume, app, output, temp = map(absolute, ("VOLUME_DIRECTORY", "APP_PATH", "OUTPUT_DMG", "RUNNER_TEMP"))
for path in (volume, app, output.parent, temp):
    directory(path)
require(app.parent == volume and app.suffix == ".app", "Expected one top-level application")
require(output.suffix == ".dmg" and not os.path.lexists(output), "Output must be a new .dmg")
for path in (temp, output.parent):
    require(not any(volume.samefile(p) for p in (path, *path.parents)),
            "Staging must exclude secrets and output")
require(output.parent.stat().st_dev == temp.stat().st_dev,
        "Output must share the runner temporary volume")

frameworks = app / "Contents" / "Frameworks"
nested = []
def walk_error(error):
    raise error

for root, dirs, files in os.walk(volume, onerror=walk_error, followlinks=False):
    for name in dirs + files:
        path = Path(root) / name
        require(name.isprintable(), "Invalid file name")
        if path.is_symlink():
            link = os.readlink(path)
            if path == volume / "Applications" and link == "/Applications":
                continue
            framework = next((p for p in path.parents if p.suffix == ".framework"), None)
            require(framework and frameworks in framework.parents and not os.path.isabs(link)
                    and ".." not in Path(link).parts and framework in path.resolve(strict=True).parents,
                    "Unsafe link in volume")
            continue
        require(path != volume / "Applications", "Invalid Applications shortcut")
        kind = path.suffix.lower()
        require(kind not in {".p8", ".p12", ".pfx", ".pem", ".keychain", ".keychain-db"},
                "Private material in volume")
        if not path.is_dir():
            regular(path)
        if kind in {".app", ".appex", ".xpc"}:
            require(path == app, "Extra application or service requires its own signing policy")
        if kind in {".framework", ".dylib", ".so"}:
            require(frameworks in path.parents, "Unexpected nested code location")
            if kind == ".framework":
                require(path.is_dir(), "Malformed framework")
                versions = path / "Versions"
                if versions.exists():
                    require(versions.is_dir() and not versions.is_symlink()
                            and (versions / "Current").is_symlink()
                            and len(list(versions.iterdir())) == 2,
                            "Expected a single current framework version")
            else:
                regular(path)
            nested.append(path)

info = app / "Contents" / "Info.plist"
regular(info)
with info.open("rb") as stream:
    metadata = plistlib.load(stream)
exe = metadata.get("CFBundleExecutable", "")
require(metadata.get("CFBundlePackageType") == "APPL" and metadata.get("CFBundleIdentifier")
        and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._ -]*", exe), "Invalid app metadata")
main = app / "Contents" / "MacOS" / exe
regular(main)
require(os.access(main, os.X_OK), "Main executable is not runnable")
print(main)
for target in sorted(nested, key=lambda p: (-len(p.parts), str(p))):
    print(target)
PY
)
main_executable=${targets%%$'\n'*}
archs=$(lipo -archs "$main_executable")
case $archs in
    arm64|x86_64|"arm64 x86_64"|"x86_64 arm64") ;;
    *) die "Unexpected Mach-O architecture" ;;
esac

# Verify the cryptographic requirement on every slice, not a certificate's
# display name alone. A local signing time is not a trusted Timestamp.
verify_developer_id() {
    local product=$1 details arch
    if [[ $product == *.app ]]; then
        codesign --verify --deep --strict --all-architectures -R="$requirement" "$product"
        for arch in $archs; do
            python3 -I -B "$GITHUB_ACTION_PATH/entitlements.py" verify "$product" "$arch"
            details=$(codesign --display --verbose=4 --architecture "$arch" "$product" 2>&1)
            grep -q '^Timestamp=.' <<<"$details" || die "Missing secure $arch timestamp"
            grep -Eq 'flags=0x[[:xdigit:]]+\([^)]*runtime' <<<"$details" || die "Missing $arch hardened runtime"
        done
    else
        codesign --verify --strict -R="$requirement" "$product"
        details=$(codesign --display --verbose=4 "$product" 2>&1)
        grep -q '^Timestamp=.' <<<"$details" || die "Missing secure disk image timestamp"
    fi
}

echo "Preparing a temporary signing keychain"
original=()
while IFS= read -r path; do
    [[ -z $path ]] || original+=("$path")
done < <(security list-keychains -d user | sed -E 's/^[[:space:]]*"//;s/"[[:space:]]*$//')
private=$(mktemp -d "$RUNNER_TEMP/eq-sign.XXXXXXXX")
chain=$private/signing.keychain-db
cleanup_signing() {
    local failed=0
    if [[ ${#original[@]} -gt 0 ]]; then
        security list-keychains -d user -s "${original[@]}" || failed=1
    fi
    if [[ -e $chain ]]; then
        security delete-keychain "$chain" || failed=1
    fi
    rm -rf "$private" || failed=1
    if [[ $failed == 1 ]]; then
        echo "Could not clean up the signing directory" >&2
        exit 1
    fi
}
trap cleanup_signing EXIT
trap 'exit 1' HUP INT TERM
plist="$private/entitlements.plist"
python3 -I -B "$GITHUB_ACTION_PATH/entitlements.py" write "$plist"
(umask 077; printf '%s' "$MACOS_CERTIFICATE_P12_BASE64" | base64 -D > "$private/signing.p12")
[[ -s $private/signing.p12 ]] || die "Missing decoded certificate"
unset MACOS_CERTIFICATE_P12_BASE64
password=$(openssl rand -hex 32)
security create-keychain -p "$password" "$chain"
security set-keychain-settings -lut 1800 "$chain"
security unlock-keychain -p "$password" "$chain"
if [[ ${#original[@]} -gt 0 ]]; then
    security list-keychains -d user -s "$chain" "${original[@]}"
else
    security list-keychains -d user -s "$chain"
fi
echo "Importing the Developer ID Application identity"
security import "$private/signing.p12" -f pkcs12 -k "$chain" \
    -P "$MACOS_CERTIFICATE_PASSWORD" -T /usr/bin/codesign
unset MACOS_CERTIFICATE_PASSWORD
rm -f "$private/signing.p12"
echo "Checking the signing identity and Apple team"
identity=$(security find-identity -v -p codesigning "$chain" | awk -v team="$APPLE_TEAM_ID" '
    $0 ~ ("\"Developer ID Application: .* \\(" team "\\)\"[[:space:]]*$") { print $2 }
')
[[ $identity =~ ^[[:xdigit:]]{40}$ ]] || die "Expected one valid Developer ID Application identity for APPLE_TEAM_ID"
security find-identity -v -p codesigning | grep -F "$identity" >/dev/null ||
    die "Temporary identity unavailable in user keychain search list"
echo "Granting the signing tools key access"
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$password" "$chain" >/dev/null
echo "Signing the app"

# Sign dependencies inside-out. Do not inherit caller entitlements, load
# caller scripts, run the product, or use --deep when signing.
requirement="anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists and certificate leaf[subject.OU] = \"$APPLE_TEAM_ID\""
while IFS= read -r target; do
    [[ $target != "$main_executable" ]] || continue
    codesign --force --sign "$identity" --timestamp --options runtime "$target"
    codesign --verify --strict --all-architectures -R="$requirement" "$target"
done <<<"$targets"
app_options=(--force --sign "$identity" --timestamp --options runtime)
if [[ -f $plist ]]; then
    app_options+=(--entitlements "$plist")
fi
codesign "${app_options[@]}" "$APP_PATH"
echo "Verifying every architecture"
verify_developer_id "$APP_PATH"
echo "Packaging and signing the image"
dmg_path=$private/release.dmg
hdiutil create -quiet -volname "$VOLUME_NAME" -srcfolder "$VOLUME_DIRECTORY" -fs HFS+ -format UDZO "$dmg_path"
codesign --sign "$identity" --timestamp "$dmg_path"
verify_developer_id "$dmg_path"
security delete-keychain "$chain"
if [[ ${#original[@]} -gt 0 ]]; then
    security list-keychains -d user -s "${original[@]}"
fi
echo "Submitting to Apple for notarization"

# Submit the outermost container. The service also scans the signed app.
key="$private/AuthKey_$APPLE_API_KEY_ID.p8"
(umask 077; printf '%s' "$APPLE_API_KEY_P8_BASE64" | base64 -D > "$key")
[[ -s $key ]] || die "Missing decoded App Store Connect key"
unset APPLE_API_KEY_P8_BASE64
result=$private/notary.json
xcrun notarytool submit "$dmg_path" --key "$key" --key-id "$APPLE_API_KEY_ID" \
    --issuer "$APPLE_API_ISSUER_ID" --wait --output-format json > "$result"
rm -f "$key"
status=$(plutil -extract status raw -o - "$result")
[[ $status == Accepted ]] || die "Apple did not accept the disk image for notarization"
xcrun stapler staple "$dmg_path"
xcrun stapler validate "$dmg_path"
verify_developer_id "$dmg_path"
spctl --assess --type open --context context:primary-signature --verbose=4 "$dmg_path"
spctl --assess --type execute --verbose=4 "$APP_PATH"
hdiutil verify "$dmg_path"
# GitHub-hosted runner temp and workspace share one volume. Publish only
# after all checks succeed, never overwrite an existing output.
python3 -I -B -c 'import os, sys; os.link(sys.argv[1], os.environ["OUTPUT_DMG"])' "$dmg_path"
