"""Convert caller requests into a plist and compare each signed architecture."""
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys


def unique_dict(items):
    result = {}
    for key, value in items:
        if not isinstance(key, str) or not key or key != key.strip() or not key.isprintable():
            raise ValueError("Expected a nonempty entitlement name")
        if key in result:
            raise ValueError("Duplicate entitlement name")
        result[key] = value
    return result


def requested(raw):
    value = json.loads(raw.strip() or "[]", object_pairs_hook=unique_dict)
    if isinstance(value, list):
        value = unique_dict((key, True) for key in value)
    if not isinstance(value, dict):
        raise ValueError("Expected a JSON array of entitlement names or a JSON object")
    # Reject JSON extensions (NaN or infinity) and unsupported plist types.
    json.dumps(value, allow_nan=False)
    canonical(value)
    return value


def canonical(value):
    # Differentiate plist booleans and numbers, even when True == 1 in Python.
    return plistlib.dumps(value, sort_keys=True)


def write_request(path, value):
    if value:
        with path.open("xb") as output:
            output.write(canonical(value))


def verify(app, arch, expected):
    raw = subprocess.check_output([
        "/usr/bin/codesign", "--display", "--architecture", arch,
        "--entitlements", "-", "--xml", str(app),
    ])
    actual = plistlib.loads(raw) if raw.strip() else {}
    if canonical(actual) != canonical(expected):
        raise ValueError(f"Signed entitlements differ from request on {arch}")


if __name__ == "__main__":
    mode, path, *args = sys.argv[1:]
    expected = requested(os.environ.get("APP_ENTITLEMENTS", ""))
    if mode == "write" and not args:
        write_request(Path(path), expected)
    elif mode == "verify" and len(args) == 1:
        verify(path, args[0], expected)
    else:
        raise SystemExit("Invalid entitlement operation")
