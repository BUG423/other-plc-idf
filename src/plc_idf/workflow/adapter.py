"""Single-attempt deployment of one schema-3 application via its trusted adapter.

A fresh build and matching adapter acknowledgements are necessary for success.
File checks bind the declared inputs and handoff, but cannot prove compiler
correctness, a vendor application format, or the state of physical hardware.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
import secrets
import stat

from ..project_adapter import load_project, perform


_RESERVED = {"deployment", "deployment_id", "candidate", "manifest", "manifest_path", "run_id",
             "target_id", "build_dir", "source", "source_sha256", "application_sha256"}
_CANDIDATE = {"kind", "path", "sha256", "target_id", "source_sha256"}


def _options(options: dict | None) -> dict:
    groups = {} if options is None else options
    if type(groups) is not dict or groups.keys() - {"build", "flash", "run"}:
        raise ValueError("deploy options must be grouped by build, flash and run")
    for name, group in groups.items():
        if type(group) is not dict or _RESERVED.intersection(group):
            raise ValueError(f"{name} options must be an object without reserved deployment fields")
    # Check even the last group before the first process. The existing adapter
    # runner accepts at most 1 MiB including paths, envelopes and the candidate.
    try:
        raw = json.dumps(groups, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as error:
        raise ValueError("deploy options must contain finite JSON values") from error
    if len(raw) > 1024 * 1024 - 65536:
        raise ValueError("deploy options exceed 960 KiB")
    return json.loads(raw)


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _inputs(project: dict) -> dict:
    if load_project(project["root"]) != project:
        raise ValueError("project declaration changed, reload before deployment")
    return {key: _digest(Path(project[key])) for key in ("manifest_path", "source", "adapter")}


def _intermediate(path: Path) -> bool:
    # ELF e_type is at byte 16, using EI_DATA at byte 5. ET_REL=1 is an
    # intermediate object even if a compiler wrapper renamed it to .bin.
    with path.open("rb") as stream:
        header = stream.read(128)
        # A renamed SDK build record is still only metadata. Do not infer
        # anything about other targets' JSON-based application formats.
        if header.removeprefix(b"\xef\xbb\xbf").lstrip().startswith(b"{"):
            stream.seek(0)
            try:
                record = json.loads(stream.read(1024 * 1024))
            except (ValueError, RecursionError):
                return False
            return isinstance(record, dict) and record.get("schema") in (
                "plcidf.bundle-pointer.v2", "plcidf.open-linux.build.v1", "plcidf.open-linux.release.v1")
    if header.startswith(b"\x7fELF"):
        if len(header) < 18 or header[5] not in (1, 2):
            return True
        return int.from_bytes(header[16:18], "little" if header[5] == 1 else "big") == 1
    return header.startswith((b"!<arch>\n", b"!<thin>\n"))


def _check_candidate(project: dict, deployment: dict, candidate: object) -> None:
    if (type(candidate) is not dict or candidate.keys() != _CANDIDATE
            or candidate["kind"] != "application"
            or candidate["target_id"] != project["target_id"]
            or candidate["source_sha256"] != deployment["source_sha256"]):
        raise ValueError("build must identify a complete application for this target and source")
    name = candidate["path"]
    if type(name) is not str or not name or "\\" in name or ".." in Path(name).parts or Path(name).is_absolute():
        raise ValueError("application path must be project-relative")
    path = Path(project["root"]) / name
    if not path.is_relative_to(deployment["directory"]) or path.resolve(strict=True) != path:
        raise ValueError("application must be in this deployment's directory without symlinks")
    info = path.stat()
    if not stat.S_ISREG(info.st_mode) or not info.st_size or info.st_nlink != 1:
        raise ValueError("application must be a nonempty regular file without hard links")
    if path.suffix.lower() in {".o", ".obj", ".a", ".lib"} or _intermediate(path):
        raise ValueError("a build record, object file or library is not a deployable application")
    if candidate["sha256"] != _digest(path):
        raise ValueError("application digest mismatch")


def _confirm(operation: str, project: dict, deployment: dict, result: dict) -> None:
    if (type(result.get("device_access")) is not bool
            or result.get("request_outcome", "confirmed") != "confirmed"):
        raise ValueError(f"{operation} result lacks a definite device access or outcome")
    if operation == "build":
        if result.get("status") != "built" or result["device_access"] or result.get("operation", "build") != "build":
            raise ValueError("expected a local application build without device access")
        _check_candidate(project, deployment, result.get("candidate"))
        deployment["candidate"] = result["candidate"]
        return
    expected = {"operation": operation, "status": "flashed" if operation == "flash" else "running",
                "target_id": project["target_id"], "deployment_id": deployment["id"],
                "application_sha256": deployment["candidate"]["sha256"]}
    if result.get("confirmed") is not True or any(result.get(k) != v for k, v in expected.items()):
        raise ValueError(f"{operation} not confirmed for this deployment, target and application")


def deploy_adapter(project: dict, *, execute: bool = False, options: dict | None = None,
                   timeout_s: float = 60, start: bool = True) -> dict:
    """Preview or deploy a load_project() result, optionally omitting run.

    options groups adapter arguments by operation. timeout_s bounds each child
    in seconds. Bad parameters or unsupported capabilities raise ValueError
    before execution. Preview only reads project files. Explicit execution
    creates a fresh build directory, runs trusted code and may alter hardware.
    The returned report stops at the first failure, marking uncertain requests
    unknown without retrying or rolling back any prior step.
    """
    if type(execute) is not bool or type(start) is not bool:
        raise ValueError("execute and start must be booleans")
    groups = _options(options)
    if not start and "run" in groups:
        raise ValueError("run options cannot be used with --no-start")
    operations = ("build", "flash", "run") if start else ("build", "flash")
    for operation in operations:
        if operation not in project["manifest"]["target"]["operations"]:
            raise ValueError(f"project target does not implement {operation}")
    if type(timeout_s) not in (int, float) or not 0 < timeout_s <= 600:
        raise ValueError("adapter timeout must be in (0,600] seconds")
    inputs = _inputs(project)
    report = {"schema": "plcidf.adapter-deployment.v1", "ok": True, "status": "preview",
              "target": project["target_id"], "project_dir": project["root"],
              "input_hashes": inputs, "source_sha256": inputs["source"],
              "steps": [], "executed": False, "device_access": False,
              "automatic_retries": 0, "evidence": "adapter_report", "hardware_verified": False}
    if not execute:
        for op in operations:
            preview = perform(project, op, options=groups.get(op), timeout_s=timeout_s)
            report["steps"].append({k: preview[k] for k in
                                    ("operation", "status", "ok", "executed", "device_access")})
        return report

    deployment_id = secrets.token_hex(16)
    directory = Path(project["build_dir"]) / f"deploy-{deployment_id}"
    directory.mkdir(parents=True, exist_ok=False)
    deployment = {"id": deployment_id, "directory": str(directory), "source_sha256": inputs["source"]}
    report.update(deployment_id=deployment_id, executed=True)
    for operation in operations:
        # Never consult a 'latest' pointer. The build request must remain a
        # snapshot even after the verified candidate is attached to later steps.
        arguments = {**groups.get(operation, {}), "deployment": dict(deployment)}
        step = {"operation": operation, "executed": False, "device_access": False,
                "deployment_id": deployment_id, "target": project["target_id"]}
        report["steps"].append(step)
        try:
            if _inputs(project) != inputs:
                raise ValueError("deployment input changed")
            if operation != "build":
                _check_candidate(project, deployment, deployment["candidate"])
            step.update(executed=True, device_access="unknown")
            # perform() also returns request options, raw diagnostics and any
            # adapter payload. Keep these out of public deployment receipts.
            receipt = perform(project, operation, execute=True, options=arguments, timeout_s=timeout_s)
            result = receipt.get("adapter_result", {})
            if type(receipt["device_access"]) is bool:
                step["device_access"] = receipt["device_access"]
            if receipt["ok"] is not True:
                if (operation == "build" and result.get("ok") is False
                        and result.get("status") in ("unsupported", "failed")
                        and result.get("device_access") is False
                        and result.get("request_outcome") != "unknown"):
                    step.update(ok=False, status=result["status"], error="adapter could not build the application")
                    return {**report, "ok": False, "status": result["status"],
                            "error": step["error"]}
                raise ValueError(receipt.get("error") or f"adapter did not confirm {operation}")
            _confirm(operation, project, deployment, result)
            if _inputs(project) != inputs:
                raise ValueError("deployment input changed")
            if operation == "build":
                step["candidate"] = report["candidate"] = deployment["candidate"]
            else:
                _check_candidate(project, deployment, deployment["candidate"])
                step.update(confirmed=True, application_sha256=deployment["candidate"]["sha256"])
                session = result.get("run_id")
                if (operation == "run" and isinstance(session, str) and session.strip()
                        and len(session) <= 128 and session.isprintable()):
                    step["run_id"] = report["run_id"] = session
            step.update(ok=True, status=result["status"])
        except (OSError, ValueError, TypeError, RuntimeError) as error:
            if step["executed"] and operation != "build" and step["device_access"] is not True:
                step["device_access"] = "unknown"
            step.update(ok=False, status="unknown", request_outcome="unknown", error=str(error))
            report.update(ok=False, request_outcome="unknown", error=str(error))
        if report["device_access"] is not True:
            report["device_access"] = step["device_access"]
        report["status"] = step["status"]
        if not report["ok"]:
            break
    return report
