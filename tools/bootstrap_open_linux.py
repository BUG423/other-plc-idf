#!/usr/bin/env python3
"""Build the pinned upstream MatIEC locally; no sudo or system installation.

Two ways to satisfy the autotools/bison prerequisites, both confined to
--directory and neither installing anything system-wide:

* --local-autotools extracts Ubuntu/Debian autoconf/automake packages (fast, but
  Debian-only).
* otherwise, any missing tool is built from a pinned GNU tarball: m4, autoconf,
  automake and bison. This is the portable path, and the only one that works on
  macOS, which ships no autoconf and a bison 2.3 that rejects the ``%code``
  directive used by MatIEC's ``stage1_2/iec_bison.yy``.

Upstream source archives are hash-pinned. Upstream code and binaries are never
added to this repo; everything lands under --directory.
"""
from __future__ import annotations
import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import tarfile
import urllib.error
import urllib.request

MATIEC_COMMIT = "3a41303bcb4e50403417bc39c63f88981d7d961e"
ARCHIVE_SHA256 = "21d249d9c65ff1a26404cfe0969a14a0c12d05e53871e26d77bdd4e8fd0a89a2"
URL = "https://codeload.github.com/beremiz/matiec/tar.gz/" + MATIEC_COMMIT

# Pinned GNU build tools, used only when the host lacks a usable version. The
# SHA-256 values are of the published .tar.xz archives and are re-checked on
# every bootstrap; the archives are cached under --directory. xz is used because
# these are the exact bytes this path was validated with. Mirrors are tried in
# order and the hash decides, so an unreliable mirror cannot change the input.
GNU_MIRRORS = ("https://ftp.gnu.org/gnu", "https://mirrors.kernel.org/gnu")
GNU_TOOLS = {
    "m4": {"version": "1.4.19", "path": "m4/m4-1.4.19.tar.xz",
           "sha256": "63aede5c6d33b6d9b13511cd0be2cac046f2e70fd0a07aa9573a04a82783af96"},
    "autoconf": {"version": "2.71", "path": "autoconf/autoconf-2.71.tar.xz",
                 "sha256": "f14c83cfebcc9427f2c3cea7258bd90df972d92eb26752da4ddad81c87a0faa4"},
    "automake": {"version": "1.16.5", "path": "automake/automake-1.16.5.tar.xz",
                 "sha256": "f01d58cd6d9d77fbdca9eb4bbd5ead1988228fdb73d6f7a201f5f8d6b118b469"},
    # bison >= 2.4 is required for `%code`; Apple's 2.3 cannot parse iec_bison.yy.
    "bison": {"version": "3.8.2", "path": "bison/bison-3.8.2.tar.xz",
              "sha256": "9bba0214ccf7f1079c5d59210045227bcf619519840ebfa80cd3849cff5a5bf2"},
}
BOOTSTRAP_TOOLS = ("m4", "autoconf", "automake", "bison")


