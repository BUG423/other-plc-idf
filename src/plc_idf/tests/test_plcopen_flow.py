"""Exercise standard XML graph edits and locally compiled scan equivalence.

No PLC is accessed. Tests use the public structured template and synthetic
values chosen to distinguish control or arithmetic translation mistakes.
"""
import json
from pathlib import Path
from xml.etree import ElementTree as ET

import pytest

from plc_idf import cli
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder import NS, export_ladder
from plc_idf.ladder_import import import_ld, parse_ld
from plc_idf.plcopen_ld import export_flow

EXAMPLE = Path(__file__).resolve().parents[3] / "examples/open_linux/structured"
Q = "{" + NS + "}"


def _xml():
    return export_ladder((EXAMPLE / "main.st").read_text(), plcopen=True)["xml"]


def _change_limit(xml):
    # Modify an actual operand feeding the loop comparison. No sidecar,
    # private attributes, layout or embedded ST are consulted on import.
    root = ET.fromstring(xml)
    ld = root.find(f".//{Q}LD")
    head = next(i for i,n in enumerate(ld) if (n.get("label") or "").startswith("FORHEAD"))
    limit = ld[head+2].find(Q+"expression")
    assert limit.text == "3"
    limit.text = "2"
    for node in ld:
        node.find(Q+"position").set("x","0")
    ld[:] = reversed(ld[:])
    return ET.tostring(root,encoding="unicode")


def test_exchange_controls_by_real_nodes_and_order():
    xml = _xml()
    root = ET.fromstring(xml)
    names = {n.tag.removeprefix(Q) for n in root.iter()}
    assert {"array","jump","label","return","block","contact","coil"} <= names
    assert not names.intersection({"ST","addData","documentation"})
    assert {"ADD","LE","MAX","SEL","LIMIT"} <= {n.get("typeName") for n in root.iter()}
    parsed = parse_ld(xml)
    assert parsed["networks"] == 22 and parsed["cycle_ms"] == 20
    assert not parsed["task_defaulted"]
    for token in ("CASE MODE OF", "0..1:", "EXIT;", "RETURN;", "TRAY[IDX]", "WHILE ", "END_REPEAT;"):
        assert token in parsed["source"]
    edited = import_ld(_change_limit(xml))
    assert edited == parsed["source"].replace("1 TO 3 DO","1 TO 2 DO")
    assert import_ld(export_flow(edited)["xml"]) == edited


