"""Local-only editor transport, draft identity, shape and real compiler checks."""
from __future__ import annotations

import codecs
from http.client import HTTPConnection
import json
from pathlib import Path
import threading
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from plc_idf import cli, editor, watch, watch_server
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.open_project import create_open_project, check_open_project


@pytest.fixture
def motor(tmp_path):
    root = tmp_path / "motor"
    return root, create_open_project(root, template="motor").manifest


def test_changes_are_drafts_and_save_preserves_crlf_bom_and_permissions(motor):
    root, manifest = motor
    path = root / "main.st"
    old = codecs.BOM_UTF8 + path.read_bytes().replace(b"\n", b"\r\n")
    path.write_bytes(old)
    path.chmod(0o640)
    doc = editor.Document(root, manifest)
    read = doc.dispatch({"action": "read"})
    model = doc.dispatch({"action": "analyze", **read})["model"]
    original = read["source"]
    n = next(n for n in model["networks"] if n["target"] == "MOTOR")
    request = {"op": "toggle", "network": n["id"], "path": 0, "contact": 1,
               "source_sha256": model["source_sha256"]}
    changed = doc.dispatch({"action": "change", "edit": request, **read})
    assert path.read_bytes() == old
    assert "MOTOR := requested AND NOT startup_delay.Q;" in changed["source"]
    assert changed["model"]["networks"][n["id"]]["paths"][0][1]["negated"]
    with pytest.raises(ValueError):
        doc.dispatch({"action": "change", "source": changed["source"], "edit": request})
    result = doc.dispatch({"action": "save", "source": changed["source"], "revision": read["revision"]})
    assert result["deployed"] is False
    assert path.read_bytes() == codecs.BOM_UTF8 + changed["source"].replace("\n", "\r\n").encode()
    assert path.stat().st_mode & 0o777 == 0o640
    assert editor.Document(root, manifest).initial == {"source": changed["source"], "revision": result["revision"]}
    with pytest.raises(editor.Conflict):
        doc.save(original, read["revision"])
    assert not (root / ".plcidf").exists()


def test_disk_change_symlink_replacement_and_manifest_changes_rejected(motor, tmp_path):
    root, manifest = motor
    doc = editor.Document(root, manifest)
    source, rev = doc.initial.values()
    path = root / "main.st"
    path.write_text(source+"(* concurrent edit *)")
    with pytest.raises(editor.Conflict):
        doc.save(source, rev)
    assert "concurrent" in path.read_text()
    other = tmp_path / "other.st"
    other.write_text(source)
    path.unlink()
    path.symlink_to(other)
    with pytest.raises(editor.Conflict):
        doc.save(source+"(* candidate *)", rev)
    assert other.read_text() == source
    path.unlink()
    path.write_text(source)
    (root / "plcidf.json").write_text("{}")
    with pytest.raises(editor.Conflict):
        doc.save(source, rev)


def test_no_monitor_or_device_actions_via_draft_transport(motor):
    root, manifest = motor
    doc = editor.Document(root, manifest)
    server, url = watch_server._server(0, editor=lambda h, route: editor._post(h, route, doc))
    addr = urlsplit(url)
    with server:
        worker = threading.Thread(target=server.serve_forever, args=(.01,))
        worker.start()
        try:
            def post(code, data, **changes):
                headers = {"Content-Type":"application/json", "Origin":"http://"+addr.netloc, "X-PLC-IDF":"draft"}
                headers.update(changes)
                connection = HTTPConnection(addr.hostname, addr.port, timeout=2)
                try:
                    connection.request("POST", addr.path + "draft", json.dumps(data), headers)
                    response = connection.getresponse()
                    assert response.status == code
                    assert not response.getheader("Access-Control-Allow-Origin")
                    return response.read()
                finally:
                    connection.close()
            request = {"action": "read"}
            assert json.loads(post(200,request)) == doc.initial
            for headers in ({"Origin":"null"}, {"Host":"example.test"}, {"X-PLC-IDF":""},
                            {"Content-Type":"text/plain"}):
                post(403,request,**headers)
            for action in ("flash", "run", "stop", "monitor", "build", "verify"):
                post(400, {**doc.initial, "action":action})
            post(409, {"action":"save", "revision":"stale", "source":doc.initial["source"]})
            assert doc.read() == doc.initial
        finally:
            server.shutdown()
            worker.join(2)


