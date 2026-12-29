"""Cross-scan LD graph verification with BOOL inputs, no physical I/O.

Evaluate XML independently of the parser's expression tree. Where the SDK
toolchain is present, compare the same sequence against compiled ST.
"""
from itertools import product
import json
import xml.etree.ElementTree as ET

import pytest

from plc_idf import cli, ladder
from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder import (NS, SVG, LadderError, evaluate_program, export_files,
                            export_ladder, parse_boolean_st, validate_plcopen_xml)


# MAIN runs every 20 ms, memory only. All pins are non-retentive BOOLs, initially
# false. STOP wins over START. The command holds until STOP, and a held START
# may set it again on the next scan. PREVIOUS captures the prior scan's command.
SOURCE = """PROGRAM MAIN
VAR
    START, STOP, REMOTE : BOOL := FALSE;
    CMD, PREVIOUS, LAMP, LOCAL_RUN : BOOL := FALSE;
END_VAR
PREVIOUS := CMD;
IF STOP THEN CMD := FALSE;
ELSIF START XOR REMOTE THEN CMD := TRUE;
END_IF;
LAMP := CMD AND NOT STOP;
LOCAL_RUN := (START OR LOCAL_RUN) AND NOT STOP;
END_PROGRAM

CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""

FRAMES = [dict(zip(("START", "STOP", "REMOTE"), frame)) for frame in [
    (False, False, False), (True, False, False), (False, False, False),
    (True, True, False), (True, False, True), (False, False, True),
    (False, False, False), (False, True, True)]]


def graph_scan(xml, values):
    """Evaluate generated contacts and coils using XML refs and execution IDs."""
    root = ET.fromstring(xml)
    env = {v.get("name"): v.find(f"{{{NS}}}initialValue/{{{NS}}}simpleValue").get("value") == "true"
           for v in root.findall(f".//{{{NS}}}interface/*/{{{NS}}}variable")}
    env.update(values)
    nodes = list(root.find(f".//{{{NS}}}body/{{{NS}}}LD"))
    wires = {e.get("localId"): True for e in nodes if e.tag == f"{{{NS}}}leftPowerRail"}
    operators = [e for e in nodes if e.tag in (f"{{{NS}}}contact", f"{{{NS}}}coil")]
    result = {}
    for node in sorted(operators, key=lambda e: int(e.attrib["executionOrderId"])):
        upstream = [wires[c.attrib["refLocalId"]] for c in node.findall(
            f"{{{NS}}}connectionPointIn/{{{NS}}}connection")]
        assert upstream
        name = node.find(f"{{{NS}}}variable").text
        power = any(upstream)
        if node.tag == f"{{{NS}}}contact":
            power &= env[name] != (node.get("negated") == "true")
        else:
            storage = node.attrib["storage"]
            env[name] = {"none": power, "set": env[name] or power,
                         "reset": env[name] and not power}[storage]
            result[name] = env[name]
        wires[node.attrib["localId"]] = power
    return result


def test_ordered_feedback_and_set_reset_across_scans():
    program = parse_boolean_st(SOURCE, extended=True)
    exported = export_ladder(SOURCE, extended=True)
    model = exported["model"]
    assert model["schema"] == "plcidf.ladder.boolean.v2"
    assert model["source_cycle_ms"] == 20 and model["task_exported"] is False
    assert [n["order"] for n in model["networks"]] == [1, 2, 3, 4, 5]
    assert [n["storage"] for n in model["networks"]] == ["none", "reset", "set", "none", "none"]
    assert not ET.fromstring(exported["xml"]).findall(f".//{{{NS}}}configuration")
    labels = [e.text for e in ET.fromstring(exported["svg"]).iter(f"{{{SVG}}}text")]
    assert labels.count("S") == labels.count("R") == 1
    state = {}
    for frame in FRAMES:
        inputs = state | frame
        cmd = (state.get("CMD", False) or frame["START"] != frame["REMOTE"]) and not frame["STOP"]
        local = (state.get("LOCAL_RUN", False) or frame["START"]) and not frame["STOP"]
        expected = {"PREVIOUS": state.get("CMD", False), "CMD": cmd, "LAMP": cmd, "LOCAL_RUN": local}
        state = evaluate_program(program, inputs)
        assert state == graph_scan(exported["xml"], inputs) == expected
    assert evaluate_program(program, {}) == dict.fromkeys(state, False)


def test_matiec_generated_scans_match_xml(real_toolchain, tmp_path):
    path = tmp_path / "main.st"
    # SEEN and SENSE add a conditional pair. The second assignment observes
    # the first write immediately, and skipped assignments must keep values.
    source = SOURCE.replace("END_VAR", "    SEEN, SENSE : BOOL := FALSE;\nEND_VAR")
    source = source.replace("END_PROGRAM", """IF START = REMOTE THEN
    SEEN := PREVIOUS & NOT STOP;
    SENSE := SEEN <> REMOTE;
