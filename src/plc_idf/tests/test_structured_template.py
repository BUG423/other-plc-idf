"""Verify the public three-item packing template without any device I/O.

The editor tests use source spans for the actual example. The real MatIEC
test checks repeated writes within one scan, beyond end-of-scan assertions.
"""
import json

import pytest

from plc_idf import cli
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.edit_model import analyze, apply_edit
from plc_idf.open_project import create_open_project
from plc_idf.verification import verify_project


def test_structured_init_reproduces_the_complete_public_project(repo_root, tmp_path, capsys):
    target = tmp_path / "structured"
    assert cli.main(["init", str(target), "--template", "structured", "--json"]) == 0
    checked = json.loads(capsys.readouterr().out)
    assert checked["ok"] and checked["compiled"] is False
    assert {p.name for p in target.iterdir()} == {
        "AGENTS.md", "README.md", "main.st", "plcidf.json", "scenarios.json"}
    example = repo_root / "examples/open_linux/structured"
    for path in target.iterdir():
        assert path.read_bytes() == (example / path.name).read_bytes()
    with pytest.raises(FileExistsError):
        create_open_project(target, template="structured")


@pytest.mark.parametrize("period", [1, 50, 1000])
def test_custom_period_keeps_the_whole_tray_within_each_scan(repo_root, tmp_path, period):
    target = tmp_path / "tray"
    check = create_open_project(target, template="structured", cycle_ms=period)
    assert check.ok and check.manifest["task"]["cycle_ms"] == period
    assert check.manifest["io"] == {"provider": "memory-only", "bindings": {}}
    assert check.manifest["observables"] == check.manifest["signals"]["outputs"]
    assert f"INTERVAL := T#{period}ms" in (target / "main.st").read_text(encoding="utf-8")
    assert f"每 {period} ms" in (target / "README.md").read_text(encoding="utf-8")
    assert (target / "scenarios.json").read_bytes() == (
        repo_root / "examples/open_linux/structured/scenarios.json").read_bytes()


def test_complete_editor_networks_with_dynamic_read_and_reversible_source_edit(repo_root):
    source = (repo_root / "examples/open_linux/structured/main.st").read_text(encoding="utf-8")
    graph = analyze(source)
    assert not graph["warnings"] and graph["networks"]
    nodes = graph["networks"]
    assert all(n["editable"] and n["kind"] != "st" for n in nodes)
    assert {c["kind"] for n in nodes for c in n["controls"]} >= {"CASE", "IF", "FOR", "WHILE", "REPEAT"}
    assert {n["target"] for n in nodes if n["kind"] == "jump"} == {"EXIT", "RETURN"}
    addition = next(n for n in nodes if n["rhs"] == "TOTAL_G + TRAY[IDX]")
    operation = {"op": "rhs", "network": addition["id"], "value": "TRAY[IDX] + TOTAL_G"}
    draft = apply_edit(source, operation)
    assert draft == source.replace("TOTAL_G + TRAY[IDX];", "TRAY[IDX] + TOTAL_G;")
    assert analyze(draft)["networks"][addition["id"]]["rhs"] == operation["value"]
    assert apply_edit(draft, {**operation, "value": addition["rhs"]}) == source


def test_real_structured_trace_records_each_value_before_and_after_exit(real_toolchain, tmp_path):
    project = tmp_path / "tray"
    assert create_open_project(project, template="structured").ok
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    report = verify_project(project, backend, trace=True)
    assert report["ok"] and report["summary"]["passed"] == 5, report
    assert report["summary"]["assertions_passed"] == 105
    samples = {}
    for case in report["scenarios"]:
        file = backend.state_dir / "replays" / case["run_id"] / "samples.jsonl"
        samples[case["name"]] = [json.loads(line) for line in file.read_text().splitlines()]
    assert sum(map(len, samples.values())) == 22
    assert not any(s["trace_dropped"] for sequence in samples.values() for s in sequence)
    source = (project / "main.st").read_text(encoding="utf-8")
    graph = analyze(source)["networks"]
    line = next(n["line"] for n in graph if n["rhs"] == "TOTAL_G + TRAY[IDX]")

    def additions(name):
        first = samples[name][0]
        return [event["values"]["TOTAL_G"] for event in first["trace"]
                if event["line"] == line and event["target"] == "TOTAL_G"]

    assert additions("full_tray_three_additions") == [120, 350, 700]
    assert additions("exit_before_excess") == [120, 350]
    invalid = samples["invalid_mode_clears_and_recovers"][1]
    assert invalid["values"]["VALID"] is False
    # RETURN exits before the final VALID and REACHED writes.
    assert [e["values"]["VALID"] for e in invalid["trace"] if e["target"] == "VALID"] == [False]
