"""End-to-end workflow contracts, isolated MatIEC and file-only adapter tests.

Tests intercept the loopback serving loop after the first real read, avoiding
timing assumptions about a second frame. No controller or vendor files.
"""
from __future__ import annotations

import json
from pathlib import Path
import socket
import subprocess
from unittest.mock import Mock

import pytest

from plc_idf import cli, watch_server
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.open_project import create_open_project
from plc_idf.workflow.local import deploy_local
from plc_idf.workflow.scaffold import create_adapter_project


def invoke(root, capsys, *args, code=0):
    result = cli.main(["-C", str(root), *map(str, args), "--json"])
    out = capsys.readouterr().out
    assert result == code, out
    return json.loads(out)


@pytest.fixture
def pages(monkeypatch):
    seen = []

    def observe(server, poll_interval):
        seen.append((server.page, server.feed.snapshot() if server.feed.read else None))

    monkeypatch.setattr(watch_server._LoopbackServer, "serve_forever", observe)
    return seen


def test_preview_tools_work_without_compiler_or_output_files(tmp_path, capsys, pages):
    root = tmp_path / "app"
    create_open_project(root, template="bindings")
    before = set(root.iterdir())
    target = invoke(root, capsys, "targets")["project"]
    assert target["can_preview_deploy"] and target["default_dev_mode"] == "live"
    missing = tmp_path / "missing"
    plan = invoke(root, capsys, "deploy", "--watch", "--toolchain-dir", missing)
    assert not plan["executed"] and not plan["device_access"] and not pages
    assert [s["operation"] for s in plan["steps"]] == ["build", "flash", "run", "monitor"]
    assert cli.main(["-C", str(root), "deploy", "--no-start"]) == 0
    summary = capsys.readouterr().out
    assert "未执行" in summary and "flash" in summary and "run_id" not in summary
    assert invoke(root, capsys, "dev", "--offline", "--toolchain-dir", missing)["mode"] == "offline"
    assert pages[0][1] is None
    error = invoke(root, capsys, "dev", "--toolchain-dir", missing, code=2)
    assert "toolchain --install" in error["diagnostics"][0]["message"]
    assert set(root.iterdir()) == before and not missing.exists()


def test_external_dev_defaults_to_offline_and_targets_never_import(tmp_path, capsys, pages):
    create_adapter_project(tmp_path, name="machine", target="fixture")
    (tmp_path / "target/adapter.py").write_text("raise AssertionError('do not import')")
    target = invoke(tmp_path, capsys, "targets")["project"]
    assert target["scaffold"] and target["default_dev_mode"] == "offline"
    assert invoke(tmp_path, capsys, "dev")["mode"] == "offline"
    assert pages[0][1] is None
    assert invoke(tmp_path, capsys, "deploy", "--watch")["executed"] is False
    assert not (tmp_path / "build").exists()


@pytest.mark.parametrize("args", [
    ["--no-start", "--watch"], ["--port", "1000"], ["--watch", "--sample-ms", "0"],
    ["--watch", "--port", "-2"], ["--duration", "nan"], ["--target", "other"],
])
def test_reject_bad_deploy_before_build(tmp_path, capsys, args):
    create_open_project(tmp_path, name="test")
    invoke(tmp_path, capsys, "deploy", "--execute", *args, code=2)
    assert not (tmp_path / "build").exists()


def test_local_pipeline_never_hands_off_stale_inputs_or_an_unrelated_release(tmp_path):
    manifest = create_open_project(tmp_path, name="test").manifest
    backend = Mock()
    plan = deploy_local(tmp_path, manifest, backend)
    assert not backend.mock_calls
    hashes = dict(build_hash="a"*64, program_hash="b"*64, binary_sha256="c"*64,
                  source_sha256=plan["source_sha256"])
    backend.build.return_value = dict(ok=True, manifest_path="build", cycle_ms=20, **hashes)
    backend.deploy.return_value = dict(ok=True, manifest_path="other", release_id="x"*64, **hashes)
    assert deploy_local(tmp_path, manifest, backend, execute=True)["stage"] == "flash"
    backend.run.assert_not_called()

    def edit_during_compile(*args, **kwargs):
        with (tmp_path / "main.st").open("a") as stream:
            stream.write("\n(* concurrent edit *)\n")
        return backend.build.return_value

    backend.build.side_effect = edit_during_compile
    result = deploy_local(tmp_path, manifest, backend, execute=True)
    assert not result["ok"] and not result["steps"][-1]["executed"]
    backend.deploy.assert_called_once()
    backend.run.assert_not_called()