END_IF;
END_PROGRAM""")
    path.write_text(source)
    signals = {"inputs": dict.fromkeys(FRAMES[0], "BOOL"),
               "outputs": dict.fromkeys(("CMD", "PREVIOUS", "LAMP", "LOCAL_RUN",
                                         "SEEN", "SENSE"), "BOOL")}
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    built = backend.build(path, tmp_path / "build", signals=signals)
    assert built["ok"], built
    release = backend.deploy(built["manifest_path"], execute=True)
    replay = backend.replay(release["manifest_path"], FRAMES)
    assert replay["ok"], replay
    xml = export_ladder(source, extended=True)["xml"]
    state = {}
    for frame, sample in zip(FRAMES, replay["samples"], strict=True):
        state = graph_scan(xml, frame | state)
        assert sample["values"] == frame | state


@pytest.mark.parametrize("expression,expected", [
    ("A OR B XOR C AND D", lambda a, b, c, d: a or b != (c and d)),
    ("NOT (A XOR B) XOR C", lambda a, b, c, d: (a == b) != c),
    ("(A XOR B) XOR (C XOR D)", lambda a, b, c, d: (a != b) != (c != d)),
    ("NOT (A XOR TRUE)", lambda a, b, c, d: a),
    ("A XOR A", lambda a, b, c, d: False),
    ("A & B = C", lambda a, b, c, d: a and (b == c)),
    ("A <> B OR C = NOT D", lambda a, b, c, d: a != b or c == (not d)),
])
def test_xor_precedence_and_negation(expression, expected):
    source = f"VAR A,B,C,D,Q:BOOL; END_VAR Q := {expression};"
    program = parse_boolean_st(source, extended=True)
    xml = export_ladder(source, extended=True)["xml"]
    for frame in product((False, True), repeat=4):
        inputs = dict(zip("ABCD", frame))
        result = {"Q": expected(*frame)}
        assert evaluate_program(program, inputs) == graph_scan(xml, inputs) == result


def test_first_matching_arm_and_last_executed_write():
    source = """VAR A,B,C,T:BOOL; Flag:BOOL:=TRUE; END_VAR
    IF A THEN Flag:=FALSE; ELSIF B THEN Flag:=TRUE; ELSE T:=TRUE; END_IF;
    IF C THEN flag:=TRUE; END_IF;"""
    program = parse_boolean_st(source, extended=True)
    xml = export_ladder(source, extended=True)["xml"]
    for a, b, c in product((False, True), repeat=3):
        inputs = {"A": a, "B": b, "C": c}
        result = {"Flag": not a or c, "T": not (a or b)}
        assert evaluate_program(program, inputs) == graph_scan(xml, inputs) == result


def test_guarded_coils_hold_when_skipped_and_read_preceding_assignment():
    source = """IF A THEN
        Q:=B; T:=Q XOR C;
    ELSIF D THEN
        T:=FALSE; Q:=NOT T;
    ELSE
        Q:=NOT Q;
    END_IF;"""
    program = parse_boolean_st(source, extended=True)
    xml = export_ladder(source, extended=True)["xml"]
    for frame in product((False, True), repeat=6):
        inputs = dict(zip("ABCDQT", frame))
        a, b, c, d, q, t = frame
        if a:
            q = b
            t = q != c
        elif d:
            t = False
            q = not t
        else:
            q = not q
        result = {"Q": q, "T": t}
        assert evaluate_program(program, inputs) == graph_scan(xml, inputs) == result


@pytest.mark.parametrize("source", ["Q:=A & B;", "Q:=A = B;", "Q:=A <> B;",
                                     "IF A THEN Q:=B; END_IF;", "Q:=A; Q:=B;"])
def test_ordered_profile_does_not_change_default_acceptance(source):
    with pytest.raises(LadderError):
        export_ladder(source)
    assert export_ladder(source, extended=True)["model"]["execution"] == "source-order"


@pytest.mark.parametrize("source", [
    "IF A THEN A:=FALSE; ELSE Q:=TRUE; END_IF;",
    "IF A THEN Q:=TRUE; ELSIF B THEN B:=FALSE; ELSE Q:=FALSE; END_IF;",
    "IF Start THEN Start:=FALSE; L:=FALSE; END_IF;",
    "IF Start THEN Q:=B+1; END_IF;",
    "IF Start THEN ELSE Q:=TRUE; END_IF;",
    "IF Start THEN Q:=TRUE; ELSE END_IF;",
    "IF Start THEN IF B THEN Q:=TRUE; END_IF; END_IF;",
    "IF Start THEN Q:=TRUE; ELSE Q:=FALSE; ELSE Q:=TRUE; END_IF;",
    "VAR_INPUT A:BOOL; END_VAR IF A THEN A:=FALSE; END_IF;",
    "VAR Q:BOOL; END_VAR IF A THEN Q:=TRUE; END_IF;",
    "IF A THEN Q:=TRUE; END_IF",
    "Q := A XOR 0;", "Q := T#20ms;", "Q := F(A);",
    SOURCE.replace("T#20ms", "T#0ms"), SOURCE.replace("T#20ms", "T#1001ms"),
    SOURCE.replace("PRIORITY := 0", "PRIORITY := 1"),
    SOURCE.replace("WITH scan : MAIN", "WITH scan : OTHER"),
    SOURCE.replace("END_RESOURCE", "PROGRAM x WITH scan : MAIN; END_RESOURCE"),
    SOURCE + " PROGRAM SECOND END_PROGRAM",
])
def test_unsafe_or_unsupported_sources_leave_no_artifacts(tmp_path, source):
    path = tmp_path / "main.st"
    path.write_text(source)
    with pytest.raises(LadderError):
        export_files(path, tmp_path / "ld", extended=True)
    assert not (tmp_path / "ld").exists()


def test_order_storage_and_expansion_bounds():
    xml = export_ladder("IF A THEN Q:=TRUE; END_IF;", extended=True)["xml"]
    with pytest.raises(LadderError, match="storage"):
        validate_plcopen_xml(xml.replace('storage="set"', 'storage="invalid"'))
    with pytest.raises(LadderError, match="execution order"):
        validate_plcopen_xml(xml.replace('executionOrderId="3"', 'executionOrderId="2"'))
    with pytest.raises(LadderError, match="expansion"):
        export_ladder("Q := " + " XOR ".join(f"A{i}" for i in range(10)) + ";", extended=True)
    long_chain = "Q := " + " XOR ".join(["A"] * 100) + ";"
    assert evaluate_program(parse_boolean_st(long_chain, extended=True), {"A": True}) == {"Q": False}
    with pytest.raises(LadderError, match="boolean"):
        parse_boolean_st("Q:=A;", extended="false")


@pytest.mark.parametrize("entry", [ladder.main, cli.main])
def test_extended_cli_is_explicit(tmp_path, capsys, entry):
    source = tmp_path / "main.st"
    source.write_text(SOURCE)
    output = tmp_path / "new"
    args = ["export", str(source), "--output-dir", str(output)]
    if entry is cli.main:
        args.insert(0, "ladder")
        args.append("--json")
    assert entry(args) != 0
    capsys.readouterr()
    assert not output.exists()
    assert entry(args + ["--extended"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["extended"] and not report["device_access"] and not report["task_exported"]
    assert report["source_cycle_ms"] == 20
    assert json.loads((output / "ladder.json").read_text())["execution"] == "source-order"


def test_long_tag_layout_stays_inside_svg():
    names = [letter * 64 for letter in "ABC"]
    svg = export_ladder(f"{names[2]} := {names[0]} AND {names[1]};", extended=True)["svg"]
    root = ET.fromstring(svg)
    labels = [int(node.get("x")) for node in root.iter(f"{{{SVG}}}text") if node.text in names]
    assert len(labels) == 3
    assert all(b - a >= 8 * 64 for a, b in zip(labels, labels[1:]))
    assert labels[-1] + 4 * 64 < int(root.get("viewBox").split()[2])
