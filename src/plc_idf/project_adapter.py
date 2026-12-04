"""Project-owned target adapters, independent of the public SDK installation.

Schema3 keeps one application, its ST and target adapter in one directory.
Preview validates paths but never imports project code. Explicit execution
runs trusted project code in a bounded child process; no device retry occurs.
This interface supplies no manufacturer compiler, firmware or device proof.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import signal
import subprocess
import sys

MANIFEST = "plcidf.json"
OPERATIONS = {"build", "flash", "monitor", "run", "stop", "doctor"}
NAME = re.compile(r"[A-Za-z_][A-Za-z_0-9.-]*\Z")


def _inside(root: Path, value: object, label: str) -> Path:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ValueError(f"{label} must be a nonempty project-relative path")
    relative = Path(value)
    path = (root / relative).resolve()
    if relative.is_absolute() or not path.is_relative_to(root):
        raise ValueError(f"{label} must stay inside the project")
    return path


def load_project(path: str | Path) -> dict:
    """Validate one external project and resolve only its declared local paths.

    Returns a caller-owned dictionary with absolute resolved paths. The
    adapter's code is not loaded and build output is not created. Malformed,
    oversized, duplicate-key, escaping or missing source/adapter paths fail.
    """
    given = Path(path).expanduser().resolve()
    root = given.parent if given.is_file() else given
    raw = (root / MANIFEST).read_bytes()
    if not 0 < len(raw) <= 1024 * 1024:
        raise ValueError("project manifest must be nonempty and at most1MiB")
    def unique(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError(f"duplicate manifest key: {key}")
            result[key] = value
        return result
    data = json.loads(raw, object_pairs_hook=unique)
    if type(data) is not dict or type(data.get("schema_version")) is not int or data["schema_version"] != 3:
        raise ValueError("external projects require schema_version3")
    if not isinstance(data.get("name"), str) or not NAME.fullmatch(data["name"]):
        raise ValueError("invalid project name")
    target = data.get("target")
    if type(target) is not dict or not isinstance(target.get("id"), str) or not NAME.fullmatch(target["id"]):
        raise ValueError("target.id must name the project-owned target")
    operations = target.get("operations")
    if (type(operations) is not list or not operations or
            any(type(item) is not str or item not in OPERATIONS for item in operations)
            or len(set(operations)) != len(operations)):
        raise ValueError("target.operations must contain unique supported operations")
    source = _inside(root, data.get("source"), "source")
    adapter = _inside(root, target.get("adapter"), "target.adapter")
    build = data.get("build", {})
    if type(build) is not dict:
        raise ValueError("build must be an object")
    directory = _inside(root, build.get("directory", "build"), "build.directory")
    if not source.is_file() or not adapter.is_file():
        raise ValueError("project source and adapter must exist")
    if source.is_relative_to(directory) or adapter.is_relative_to(directory):
        raise ValueError("build output must not contain source or adapter")
    return {"root": str(root), "manifest_path": str(root / MANIFEST),
            "manifest": data, "source": str(source), "adapter": str(adapter),
            "build_dir": str(directory), "target_id": target["id"]}


def perform(project: dict, operation: str, *, execute: bool = False,
            options: dict | None = None, timeout_s: float = 60) -> dict:
    """Preview or execute one project-owned operation without retries.

    Execute loads trusted project code in a separate Python process. Adapter
    ``execute(operation, request)`` returns a dict with a strict boolean ``ok``.
    A timeout preserves ``unknown`` for a potentially started device action;
    killing the local process does not undo a remote operation.
    """
    if type(execute) is not bool or operation not in OPERATIONS:
        raise ValueError("invalid operation/execute selection")
    if operation not in project["manifest"]["target"]["operations"]:
        raise ValueError(f"project target does not implement {operation}")
    if type(timeout_s) not in (int, float) or not 0 < timeout_s <= 600:
        raise ValueError("adapter timeout must be in(0,600] seconds")
    if options is not None and type(options) is not dict:
        raise ValueError("adapter options must be an object")
    request = {"schema": "plcidf.adapter-request.v1", "operation": operation,
               "execute": execute, "read_only": operation == "monitor",
               "project_dir": project["root"], "manifest_path": project["manifest_path"],
               "source": project["source"], "build_dir": project["build_dir"],
               "target_id": project["target_id"], "options": options or {}}
    result = {"schema": "plcidf.project-operation.v1", "ok": True,
              "status": "preview", "executed": False, "operation": operation,
              "target": project["target_id"], "project_dir": project["root"],
              "adapter": project["adapter"], "request": request,
              "device_access": False, "automatic_retries": 0}
    if not execute:
        return result
    command = [sys.executable, "-m", "plc_idf.adapter_runner", project["adapter"]]
    adapter_env = dict(os.environ)
    adapter_env["PYTHONPATH"] = os.pathsep.join(filter(None, (
        str(Path(__file__).resolve().parents[1]), adapter_env.get("PYTHONPATH"))))
    child = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, text=True,
                             env=adapter_env, start_new_session=os.name == "posix")
    try:
        output, error = child.communicate(json.dumps(request), timeout=timeout_s)
    except subprocess.TimeoutExpired:
        if os.name == "posix":
            os.killpg(child.pid, signal.SIGKILL)
        else:
            child.kill()
        child.communicate()
        return {**result, "ok": False, "status": "unknown", "executed": True,
                "request_outcome": "unknown", "device_access": "unknown" if operation != "build" else False,
                "error": "adapter process exceeded its deadline; no retry or rollback"}
    if len(output) > 4 * 1024 * 1024 or len(error) > 1024 * 1024:
        return {**result, "ok": False, "status": "unknown", "executed": True,
                "request_outcome": "unknown", "device_access": "unknown",
                "error": "adapter result exceeds the output bound"}
    try:
        reported = json.loads(output)
    except ValueError:
        return {**result, "ok": False, "status": "unknown", "executed": True,
                "request_outcome": "unknown", "device_access": "unknown",
                "error": "adapter returned no valid result",
                "stderr": error[-4096:]}
    if type(reported) is not dict or type(reported.get("ok")) is not bool:
        return {**result, "ok": False, "status": "unknown", "executed": True,
                "request_outcome": "unknown", "device_access": "unknown",
                "error": "adapter must return an object with boolean ok"}
    return {**result, "ok": reported["ok"] and child.returncode == 0,
            "status": reported.get("status", "completed" if reported["ok"] else "failed"),
            "executed": True, "adapter_result": reported,
            "device_access": reported.get("device_access", "unknown"),
            "stderr": error[-4096:], "returncode": child.returncode}
