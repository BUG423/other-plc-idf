"""Public SDK/application boundaries, with inert or local-only adapters."""
import json
from pathlib import Path

import pytest

from plc_idf import cli
from plc_idf.config import find_project_root
from plc_idf.open_project import create_open_project
from plc_idf.project_adapter import load_project, perform


@pytest.fixture
def application(tmp_path):
    root = tmp_path / "external_application"
    (root / "application").mkdir(parents=True)
    (root / "target").mkdir()
    (root / "application/main.st").write_text("PROGRAM MAIN\nEND_PROGRAM\n")
    (root / "target/adapter.py").write_text(
        "from pathlib import Path\n"
        "Path(__file__).with_suffix('.imported').touch()\n"
        "def execute(operation, request):\n"
        "    print('adapter diagnostic')\n"
        "    return {'ok': True, 'operation': operation, 'request': request, 'device_access': False}\n")
    manifest = {"schema_version": 3, "name": "example_application",
                "source": "application/main.st", "task": {"cycle_ms": 20},
                "target": {"id": "example-controller", "adapter": "target/adapter.py",
                           "operations": ["build", "flash", "run", "stop", "monitor", "doctor"]},
                "build": {"directory": "build"}}
    (root / "plcidf.json").write_text(json.dumps(manifest))
    return root


def invoke(capsys, argv, expected=0):
    assert cli.main(argv) == expected
    out = capsys.readouterr()
    assert not out.err
    return json.loads(out.out)


def test_public_targets_have_no_site_defaults(capsys):
    report = invoke(capsys, ["targets", "--json"])
    assert [p["id"] for p in report["profiles"]] == ["open-linux", "project-adapter"]
    assert report["hardware_checked"] is False


def test_open_linux_capabilities_include_readonly_doctor(tmp_path, capsys):
    # doctor is implemented for open-linux by the CLI and documented in the
    # README; the capability list must not hide it from tooling.
    profiles = {p["id"]: p for p in invoke(capsys, ["targets", "--json"])["profiles"]}
    assert "doctor" in profiles["open-linux"]["operations"]
    assert "clean" in profiles["open-linux"]["operations"]
    report = invoke(capsys, ["doctor", "--target", "open-linux", "--toolchain-dir",
                             str(tmp_path / "missing-toolchain"), "--json"], 1)
    assert report["status"] == "unavailable"
    assert not (tmp_path / "missing-toolchain").exists()


def test_clean_requires_local_project_and_previews_build_snapshots(tmp_path, capsys, application):
    device = invoke(capsys, ["-C", str(application), "clean", "--json"], 2)
    assert device["ok"] is False
    assert "device targets own their build cleanup" in device["diagnostics"][0]["message"]

    root = tmp_path / "local_application"
    create_open_project(root)
    snapshot = root / "build" / "build-abcdefgh"
    (snapshot / "generated").mkdir(parents=True)
    (snapshot / "source.st").write_text("PROGRAM MAIN\nEND_PROGRAM\n")
    preview = invoke(capsys, ["-C", str(root), "clean", "--json"])
    assert preview["status"] == "preview" and preview["candidates"] == ["build-abcdefgh"]
    assert snapshot.exists()
    result = invoke(capsys, ["-C", str(root), "clean", "--execute", "--json"])
    assert result["status"] == "cleaned" and result["removed"] == ["build-abcdefgh"]
    assert not snapshot.exists()


def test_project_preview_never_imports_adapter_or_creates_build(application, capsys):
    for operation in ("build", "flash", "run", "stop", "monitor", "doctor"):
        report = invoke(capsys, ["-C", str(application), operation, "--json"])
        assert report["status"] == "preview" and report["executed"] is False
        assert report["target"] == "example-controller"
        assert report["request"]["read_only"] is (operation == "monitor")
    assert not (application / "target/adapter.imported").exists()
    assert not (application / "build").exists()


