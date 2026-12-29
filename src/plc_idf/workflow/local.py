"""One local build, release and optional bounded run shared by dev and deploy.

Inputs are checked schema-2 projects. Release verification and process control
belong to the MatIEC backend. No device transport or adapter is loaded here.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

from ..open_project import check_open_project
from ..targets import BuildRequestV2
from ..verification import _hashes


def _snapshot(root, manifest):
    check = check_open_project(root)
    if not check.ok or check.manifest != manifest:
        raise ValueError("project changed or failed validation, reload plcidf.json")
    return check.source_hashes


def deploy_local(root: Path, manifest: dict, backend, *, execute=False, start=True,
                 trace=False, duration_s=600, sample_ms=100, build_dir=None,
                 expected_source=None) -> dict:
    """Plan or execute the local project, returning ordered per-step receipts.

    root identifies the checked application, backend owns its runtime state.
    duration_s bounds process lifetime in seconds and sample_ms is the observer
    interval in milliseconds. trace enables instrumentation. expected_source
    is the editor's normalized ST text, if supplied. Invalid inputs raise
    ValueError or OSError. Execution failures preserve completed steps and
    never retry. The caller owns a successful run until stop or expiry.
    A preview writes nothing and does not require a compiler.
    """
    if not all(type(flag) is bool for flag in (execute, start, trace)):
        raise ValueError("execute, start and trace must be booleans")
    if type(duration_s) not in (float, int) or not 0 < duration_s <= 3600:
        raise ValueError("duration must be in (0, 3600] seconds")
    if type(sample_ms) is not int or not 1 <= sample_ms <= 10000:
        raise ValueError("sample interval must be in 1..10000 ms")
    root = Path(root).resolve()
    inputs = _snapshot(root, manifest)
    source = root / manifest["source"]
    build = Path(build_dir).resolve() if build_dir else root / "build"
    BuildRequestV2(source=source.resolve(), build_dir=build.resolve(), profile_id="open-linux").validate()
    # MatIEC snapshots normalize the UTF-8 BOM and CRLF. Keep the byte-level
    # fingerprint as well to catch a file change between operations.
    text = source.read_text(encoding="utf-8-sig")
    if expected_source is not None and text != expected_source:
        raise ValueError("ST changed before the local build, reload the project")
    cycle = manifest["task"]["cycle_ms"]
    digest = hashlib.sha256(text.encode()).hexdigest()
    actions = ("build", "flash", "run") if start else ("build", "flash")
    report = {"schema": "plcidf.local-deployment.v1", "target": "open-linux",
              "project_dir": str(root), "build_dir": str(build), "source_sha256": digest,
              "input_hashes": inputs, "executed": execute, "device_access": False,
              "physical_io": False, "cycle_ms": cycle, "trace": trace, "steps": [],
              "automatic_retries": 0}
    if start:
        report.update(duration_s=duration_s, sample_ms=sample_ms)
    if not execute:
        return {**report, "ok": True, "status": "preview",
                "steps": [{"operation": op, "status": "preview", "executed": False} for op in actions]}

    for op in actions:
        step = {"operation": op, "executed": False}
        report["steps"].append(step)
        try:
            if _snapshot(root, manifest) != inputs:
                raise ValueError("source or manifest changed before " + op)
            step["executed"] = True
            if op == "build":
                result = backend.build(source, build, cycle_ms=cycle,
                                       signals=manifest.get("signals"), trace=trace)
            elif op == "flash":
                result = backend.deploy(report["build_manifest"], execute=True)
            else:
                result = backend.run(report["release_manifest"], duration_s=duration_s,
                                     sample_interval_ms=sample_ms)
            step.update({k: result[k] for k in ("status", "manifest_path", "stage", "run_id", "timeout_s", "error_code")
                         if k in result})
            if result.get("ok") is not True:
                if result.get("error_code") == "E_TIMEOUT":
                    report["error_code"] = "E_TIMEOUT"
                raise ValueError(str(result.get("diagnostics") or result.get("error")
                                     or f"{op} not confirmed")[:2400])
            if op == "build":
                hashes = _hashes(result)
                if hashes["source_sha256"] != digest or result.get("cycle_ms") != cycle:
                    raise ValueError("build does not match the requested source and cycle")
                report.update(hashes, build_manifest=result["manifest_path"])
            elif op == "flash":
                if (result.get("release_id") != report["build_hash"] or
                        any(result.get(k) != report[k] for k in ("build_hash", "program_hash"))):
                    raise ValueError("local release does not match this build")
                report.update(release_id=result["release_id"], release_manifest=result["manifest_path"])
            else:
                _hashes(result, report)
                if not result.get("run_id") or not result.get("sample"):
                    raise ValueError("local run has no confirmed first sample")
                report.update(run_id=result["run_id"], sample=result["sample"])
            step["ok"] = True
        except (ValueError, OSError, KeyError) as error:
            if op == "run" and step.get("run_id"):
                # Only the process created by this call may be cleaned up.
                try:
                    step["stopped"] = backend.stop(step["run_id"]).get("ok") is True
                except (OSError, ValueError):
                    step["stopped"] = False
            step.update(ok=False, status="failed", error=str(error))
            return {**report, "ok": False, "status": "failed", "stage": op, "error": str(error)}
    return {**report, "ok": True, "status": report["steps"][-1]["status"]}
