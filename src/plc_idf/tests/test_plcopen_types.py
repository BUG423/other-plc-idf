"""Check TC6 type and declaration conversion without any vendor runtime.

Declarations are independent test inputs. When installed, the pinned
MatIEC compiler runs a local periodic program built from the reloaded
header. There are no device bindings and no network requests.
"""
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.backends.watch import WATCH_TYPES
from plc_idf.ladder import NS
from plc_idf.ladder_import import _project
from plc_idf.plcopen_types import read_types, write_types
from plc_idf.typed_ladder import _Drawing


SOURCE = """(* Mock 20 ms program. All item counts are local to this process. *)
TYPE
    Tray : ARRAY[-1..1] OF INT;
    Batch : STRUCT
        Ready : BOOL := TRUE;
        Count : INT := 12;
        Samples : Tray;
    END_STRUCT;
END_TYPE
PROGRAM Pack
VAR_INPUT Enable : BOOL := FALSE; END_VAR
VAR_OUTPUT Total : INT := 0; END_VAR
VAR RETAIN
    Starts : UINT := 2;
END_VAR
VAR NON_RETAIN
    Current : Batch;
    Matrix : ARRAY[1..2, -1..1] OF INT;
END_VAR
VAR CONSTANT Bias : INT := -3; END_VAR
VAR
    CopyA, CopyB : INT := 1;
    Pulse : R_TRIG;
    WaitTimer : TON;
    Duration : TIME := T#0.04s;
END_VAR
Total := Current.Count + Bias;
END_PROGRAM"""
TASK = """CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""


def _convert(source, signals=None):
    drawing = _Drawing("MAIN")
    original, header = write_types(source, drawing, signals)
    xml, _ = drawing.finish({}, ("Config0", "Res0", "scan", "instance0", 20, 0))
    root, pou, _ = _project(xml)
    restored, fields, mappings = read_types(root, pou, "MAIN")
    assert restored == header and not mappings
    return original, xml, header, fields


def test_named_types_qualifiers_and_grouped_initial_values():
    name, xml, header, fields = _convert(SOURCE)
    assert name == "Pack" and "PROGRAM MAIN" in header and "Total :=" not in header
    assert "VAR RETAIN" in header and "VAR NON_RETAIN" in header and "VAR CONSTANT" in header
    assert "Ready : BOOL := TRUE;" in header and "Count : INT := 12;" in header
    assert fields["CURRENT"].kind == "Batch"
    assert fields["MATRIX"].kind == "ARRAY[1..2, -1..1] OF INT"
    assert fields["BIAS"].initial == "-3" and fields["DURATION"].initial == "T#40ms"
    assert fields["COPYA"].initial == fields["COPYB"].initial == "1"
    assert fields["PULSE"].kind == "R_TRIG" and fields["WAITTIMER"].kind == "TON"
    root = ET.fromstring(xml)
    assert len(root.findall(f".//{{{NS}}}dimension")) == 3
    assert root.find(f".//{{{NS}}}struct") is not None
    assert "addData" not in xml and "END_VAR" not in xml


def test_new_type_xml_matches_optional_pinned_schema(repo_root, tmp_path):
    schema = repo_root / ".plcidf/TC6_XML_V201.xsd"
    if not schema.is_file() or not shutil.which("xmllint"):
        pytest.skip("requires optional local TC6 XSD and xmllint")
    _, xml, _, _ = _convert(SOURCE)
    path = tmp_path / "types.xml"
    path.write_text(xml, encoding="utf-8")
    compiled = subprocess.run([sys.executable, repo_root / "tools/check_plcopen_xsd.py", path],
                              capture_output=True, text=True, timeout=30)
    assert compiled.returncode == 0, compiled.stderr


def _all_scalars():
    literals = {"BOOL": "TRUE", "SINT": "-128", "INT": "-2", "DINT": "-70000", "USINT": "255",
                "UINT": "65535", "UDINT": "4294967295", "BYTE": "16#A5", "WORD": "16#FF00",
                "DWORD": "16#0FFF_FFFF", "REAL": "2.5", "LREAL": "1.25E-5", "TIME": "T#2s"}
    assert set(literals) == WATCH_TYPES
    return "\n".join(f"Value{kind} : {kind} := {value};" for kind, value in literals.items())


def test_real_matiec_roundtrip_preserves_struct_and_scalar_initial_values(real_toolchain, tmp_path):
    source = SOURCE.replace("CopyA,", _all_scalars() + "\n    CopyA,")
    _, _, header, fields = _convert(source)
    assert WATCH_TYPES <= {v.kind for v in fields.values()}
    # Rebuild the example task independently of the type codec. Verify a
    # struct field default, named array, 2D array and one FB across scans.
    code = header + """
    Pulse(CLK := Enable);
    IF Pulse.Q THEN
        Current.Samples[-1] := Current.Samples[-1] + CopyB;
    END_IF;
    Matrix[1,-1] := Current.Samples[-1] + Current.Count + Bias;
    Total := Matrix[1,-1];
    END_PROGRAM
    """ + TASK
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    path = tmp_path / "main.st"
    path.write_text(code, encoding="utf-8")
    built = backend.build(path, tmp_path / "build", signals={"inputs": {"Enable": "BOOL"},
                                                             "outputs": {"Total": "INT"}})
    assert built["ok"], built.get("diagnostics", str(built))[:1200]
    release = backend.deploy(built["manifest_path"], execute=True)
    replay = backend.replay(release["manifest_path"], [{"Enable": x} for x in (False, True, True, False, True)])
    assert replay["ok"], replay
    assert [s["values"]["Total"] for s in replay["samples"]] == [9, 10, 10, 10, 11]


def test_logical_signal_mapping_and_address_alias_rules():
    source = "PROGRAM Demo VAR InA, InB, OutA : BOOL := FALSE; END_VAR OutA := InA; END_PROGRAM"
    _, xml, header, _ = _convert(source, {"inputs": {"INA": "BOOL"}, "outputs": {"OutA": "BOOL"}})
    assert "VAR_INPUT\n    InA" in header and "VAR_OUTPUT\n    OutA" in header and "VAR\n    InB" in header
    raw = xml.replace('name="InA"', 'name="InA" address="%IX1.1"')
    root, pou, _ = _project(raw)
    with pytest.raises(ValueError, match="map-io"):
        read_types(root, pou, "MAIN")
    assert read_types(root, pou, "MAIN", map_io=True)[2] == {"InA": "%IX1.1"}
    other, child, _ = _project(raw.replace('name="InB"', 'name="InB" address="%I01.1"'))
    with pytest.raises(ValueError, match="aliased"):
        read_types(other, child, "MAIN", map_io=True)


@pytest.mark.parametrize("before,after", [
    ("UINT := 2", "UINT := -1"), ("UINT := 2", "UINT := 65536"),
    ("UINT := 2", "REAL := 1E900"), ("UINT := 2", "LREAL := 1E-999"),
    ("UINT := 2", "BOOL := 4"), ("UINT := 2", "BYTE := 16#100"),
    ("UINT := 2", "UINT := 1 + 1"), ("UINT := 2", "DWORD := 2#2"),
    ("UINT := 2", "STRING := 'no'"), ("TRUE;", "TRUE; Ready : BOOL;"),
    ("CopyA, CopyB", "CopyA, copya"), ("VAR NON_RETAIN", "VAR PERSISTENT"),
    ("Current : Batch", "Current : Missing"), ("Tray : ARRAY", "Batch : ARRAY"),
    ("-1..1", "4..1"), ("-1..1", "1..1000000"),
    ("CopyA, CopyB : INT := 1", "CopyA : ARRAY[1..2] OF INT := [1,2]"),
    ("Pulse : R_TRIG", "Pulse : R_TRIG := 2"),
    ("VAR RETAIN", "VAR_INPUT RETAIN CONSTANT"),
    ("END_PROGRAM", "END_PROGRAM PROGRAM Other END_PROGRAM"),
])
def test_invalid_declarations_fail_without_partially_mutating_the_drawing(before, after):
    graph = _Drawing("MAIN")
    assert before in SOURCE
    previous = ET.tostring(graph.root)
    with pytest.raises(ValueError):
        write_types(SOURCE.replace(before, after), graph)
    assert ET.tostring(graph.root) == previous


@pytest.mark.parametrize("before,after", [
    ('retain="true"', 'retain="true" nonretain="true"'),
    ('retain="true"', 'persistent="true"'),
    ('retain="true"', 'retain="unknown"'),
    ('value="12"', 'value="12; END_VAR"'),
    ('name="Ready"', 'name="Ready;bad"'),
    ('lower="-1"', 'lower="1 OR TRUE"'),
    ('<simpleValue value="12" />', '<arrayValue/>'),
    ('name="Current"', 'name="Current" volatile="true"'),
    ('<derived name="Batch"', '<derived name="Missing"'),
])
def test_unsupported_xml_qualifiers_and_embedded_code_are_rejected(before, after):
    _, xml, _, _ = _convert(SOURCE)
    assert before in xml
    root, pou, _ = _project(xml.replace(before, after, 1))
    with pytest.raises(ValueError):
        read_types(root, pou, "MAIN")