def test_explicit_adapter_execution_is_bound_to_one_project(application, capsys):
    options = application / "options.json"
    options.write_text(json.dumps({"device": "fixture", "duration_s": .2}))
    report = invoke(capsys, ["build", "--project", str(application), "--options", str(options),
                             "--execute", "--json"])
    assert report["executed"] is True and report["device_access"] is False
    assert report["adapter_result"]["request"]["options"] == {"device": "fixture", "duration_s": .2}
    assert "adapter diagnostic" in report["stderr"]
    assert (application / "target/adapter.imported").exists()


def test_explicit_target_cannot_override_project(application, capsys):
    report = invoke(capsys, ["-C", str(application), "flash", "--target", "open-linux", "--json"], 2)
    assert "conflicts" in report["diagnostics"][0]["message"]
    assert not (application / "target/adapter.imported").exists()


def test_adapter_timeout_reports_unknown_and_runs_once(application):
    (application / "target/adapter.py").write_text(
        "from pathlib import Path\nimport time\n"
        "def execute(operation, request):\n"
        "    p = Path(request['project_dir']) / 'calls.txt'\n"
        "    with p.open('a') as stream: stream.write('started\\n')\n"
        "    time.sleep(10)\n"
        "    return {'ok': True}\n")
    report = perform(load_project(application), "flash", execute=True, timeout_s=.3)
    assert report["ok"] is False and report["status"] == "unknown"
    assert report["request_outcome"] == "unknown" and report["automatic_retries"] == 0
    assert (application / "calls.txt").read_text() == "started\n"


@pytest.mark.parametrize("value", ["../outside.py", "/tmp/outside.py"])
def test_adapter_cannot_escape_application(application, value):
    path = application / "plcidf.json"
    data = json.loads(path.read_text())
    data["target"]["adapter"] = value
    path.write_text(json.dumps(data))
    with pytest.raises(ValueError, match="inside|stay"):
        load_project(application)


def test_duplicate_manifest_and_nonboolean_results_fail(application):
    manifest = application / "plcidf.json"
    original = manifest.read_text()
    manifest.write_text(original[:-1] + ', "schema_version": 3}')
    with pytest.raises(ValueError, match="duplicate"):
        load_project(application)
    manifest.write_text(original)
    (application / "target/adapter.py").write_text("def execute(op, req): return {'ok': 1}\n")
    report = perform(load_project(application), "build", execute=True)
    assert report["ok"] is False and report["status"] == "unknown"


def test_failed_adapter_cannot_claim_no_device_change(application):
    (application / "target/adapter.py").write_text(
        "def execute(op, request):\n"
        "    raise RuntimeError('response lost after request')\n")
    report = perform(load_project(application), "flash", execute=True)
    assert report["ok"] is False and report["status"] == "unknown"
    assert report["device_access"] == "unknown"
    assert report["adapter_result"]["request_outcome"] == "unknown"


def test_external_local_template_check_and_build_preview(tmp_path, capsys):
    path = tmp_path / "motor"
    created = invoke(capsys, ["init", str(path), "--template", "motor", "--json"])
    assert created["ok"] and (path / "plcidf.json").is_file()
    assert invoke(capsys, ["-C", str(path), "check", "--json"])["compiled"] is False
    preview = invoke(capsys, ["-C", str(path), "build", "--json"])
    assert preview["build_dir"] == str(path / "build")
    assert not (path / "build").exists()


def test_ladder_cli_preserves_export_limits(tmp_path, capsys):
    source = tmp_path / "main.st"
    source.write_text("PROGRAM Main\nVAR\nA : BOOL;\nY : BOOL;\nEND_VAR\nY := A;\nEND_PROGRAM\n")
    report = invoke(capsys, ["ladder", "export", str(source), "--output-dir", str(tmp_path / "ladder"), "--json"])
    assert report["device_access"] is False
    assert report["device_compilation_verified"] is False


def test_project_discovery_never_falls_back_to_sdk(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    for name in ("PLCIDF_ROOT", "PY2PLC_ROOT"):
        monkeypatch.delenv(name, raising=False)
    assert find_project_root() == tmp_path