def run_bounded(argv, *, cwd=None, env=None, log=None, timeout=60):
    """Bound the whole build process group, including make/compiler children."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdout=log or subprocess.PIPE,
                            stderr=subprocess.STDOUT, text=True, stdin=subprocess.DEVNULL,
                            start_new_session=True)
    try:
        output, _ = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except ProcessLookupError:
            pass
        try:
            proc.communicate(timeout=3)
        except subprocess.TimeoutExpired:
            try:
                os.killpg(proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
            proc.communicate(timeout=3)
        raise RuntimeError(f"{argv[0]} timed out after {timeout}s; process group terminated") from exc
    if proc.returncode:
        raise RuntimeError(f"{argv[0]} failed ({proc.returncode}); " + (output or "see toolchain-build.log")[-2000:])
    return output or ""


def sha(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def extract(tar, destination):
    """Extract one verified archive, refusing paths that escape `destination`.

    `filter=` exists from Python 3.12, but this script is also runnable directly
    by the interpreter it is meant to replace (stock macOS ships 3.9), so the
    member names are checked here too instead of relying on the newer keyword.
    Only archives whose SHA-256 matched a pin reach this function.
    """
    if hasattr(tarfile, "data_filter"):
        tar.extractall(destination, filter="data")
        return
    for member in tar.getmembers():
        parts = Path(member.name).parts
        if member.name.startswith("/") or ".." in parts:
            raise RuntimeError(f"archive contains an unsafe path: {member.name}")
        if (member.issym() or member.islnk()) and member.linkname.startswith("/"):
            raise RuntimeError(f"archive links outside the tree: {member.name}")
    tar.extractall(destination)


def tool_version(tool, path=None):
    """Return (major, minor) of an installed tool, or None when unusable.

    ``path`` overrides PATH so the check can see tools built in a previous
    bootstrap run. A tool that cannot run, or prints no version, counts as
    missing rather than raising: the caller then builds a pinned replacement.
    """
    resolved = shutil.which(tool, path=path) if path else shutil.which(tool)
    if not resolved:
        return None
    try:
        printed = run_bounded([resolved, "--version"], timeout=10)
    except (RuntimeError, OSError, subprocess.SubprocessError):
        return None
    match = re.search(r"(\d+)\.(\d+)", printed.splitlines()[0] if printed else "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def download_pinned(relative_path, archive, expected_sha256, label):
    """Download one archive from the first mirror that serves the pinned bytes.

    A mirror failure (TLS error, timeout, wrong hash) moves to the next mirror
    rather than aborting, because ftp.gnu.org intermittently drops TLS handshakes.
    Returns the URL that produced the pinned bytes; raises when none do.
    """
    failures = []
    for host in GNU_MIRRORS:
        url = f"{host}/{relative_path}"
        try:
            with urllib.request.urlopen(url, timeout=60) as response:
                data = response.read(64 * 1024 * 1024 + 1)
            if len(data) > 64 * 1024 * 1024:
                raise RuntimeError("archive exceeds size bound")
            if hashlib.sha256(data).hexdigest() != expected_sha256:
                raise RuntimeError("served bytes do not match the pin")
            archive.write_bytes(data)
            return url
        except (OSError, RuntimeError, urllib.error.URLError) as exc:
            failures.append(f"{url}: {exc}")
    raise RuntimeError(f"cannot fetch pinned {label} source from any mirror; " + "; ".join(failures))


def build_gnu_tools(directory, env, log, jobs):
    """Build only the missing GNU build tools from pinned tarballs.

    Uses PATH-resolved versions first, including tools built by an earlier run
    under ``<directory>/gnu-tools``, so repeated bootstraps do not rebuild. Tools
    built here are added to the front of ``env["PATH"]`` for MatIEC's
    autoreconf/configure/make. Returns a list of provenance records.

    Side effects: downloads and extracts tarballs under ``<directory>``, runs
    configure/make/make install, and mutates ``env``.
    """
    prefix = directory / "gnu-tools"
    search = os.pathsep.join(filter(None, [str(prefix / "bin"), env.get("PATH", "")]))

    needed = []
    autotools_ok = all(tool_version(name, search) for name in ("autoreconf", "automake", "aclocal"))
    if not autotools_ok:
        # autoconf's generated scripts and aclocal must agree with each other,
        # so a partial set is treated as missing and rebuilt as a group.
        needed += ["m4", "autoconf", "automake"]
    if (tool_version("bison", search) or (0, 0)) < (2, 4):
        needed.append("bison")
    if not needed:
        return []
    if "m4" not in needed and not tool_version("m4", search):
        needed.insert(0, "m4")

    sources = directory / "gnu-tools-src"
    sources.mkdir(parents=True, exist_ok=True)
    built = []
    for name in needed:
        spec = GNU_TOOLS[name]
        archive = sources / Path(spec["path"]).name
        used_url = None
        if not archive.exists():
            used_url = download_pinned(spec["path"], archive, spec["sha256"], name)
        if sha(archive) != spec["sha256"]:
            raise RuntimeError(f"pinned {name} source archive SHA-256 mismatch")
        source = sources / f"{name}-{spec['version']}"
        if not source.exists():
            with tarfile.open(archive, mode="r:xz") as tar:
                extract(tar, sources)
        log.write(f"\n=== {name} {spec['version']} (pinned tarball build) ===\n")
        log.flush()
        build_env = dict(env, PATH=search)
        run_bounded(["./configure", "--prefix", str(prefix)], cwd=source, env=build_env,
                    log=log, timeout=300)
        run_bounded(["make", "-j" + str(jobs)], cwd=source, env=build_env, log=log, timeout=600)
        run_bounded(["make", "install"], cwd=source, env=build_env, log=log, timeout=120)
        built.append({"name": name, "version": spec["version"],
                      "url": used_url or "cached under " + str(sources),
                      "sha256": spec["sha256"], "prefix": str(prefix)})
    env["PATH"] = search
    return built


def reused_toolchain(directory: Path):
    """Return the existing toolchain record when it still validates, else None.

    Re-running the bootstrap must not rebuild a compiler that is already present
    and unmodified: every caller (CLI ``toolchain --install``, CI, the macOS entry
    point) can then be idempotent. A hash mismatch falls through to a full rebuild
    rather than trusting the record.
    """
    record_path = directory / "toolchain.json"
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if record.get("schema") != "plcidf.open-linux.toolchain.v1" or record.get("matiec_commit") != MATIEC_COMMIT:
        return None
    compiler = directory / "bin/iec2c"
    if not compiler.is_file() or sha(compiler) != record.get("iec2c_sha256"):
        return None
    libraries = record.get("library_sha256")
    if not isinstance(libraries, dict) or not libraries:
        return None
    for relative, digest in libraries.items():
        path = directory / relative
        if not isinstance(relative, str) or not path.is_file() or sha(path) != digest:
            return None
    return record


def bootstrap(directory: Path, local_autotools: bool = False, jobs: int = 2):
    directory = directory.expanduser().resolve()
    directory.mkdir(parents=True, exist_ok=True)
    existing = reused_toolchain(directory)
    if existing is not None:
        return {"ok": True, "status": "reused", "toolchain_dir": str(directory),
                "manifest_path": str(directory / "toolchain.json"),
                "matiec_commit": MATIEC_COMMIT}
    # Hard prerequisites: a C/C++ compiler pair, make, and the two tools MatIEC's
    # own build invokes. autoconf/automake/bison/m4 are optional here because
    # build_gnu_tools() can supply pinned builds of them.
    for name in ("make", "flex", "perl"):
        if not shutil.which(name):
            raise RuntimeError(f"missing build dependency: {name}; no system installation attempted")
    compilers = [(c, cxx) for c, cxx in (("gcc", "g++"), ("cc", "c++"), ("clang", "clang++"))
                 if shutil.which(c) and shutil.which(cxx)]
    if not compilers:
        raise RuntimeError("missing C/C++ compiler pair (tried gcc/g++, cc/c++, clang/clang++); "
                           "no system installation attempted")
    cc, cxx = compilers[0]
    archive = directory / "matiec.tar.gz"
    if not archive.exists():
        with urllib.request.urlopen(URL, timeout=60) as response:
            data = response.read(16 * 1024 * 1024 + 1)
        if len(data) > 16 * 1024 * 1024:
            raise RuntimeError("upstream archive exceeds size bound")
        archive.write_bytes(data)
    if sha(archive) != ARCHIVE_SHA256:
        raise RuntimeError("pinned MatIEC source archive SHA-256 mismatch")
    source = directory / ("matiec-" + MATIEC_COMMIT)
    if not source.exists():
        with tarfile.open(fileobj=io.BytesIO(archive.read_bytes()), mode="r:gz") as tar:
            extract(tar, directory)
    # Verify every tracked upstream member before rebuilding an existing tree.
    # Configure/build products are additional files and do not alter this check.
    with tarfile.open(archive, mode="r:gz") as tar:
        for member in tar.getmembers():
            if member.isfile():
                relative = Path(member.name).relative_to("matiec-" + MATIEC_COMMIT)
                expected = tar.extractfile(member).read()
                if (source / relative).read_bytes() != expected:
                    raise RuntimeError("existing upstream source was modified: " + str(relative))
    env = os.environ.copy()
    dependency_packages = []
    # MatIEC's configure defaults to gcc/g++; name the detected pair explicitly
    # so a host without those aliases (or a differently named clang) still builds.
    env.setdefault("CC", cc)
    env.setdefault("CXX", cxx)
    log_path = directory / "toolchain-build.log"
    with log_path.open("w") as log:
        gnu_built = []
        if local_autotools:
            if not shutil.which("apt-get") or not shutil.which("dpkg-deb"):
                raise RuntimeError("--local-autotools requires Ubuntu/Debian apt-get and dpkg-deb")
            debs = directory / "debs"
            debs.mkdir(exist_ok=True)
            run_bounded(["apt-get", "download", "autoconf", "automake", "autotools-dev"], cwd=debs, timeout=90)
            prefix = directory / "autotools"
            for deb in sorted(debs.glob("*.deb")):
                run_bounded(["dpkg-deb", "-x", str(deb), str(prefix)], timeout=30)
                dependency_packages.append({"file": deb.name, "sha256": sha(deb)})
            usr = prefix / "usr"
            automakes = sorted((usr / "bin").glob("automake-*"))
            aclocals = sorted((usr / "bin").glob("aclocal-*"))
            if len(automakes) != 1 or len(aclocals) != 1:
                raise RuntimeError("cannot identify one extracted automake/aclocal version")
            automake_version = automakes[0].name.removeprefix("automake-")
            config = usr / "share/autoconf/autom4te.cfg"
            config.write_text(config.read_text().replace("/usr/share/autoconf", str(usr / "share/autoconf")))
            env.update({
                "PATH": str(usr / "bin") + os.pathsep + env.get("PATH", ""),
                "AUTOCONF": str(usr / "bin/autoconf"), "AUTOM4TE": str(usr / "bin/autom4te"),
                "AUTOHEADER": str(usr / "bin/autoheader"), "AUTOMAKE": str(automakes[0]),
                "ACLOCAL": str(aclocals[0]),
                "AC_MACRODIR": str(usr / "share/autoconf"),
                "autom4te_perllibdir": str(usr / "share/autoconf"),
                "autom4te_buildauxdir": str(usr / "share/autoconf/build-aux"),
                "PERL5LIB": str(usr / ("share/automake-" + automake_version)),
                "ACLOCAL_AUTOMAKE_DIR": str(usr / ("share/aclocal-" + automake_version)),
                "AUTOMAKE_LIBDIR": str(usr / ("share/automake-" + automake_version)),
                "trailer_m4": str(usr / "share/autoconf/autoconf/trailer.m4"),
            })
        else:
            # Portable path: no system installation and no apt-get. On macOS this
            # is the only route (Apple ships no autoconf and bison 2.3).
            gnu_built = build_gnu_tools(directory, env, log, jobs)
        commands = [([str(Path(env["AUTOCONF"]).with_name("autoreconf")) if "AUTOCONF" in env else "autoreconf", "-i"], 300),
                    (["./configure"], 300), (["make", "-j" + str(jobs)], 900)]
        for argv, timeout in commands:
            run_bounded(argv, cwd=source, env=env, log=log, timeout=timeout)
    (directory / "bin").mkdir(exist_ok=True)
    shutil.copy2(source / "iec2c", directory / "bin/iec2c")
    shutil.copytree(source / "lib", directory / "lib", dirs_exist_ok=True)
    (directory / "licenses").mkdir(exist_ok=True)
    shutil.copy2(source / "COPYING", directory / "licenses/MATIEC-COPYING")
    # Runtime C headers carry their own LGPLv3-or-later notices; preserve headers.
    # Record the compiler/parser actually used, not the host default, so the
    # manifest shows when a pinned GNU build tool replaced a host one.
    versions = {}
    reported = {"cc": env["CC"], "cxx": env["CXX"], "make": "make", "bison": "bison", "flex": "flex"}
    for label, tool in reported.items():
        versions[label] = run_bounded([shutil.which(tool, path=env.get("PATH")) or tool, "--version"],
                                      timeout=10).splitlines()[0]
    record = {"schema": "plcidf.open-linux.toolchain.v1", "matiec_commit": MATIEC_COMMIT,
              "source_url": URL, "source_archive_sha256": ARCHIVE_SHA256,
              "iec2c_sha256": sha(directory / "bin/iec2c"),
              "library_sha256": {str(p.relative_to(directory)): sha(p) for p in sorted((directory / "lib").rglob("*")) if p.is_file()},
              "build_tools": versions, "local_build_packages": dependency_packages,
              "gnu_build_tools": gnu_built,
              "licenses": {"compiler": "GPL-3.0-or-later (upstream COPYING)",
                           "C_runtime_headers": "Mixed LGPL-2.0-or-later / LGPL-3.0-or-later; individual upstream header notices apply"}}
    (directory / "toolchain.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n")
    return {"ok": True, "status": "installed", "toolchain_dir": str(directory),
            "manifest_path": str(directory / "toolchain.json"), "matiec_commit": MATIEC_COMMIT}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, required=True)
    parser.add_argument("--local-autotools", action="store_true")
    parser.add_argument("--jobs", type=int, default=2)
    args = parser.parse_args()
    if not 1 <= args.jobs <= 16:
        parser.error("--jobs must be 1..16")
    try:
        result = bootstrap(args.directory, args.local_autotools, args.jobs)
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"ok": False, "status": "failed", "error": str(exc)}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