def test_isolated_draft_uses_original_requirements_and_real_trace(motor, real_toolchain):
    root, manifest = motor
    doc = editor.Document(root, manifest, OpenLinuxBackend(real_toolchain, root/"state"), trace=True)
    changed = doc.initial["source"].replace("T#60ms", "T#100ms")
    failed = doc.dispatch({"action":"verify", "source":changed})
    assert failed["summary"]["failed"] and not failed["view"]["traces"][0]["passed"]
    result = doc.dispatch({"action":"verify", "source":doc.initial["source"]})
    assert result["summary"]["assertions_passed"] == 56
    frames = result["view"]["traces"][0]["frames"]
    assert [e["line"] for e in frames[0]["trace"]] == [17,18,22,25,26,27]
    assert frames[3]["values"]["MOTOR"] and not frames[2]["values"]["MOTOR"]
    assert doc.initial == doc.read() and not (root/".plcidf").exists()
    assert not (root/"state").exists()


def test_editor_activation_and_source_only_page(motor, monkeypatch, capsys):
    root, manifest = motor
    captured = {}
    def observe(root, manifest, backend, data, reader, args):
        captured.update(data)
        assert not reader
        return 0
    monkeypatch.setattr(editor, "serve_editor", observe)
    assert cli.main(["-C", str(root), "edit", "--json"]) == 0
    assert captured["mode"] == "offline"
    standalone = watch_server._page(captured)
    assert b'id="draft"' not in standalone and b"X-PLC-IDF" not in standalone
    rendered = watch_server._page({**captured, "editor":{"name":"main.st"}})
    assert b'id="draft"' in rendered and b"X-PLC-IDF" in rendered
    assert not (root/".plcidf").exists()


def test_real_xml_cli_import_and_project_generation(repo_root, tmp_path, capsys):
    src = repo_root / "examples/open_linux/boolean_ladder/main.st"
    xml = tmp_path / "ld/program.ld.xml"
    assert cli.main(["ladder","export",str(src),"--output-dir",str(xml.parent),"--json"]) == 0
    capsys.readouterr()
    project = tmp_path / "external"
    cmd = ["ladder","import",str(xml),"--new-project",str(project),"--json"]
    assert cli.main(cmd) == 0
    assert json.loads(capsys.readouterr().out)["compiled"] is False
    assert check_open_project(project).ok
    assert cli.main(cmd) == 1
    original = (project/"main.st").read_bytes()
    assert cli.main(["ladder","import",str(xml),"--output",str(project/"main.st"),"--json"]) == 1
    assert (project/"main.st").read_bytes() == original
    assert not (project/".plcidf").exists()


def test_interface_only_mode_never_overlays_local_source(tmp_path, monkeypatch, capsys):
    st = "PROGRAM MAIN (* PRIVATE *) END_PROGRAM"
    (tmp_path/"main.st").write_text(st)
    (tmp_path/"plcidf.json").write_text(json.dumps({"schema_version":3,"name":"fixture","source":"main.st",
        "target":{"id":"fixture","operations":["monitor"],"adapter":"adapter.py"}}))
    (tmp_path/"adapter.py").write_text("""
def execute(operation, request):
    assert operation=="monitor" and request["read_only"]
    options=request["options"]
    assert options["watch_interfaces"]
    return {"read_only":True, "ok":True, "interfaces_only":True,
            "signals":{"inputs":{"LEVEL":"REAL"},"outputs":{"ACK":"BOOL"}},
            "sample":{"run_id":options["watch_session"],"source_sha256":None,
                      "scan_count":8,"elapsed_ms":100,"age_ms":0,"values":{"LEVEL":1.5,"ACK":None}}}
""")
    args = ["-C",str(tmp_path),"watch","--interfaces","--json"]
    assert cli.main(args) == 0
    assert not json.loads(capsys.readouterr().out)["device_access"]
    def inspect(data, reader, **kwargs):
        frame = reader()["frame"]
        assert frame["values"] == {"LEVEL":1.5,"ACK":None}
        assert data["source"] == "" and data["source_sha256"] is None
        assert not data["networks"] and b"PRIVATE" not in watch_server._page(data)
        return 0
    monkeypatch.setattr(watch,"present",inspect)
    assert cli.main(args + ["--execute"]) == 0


def test_interface_mode_rejects_changed_contract_or_source():
    data = {"run_id":"observer", "source_sha256":None, "interfaces_only":True, "interval_ms":200}
    sample = {"scan_count":1,"run_id":"observer","source_sha256":None,
              "values":{"A":True},"age_ms":0,"elapsed_ms":0}
    item = {"ok":True, "read_only":True, "interfaces_only":True,
            "signals":{"outputs":{"A":"BOOL"}},"sample":sample}
    read = watch._adapter_reader(data, Mock(return_value={"ok":True,"adapter_result":item}))
    assert read()["frame"]["values"] == {"A":True}
    item["signals"]["outputs"]["B"]="BOOL"
    with pytest.raises(ValueError):
        read()
    del item["signals"]["outputs"]["B"]
    sample["source_sha256"]="a"*64
    with pytest.raises(ValueError):
        read()
