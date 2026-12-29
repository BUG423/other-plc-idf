"""Watch view binding for trusted local samples, adapter reports and replays.

The adapter and local monitor doubles cannot access devices. The replay test
uses a temporary, real MatIEC project and never modifies the SDK examples.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from plc_idf import watch
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.open_project import create_open_project
from plc_idf.verification import verify_project


SOURCE = "a" * 64
RUN = "f" * 32


@pytest.fixture
def data():
    return {"source_sha256": SOURCE, "cycle_ms": 20, "interval_ms": 100,
            "signals": {"inputs": {"Enable": "BOOL"}, "outputs": {"Level": "REAL"}}}


def _local_report(data):
    return {"ok": True, "status": "running", "sample_age_s": .025, "run_id": RUN,
            "source_sha256": SOURCE, "build_hash": "b" * 64, "program_hash": "c" * 64,
            "binary_sha256": "d" * 64, "signals": data["signals"],
            "bundle_integrity": "verified", "watch_types": {"TIMER.ET": "TIME"}, "watch_omitted": 0,
            "sample": {"schema_version": 2, "cycle_ns": 20_000_000,
                       "state": "running", "scan_count": 4, "elapsed_ns": 60_000_000,
                       "values": {"Enable": False, "Level": 2.5},
                       "watch": {"TIMER.ET": 40}, "watch_types": {"TIMER.ET": "TIME"}},
            "samples_path": "/do/not/expose"}


@pytest.mark.parametrize("terminal", ["completed", "stopped"])
def test_local_frames_distinguish_live_terminal_and_bad_samples(data, terminal):
    report = _local_report(data)
    backend = Mock()
    backend.monitor.return_value = report
    read = watch._local_reader(data, backend, RUN)
    assert read() == {"status": "running", "age_ms": 25,
                      "frame": {"scan": 4, "elapsed_ms": 60,
                                "values": {"ENABLE": False, "LEVEL": 2.5, "TIMER.ET": 40}}}
    assert data["run_id"] == RUN and data["build_hash"] == report["build_hash"]
    assert data["watch_types"] == {"TIMER.ET": "TIME"}
    assert "samples_path" not in data
    backend.monitor.assert_called_once_with(RUN)
    report.update(ok=False, status="stale-unverified")
    assert read() == {"status": "stale-unverified", "frame": None}
    report.update(status="sample-unverified")
    assert read()["frame"] is None
    report.update(ok=True, status=terminal)
    report["sample"]["state"] = terminal
    historical = read()
    assert historical["status"] == terminal and historical["frame"]["scan"] == 4


def test_local_startup_binds_verified_types_before_the_first_frame(data):
    backend = Mock()
    report = _local_report(data)
    report["sample_interval_ms"] = 800
    backend.monitor.side_effect = [
        {**report, "ok": False, "status": "starting", "sample": None}, report,
        {**report, "ok": False, "status": "bundle-changed-unverified", "bundle_integrity": "changed-or-unavailable"},
    ]
    read = watch._local_reader(data, backend, RUN)
    assert read() == {"status": "starting", "frame": None}
    assert data["runtime_sample_ms"] == 800 and data["interval_ms"] == 100
    assert data["watch_types"] == report["watch_types"]
    assert read()["frame"]["values"]["TIMER.ET"] == 40
    assert read()["frame"] is None


def test_watch_fields_cannot_override_case_insensitive_io(data):
    sample = _local_report(data)["sample"]
    sample["watch"]["ENABLE"] = True
    with pytest.raises(ValueError, match="shadow"):
        watch._frame(sample)


@pytest.mark.parametrize("change", [
    {"run_id": "0" * 32}, {"source_sha256": "1" * 64}, {"signals": {}},
    {"program_hash": "2" * 64}, {"binary_sha256": "3" * 64}, {"build_hash": "4" * 64},
])
def test_local_reader_rejects_project_or_execution_change(data, change):
    backend = Mock()
    report = _local_report(data)
    backend.monitor.side_effect = [report, {**report, **change}]
    read = watch._local_reader(data, backend, RUN)
    assert read()["status"] == "running"
    with pytest.raises(ValueError):
        read()


def _adapter_report(**overrides):
    sample = {"run_id": "demo", "scan_count": 5, "source_sha256": SOURCE, "age_ms": 7,
              "elapsed_ms": 80, "values": {"Enable": True, "Level": 10.5}, **overrides}
    return {"ok": True, "adapter_result": {"ok": True, "read_only": True, "sample": sample},
            "stderr": "diagnostics for operator only"}


def test_adapter_source_binding_uses_normalized_checked_st(data, tmp_path):
    source = "PROGRAM MAIN\nVAR\nEnable : BOOL;\nLevel : REAL;\nEND_VAR\nEND_PROGRAM\n"
    (tmp_path / "main.st").write_bytes(source.replace("\n", "\r\n").encode("utf-8-sig"))
    manifest = {"schema_version": 3, "name": "unit", "source": "main.st",
                "signals": data["signals"], "target": {"id": "local-fixture"}}
    project = watch._project(tmp_path, manifest, "adapter")
    project["interval_ms"] = 100
    assert project["source"] == source
    digest = hashlib.sha256(source.encode()).hexdigest()
    assert project["source_sha256"] == digest
    read = watch._adapter_reader(project, lambda: _adapter_report(source_sha256=digest))
    assert read()["status"] == "running"


def test_invalid_first_sample_cannot_claim_session_identity(data):
    request = Mock(return_value=_adapter_report(run_id="invalid", age_ms=-1))
    with pytest.raises(ValueError):
        watch._adapter_reader(data, request)()
    assert "run_id" not in data


def test_adapter_missing_points_stay_unknown_and_stale_values_disappear(data):
    request = Mock(side_effect=[
        _adapter_report(),
        _adapter_report(scan_count=6, elapsed_ms=100, values={"Level": 0}),
        _adapter_report(scan_count=7, elapsed_ms=120, values={"Level": None, "Enable": False}),
        _adapter_report(scan_count=8, elapsed_ms=140, age_ms=501),
        _adapter_report(scan_count=9, elapsed_ms=160, age_ms=5),
    ])
    read = watch._adapter_reader(data, request)
    assert read() == {"status": "running", "age_ms": 7,
                      "frame": {"scan": 5, "elapsed_ms": 80, "values": {"ENABLE": True, "LEVEL": 10.5}}}
    assert read()["frame"]["values"] == {"ENABLE": None, "LEVEL": 0}
    assert read()["frame"]["values"] == {"ENABLE": False, "LEVEL": None}
    assert read() == {"status": "stale-unverified", "age_ms": 501, "frame": None}
    assert read()["status"] == "running"
    assert request.call_count == 5


@pytest.mark.parametrize("bad_sample", [
    {"source_sha256": "0" * 64}, {"run_id": "other"}, {"scan_count": 4},
    {"scan_count": True}, {"scan_count": 2 ** 53}, {"elapsed_ms": 79},
    {"age_ms": -1}, {"age_ms": False}, {"values": {"Enable": 1}},
    {"values": {"Level": float("inf")}}, {"values": {"NotDeclared": True}},
    {"values": {"Enable": False, "Level": 10.5}},  # Same scan, different value.
])
def test_adapter_rejects_invalid_or_contradictory_scans_once(data, bad_sample):
    request = Mock(side_effect=[_adapter_report(), _adapter_report(**bad_sample)])
    read = watch._adapter_reader(data, request)
    assert read()["status"] == "running"
    with pytest.raises(ValueError):
        read()
    assert request.call_count == 2


@pytest.mark.parametrize("response", [
    {"ok": False, "status": "unknown"}, {"ok": True, "adapter_result": {}},
    {"ok": True, "adapter_result": {"ok": True, "read_only": False, "sample": {}}},
])
def test_adapter_requires_successful_read_only_result(data, response):
    request = Mock(return_value=response)
    with pytest.raises(ValueError, match="read_only"):
        watch._adapter_reader(data, request)()
    request.assert_called_once_with()


def test_motor_replay_uses_bound_original_frames_and_rejects_changed_evidence(real_toolchain, tmp_path):
    root = tmp_path / "motor"
    manifest = create_open_project(root, template="motor").manifest
    backend = OpenLinuxBackend(real_toolchain, root / ".plcidf/runtime")
    report = verify_project(root, backend)
    assert report["ok"], report["diagnostics"]
    data = watch._project(root, manifest, "replay")
    watch._replay(data, report, backend, manifest)
    case = report["scenarios"][0]
    trace = data["traces"][0]
    assert trace["run_id"] == case["run_id"] and trace["passed"]
    assert data["build_hash"] == report["build_hash"]
    assert data["watch_types"]["STARTUP_DELAY.ET"] == "TIME"
    frames = trace["frames"]
    assert [frame["scan"] for frame in frames] == [1, 2, 3, 4, 5, 6]
    assert [frame["elapsed_ms"] for frame in frames] == [0, 20, 40, 60, 80, 100]
    assert [frame["values"]["STARTUP_DELAY.ET"] for frame in frames] == [0, 20, 40, 60, 60, 0]
    assert [frame["values"]["MOTOR"] for frame in frames] == [False, False, False, True, True, False]
    assert str(root) not in json.dumps(data)
    with pytest.raises(ValueError):
        watch._replay({**data, "source_sha256": "0" * 64}, report, backend, manifest)

    evidence = case["evidence"]
    path = Path(evidence["path"])
    original = path.read_bytes()
    # A plausible value edit of identical length still fails the report hash.
    changed = original.replace(b'"STARTUP_DELAY.PT":60', b'"STARTUP_DELAY.PT":61', 1)
    assert original != changed and len(original) == len(changed)
    path.write_bytes(changed)
    with pytest.raises(ValueError, match="evidence"):
        watch._replay(data, report, backend, manifest)
    # Even a matching file digest cannot substitute a different execution ID.
    wrong_run = original.replace(case["run_id"].encode(), b"0" * 32, 1)
    path.write_bytes(wrong_run)
    evidence["sha256"] = hashlib.sha256(wrong_run).hexdigest()
    with pytest.raises(ValueError, match="identity"):
        watch._replay(data, report, backend, manifest)
