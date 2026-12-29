#!/usr/bin/env python3
"""Build an sdist and its wheel, then exercise only the installed public SDK.

Inputs are the checkout and optionally an existing MatIEC toolchain. A fresh
temporary environment runs outside the checkout with no device access. Site
sources, model files, vendor binaries and device records must not be packaged.
Only an explicitly requested report/dist directory persists after this check.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import venv
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]


def run(argv, *, cwd, env, expected=0, timeout=180):
    """Run one bounded local process; retain failures and never retry it."""
    result = subprocess.run(list(map(str, argv)), cwd=cwd, env=env, text=True,
                            capture_output=True, timeout=timeout)
    if result.returncode != expected:
        raise RuntimeError(f"{argv!r} returned {result.returncode}:\n{result.stdout}\n{result.stderr}")
    return result


def _public_path(name):
    parts = Path(name.lower()).parts
    forbidden = {"plc", "wsl-tools", "projects", "data", "logs", "wsl-probe"}
    return (not any(part in forbidden for part in parts)
            and not any(word in name.lower() for word in ("easy521", "bess", "autoshop", "vendor_"))
            and Path(name).suffix.lower() not in {".slx", ".slxc", ".pdb", ".exe", ".dll", ".bin"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--dist-dir", type=Path)
    parser.add_argument("--toolchain-dir", type=Path,
                        help="Existing MatIEC toolchain; this check never downloads one")
    parser.add_argument("--skip-git-metadata", action="store_true",
                        help="Compatibility option; this check never invokes Git")
    args = parser.parse_args()
    env = dict(os.environ)
    for key in ("PYTHONPATH", "PLC_IDF_PATH", "PLCIDF_ROOT", "PLCIDF_CONFIG", "PY2PLC_ROOT",
                "PY2PLC_CONFIG", "PLCIDF_OPEN_LINUX_TOOLCHAIN", "PLCIDF_OPEN_LINUX_STATE"):
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    with tempfile.TemporaryDirectory(prefix="plcidf-public-dist-") as temp:
        work = Path(temp)
        dist = work / "dist"
        # PyPA build's default flow builds the wheel from the newly built sdist.
        run([sys.executable, "-m", "build", "--outdir", dist, ROOT],
            cwd=work, env=env)
        wheel, = dist.glob("*.whl")
        sdist, = dist.glob("*.tar.gz")
        with ZipFile(wheel) as archive:
            wheel_files = {name: archive.read(name) for name in archive.namelist() if not name.endswith("/")}
        with tarfile.open(sdist, "r:gz") as archive:
            sdist_files = {m.name.split("/", 1)[1]: archive.extractfile(m).read()
                           for m in archive.getmembers() if m.isfile() and "/" in m.name}
        for kind, files in (("wheel", wheel_files), ("sdist", sdist_files)):
            rejected = [name for name in files if not _public_path(name)]
            if rejected:
                raise AssertionError(f"private/vendor files in {kind}: {rejected}")
        resource_hashes = {}
        for name, data in wheel_files.items():
            prefix = "plc_idf/_resources/"
            if not name.startswith(prefix):
                continue
            relative = name[len(prefix):]
            if data != (ROOT / relative).read_bytes() or sdist_files.get(relative) != data:
                raise AssertionError(f"resource is not identical in checkout/sdist/wheel: {relative}")
            resource_hashes[relative] = hashlib.sha256(data).hexdigest()
        assert "examples/open_linux/boolean_ladder/main.st" in resource_hashes
        template_files = ("main.st", "scenarios.json", "plcidf.json", "README.md", "AGENTS.md")
        for template in ("structured", "bindings"):
            for filename in template_files:
                assert f"examples/open_linux/{template}/{filename}" in resource_hashes
        for asset in ("index.html", "watch.css", "watch.js", "edit.html", "edit.css", "edit.js"):
            name = "plc_idf/viewer/" + asset
            assert wheel_files[name] == sdist_files["src/" + name] == (ROOT / "src" / name).read_bytes()
        environment = work / "installed"
        venv.EnvBuilder(with_pip=True).create(environment)
        python = environment / "bin/python"
        command = environment / "bin/plcidf"
        run([python, "-m", "pip", "install", "--no-deps", wheel], cwd=work, env=env)
        checks = []

        def call(*options, expected=0):
            completed = run([command, *options], cwd=work, env=env, expected=expected)
            value = json.loads(completed.stdout)
            checks.append({"command": list(map(str, options)), "ok": value.get("ok"),
                           "status": value.get("status")})
            return value

        location = json.loads(run([python, "-c", "import json,plc_idf;print(json.dumps(plc_idf.__file__))"],
                                  cwd=work, env=env).stdout)
        assert Path(location).is_relative_to(environment)
        assert run([environment / "bin/py2plc", "--version"], cwd=work, env=env).stdout.startswith("plcidf ")
        assert len(call("targets", "--json")["profiles"]) == 2
        project = work / "motor"
        assert call("init", project, "--template", "motor", "--json")["ok"]
        assert call("-C", project, "check", "--json")["ok"]
        assert call("-C", project, "build", "--json")["status"] == "preview"
        structured = work / "structured"
        bindings = work / "bindings"
        for directory in (structured, bindings):
            assert call("init", directory, "--template", directory.name, "--json")["ok"]
            assert call("-C", directory, "check", "--json")["ok"]
            for filename in template_files:
                actual = hashlib.sha256((directory / filename).read_bytes()).hexdigest()
                assert actual == resource_hashes[f"examples/open_linux/{directory.name}/{filename}"]
        exchange = call("ladder", "export", bindings / "main.st", "--plcopen",
                        "--output-dir", work / "bindings-ld", "--json")
        assert exchange["reimport_checked"] and not exchange["device_access"]
        plan = call("-C", bindings, "deploy", "--watch", "--json")
        assert not plan["executed"] and [s["operation"] for s in plan["steps"]] == [
            "build", "flash", "run", "monitor"]
        starter = work / "adapter_demo"
        assert call("init", starter, "--target", "example-controller", "--json")["scaffold"]
        assert call("-C", starter, "targets", "--json")["project"]["default_dev_mode"] == "offline"
        assert call("-C", starter, "deploy", "--json")["status"] == "preview"
        assert not (starter / "build").exists()
        missing = work / "missing-toolchain"
        assert call("-C", project, "doctor", "--toolchain-dir", missing, "--json", expected=1)["status"] == "unavailable"
        assert not missing.exists() and not (project / "build").exists()
        boolean = work / "boolean.st"
        boolean.write_text("PROGRAM Main\nVAR\nA:BOOL;\nY:BOOL;\nEND_VAR\nY := A;\nEND_PROGRAM\n")
        ladder = call("ladder", "export", boolean, "--output-dir", work / "ladder", "--json")
        assert ladder["device_access"] is False and ladder["device_compilation_verified"] is False
        imported = call("ladder", "import", work / "ladder/program.ld.xml", "--new-project",
                        work / "roundtrip", "--json")
        assert imported["ok"] and not imported["device_access"] and not imported["compiled"]
        assert call("-C", work / "roundtrip", "check", "--json")["ok"]
        application = work / "external"
        application.mkdir()
        (application / "main.st").write_text("PROGRAM Main\nEND_PROGRAM\n")
        (application / "adapter.py").write_text(
            "def execute(operation, request):\n"
            "    return {'ok': True, 'device_access': False, 'operation': operation}\n")
        (application / "plcidf.json").write_text(json.dumps({
            "schema_version": 3, "name": "external", "source": "main.st",
            "target": {"id": "fixture-controller", "adapter": "adapter.py", "operations": ["build"]}}))
        assert call("-C", application, "check", "--json")["ok"]
        assert call("-C", application, "build", "--json")["status"] == "preview"
        assert call("-C", application, "build", "--execute", "--json")["executed"] is True
        verification = structured_verification = bindings_verification = None
        if args.toolchain_dir:
            verification = call("-C", project, "verify", "--trace", "--toolchain-dir",
                                args.toolchain_dir.expanduser().resolve(), "--json")
            assert verification["ok"] and verification["status"] == "verified"
            page = work / "motor.html"
            view = call("-C", project, "watch", "--replay", "--output", page, "--json")
            assert view["assertions_passed"] and view["build_hash"] == verification["build_hash"]
            assert verification["build"]["trace_sites"]
            assert "STARTUP_DELAY.ET" in page.read_text(encoding="utf-8")
            structured_verification = call("-C", structured, "verify", "--trace", "--toolchain-dir",
                                           args.toolchain_dir.expanduser().resolve(), "--json")
            assert structured_verification["ok"] and structured_verification["build"]["trace_sites"]
            assert structured_verification["summary"]["passed"] == 5
            bindings_verification = call("-C", bindings, "verify", "--trace", "--toolchain-dir",
                                         args.toolchain_dir.expanduser().resolve(), "--json")
            assert bindings_verification["ok"] and bindings_verification["build"]["trace_sites"]
            assert bindings_verification["summary"]["assertions_passed"] == 63
            local = call("-C", bindings, "deploy", "--execute", "--duration", 15,
                         "--toolchain-dir", args.toolchain_dir.expanduser().resolve(), "--json")
            try:
                assert local["sample"]["values"]["COUNTER"] > 0 and not local["device_access"]
                observed = call("-C", bindings, "monitor", "--run-id", local["run_id"], "--json")
                assert observed["build_hash"] == local["build_hash"]
            finally:
                call("-C", bindings, "stop", "--run-id", local["run_id"], "--json")
        report = {"schema": "plcidf.public-distribution-check.v1", "result": "passed",
                  "timestamp_utc": datetime.now(timezone.utc).isoformat(),
                  "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
                  "sdist_sha256": hashlib.sha256(sdist.read_bytes()).hexdigest(),
                  "wheel_files": sorted(wheel_files), "sdist_files": sorted(sdist_files),
                  "resource_hashes": resource_hashes, "installed_package": location,
                  "checks": checks, "verification": verification,
                  "structured_verification": structured_verification,
                  "bindings_verification": bindings_verification,
                  "hardware_accessed": False, "device_firmware_compiled": False,
                  "source_revision": None, "note": "Temporary installation paths are removed after validation."}
        if args.dist_dir:
            args.dist_dir.mkdir(parents=True, exist_ok=True)
            for path in (wheel, sdist):
                shutil.copy2(path, args.dist_dir / path.name)
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
        print(json.dumps({"result": report["result"], "wheel_files": len(wheel_files),
                          "sdist_files": len(sdist_files), "public_resources": len(resource_hashes),
                          "installed_checks": len(checks), "local_st_verified": verification is not None,
                          "hardware_accessed": False,
                          "report": str(args.report) if args.report else None}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