def test_cli_roundtrip(tmp_path, capsys):
    dest = tmp_path/"ld"
    assert cli.main(["ladder","export",str(EXAMPLE/"main.st"),"--plcopen",
                     "--output-dir",str(dest),"--json"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["reimport_checked"] and report["task_exported"] and not report["device_access"]
    assert report["profile"] == "plcidf.ladder.flow.v1"
    assert "JUMP" in (dest/"program.ld.svg").read_text()
    new = tmp_path/"new.st"
    assert cli.main(["ladder","import",str(dest/"program.ld.xml"),"--output",str(new),"--json"]) == 0
    assert new.read_text() == import_ld(_xml())


def _program(statement):
    return ("PROGRAM MAIN VAR T:TON; FLAG,B:BOOL; X,Y,Z:INT; END_VAR\n"
            +statement+"\nEND_PROGRAM")


@pytest.mark.parametrize(("before","after"),[
    ("FOR X:=5 TO -2 BY -1 DO Y:=Y+1; END_FOR;", "FOR X := 5 TO -2 BY -1 DO"),
    ("CASE X+1 OF 0, 1: Y:=3; END_CASE;", "CASE (X + 1) OF"),
    ("IF X > 0 THEN Y:=Y-1; ELSIF FLAG THEN X:=5; ELSE X:=4; END_IF;", "ELSIF FLAG THEN"),
    ("IF FLAG THEN T(IN:=TRUE,PT:=T#20ms,Q=>B); ELSE RETURN; END_IF;", "T(IN := TRUE, PT := T#20MS, Q => B);"),
    ("IF Z<>0 THEN X:=Y/Z; END_IF;", "X := (Y / Z);"),
    ("X:=DIV(Y,Z);","X := DIV(Y, Z);"),
    ("X:=Y MOD Z;", "X := (Y MOD Z);"),
    ("X:=Y-(Z-X);","X := (Y - (Z - X));"),
    ("WHILE X<5 DO REPEAT X:=X+1; IF FLAG THEN EXIT; END_IF; UNTIL X>3 END_REPEAT; END_WHILE;", "EXIT;"),
])
def test_shapes_and_boundaries(before,after):
    assert after in import_ld(export_flow(_program(before))["xml"])


@pytest.mark.parametrize(("old","new"),[
    ('<jump ', '<jump negated="true" '),
    ('<return ', '<return label="NONE" '),
    ('label="CASEEND1"', 'label="MISSING"'),
    ('typeName="ADD"', 'typeName="UNDECLARED"'),
    ('<expression>TARGET_G</expression>', '<expression>MODE; VALID := TRUE</expression>'),
    ('<expression>GOAL_G</expression>', '<expression>MODE</expression>'),
    ('<expression>3000</expression>', '<expression>TRUE</expression>'),
    ('<block ', '<block edge="rising" '),
    ('<return ', '<jump label="FORHEAD3" '),
    ('executionOrderId="1"', 'executionOrderId="2"'),
    ('refLocalId="1"', 'refLocalId="30000"'),
])
def test_invalid_graph_cannot_silently_change_execution(old,new):
    xml = _xml()
    assert old in xml
    with pytest.raises(ValueError):
        parse_ld(xml.replace(old,new,1))


def test_reject_unresolved_instructions_and_tampered_type():
    with pytest.raises(ValueError):
        export_flow(_program("X:=Vendor(Y);"))
    xml = export_flow(_program("X:=ADD(Y,Z);"))["xml"]
    assert 'typeName="ADD_INT"' in xml
    with pytest.raises(ValueError):
        parse_ld(xml.replace('typeName="ADD_INT"', 'typeName="ADD_REAL"'))


def _replay(backend,tmp_path,source,signals,frames,name):
    path = tmp_path/(name+".st")
    path.write_text(source)
    build = backend.build(path,tmp_path/name,signals=signals)
    assert build["ok"], build
    runtime = backend.deploy(build["manifest_path"],execute=True)
    result = backend.replay(runtime["manifest_path"],frames,timeout_s=5)
    assert result["ok"], result
    return [sample["values"] for sample in result["samples"]]


def test_matiec_graph_edit_changes_only_affected_scans(tmp_path,real_toolchain):
    backend = OpenLinuxBackend(real_toolchain,tmp_path/"state")
    frames = [{"MODE":k,"A_G":10,"B_G":15,"C_G":20,"TARGET_G":25,"REVERSE":r}
              for k in range(5) for r in (False,True)]
    signals = json.loads((EXAMPLE/"plcidf.json").read_text())["signals"]
    src = (EXAMPLE/"main.st").read_text()
    original, imported, changed = [
        _replay(backend,tmp_path,code,signals,frames,str(n))
        for n, code in enumerate((src,import_ld(_xml()),import_ld(_change_limit(_xml()))))]
    assert original == imported
    assert [v["TOTAL_G"] for v in changed[:2]] == [25,35]
    assert [v["TOTAL_G"] for v in original[:2]] == [45,45]
    assert changed[2:] == original[2:]


def test_matiec_explicit_narrowing_and_real_negation(tmp_path,real_toolchain):
    # All signals are unitless, 20 ms task. Narrowing happens before EQ.
    source = """PROGRAM MAIN
VAR_INPUT A : UINT := 0; B : UINT := 0; G : REAL := 0.0; END_VAR
VAR_OUTPUT Y : BOOL := FALSE; F : REAL := 0.0; END_VAR
IF ADD(A,B) = 0 THEN Y:=TRUE; ELSE Y:=FALSE; END_IF;
F := -G;
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""
    signals = {"inputs":{"A":"UINT","B":"UINT","G":"REAL"},"outputs":{"Y":"BOOL","F":"REAL"}}
    frames = [{"A":65535, "B":1, "G":1.25}, {"A":2, "B":3, "G":-2.5}]
    backend = OpenLinuxBackend(real_toolchain,tmp_path/"state")
    after = import_ld(export_flow(source)["xml"])
    assert "ADD(A, B)" in after and "-(G)" in after
    outputs = _replay(backend,tmp_path,source,signals,frames,"original")
    assert _replay(backend,tmp_path,after,signals,frames,"imported") == outputs
    assert [(v["Y"],v["F"]) for v in outputs] == [(True,-1.25),(False,2.5)]


def test_controlled_edge_instances_execute_inside_branch(real_toolchain,tmp_path):
    # Skipping the IF must not clock the edge detector. A first high value
    # after a skipped region is still a rising edge for this LD contact.
    source = """PROGRAM MAIN
VAR_INPUT Enabled, Button : BOOL; END_VAR
VAR_OUTPUT Pulse : BOOL; END_VAR
Pulse := FALSE;
IF Enabled THEN Pulse := Button; END_IF;
END_PROGRAM
"""
    xml = export_flow(source)["xml"]
    root = ET.fromstring(xml)
    contact = next(n for n in root.iter(Q+"contact") if n.findtext(Q+"variable")=="BUTTON")
    contact.set("edge","rising")
    text = import_ld(ET.tostring(root,encoding="unicode"))
    assert text.index("IF ENABLED") < text.index("(CLK := BUTTON);") < text.index("END_IF;")
    assert "R_TRIG" in text and "R_TRIG" in export_flow(text)["xml"]
    signals = {"inputs":{"ENABLED":"BOOL","BUTTON":"BOOL"},"outputs":{"PULSE":"BOOL"}}
    frames = [{"ENABLED":bool(e),"BUTTON":bool(b)} for e,b in [(0,1),(1,1),(1,1),(0,0),(1,1),(1,0),(1,1)]]
    backend = OpenLinuxBackend(real_toolchain,tmp_path/"state")
    results = _replay(backend,tmp_path,text,signals,frames,"pulse")
    assert [r["PULSE"] for r in results] == [False,True,False,False,False,False,True]
    coil = list(root.iter(Q+"coil"))[-1]
    coil.set("edge","falling")
    both = import_ld(ET.tostring(root,encoding="unicode"))
    assert "F_TRIG" in both and both.count("(CLK :=")==2


def test_local_continuation_preserves_branch_power():
    xml = export_flow(_program("IF FLAG THEN B:=FLAG; END_IF;"))["xml"]
    root = ET.fromstring(xml)
    ld = root.find(f".//{Q}LD")
    for n in ld:
        n.attrib.pop("executionOrderId",None)
    coil = ld.find(Q+"coil")
    before = list(ld).index(coil)
    target = coil.find(f".//{Q}connection")
    connector = ET.Element(Q+"connector", name="Link", localId="800")
    point = ET.SubElement(connector,Q+"connectionPointIn")
    ET.SubElement(point,Q+"connection",refLocalId=target.get("refLocalId"))
    target.set("refLocalId","801")
    end = ET.Element(Q+"continuation", name="Link", localId="801")
    ET.SubElement(end,Q+"connectionPointOut")
    ld.insert(before,connector)
    ld.insert(before+1,end)
    assert import_ld(ET.tostring(root,encoding="unicode")) == import_ld(xml)
    end.set("name","Other")
    with pytest.raises(ValueError, match="connector"):
        import_ld(ET.tostring(root,encoding="unicode"))
