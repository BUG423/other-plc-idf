"""Typed IEC reference and static recursive graph exchange, without a device.

Only the finite, nonrecursive fixtures run in the local MatIEC backend.
Recursive graphs are parsed, edited and compared as inert XML and ST.
"""
from copy import deepcopy
import hashlib
import json
from pathlib import Path
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.edit_instructions import TypedEditor
from plc_idf.edit_units import analyze_unit, apply_unit_edit
from plc_idf.ladder import NS
from plc_idf.ladder_import import _project, parse_ld
from plc_idf.plcopen_ld import export_flow
from plc_idf.plcopen_pous import active, owner, recursive_functions, signatures

Q = f"{{{NS}}}"
TASK = """
CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""
MUTABLE = """(* Local 20 ms scan. All INTs are small unitless counters, initially
   zero and non-retained. Update two slots and then double the new total. *)
FUNCTION Advance : INT
VAR_INPUT Delta : INT; END_VAR
VAR_IN_OUT Acc, Seen : INT; END_VAR
Acc := Acc + Delta;
Seen := Seen + 1;
Advance := Acc;
END_FUNCTION
FUNCTION_BLOCK Doubler
VAR_IN_OUT Value : INT; END_VAR
VAR_OUTPUT After : INT; END_VAR
Value := Value * 2;
After := Value;
END_FUNCTION_BLOCK
PROGRAM MAIN
VAR_INPUT Amount : INT; END_VAR
VAR_OUTPUT Total, Running, Visits, Snapshot : INT; END_VAR
VAR Worker : Doubler; Spare : INT; Bit : BOOL; END_VAR
Total := Advance(Amount, Running, Visits);
Worker(Value := Running, After => Snapshot);
END_PROGRAM""" + TASK
SIGNALS = {"inputs": {"Amount": "INT"},
           "outputs": {"Total": "INT", "Running": "INT", "Visits": "INT", "Snapshot": "INT"}}


def test_stateful_call_cannot_mutate_a_constant_instance():
    with pytest.raises(ValueError, match="writable instance"):
        export_flow(MUTABLE.replace("VAR Worker", "VAR CONSTANT Worker"))
    xml = export_flow(MUTABLE)["xml"]
    # Change only the external LD declaration of MAIN's local variables.
    root = ET.fromstring(xml)
    local = root.find(f".//{Q}pou[@name='MAIN']/{Q}interface/{Q}localVars")
    local.set("constant", "true")
    with pytest.raises(ValueError, match="writable instance"):
        parse_ld(ET.tostring(root, encoding="unicode"))


SELF = """FUNCTION Down : INT
VAR_INPUT N : INT; END_VAR
IF N <= 0 THEN Down := 0; ELSE Down := 1 + Down(N - 1); END_IF;
END_FUNCTION
PROGRAM MAIN VAR_INPUT Amount : INT; END_VAR VAR_OUTPUT Total : INT; END_VAR
Total := Down(Amount);
END_PROGRAM""" + TASK
PAIR = """FUNCTION AnyEven : BOOL
VAR_INPUT N : INT; END_VAR
IF N <= 0 THEN AnyEven := TRUE; ELSE AnyEven := AnyOdd(N - 1); END_IF;
END_FUNCTION
FUNCTION AnyOdd : BOOL
VAR_INPUT N : INT; END_VAR
IF N <= 0 THEN AnyOdd := FALSE; ELSE AnyOdd := AnyEven(N - 1); END_IF;
END_FUNCTION
PROGRAM MAIN VAR_INPUT Amount : INT; END_VAR VAR_OUTPUT Total : BOOL; END_VAR
Total := AnyEven(Amount);
END_PROGRAM""" + TASK


def _edit(source, unit="", **options):
    graph = analyze_unit(source, unit)
    instruction = {"op": "port", "network": 0, "call": 0, "port": 1,
                   "source_sha256": graph["source_sha256"], **options}
    return apply_unit_edit(source, instruction, unit)


def test_editable_reference_bindings_and_body_spans():
    graph = analyze_unit(MUTABLE)
    assert [u["id"] for u in graph["units"]] == ["", "@ADVANCE", "WORKER"]
    first, second = graph["networks"]
    ports = first["calls"][0]["ports"]
    assert [p["direction"] for p in ports] == ["arg", "inout", "inout"]
    assert [p["formal"] for p in ports] == ["DELTA", "ACC", "SEEN"]
    assert second["inouts"] == {"VALUE": "RUNNING"}
    assert _edit(MUTABLE, value="Spare") == MUTABLE.replace("Running, Visits);", "Spare, Visits);")
    for bad in ("1", "Bit", "Amount", "Visits", "Total", "Spare + 1", "Missing"):
        with pytest.raises(ValueError):
            _edit(MUTABLE, value=bad)
    assert _edit(MUTABLE, unit="@ADVANCE", op="rhs", value="Acc - Delta") == MUTABLE.replace(
        "Acc + Delta", "Acc - Delta")
    assert _edit(MUTABLE, unit="WORKER", op="rhs", value="Value * 3") == MUTABLE.replace(
        "Value * 2", "Value * 3")
    assert "WORKER.VALUE" not in sum(analyze_unit(MUTABLE, "WORKER")["references"], [])
    assert _edit(MUTABLE, op="pin", network=1, pin="Value", value="Spare") == MUTABLE.replace(
        "Value := Running", "Value := Spare")
    for bad in ("Amount", "Bit", "1", "Running + 1", "Snapshot"):
        with pytest.raises(ValueError):
            _edit(MUTABLE, op="pin", network=1, pin="Value", value=bad)
    model = TypedEditor(MUTABLE)
    model.build()
    assert model.signatures["ADVANCE"]["inouts"] == {"ACC": "INT", "SEEN": "INT"}
    assert model.signatures["DOUBLER"]["inouts"] == {"VALUE": "INT"}


def test_reference_xml_body_and_recovered_call_order():
    source = MUTABLE.replace("Amount, Running, Visits);", "Seen := Visits, Delta := Amount, Acc := Running);")
    data = export_flow(source)
    root = ET.fromstring(data["xml"])
    assert len(root.findall(f".//{Q}inOutVars/{Q}variable")) == 3
    assert len(root.findall(f".//{Q}inOutVariables/{Q}variable")) == 3
    assert len(root.findall(f".//{Q}inOutVariable")) == 3
    result = parse_ld(data["xml"])
    assert result["inputs"] == SIGNALS["inputs"] and result["outputs"] == SIGNALS["outputs"]
    assert result["source"].count("VAR_IN_OUT") == 2
    assert "ADVANCE(AMOUNT, RUNNING, VISITS)" in result["source"]
    assert "VALUE := RUNNING" in result["source"]


def test_nonrecursive_matiec_reference_writes_over_multiple_scans(real_toolchain, tmp_path):
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    frames = [{"Amount": value} for value in (2, -1, 0, 3, -2)]

    def run(code, *, trace):
        path = tmp_path / "main.st"
        path.write_text(code, encoding="utf-8")
        built = backend.build(path, tmp_path / "build", signals=SIGNALS, trace=trace)
        assert built["ok"], built.get("diagnostics", str(built))[-2200:]
        manifest = Path(built["manifest_path"])
        recorded = json.loads(manifest.read_text())["compiler"]["init_guard"]
        generated = (manifest.parent / "generated/POUS.c").read_bytes()
        assert recorded == {"adapters": 1, "pous_sha256": hashlib.sha256(generated).hexdigest()}
        assert b"#ifndef __POUS_INIT_ONLY__\nstatic inline INT __MAIN_ADVANCE1(" in generated
        assert bool(built.get("trace_sites")) == trace
        release = backend.deploy(built["manifest_path"], execute=True)
        replay = backend.replay(release["manifest_path"], frames)
        assert replay["ok"], replay
        return [s["values"] for s in replay["samples"]]

    original = run(MUTABLE, trace=False)
    imported = run(parse_ld(export_flow(MUTABLE)["xml"])["source"], trace=True)
    assert imported == original
    assert [row["Visits"] for row in imported] == [1, 2, 3, 4, 5]
    assert [row["Total"] for row in imported] == [2, 3, 6, 15, 28]
    assert all(row["Snapshot"] == row["Running"] == 2 * row["Total"] for row in imported)


@pytest.mark.parametrize("source, names, unit, target", [
    (SELF, ["DOWN"], "@DOWN", "Down"),
    (PAIR, ["ANYEVEN", "ANYODD"], "@ANYEVEN", "AnyOdd"),
    (PAIR, ["ANYEVEN", "ANYODD"], "@ANYODD", "AnyEven"),
])
def test_recursive_calls_are_static_typed_and_editable(source, names, unit, target):
    data = export_flow(source)
    assert data["model"]["recursive_functions"] == names
    assert recursive_functions(_project(data["xml"])[0]) == names
    parsed = parse_ld(data["xml"])
    assert parsed["recursive_functions"] == names
    restored = parsed["source"]
    assert export_flow(restored)["model"]["recursive_functions"] == names
    call = analyze_unit(source, unit)["networks"][1]["calls"][0]
    assert call["name"] == target and call["kind"] == "function"
    assert call["ports"][0]["formal"] == "N" and call["ports"][0]["type"] == "INT"
    edited = _edit(source, unit, network=1, port=0, value="N - 2")
    assert edited == source.replace(target + "(N - 1)", target + "(N - 2)")
    with pytest.raises(ValueError):
        _edit(source, unit, network=1, port=0, value="TRUE")
    assert not active() and owner() is None and not signatures()


def test_advanced_declarations_and_recursive_graphs_against_optional_xsd(repo_root, tmp_path):
    if not (repo_root / ".plcidf/TC6_XML_V201.xsd").is_file() or not shutil.which("xmllint"):
        pytest.skip("requires local official TC6 XSD and xmllint")
    files = []
    for idx, source in enumerate((MUTABLE, SELF, PAIR)):
        path = tmp_path / f"typed-{idx}.xml"
        path.write_text(export_flow(source)["xml"], encoding="utf-8")
        files.append(path)
    result = subprocess.run([sys.executable, repo_root / "tools/check_plcopen_xsd.py", *files],
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0, result.stderr


@pytest.mark.parametrize("original,changed", [
    ("Amount, Running, Visits);", "Amount, Running, Running);"),
    ("Amount, Running, Visits);", "Amount, Amount, Visits);"),
    ("Amount, Running, Visits);", "Amount, Bit, Visits);"),
    ("Amount, Running, Visits);", "Amount, 1, Visits);"),
    ("Amount, Running, Visits);", "Amount, Running + 1, Visits);"),
    ("Amount, Running, Visits);", "Amount, Running);"),
    ("Total := Advance", "Running := Advance"),
    ("Total := Advance", "Total := 1 + Advance"),
    ("Value := Running", "Value := Amount"),
    ("Value := Running", "Value := Bit"),
    ("Value := Running", "Value := 1"),
    ("Value := Running", "Value := Running + 1"),
    ("Value := Running, ", ""),
    ("After => Snapshot", "After => Running"),
    ("Value : INT;", "Value : INT := 3;"),
    ("Value : INT;", "Value : ARRAY[1..2] OF INT;"),
    ("VAR_IN_OUT Value", "VAR_IN_OUT RETAIN Value"),
    ("VAR_INPUT Amount", "VAR_IN_OUT Amount"),
])
def test_unbound_or_ambiguous_references_stop_conversion(original, changed):
    assert original in MUTABLE
    with pytest.raises(ValueError):
        export_flow(MUTABLE.replace(original, changed, 1))
    assert not active() and owner() is None and not signatures()


@pytest.mark.parametrize("fault", [
    "same-wire", "different-wires-alias", "extra-input", "read-only", "wrong-type", "inverted",
    "unknown-pin", "mixed-direction", "wire-to-normal-pin", "duplicate-pin", "modified-pin", "missing-port",
    "aliased-result", "aliased-fb-output", "extra-output", "wrong-output-pin", "unknown-output",
    "wire-is-expression", "wire-is-literal", "missing-wire", "initializer", "main-mutant",
    "missing-reference-output",
])
def test_reference_xml_requires_matching_unique_writable_connections(fault):
    doc = ET.fromstring(export_flow(MUTABLE)["xml"])
    units = doc.findall(f".//{Q}pou")
    ld = units[-1].find(f"{Q}body/{Q}LD")
    refs = ld.findall(Q + "inOutVariable")
    block = ld.find(Q + "block")
    ports = block.find(Q + "inOutVariables")
    first, last = ports
    links = [port.find(f"{Q}connectionPointIn/{Q}connection") for port in ports]
    dest = ld.findall(Q + "outVariable")
    if fault == "same-wire":
        links[1].set("refLocalId", links[0].get("refLocalId"))
    elif fault == "different-wires-alias":
        refs[1].find(Q + "expression").text = "running"
    elif fault == "extra-input":
        first.find(Q + "connectionPointIn").append(deepcopy(links[1]))
    elif fault == "read-only":
        refs[0].find(Q + "expression").text = "AMOUNT"
    elif fault == "wrong-type":
        refs[0].find(Q + "expression").text = "BIT"
    elif fault == "inverted":
        refs[0].set("negated", "true")
    elif fault == "unknown-pin":
        first.set("formalParameter", "UNKNOWN")
    elif fault == "mixed-direction":
        first.set("formalParameter", "DELTA")
    elif fault == "wire-to-normal-pin":
        source = block.find(f"{Q}inputVariables/{Q}variable/{Q}connectionPointIn/{Q}connection")
        source.set("refLocalId", refs[0].get("localId"))
    elif fault == "duplicate-pin":
        last.set("formalParameter", first.get("formalParameter"))
    elif fault == "modified-pin":
        first.set("negated", "true")
    elif fault == "missing-port":
        ports.remove(last)
    elif fault == "aliased-result":
        dest[0].find(Q + "expression").text = "VISITS"
    elif fault == "aliased-fb-output":
        dest[1].find(Q + "expression").text = "RUNNING"
    elif fault == "extra-output":
        first.append(deepcopy(first.find(Q + "connectionPointOut")))
    elif fault == "wrong-output-pin":
        dest[0].find(f"{Q}connectionPointIn/{Q}connection").set("formalParameter", "ACC")
    elif fault == "unknown-output":
        dest[1].find(f"{Q}connectionPointIn/{Q}connection").set("formalParameter", "VALUE")
    elif fault == "wire-is-expression":
        refs[0].find(Q + "expression").text = "RUNNING + 1"
    elif fault == "wire-is-literal":
        refs[0].find(Q + "expression").text = "1"
    elif fault == "missing-wire":
        first.remove(first.find(Q + "connectionPointIn"))
    elif fault == "missing-reference-output":
        refs[0].remove(refs[0].find(Q + "connectionPointOut"))
    elif fault == "initializer":
        variable = units[0].find(f"{Q}interface/{Q}inOutVars/{Q}variable")
        ET.SubElement(ET.SubElement(variable, Q + "initialValue"), Q + "simpleValue", value="1")
    elif fault == "main-mutant":
        units[-1].find(f"{Q}interface/{Q}inputVars").tag = Q + "inOutVars"
    else:
        raise AssertionError(fault)
    with pytest.raises(ValueError):
        parse_ld(ET.tostring(doc, encoding="unicode"))
    assert not active() and owner() is None and not signatures()


@pytest.mark.parametrize("source", [
    SELF.replace("Down := 0;", "Down := Down(N);"),
    SELF.replace("N - 1", "FALSE"),
    SELF.replace("N - 1", "N, N"),
    SELF.replace("ELSE Down := 1 + Down(N - 1); END_IF;", "END_IF; Down := Down(N);"),
    PAIR.replace("AnyEven(N - 1)", "FALSE"),
    PAIR.replace("AnyOdd := FALSE", "AnyOdd := AnyEven(N)"),
])
def test_invalid_recursive_or_prototype_graphs_are_rejected(source):
    with pytest.raises(ValueError):
        export_flow(source)
    assert not active() and owner() is None and not signatures()


def test_direct_boolean_slot_cannot_be_replaced_with_a_powered_contact():
    source = """FUNCTION_BLOCK Flip
        VAR_IN_OUT Slot : BOOL; END_VAR
        Slot := NOT Slot;
        END_FUNCTION_BLOCK
        PROGRAM MAIN VAR_INPUT Enable : BOOL; END_VAR VAR_OUTPUT Lamp : BOOL; END_VAR
        VAR Worker : Flip; END_VAR
        Lamp := Enable;
        Worker(Slot := Lamp);
        END_PROGRAM"""
    doc = ET.fromstring(export_flow(source)["xml"])
    main = doc.findall(f".//{Q}pou")[-1].find(f"{Q}body/{Q}LD")
    slot = main.find(Q + "inOutVariable")
    assert slot.findtext(Q + "expression") == "LAMP"
    # An ordinary direct variable is also an unambiguous writable reference.
    slot.tag = Q + "inVariable"
    assert "SLOT := LAMP" in parse_ld(ET.tostring(doc, encoding="unicode"))["source"]
    # A contact returns the result of an electrical path, never its address.
    slot.tag = Q + "contact"
    slot.find(Q + "expression").tag = Q + "variable"
    slot.insert(1, deepcopy(main.find(f"{Q}contact/{Q}connectionPointIn")))
    with pytest.raises(ValueError):
        parse_ld(ET.tostring(doc, encoding="unicode"))


def test_scalar_subfields_may_bind_but_runtime_addresses_cannot():
    source = "TYPE Holder : STRUCT One : INT; END_STRUCT; END_TYPE\n" + MUTABLE.replace(
        "Spare : INT;", "Spare : INT; Cells : ARRAY[1..2] OF INT; Box : Holder;")
    fixed = source.replace("Amount, Running, Visits);", "Amount, Cells[1], Box.One);")
    reloaded = parse_ld(export_flow(fixed)["xml"])["source"]
    assert "ADVANCE(AMOUNT, CELLS[1], BOX.ONE)" in reloaded
    for expression in ("Cells[Amount]", "Cells[0]", "Box", "Box.NoSuchField"):
        with pytest.raises(ValueError):
            export_flow(fixed.replace("Cells[1]", expression))


def test_recursive_group_is_rechecked_after_xml_edits():
    root = ET.fromstring(export_flow(SELF)["xml"])
    ld = root.find(f".//{Q}pou/{Q}body/{Q}LD")
    # An ordinary number changed to a call inside a TC6 expression leaf
    # must not bypass the independent result-path check.
    target = next(n for n in ld.findall(f"{Q}inVariable/{Q}expression") if n.text == "0")
    target.text = "DOWN(N)"
    with pytest.raises(ValueError, match="non-recursive"):
        parse_ld(ET.tostring(root, encoding="unicode"))
    assert not active() and owner() is None and not signatures()
