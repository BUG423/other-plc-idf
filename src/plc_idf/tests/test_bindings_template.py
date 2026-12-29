"""Public reference-binding demo, local scans only, no vendor/device access."""
from __future__ import annotations

import json

import pytest

from plc_idf import cli
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.edit_units import analyze_unit, apply_unit_edit
from plc_idf.editor import Document
from plc_idf.open_project import create_open_project


def test_init_bindings_installs_the_exact_public_example(repo_root, tmp_path, capsys):
    project = tmp_path / "bindings"
    assert cli.main(["init", str(project), "--template", "bindings", "--json"]) == 0
    result = json.loads(capsys.readouterr().out)
    assert result["ok"] and not result["compiled"]
    assert {p.name for p in project.iterdir()} == {
        "main.st", "scenarios.json", "plcidf.json", "AGENTS.md", "README.md"}
    for path in project.iterdir():
        assert path.read_bytes() == (repo_root / "examples/open_linux/bindings" / path.name).read_bytes()
    with pytest.raises(FileExistsError):
        create_open_project(project, template="bindings")


@pytest.mark.parametrize("period", [1, 50, 1000])
def test_bindings_period_changes_timing_but_not_scan_count(tmp_path, period):
    project = tmp_path / "bindings"
    check = create_open_project(project, template="bindings", cycle_ms=period)
    assert check.ok and check.manifest["task"]["cycle_ms"] == period
    assert check.manifest["io"] == {"provider": "memory-only", "bindings": {}}
    assert f"T#{period}ms" in (project / "main.st").read_text()
    assert f"每 {period} ms" in (project / "README.md").read_text()
    steps = json.loads((project / "scenarios.json").read_text())["scenarios"][0]["steps"]
    assert len(steps) == 21 and all(item["scans"] == 1 for item in steps)
    assert [s["expect"]["HEARTBEAT"] for s in steps] == [False]*9 + [True]*10 + [False]*2


def test_real_bindings_xml_and_draft_comparisons(tmp_path, real_toolchain):
    root = tmp_path / "bindings"
    manifest = create_open_project(root, template="bindings").manifest
    document = Document(root, manifest, OpenLinuxBackend(real_toolchain, tmp_path / "state"), trace=True)
    source, revision = document.initial["source"], document.initial["revision"]
    model = analyze_unit(source)
    assert [u["id"] for u in model["units"]] == ["", "@ADVANCE", "INDICATOR"]
    function, block = model["networks"]
    assert function["calls"][0]["ports"][1]["direction"] == "inout"
    assert block["inouts"] == {"LAMP": "HEARTBEAT"}
    same = document.compare(source, revision, roundtrip=True)
    assert (same["scans"], same["differences"]) == (21, 0)
    assert all(run["summary"]["assertions_passed"] == 63 for run in same["runs"])
    changed = apply_unit_edit(source, {"op": "pin", "network": 1, "pin": "Lamp", "value": "SpareLamp",
                                      "source_sha256": model["source_sha256"]})
    different = document.compare(changed, revision)
    assert different["differences"] == 10
    assert different["first"]["scan"] == 10 and different["first"]["signal"] == "HEARTBEAT"
    assert document.read()["source"] == source


def test_real_bindings_wrap_preserves_tenth_scan_toggle(tmp_path, real_toolchain):
    project = tmp_path / "bindings"
    checked = create_open_project(project, template="bindings", cycle_ms=50)
    source = (project / "main.st").read_text().replace("COUNTER : DINT := 0;", "COUNTER : DINT := 2147483639;")
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    path = tmp_path / "limit.st"
    path.write_text(source)
    built = backend.build(path, tmp_path / "builds", cycle_ms=50, signals=checked.manifest["signals"], trace=True)
    assert built["ok"], built.get("diagnostics")
    release = backend.deploy(built["manifest_path"], execute=True)
    replay = backend.replay(release["manifest_path"], [{}] * 11)
    assert replay["ok"]
    assert [s["values"]["COUNTER"] for s in replay["samples"]] == [2147483640, *range(1, 11)]
    assert [s["values"]["HEARTBEAT"] for s in replay["samples"]] == [True]*10 + [False]
    for row in replay["samples"]:
        assert row["watch"]["STEPN"] == row["values"]["Last"] == row["values"]["COUNTER"]
        assert row["trace"][-1]["target"] == "INDICATOR" and not row["trace_dropped"]
