"""End-to-end checks on disposable application-owned adapter starters.

All adapter executions use generated, inert code or an import sentinel in a
temporary directory. The only ST execution is a separate, optional in-memory
MatIEC replay. No controller, external compiler for a device or transport.
"""
import hashlib
import json
from pathlib import Path

import pytest

from plc_idf import cli, watch
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.editor import Document
from plc_idf.open_contract import validate_value
from plc_idf.open_project import check_any_project
from plc_idf.project_adapter import load_project, perform
from plc_idf.verification import _scenarios
from plc_idf.workflow.adapter import deploy_adapter
from plc_idf.workflow.scaffold import create_adapter_project


TARGET = "demo-controller.v1"
ROUTES = {"doctor", "build", "flash", "run", "stop", "monitor"}
SIGNALS = {"inputs": {"ENABLE": "BOOL", "VALUE_IN": "INT"},
           "outputs": {"ACTIVE": "BOOL", "VALUE_OUT": "INT"}}


def _invoke(capsys, *args, code=0):
    assert cli.main([*map(str, args), "--json"]) == code
    return json.loads(capsys.readouterr().out)


def test_cli_quick_start_is_offline_and_distinguishes_declarations_from_support(tmp_path, capsys, monkeypatch):
    root = tmp_path / "projects" / "sorting_demo"
    invalid = _invoke(capsys, "init", root, "--target", TARGET, "--template", "motor", code=2)
    assert not invalid["ok"] and not root.exists()
    created = _invoke(capsys, "init", root, "--target", TARGET, "--name", "sorting", "--cycle-ms", 25)
    assert created["scaffold"] and created["target"] == TARGET and created["cycle_ms"] == 25
    assert _invoke(capsys, "-C", root, "check")["source_hashes"] == created["source_hashes"]
    profile = _invoke(capsys, "-C", root, "targets")["project"]
    assert profile["name"] == "sorting" and profile["target"] == TARGET and profile["scaffold"]
    assert set(profile["operations"]) == ROUTES and not profile["hardware_checked"]
    assert profile["default_dev_mode"] == "offline"
    assert profile["can_preview_deploy"] and profile["monitor_declared"]
    plan = _invoke(capsys, "-C", root, "deploy")
    assert [s["operation"] for s in plan["steps"]] == profile["deploy_steps"]
    assert not plan["executed"] and not plan["device_access"]

    def inspect(directory, manifest, backend, data, reader, args):
        assert directory == root.resolve() and manifest["name"] == "sorting"
        assert reader is backend is None and data["mode"] == "offline"
        assert data["source_sha256"] == created["source_hashes"]["main.st"]
        return {"ok": True, "status": "offline-editor"}

    monkeypatch.setattr("plc_idf.editor.serve_editor", inspect)
    for command in ("edit", "dev"):
        assert _invoke(capsys, "-C", root, command)["status"] == "offline-editor"
    assert not (root / "build").exists()
    for command in ("monitor", "deploy"):
        result = _invoke(capsys, "-C", root, command, "--execute", code=1)
        assert result["executed"] and result["status"] == "unsupported"
        assert not result["ok"] and not result["device_access"]


@pytest.mark.parametrize("period", [1, 20, 25, 1000])
def test_one_root_validates_and_opens_as_editable_ld_without_loading_python(tmp_path, period):
    root = tmp_path / "outside" / "first-demo"
    result = create_adapter_project(root, target=TARGET, cycle_ms=period)
    assert result["ok"] and result["status"] == "created" and result["schema_version"] == 3
    assert result["scaffold"] and not result["compiled"] and not result["device_access"]
    assert result["implemented_operations"] == [] and set(result["operations"]) == ROUTES
    assert result["root"] == str(root.resolve()) and result["target"] == TARGET
    assert result["name"] == "first-demo" and result["cycle_ms"] == period
    files = {str(p.relative_to(root)) for p in root.rglob("*") if p.is_file()}
    assert files == {"plcidf.json", "target/adapter.py", "main.st", "scenarios.json", "README.md"}
    assert result["source_hashes"] == {key: hashlib.sha256((root / key).read_bytes()).hexdigest()
                                        for key in files - {"README.md", "scenarios.json"}}
    project = load_project(root / "plcidf.json")
    assert project == load_project(root)
    assert Path(project["adapter"]) == root.resolve() / "target" / "adapter.py"
    assert Path(project["build_dir"]) == root.resolve() / "build"
    manifest = project["manifest"]
    assert manifest["signals"] == SIGNALS and manifest["task"]["cycle_ms"] == period
    assert manifest["target"]["scaffold"] is True and set(manifest["target"]["operations"]) == ROUTES
    assert check_any_project(root).ok
    doc = Document(root, manifest)
    source = doc.initial["source"]
    assert f"T#{period}ms" in source
    graph = doc.dispatch({"action": "analyze", "source": source})["model"]
    assert [n["kind"] for n in graph["networks"]] == ["coil", "move", "move"]
    assert set(graph["writable"]) == set(SIGNALS["outputs"])
    converted = doc.dispatch({"action": "import", "xml": doc.export_xml(source)})
    assert converted["cycle_ms"] == period and not converted["task_defaulted"]
    assert all(converted[key] == value for key, value in SIGNALS.items())
    assert doc.read() == doc.initial
    assert not (root / "target/__pycache__").exists() and not (root / "build").exists()


