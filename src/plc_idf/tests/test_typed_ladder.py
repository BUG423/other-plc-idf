"""Offline typed LD exchange with scan-by-scan local MatIEC comparisons.

Only synthetic memory interfaces and public templates are used. No hardware
or claims of equivalence for inputs outside the tested scenario sequences.
"""
import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from plc_idf import cli, editor
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder import NS, export_ladder, export_files
from plc_idf.ladder_import import parse_ld
from plc_idf.open_project import create_open_project
from plc_idf.typed_ladder import export_typed

# One non-retentive 20 ms task. Dimensionless selector, counters and BOOLs
# start at zero. Index must keep the value after the loop. An assignment to
# Selector inside the first arm must not trigger a second arm in this scan.
COMPLEX = """PROGRAM MAIN
VAR_INPUT Pick : INT; Enable : BOOL; END_VAR
VAR_OUTPUT Index, Acc, Answer : INT; Active : BOOL; END_VAR
VAR Selector : INT; ldgate1 : BOOL; END_VAR
Selector := Pick;
Acc := 0;
FOR Index := 1 TO 5 BY 2 DO
    Acc := Acc + Index;
END_FOR;
CASE Selector OF
    -1, 0: Selector := 3; Answer := Acc;
    1..3: IF Enable THEN Answer := Index; ELSE Answer := -2; END_IF;
    ELSE Answer := 0;
END_CASE;
Active := Enable XOR (Answer > 0);
IF Active THEN
    Active := FALSE;
ELSIF Enable THEN
    Active := TRUE;
END_IF;
END_PROGRAM
CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""


def test_no_opaque_st_or_hidden_control_payload(tmp_path, capsys):
    src = tmp_path / "complex.st"
    src.write_text(COMPLEX)
    out = tmp_path / "typed"
    assert cli.main(["ladder","export",str(src),"--typed","--output-dir",str(out),"--json"]) == 0
    receipt = json.loads(capsys.readouterr().out)
    assert receipt["task_exported"] and receipt["reimport_checked"] and not receipt["device_access"]
    xml = (out/"program.ld.xml").read_text()
    data = parse_ld(xml)
    assert not data["task_defaulted"] and data["cycle_ms"] == 20
    assert "addData" not in xml and "END_CASE" not in xml
    assert data["inputs"] == {"Pick":"INT","Enable":"BOOL"}
    blocks = {b.attrib["typeName"] for b in ET.fromstring(xml).iter(f"{{{NS}}}block")}
    assert {"XOR","ADD","EQ","SEL","GT"} <= blocks
    assert ET.parse(out/"program.ld.svg").getroot().tag.endswith("svg")
    assert "LDGATE2" in data["locals"] and "ldgate1" in data["locals"]
    with pytest.raises(FileExistsError):
        export_files(src, out, typed=True)
    with pytest.raises(ValueError):
        export_ladder(COMPLEX, typed=True, extended=True)


@pytest.mark.parametrize("bad", [
    "WHILE X < 5 DO X := X+1; END_WHILE;",
    "FOR X:=0 TO 2 DO X:=0; END_FOR;",
    "FOR X:=0 TO 40 DO Y:=X; END_FOR;",
    "FOR X:=32767 TO 32767 DO Y:=X; END_FOR;",
    "CASE X OF 0..4:Y:=2; 4:Y:=1; END_CASE;",
    "Y:=X/Z;", "Y:='discard' + 1;", "Y:=Unknown(X);",
    "IF X > 0 THEN Y:= DIV(4,X); END_IF;",
    "IF X > 0 THEN Pulse(CLK:=TRUE); END_IF;",
    "Y:=X; END_PROGRAM PROGRAM Other VAR X:INT; END_VAR X:=1;",
])
def test_ambiguous_export_fails_before_artifacts(tmp_path, bad):
    src = tmp_path / "input.st"
    src.write_text(f"PROGRAM MAIN VAR X,Y,Z:INT; Pulse:R_TRIG; END_VAR {bad} END_PROGRAM")
    with pytest.raises(ValueError):
        export_files(src, tmp_path/"out", typed=True)
    assert not (tmp_path/"out").exists()


def test_real_for_case_and_rewritten_guards(real_toolchain, tmp_path):
    xml = export_typed(COMPLEX)["xml"]
    result = parse_ld(xml)
    signals = {k:result[k] for k in ("inputs","outputs")}
    frames = [{"Pick":p, "Enable":flag} for flag in (True, False) for p in range(-2,5)]
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    def run(source):
        path = tmp_path / "sample.st"
        path.write_text(source)
        build = backend.build(path, tmp_path/"build", signals=signals)
        assert build["ok"], build.get("diagnostics")
        release = backend.deploy(build["manifest_path"], execute=True)
        replay = backend.replay(release["manifest_path"], frames)
        assert replay["ok"]
        return [sample["values"] for sample in replay["samples"]]
    original = run(COMPLEX)
    converted = run(result["source"])
    assert original == converted
    assert all(s["Index"] == 7 and s["Acc"] == 9 for s in original)
    assert [s["Answer"] for s in original[:7]] == [0,9,9,7,7,7,0]


def test_motor_exchange_and_first_divergence(real_toolchain, tmp_path):
    root = tmp_path / "logic"
    manifest = create_open_project(root, template="motor").manifest
    doc = editor.Document(root, manifest, OpenLinuxBackend(real_toolchain, root/"state"), trace=True)
    source = doc.initial["source"]
    xml = doc.dispatch({"action":"export_ld", "source":source})["xml"]
    parsed = parse_ld(xml)
    assert {k:parsed[k] for k in ("inputs","outputs")} == manifest["signals"]
    assert {"R_TRIG","TON"} <= set(parsed["locals"].values())
    request = {"action":"compare", **doc.initial}
    same = doc.dispatch({**request,"roundtrip":True})
    assert same["first"] is None and same["differences"] == 0
    assert same["scans"] == 75 and same["interfaces"] == 7
    assert same["runs"][0]["source_sha256"] != same["runs"][1]["source_sha256"]
    changed = doc.dispatch({**request,"source":source.replace("T#60ms","T#100ms")})
    assert changed["first"] == {"scenario":"start_delay_boundary", "scan":4, "elapsed_ms":60,
                               "signal":"MOTOR", "before":True, "after":False}
    assert changed["differences"] > 0 and changed["runs"][1]["summary"]["failed"]
    assert doc.initial == doc.read() and not (root/".plcidf").exists()
    with pytest.raises(editor.Conflict):
        doc.dispatch({**request,"revision":"stale"})
    with pytest.raises(ValueError):
        editor.Document(root, manifest).dispatch(request)
