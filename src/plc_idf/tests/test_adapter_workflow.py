"""Exercise the real adapter runner with a project-local, file-only test double."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

from plc_idf.project_adapter import load_project
from plc_idf.workflow.adapter import deploy_adapter


_ADAPTER = r'''
import hashlib
import json
from pathlib import Path
import time

Path(__file__).with_suffix(".loaded").touch()


def execute(op, req):
    root = Path(req["project_dir"])
    source = Path(req["source"])
    opts = req["options"]
    handoff = opts["deployment"]
    mode = opts.get("mode")
    with (root / "calls.jsonl").open("a") as stream:
        stream.write(json.dumps({"op": op, **opts}) + "\n")
    if mode == "timeout":
        time.sleep(20)
    if mode == "exception":
        raise ValueError("no reply")
    if mode == "echo":
        print(opts["secret"])
        return {"ok": False, "status": "failed", "device_access": False,
                "error": opts["secret"], "echo": req}
    if mode == "unsupported":
        return {"ok": False, "status": "unsupported", "device_access": False}
    if mode == "unverified":
        return {"ok": True, "device_access": False}
    if op == "build":
        path = Path(handoff["directory"]) / "image.app"
        data = b"fixture:" + source.read_bytes()
        if mode == "old":
            path = Path(req["build_dir"]) / "previous.app"
        elif mode == "alias":
            path.symlink_to(source)
        elif mode == "arm":
            path.write_bytes(b"\x7fELF\x01\x01" + bytes(10) + b"\x01\x00\x28\x00")
        elif mode == "pointer":
            path.write_text(json.dumps({"schema": "plcidf.bundle-pointer.v2",
                                        "manifest_path": "old/build.json", "build_hash": "0" * 64}))
        elif mode == "empty":
            path.touch()
        else:
            path.write_bytes(data)
        candidate = {"kind": "application", "path": path.relative_to(root).as_posix(),
                     "target_id": req["target_id"], "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
                     "source_sha256": hashlib.sha256(source.read_bytes()).hexdigest()}
        if mode == "input_change":
            source.write_text("PROGRAM MODIFIED END_PROGRAM")
        if mode == "adapter_change":
            with Path(__file__).open("a") as stream:
                stream.write("\n# changed")
        candidate.update(opts.get("replace", {}))
        return {"ok": True, "status": "built", "device_access": False, "candidate": candidate}
    image = handoff["candidate"]
    file = root / image["path"]
    assert hashlib.sha256(file.read_bytes()).hexdigest() == image["sha256"]
    if mode == "replace_file":
        file.write_bytes(b"changed after build")
    if mode == "register":
        return {"ok": True, "operation": "write", "status": "completed", "confirmed": True,
                "device_access": True, "registers_written": 1}
    result = {"ok": True, "operation": op, "status": "flashed" if op == "flash" else "running",
              "confirmed": True, "device_access": False, "target_id": req["target_id"],
              "deployment_id": handoff["id"], "application_sha256": image["sha256"]}
    result.update(opts.get("replace", {}))
    return result
'''


@pytest.fixture
def project(tmp_path):
    (tmp_path / "controller.py").write_text(_ADAPTER)
    (tmp_path / "main.st").write_bytes(b"PROGRAM MAIN\r\nEND_PROGRAM\r\n")
    (tmp_path / "plcidf.json").write_text(json.dumps({
        "schema_version": 3, "name": "fixture", "source": "main.st",
        "target": {"id": "fixture-plc", "adapter": "controller.py",
                   "operations": ["build", "flash", "run"]},
        "build": {"directory": "out/packages"},
    }))
    return load_project(tmp_path)


def calls(project):
    with (Path(project["root"]) / "calls.jsonl").open() as stream:
        return [json.loads(line) for line in stream]


def test_preview_is_read_only_and_does_not_import_project(project, tmp_path):
    before = set(tmp_path.iterdir())
    report = deploy_adapter(project, options={"flash": {"port": "dummy"}})
    assert report["status"] == "preview" and report["ok"]
    assert report["device_access"] is False and report["executed"] is False
    assert [step["operation"] for step in report["steps"]] == ["build", "flash", "run"]
    assert all(not step["executed"] for step in report["steps"])
    assert "dummy" not in json.dumps(report) and "options" not in json.dumps(report)
    assert set(tmp_path.iterdir()) == before


@pytest.mark.parametrize("args", [
    {"options": {"build": {"manifest": "old.json"}}},
    {"options": {"flash": {"candidate": "old.bin"}}},
    {"options": {"run": {"deployment": {"id": "old"}}}},
    {"options": {"run": {"run_id": "old"}}},
    {"start": False, "options": {"run": {}}},
    {"options": {"run": {"timeout": float("nan")}}},
    {"options": {"flash": []}}, {"options": {"write": {}}},
    {"timeout_s": 0}, {"execute": 1}, {"start": 1},
])
def test_all_stages_are_validated_before_build(project, tmp_path, args):
    with pytest.raises(ValueError):
        deploy_adapter(project, **{"execute": True, **args})
    assert not (tmp_path / "controller.loaded").exists() and not (tmp_path / "out").exists()


@pytest.mark.parametrize("operation", ["build", "flash", "run"])
def test_options_and_raw_adapter_diagnostics_are_not_disclosed(project, operation):
    options = {operation: {"mode": "echo", "secret": "do-not-print"}}
    report = deploy_adapter(project, execute=True, options=options)
    assert not report["ok"] and report["steps"][-1]["operation"] == operation
    assert "do-not-print" not in json.dumps(report)
    assert not any({"request", "adapter_result", "stderr"}.intersection(item) for item in report["steps"])


def test_requires_run_up_front_unless_explicitly_omitted(project, tmp_path):
    project["manifest"]["target"]["operations"].remove("run")
    Path(project["manifest_path"]).write_text(json.dumps(project["manifest"]))
    with pytest.raises(ValueError, match="run"):
        deploy_adapter(project, execute=True)
    assert not (tmp_path / "controller.loaded").exists() and not (tmp_path / "out").exists()
    report = deploy_adapter(project, execute=True, start=False,
                            options={"flash": {"replace": {"run_id": "not-from-run"}}})
    assert report["ok"] and report["status"] == "flashed" and "run_id" not in report
    assert [call["op"] for call in calls(project)] == ["build", "flash"]


def test_deployment_hands_off_only_the_new_image_and_links_run(project, tmp_path):
    options = {"build": {"arg": "build"}, "flash": {"arg": "flash"},
               "run": {"arg": "run", "replace": {"run_id": "current-session"}}}
    report = deploy_adapter(project, execute=True, options=options)
    assert report["ok"] and report["executed"] and report["status"] == "running"
    assert report["target"] == "fixture-plc" and report["run_id"] == "current-session"
    assert report["device_access"] is report["hardware_verified"] is False
    assert report["evidence"] == "adapter_report"
    assert "options" not in json.dumps(report)
    assert [step["operation"] for step in report["steps"]] == ["build", "flash", "run"]
    assert report["source_sha256"] == hashlib.sha256((tmp_path / "main.st").read_bytes()).hexdigest()
    image = report["candidate"]
    assert image["source_sha256"] == report["source_sha256"]
    assert image["sha256"] == hashlib.sha256((tmp_path / image["path"]).read_bytes()).hexdigest()
    build, flash, run = calls(project)
    assert "candidate" not in build["deployment"]
    assert flash["deployment"] == run["deployment"] == {**build["deployment"], "candidate": image}
    assert all(step["arg"] == step["op"] for step in (build, flash, run))
    assert not any("deployment" in group for group in options.values())
    another = deploy_adapter(project, execute=True)
    assert another["ok"] and "run_id" not in another
    assert another["deployment_id"] != report["deployment_id"]
    assert another["candidate"]["path"] != image["path"]


def test_placeholder_fails_without_claiming_device_access(project):
    result = deploy_adapter(project, execute=True, options={"build": {"mode": "unsupported"}})
    assert result["status"] == "unsupported" and not result["ok"]
    assert result["device_access"] is False and len(calls(project)) == 1


@pytest.mark.parametrize("bad", [
    {"mode": "unverified"}, {"mode": "arm"}, {"mode": "pointer"}, {"mode": "input_change"},
    {"mode": "adapter_change"}, {"mode": "alias"}, {"mode": "empty"}, {"mode": "old"},
    {"replace": {"kind": "object"}}, {"replace": {"target_id": "foreign"}},
    {"replace": {"source_sha256": "00" * 32}}, {"replace": {"sha256": "00" * 32}},
    {"replace": {"path": "../outside.app"}},
])
def test_invalid_application_cannot_reach_flash(project, bad):
    old = Path(project["build_dir"]) / "previous.app"
    old.parent.mkdir(parents=True)
    old.write_bytes(b"previous")
    report = deploy_adapter(project, execute=True, options={"build": bad})
    assert not report["ok"] and report["status"] == "unknown" and "candidate" not in report
    assert [call["op"] for call in calls(project)] == ["build"]
    assert old.read_bytes() == b"previous"


@pytest.mark.parametrize(("op", "bad"), [
    ("flash", {"mode": "register"}), ("flash", {"mode": "exception"}),
    ("flash", {"mode": "timeout"}), ("flash", {"mode": "unsupported"}),
    ("flash", {"mode": "replace_file"}), ("flash", {"replace": {"confirmed": 1}}),
    ("flash", {"replace": {"deployment_id": "other"}}),
    ("flash", {"replace": {"status": "unknown"}}),
    ("flash", {"replace": {"operation": "write"}}),
    ("run", {"replace": {"target_id": "other"}}),
    ("run", {"replace": {"application_sha256": "00" * 32}}),
    ("run", {"replace": {"request_outcome": "unknown", "run_id": "unconfirmed"}}),
])
def test_uncertain_action_stops_without_retry_or_invented_session(project, op, bad):
    report = deploy_adapter(project, execute=True, options={op: bad},
                            timeout_s=1 if bad.get("mode") == "timeout" else 10)
    assert not report["ok"] and report["status"] == report["request_outcome"] == "unknown"
    assert report["automatic_retries"] == 0 and "run_id" not in report
    assert report["device_access"] == ("unknown" if bad.get("mode") != "register" else True)
    assert report["steps"][-1]["ok"] is False
    expected = ["build", "flash"] + (["run"] if op == "run" else [])
    assert [call["op"] for call in calls(project)] == expected