def test_existing_empty_directory_accepts_explicit_name_but_never_reinitializes(tmp_path):
    root = tmp_path / "工程目录"
    root.mkdir()
    report = create_adapter_project(root, target=TARGET, name="Demo")
    assert report["name"] == "Demo" and report["cycle_ms"] == 20
    guide = (root / "README.md").read_text(encoding="utf-8")
    assert all(key in guide for key in ("target.scaffold", "scenarios.json", "plcidf dev --verify"))
    original = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    with pytest.raises(FileExistsError):
        create_adapter_project(root, target="other", name="Replacement")
    assert all(path.read_bytes() == content for path, content in original.items())


@pytest.mark.parametrize("options", [
    {"target": target} for target in ("open-linux", "", None, "../tag", "controller 1", "Demo\n", 1, False)
] + [
    {"name": value} for value in ("", "bad name", "../escape", "controller\n", "1demo", True)
] + [
    {"cycle_ms": value} for value in (True, None, 20.0, 0, -1, 1001, "20")
])
def test_invalid_arguments_never_create_a_parent_directory(tmp_path, options):
    root = tmp_path / "missing" / "demo"
    with pytest.raises(ValueError):
        create_adapter_project(root, **{"target": TARGET, **options})
    assert not root.parent.exists()


@pytest.mark.parametrize("existing", ["file", "hidden", "directory", "symlink", "dangling"])
def test_refuse_nonempty_files_and_symbolic_targets_without_touching_them(tmp_path, existing):
    root = tmp_path / "demo"
    if existing == "file":
        root.write_text("keep")
    elif existing in ("symlink", "dangling"):
        remote = tmp_path / "elsewhere"
        if existing == "symlink":
            remote.mkdir()
        root.symlink_to(remote, target_is_directory=True)
    else:
        root.mkdir()
        if existing == "hidden":
            (root / ".keep").write_text("keep")
        else:
            (root / "target").mkdir()
    before = {str(p): p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}
    with pytest.raises(FileExistsError):
        create_adapter_project(root, target=TARGET)
    assert before == {str(p): p.read_bytes() if p.is_file() else None for p in tmp_path.rglob("*")}


def test_all_previews_are_metadata_only_and_deleted_routes_stay_disabled(tmp_path, capsys):
    root = tmp_path / "demo"
    create_adapter_project(root, target=TARGET)
    (root / "target/adapter.py").write_text("from pathlib import Path\n"
                                            "Path(__file__).with_suffix('.loaded').touch()\n"
                                            "raise RuntimeError('must not run')\n")
    project = load_project(root)
    for op in ROUTES:
        report = perform(project, op)
        assert report["ok"] and not report["executed"] and not report["device_access"]
        assert report["request"]["read_only"] is (op == "monitor")
    assert _invoke(capsys, "-C", root, "check")["ok"]
    for extra in ([], ["--interfaces"]):
        preview = _invoke(capsys, "-C", root, "watch", *extra)
        assert preview["request"]["read_only"] and not preview["executed"]
    plan = deploy_adapter(project)
    assert plan["ok"] and plan["status"] == "preview" and not plan["device_access"]
    assert [s["operation"] for s in plan["steps"]] == ["build", "flash", "run"]
    assert not any(s["executed"] for s in plan["steps"])
    manifest = project["manifest"]
    manifest["target"]["operations"] = ["monitor"]
    del manifest["target"]["scaffold"]
    (root / "plcidf.json").write_text(json.dumps(manifest))
    reduced = load_project(root)
    with pytest.raises(ValueError, match="build"):
        deploy_adapter(reduced, execute=True)
    with pytest.raises(ValueError, match="flash"):
        perform(reduced, "flash", execute=True)
    assert not (root / "target/adapter.loaded").exists() and not (root / "build").exists()