@pytest.mark.parametrize(("stage", "deadline"), [("iec2c", 60), ("cc-version", 10), ("cc", 60)])
def test_compile_timeout_keeps_evidence_and_stops_before_flash(
        stage, deadline, tmp_path, capsys, real_toolchain, monkeypatch):
    root, state = tmp_path / "app", tmp_path / "runtime"
    create_open_project(root)
    original = subprocess.run
    attempts = []

    def interrupt(command, **kwargs):
        active = ("iec2c" if Path(command[0]).name == "iec2c" else
                  "cc-version" if "--version" in command else "cc")
        if active != stage:
            return original(command, **kwargs)
        assert kwargs["timeout"] == deadline
        attempts.append(active)
        raise subprocess.TimeoutExpired(command, deadline, output=b"partial", stderr=b"warning\xe4")

    monkeypatch.setattr(subprocess, "run", interrupt)
    result = invoke(root, capsys, "deploy", "--execute", "--toolchain-dir", real_toolchain,
                    "--state-dir", state, code=124)
    assert attempts == [stage] and not result["ok"] and result["error_code"] == "E_TIMEOUT"
    assert result["stage"] == "build" and not state.exists()
    step, = result["steps"]
    assert step["stage"] == stage and step["timeout_s"] == deadline
    snapshot, = (root / "build").glob("build-*")
    log = (snapshot / f"{stage}.log").read_text()
    assert "timed out" in log and "partialwarning" in log
    assert not (snapshot / "build.json").exists()


def test_local_deploy_and_dev_bind_their_own_samples(tmp_path, capsys, real_toolchain, pages):
    root = tmp_path / "app"
    create_open_project(root, template="bindings")
    state = tmp_path / "runtime"
    opts = ["--toolchain-dir", real_toolchain, "--state-dir", state]
    backend = OpenLinuxBackend(real_toolchain, state)
    built = invoke(root, capsys, "deploy", "--execute", "--no-start", *opts)
    assert built["status"] == "deployed" and not (state / "runs").exists()
    assert Path(built["release_manifest"]).is_file()
    result = invoke(root, capsys, "deploy", "--execute", "--watch", "--duration", 30, *opts)
    run_id = result["run_id"]
    try:
        assert result["command"] == "deploy" and result["deployment"]["run_id"] == run_id
        assert pages[0][1]["frame"]["values"]["COUNTER"] > 0
        assert b"release_manifest" not in pages[0][0]
        observed = backend.monitor(run_id)
        assert observed["process_alive"] and observed["build_hash"] == result["deployment"]["build_hash"]
        dev = invoke(root, capsys, "dev", "--duration", 30, *opts)
        assert dev["mode"] == "live" and dev["run_id"] != run_id
        assert pages[1][1]["frame"]["values"]["COUNTER"] > 0
        assert b'"trace_sites":[' in pages[1][0]
        assert not backend.monitor(dev["run_id"])["process_alive"]
        assert backend.monitor(run_id)["process_alive"]
    finally:
        backend.stop(run_id)


# A target stub that only writes a per-test candidate. Inputs/outputs have
# no physical mapping, and the sample is a simulated 20 ms scan.
_STUB = r'''
from pathlib import Path
import hashlib

def execute(operation, request):
    options = request["options"]
    root = Path(request["project_dir"])
    with (root / "invocations").open("a") as out:
        out.write(operation + "\n")
    if operation == "monitor":
        assert request["read_only"] and options["run_id"] == "new-session"
        assert options["deployment_id"] and options["application_sha256"] and options["token"] == "opaque-test-token"
        digest = hashlib.sha256(Path(request["source"]).read_text(encoding="utf-8-sig").encode()).hexdigest()
        return dict(ok=True, read_only=True, device_access=False,
                    application_sha256=options.get("image", options["application_sha256"]),
                    target_id=options.get("machine", request["target_id"]), sample={
            "run_id": options.get("reply", "new-session"), "scan_count": 2,
            "source_sha256": digest, "values": {"ACTIVE":True, "VALUE_OUT":12}, "age_ms":0, "elapsed_ms":20})
    handoff = options["deployment"]
    if operation == "build":
        app = Path(handoff["directory"]) / "compiled.app"
        app.write_bytes(b"synthetic test")
        return dict(ok=True, status="built", device_access=False, candidate={
            "kind":"application", "target_id":request["target_id"], "path":str(app.relative_to(root)),
            "source_sha256":handoff["source_sha256"], "sha256":hashlib.sha256(app.read_bytes()).hexdigest()})
    return dict(ok=True, status="flashed" if operation=="flash" else "running",
                operation=operation, target_id=request["target_id"], device_access=False, confirmed=True,
                application_sha256=handoff["candidate"]["sha256"], deployment_id=handoff["id"],
                run_id=options.get("session", "new-session"))
'''


