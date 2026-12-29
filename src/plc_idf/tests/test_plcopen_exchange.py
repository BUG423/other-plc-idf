"""Round trips spanning multiple POUs, reference arguments and explicit jumps.

All sources are invented 20 ms memory programs. The external call test
never invokes a library. Only iterative, locally compiled drafts are replayed.
"""
import json

import pytest

from plc_idf import cli
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.editor import Document
from plc_idf.open_project import create_open_project
from plc_idf.plcopen_ld import export_flow
from plc_idf.plcopen_pous import active
from plc_idf.tests.test_plcopen_inout import PAIR, SELF
from plc_idf.tests.test_plcopen_vendor import SEND, _json


def _source(doc):
    # Non-retained count and bit, initially zero. Each scan advances the
    # count once and sets the bit only for an even count. No device mapping.
    helpers = PAIR.split("PROGRAM MAIN")[0].replace("INT", "DINT")
    return helpers + """PROGRAM MAIN
VAR COUNTER : DINT := 0; HEARTBEAT : BOOL := FALSE; END_VAR
COUNTER := COUNTER + 1;
IF AnyEven(N := COUNTER) THEN JMP EvenPath; END_IF;
HEARTBEAT := FALSE;
JMP Finished;
EvenPath:
HEARTBEAT := TRUE;
Finished:
END_PROGRAM

CONFIGURATION """ + doc.initial["source"].split("CONFIGURATION ")[1]


def test_three_edit_surfaces_share_typed_project_calls_and_edges(tmp_path):
    root = tmp_path / "demo"
    manifest = create_open_project(root, template="counter").manifest
    send = dict(SEND, inputs={"Start":"BOOL", "Count":"DINT"}, inouts={"Count":"DINT"})
    (root / "plcopen-vendor.json").write_text(_json(send), encoding="utf-8")
    doc = Document(root, manifest)
    draft = _source(doc).replace("END_PROGRAM", "Demo.Send(Start := HEARTBEAT, Count := COUNTER);\nEND_PROGRAM")
    model = doc.dispatch({"action":"analyze", "source":draft})["model"]
    assert model["networks"][-1]["inouts"] == {"COUNT":"COUNTER"}
    dest = next(n for n in model["networks"] if n["kind"]=="label" and n["target"]=="EVENPATH")
    changed = doc.dispatch({"action":"change", "source":draft, "edit":{
        "network":dest["id"], "op":"rename_label", "value":"Matched", "source_sha256":model["source_sha256"]}})
    assert "JMP Matched;" in changed["source"]
    out = doc.dispatch({"action":"export_ld", "source":changed["source"]})
    assert out["recursive_functions"] == ["ANYEVEN","ANYODD"]
    assert out["explicit_jumps"] and out["vendor_execution_verified"] is False
    assert out["vendor_catalog_sha256"] == doc.catalog_id
    xml = out["xml"].replace('label="MATCHED"', 'label="VALIDCOUNT"')
    restored = doc.dispatch({"action":"import", "xml":xml})
    assert "JMP VALIDCOUNT;" in restored["source"]
    local = doc.dispatch({"action":"portable", "source":restored["source"]})
    assert local["jumps_translated"] and local["tail_calls_translated"]
    assert "WHILE TRUE DO" in local["source"] and "CASE LDPC OF" in local["source"]
    second = doc.dispatch({"action":"export_ld", "source":local["source"]})
    assert 'typeName="DEMO.SEND"' in second["xml"] and "<inOutVariables>" in second["xml"]
    assert not second.get("recursive_functions") and not second.get("explicit_jumps")
    assert not active() and doc.read() == doc.initial


def test_portable_import_reports_each_conversion_and_rejects_branching_recursion(tmp_path, capsys):
    doc = Document(tmp_path/"demo", create_open_project(tmp_path/"demo", template="counter").manifest)
    xml = tmp_path/"program.xml"
    output = tmp_path/"result.st"
    args = ["ladder","import",str(xml),"--portable","--output",str(output),"--json"]
    branching = SELF.replace("1 + Down(N - 1)", "Down(N - 1) + Down(N - 2)")
    xml.write_text(export_flow(branching)["xml"], encoding="utf-8")
    assert cli.main(args) == 2 and not output.exists()
    capsys.readouterr()
    xml.write_text(export_flow(SELF)["xml"], encoding="utf-8")
    assert cli.main(args[:-2]+[str(tmp_path/"single.st"), "--json"]) == 0
    single = json.loads(capsys.readouterr().out)
    assert single["translated_functions"] == ["DOWN"]
    assert single["recurrences_translated"] and not single["tail_calls_translated"]
    xml.write_text(doc.export_xml(_source(doc)), encoding="utf-8")
    assert cli.main(args) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["translated_functions"] == ["ANYEVEN", "ANYODD"]
    assert report["tail_calls_translated"] and report["jumps_translated"]
    assert not report["compiled"] and not report["device_access"]
    assert "WHILE TRUE DO" in output.read_text(encoding="utf-8")


def test_reject_last_exit_redirect_even_with_project_calls(tmp_path):
    doc = Document(tmp_path/"demo", create_open_project(tmp_path/"demo", template="counter").manifest)
    draft = _source(doc).replace("COUNTER := COUNTER + 1;", "Again: COUNTER := COUNTER + 1;")
    draft = draft.replace("JMP Finished;", "JMP Again;").replace("HEARTBEAT := TRUE;", "JMP Again;")
    graph = doc.dispatch({"action":"analyze", "source":draft})["model"]
    assert not graph["networks"] and graph["warnings"]
    with pytest.raises(ValueError):
        doc.export_xml(draft)


def test_matched_iterative_scans_after_recursive_ld_and_cross_jump_exchange(tmp_path, real_toolchain):
    root = tmp_path / "demo"
    doc = Document(root, create_open_project(root, template="counter").manifest,
                   OpenLinuxBackend(real_toolchain, tmp_path/"state"))
    steps = [{"scans":1, "inputs":{}, "expect":{"COUNTER":n, "HEARTBEAT":n%2==0}} for n in range(1,17)]
    (root / "scenarios.json").write_text(json.dumps({"schema":"plcidf.scenarios.v1",
        "scenarios":[{"name":"parity", "steps":steps}]}), encoding="utf-8")
    result = doc.compare(_source(doc), doc.initial["revision"], roundtrip=True)
    assert result["tail_calls_translated"] and result["jumps_translated"]
    assert (result["scans"],result["interfaces"],result["differences"]) == (16,2,0)
    assert all(run["summary"]["failed"]==0 for run in result["runs"])
    assert doc.read() == doc.initial and not active()