def test_all_explicit_operations_are_unsupported_without_data_or_acknowledgements(tmp_path):
    root = tmp_path / "demo"
    create_adapter_project(root, target=TARGET)
    project = load_project(root)
    for op in sorted(ROUTES):
        report = perform(project, op, execute=True, options={"confirmed": True, "secret": "must-not-echo"})
        assert report["executed"] and report["ok"] is False and report["returncode"] != 0
        assert report["status"] == "unsupported" and report["automatic_retries"] == 0
        adapter = report["adapter_result"]
        assert adapter["target_id"] == TARGET and adapter["operation"] == op
        assert adapter["read_only"] is (op == "monitor")
        assert adapter["device_access"] is report["device_access"] is False
        assert {"sample", "confirmed", "candidate", "run_id"}.isdisjoint(adapter)
        assert "must-not-echo" not in json.dumps(adapter)
    assert not (root / "build").exists()
    report = deploy_adapter(project, execute=True)
    assert report["ok"] is False and report["status"] == "unsupported"
    assert report["device_access"] is False and report["hardware_verified"] is False
    assert [s["operation"] for s in report["steps"]] == ["build"]
    assert not report.get("candidate")
    assert not any(p.is_file() for p in (root / "build").rglob("*"))


def test_unimplemented_monitor_cannot_be_displayed_as_a_live_scan(tmp_path, capsys, monkeypatch):
    root = tmp_path / "demo"
    create_adapter_project(root, target=TARGET)
    seen = []

    def inspect(data, reader, **options):
        assert data["target"] == TARGET and data["mode"] == "adapter"
        assert data["signals"] == SIGNALS
        with pytest.raises(ValueError, match="read_only"):
            reader()
        seen.append(data["source_sha256"])
        return {"ok": False, "status": "no-sample"}

    monkeypatch.setattr(watch, "present", inspect)
    report = _invoke(capsys, "-C", root, "watch", "--execute", code=1)
    assert report["status"] == "no-sample"
    assert seen == [hashlib.sha256((root / "main.st").read_bytes()).hexdigest()]


def _steps(root):
    path = root / "scenarios.json"
    scenario, = _scenarios(json.loads(path.read_text(encoding="utf-8")), SIGNALS, validate_value, path)
    assert scenario["frames"] == 5
    return scenario["steps"]


def test_offline_scenario_covers_both_int_limits_and_clears_previous_output(tmp_path):
    root = tmp_path / "demo"
    create_adapter_project(root, target=TARGET)
    steps = _steps(root)
    assert [step["last_scan"] for step in steps] == [1, 2, 3, 4, 5]
    assert [step["inputs"] for step in steps] == [
        {"ENABLE": flag, "VALUE_IN": n} for flag, n in (
            (False, 5), (True, 12), (True, -32768), (False, 32767), (True, 32767))]
    assert [step["expect"] for step in steps] == [
        {"ACTIVE": flag, "VALUE_OUT": n} for flag, n in (
            (False, 0), (True, 12), (True, -32768), (False, 0), (True, 32767))]


def test_optional_local_matiec_only_replays_the_source_not_the_target(tmp_path, real_toolchain):
    root = tmp_path / "demo"
    create_adapter_project(root, target=TARGET, cycle_ms=25)
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "local-state")
    built = backend.build(root / "main.st", tmp_path / "local-build", cycle_ms=25, signals=SIGNALS)
    assert built["ok"], built.get("diagnostics", str(built))[-1600:]
    release = backend.deploy(built["manifest_path"], execute=True)
    steps = _steps(root)
    replay = backend.replay(release["manifest_path"], [step["inputs"] for step in steps])
    assert replay["ok"]
    assert [s["values"] for s in replay["samples"]] == [step["inputs"] | step["expect"] for step in steps]
    assert not (root / "target/__pycache__").exists() and not (root / "build").exists()
