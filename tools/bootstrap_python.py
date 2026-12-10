#!/usr/bin/env python3
"""Locate a Python interpreter >= 3.12 for the SDK, provisioning one on macOS.

Purpose
-------
The public SDK requires Python 3.12 or newer. Linux and CI images provide it, but
a stock macOS install ships 3.9 and has no supported way to obtain a newer one
without Homebrew or a system-wide installer. This script therefore:

1. reuses an interpreter already present (``$PLCIDF_PYTHON``, ``python3.14`` /
   ``3.13`` / ``3.12`` / ``python3`` on ``PATH``, the usual macOS framework and
   Homebrew locations, and a previous provisioned copy);
2. otherwise, on macOS only, downloads a pinned python-build-standalone tarball,
   verifies its SHA-256, extracts it under the cache directory and reuses it.

Inputs
------
``--cache-dir`` (default ``~/.cache/plcidf``) and ``--json``.

Outputs
-------
Without ``--json``: the interpreter path on stdout, human notes on stderr.
With ``--json``: one object ``{"ok", "python", "version", "source"}``.
Exit status 0 when an interpreter is available and 1 otherwise.

Side effects
------------
May write only inside the cache directory. Nothing is installed system-wide, no
package manager runs, and no vendor software is involved.

Limits
------
Only ``darwin-arm64`` and ``darwin-x86_64`` are provisioned; other hosts must
supply their own Python 3.12+, which every supported Linux distribution and CI
image already does.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
from pathlib import Path
import urllib.request

MINIMUM = (3, 12)

# python-build-standalone releases pin exact bytes per platform. Both hashes were
# recorded from the published 20261208 assets and are re-checked after download.
PBS_RELEASE = "20261208"
PBS_VERSION = "3.12.16"
PBS_ASSETS = {
    "arm64": ("aarch64-apple-darwin",
              "2489be68bae32f9537f3eea1942f975db9dde5d7b75da35e94adca97657e3c90"),
    "x86_64": ("x86_64-apple-darwin",
               "dcac14758f65167cd67741ac7e1ee0b4b280970fed327a4ee79f66e372ff90c0"),
}
MAX_ARCHIVE_BYTES = 128 * 1024 * 1024
PROBE = "import sys; print('%d.%d.%d' % sys.version_info[:3])"


def version_of(interpreter: Path) -> tuple[int, int, int] | None:
    """Return the interpreter's (major, minor, micro) or None if it cannot run."""
    try:
        completed = subprocess.run([str(interpreter), "-c", PROBE], capture_output=True,
                                   text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return None
    if completed.returncode:
        return None
    match = re.fullmatch(r"(\d+)\.(\d+)\.(\d+)\s*", completed.stdout)
    return tuple(int(part) for part in match.groups()) if match else None


def candidates(cache_dir: Path):
    """Yield (path, source) pairs in preference order; duplicates are removed later."""
    explicit = os.environ.get("PLCIDF_PYTHON")
    if explicit:
        yield Path(explicit).expanduser(), "PLCIDF_PYTHON"
    for name in ("python3.14", "python3.13", "python3.12", "python3"):
        found = shutil.which(name)
        if found:
            yield Path(found), "path"
    for base in ("/opt/homebrew/bin", "/usr/local/bin", "/Library/Frameworks/Python.framework/Versions"):
        root = Path(base)
        if not root.is_dir():
            continue
        for name in ("python3.14", "python3.13", "python3.12", "python3"):
            candidate = root / name
            if candidate.is_file():
                yield candidate.resolve(), "host"
        for versioned in sorted(root.glob("3.1[2-9]/bin/python3"), reverse=True):
            yield versioned, "host"
    provisioned = cache_dir / "python" / PBS_VERSION / "python" / "bin" / f"python{PBS_VERSION.rsplit('.', 1)[0]}"
    if provisioned.is_file():
        yield provisioned, "provisioned"


def provision(cache_dir: Path, note) -> Path:
    """Download, verify and extract the pinned interpreter for this Mac."""
    arch = platform.machine()
    if platform.system() != "Darwin":
        raise RuntimeError("no Python %d.%d+ found; install it with the distribution "
                           "package manager (this script only provisions macOS)" % MINIMUM)
    if arch not in PBS_ASSETS:
        raise RuntimeError(f"no pinned Python build for macOS {arch}; install Python {MINIMUM[0]}.{MINIMUM[1]}+")
    triple, expected = PBS_ASSETS[arch]
    name = f"cpython-{PBS_VERSION}+{PBS_RELEASE}-{triple}-install_only.tar.gz"
    url = f"https://github.com/astral-sh/python-build-standalone/releases/download/{PBS_RELEASE}/{name}"
    root = cache_dir / "python"
    root.mkdir(parents=True, exist_ok=True)
    archive = root / name
    if not archive.exists():
        note(f"Downloading Python {PBS_VERSION} for macOS {arch}")
        with urllib.request.urlopen(url, timeout=120) as response:
            data = response.read(MAX_ARCHIVE_BYTES + 1)
        if len(data) > MAX_ARCHIVE_BYTES:
            raise RuntimeError("Python archive exceeds size bound")
        if hashlib.sha256(data).hexdigest() != expected:
            raise RuntimeError("pinned Python archive SHA-256 mismatch")
        archive.write_bytes(data)
    elif hashlib.sha256(archive.read_bytes()).hexdigest() != expected:
        raise RuntimeError("cached Python archive SHA-256 mismatch")
    destination = root / PBS_VERSION
    interpreter = destination / "python" / "bin" / f"python{PBS_VERSION.rsplit('.', 1)[0]}"
    if not interpreter.is_file():
        note(f"Extracting Python {PBS_VERSION} into {destination}")
        destination.mkdir(parents=True, exist_ok=True)
        with tarfile.open(archive, mode="r:gz") as tar:
            # ``filter`` exists from Python 3.12; this script must also run under
            # the old interpreter it is meant to replace, so validate manually.
            if hasattr(tarfile, "data_filter"):
                tar.extractall(destination, filter="data")
            else:
                for member in tar.getmembers():
                    if member.name.startswith("/") or ".." in Path(member.name).parts:
                        raise RuntimeError("Python archive contains an unsafe path")
                    if (member.issym() or member.islnk()) and member.linkname.startswith("/"):
                        raise RuntimeError("Python archive links outside the tree")
                tar.extractall(destination)
    if not interpreter.is_file():
        raise RuntimeError("extracted Python archive is missing its interpreter")
    return interpreter


def resolve(cache_dir: Path, note) -> tuple[Path, str, tuple[int, int, int]]:
    """Return (interpreter, source, version), provisioning only as a last resort."""
    seen = set()
    for path, source in candidates(cache_dir):
        key = str(path.resolve()) if path.exists() else str(path)
        if key in seen:
            continue
        seen.add(key)
        found = version_of(path)
        if found and found[:2] >= MINIMUM:
            return path, source, found
    interpreter = provision(cache_dir, note)
    found = version_of(interpreter)

    if not found or found[:2] < MINIMUM:
        raise RuntimeError("provisioned Python failed its version check")
    return interpreter, "provisioned", found


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cache-dir", type=Path,
                        default=Path.home() / ".cache" / "plcidf")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args(argv)

    def note(message: str):
        print(message, file=sys.stderr, flush=True)

    try:
        interpreter, source, version = resolve(args.cache_dir.expanduser(), note)
    except (OSError, RuntimeError, tarfile.TarError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}))
        else:
            note(f"error: {exc}")
        return 1
    if args.json:
        print(json.dumps({"ok": True, "python": str(interpreter), "source": source,
                          "version": "%d.%d.%d" % version}))
    else:
        print(interpreter)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