@pytest.fixture
def external(tmp_path):
    create_adapter_project(tmp_path, target="test-plc", name="test")
    (tmp_path / "target/adapter.py").write_text(_STUB)
    path = tmp_path / "plcidf.json"
    meta = json.loads(path.read_text())
    meta["target"].pop("scaffold")
    path.write_text(json.dumps(meta))
    source = tmp_path / "main.st"
    source.write_bytes(source.read_bytes().replace(b"\n", b"\r\n"))
    return tmp_path


def test_preflight_reserves_watch_port_before_dispatch(external, capsys):
    with socket.socket() as occupied:
        occupied.bind(("127.0.0.1", 0))
        occupied.listen()
        invoke(external, capsys, "deploy", "--execute", "--watch", "--port", occupied.getsockname()[1], code=1)
    assert not (external / "invocations").exists() and not (external / "build").exists()


@pytest.mark.parametrize("monitor,session,code", [
    ({}, "new-session", 0), ({"reply": "old"}, "new-session", 1), ({}, None, 1),
    ({"image": "0"*64}, "new-session", 1), ({"machine": "other-plc"}, "new-session", 1),
])
def test_deployment_monitor_is_bound_to_confirmed_run(external, capsys, pages, monitor, session, code):
    opts = external / "options.json"
    opts.write_text(json.dumps({"monitor": {"token": "opaque-test-token", **monitor}, "run": {"session": session}}))
    result = invoke(external, capsys, "deploy", "--execute", "--watch", "--options", opts, code=code)
    assert "opaque-test-token" not in json.dumps(result)
    assert result["deployment"]["status"] == "running"
    calls = (external / "invocations").read_text().splitlines()
    assert calls[:3] == ["build", "flash", "run"]
    if not code:
        assert result["run_id"] == "new-session" and calls[3] == "monitor"
        assert pages[0][1]["frame"]["values"]["VALUE_OUT"] == 12
        assert pages[0][1]["frame"]["values"]["VALUE_IN"] is None
        assert b"opaque-test-token" not in pages[0][0]
    else:
        assert result["status"] == "monitor-unavailable" and not pages
        assert calls[3:] == (["monitor"] if session else [])


def test_external_dev_verification_runs_only_the_shared_st_in_memory(tmp_path, real_toolchain, capsys, pages):
    from plc_idf.editor import Document

    create_adapter_project(tmp_path, target="fixture-a", name="test-machine", cycle_ms=25)
    marker = tmp_path / "imported"
    (tmp_path / "target/adapter.py").write_text(
        "from pathlib import Path\nPath(__file__).parent.parent.joinpath('imported').touch()\n"
        "raise AssertionError('never load adapter code during memory replay')\n")
    before = {file: file.read_bytes() for file in tmp_path.rglob("*") if file.is_file()}
    result = invoke(tmp_path, capsys, "dev", "--verify", "--toolchain-dir", real_toolchain)
    assert result["mode"] == "replay" and result["target"] == "open-linux"
    assert result["application_target"] == "fixture-a" and result["memory_only"]
    assert not result["device_access"] and not result["adapter_executed"]
    assert result["summary"]["assertions_passed"] == 10
    assert b'"application_target":"fixture-a"' in pages[0][0]
    assert b"target/adapter.py" not in pages[0][0]
    manifest = json.loads((tmp_path / "plcidf.json").read_text())
    doc = Document(tmp_path, manifest, OpenLinuxBackend(real_toolchain, tmp_path / "state"))
    source, revision = doc.initial["source"], doc.initial["revision"]
    same = doc.dispatch({"action":"compare", "source":source, "revision":revision, "roundtrip":True})
    assert same["differences"] == 0 and same["interfaces"] == 4 and same["scans"] == 5
    delta = doc.compare(source.replace("VALUE_OUT := VALUE_IN;", "VALUE_OUT := 0;"), revision)
    assert delta["first"]["scan"] == 2 and delta["first"]["signal"] == "VALUE_OUT"
    assert not marker.exists() and not (tmp_path / "build").exists() and not (tmp_path / "state").exists()
    assert {file: file.read_bytes() for file in tmp_path.rglob("*") if file.is_file()} == before
