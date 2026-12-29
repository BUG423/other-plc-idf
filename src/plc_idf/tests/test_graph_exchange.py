"""CLI and draft exchange for complex, local PLC-IDF networks.

Only the public packaging template is compiled. Byte restoration is checked
separately from the comparison of the tested I/O sequences. No hardware.
"""
import json

import pytest

from plc_idf import cli, editor
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.open_project import create_open_project


def test_structured_cli_uses_distinct_extension_and_preserves_source(tmp_path, capsys):
    root = tmp_path/"app"
    create_open_project(root, template="structured")
    st = root/"main.st"
    original = st.read_text()
    out = tmp_path/"out"
    args = ["ladder","export",str(st),"--structured","--output-dir",str(out),"--json"]
    assert cli.main(args)==0
    result = json.loads(capsys.readouterr().out)
    assert result["reimport_checked"] and not result["device_access"]
    assert cli.main(args)==1
    capsys.readouterr()
    path = out/"program.ld.json"
    graph = json.loads(path.read_text())
    assert graph["schema"]=="plcidf.structured-ld.v1"
    assert len(graph["networks"])==22
    target = tmp_path/"restored.st"
    restore = ["ladder","import",str(path),"--output",str(target),"--json"]
    assert cli.main(restore)==0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["source_sha256"]==result["source_sha256"] and not receipt["compiled"]
    assert target.read_text()==original
    assert cli.main(restore)==1
    assert cli.main(restore+["--map-io"])==2
    path.write_text('{"schema":"unrecognized","source":"not a program"}')
    assert cli.main(["ladder","import",str(path),"--output",str(tmp_path/"invalid.st")])==2
    assert not (tmp_path/"invalid.st").exists()


def test_structured_rebuild_and_draft_comparison(tmp_path, real_toolchain):
    root=tmp_path/"app"
    manifest=create_open_project(root,template="structured").manifest
    doc=editor.Document(root,manifest,OpenLinuxBackend(real_toolchain,root/"state"),trace=True)
    source=doc.initial["source"]
    request={**doc.initial, "format":"structured"}
    graph=doc.dispatch({**request,"action":"export_ld"})["graph"]
    assert doc.dispatch({"action":"import","format":"structured","graph":graph})["source"]==source
    report=doc.dispatch({**request,"action":"compare","roundtrip":True})
    assert report["format"]=="structured" and report["differences"]==0
    assert report["scans"]==22 and report["interfaces"]==11
    assert all(run["summary"]["assertions_passed"]==105 for run in report["runs"])
    assert report["runs"][0]["run_ids"]!=report["runs"][1]["run_ids"]
    assert doc.read()==doc.initial and not (root/".plcidf").exists()
    with pytest.raises(ValueError):
        doc.dispatch({"action":"import","format":"structured","graph":'{"schema":1,"schema":2}'})
