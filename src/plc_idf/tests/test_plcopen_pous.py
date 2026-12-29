"""Independent multi-POU TC6 checks against real MatIEC and optional official XSD.

Test sources belong to the public local editor suite. Execution is limited to
a new memory-only runtime. No production data, controller or network is used.
"""
import hashlib
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend
from plc_idf.ladder import NS
from plc_idf.ladder_import import parse_ld
from plc_idf.plcopen_ld import export_flow, export_plcopen
from plc_idf.plcopen_pous import active, signature, signatures
from plc_idf.tests.test_edit_instructions import SOURCE
from plc_idf.tests.test_scan_trace import COMPOSITES

Q = f"{{{NS}}}"
SIGNALS = {"inputs": {"Amount": "INT"},
           "outputs": {"Total": "INT", "ChildTotal": "INT", "Flag": "BOOL"}}
NESTED = {"inputs": {"GO": "BOOL"}, "outputs": {"MOTOR": "BOOL"}}


def test_ordered_pous_have_standard_declarations_and_independent_ld_graphs():
    data = export_plcopen(SOURCE, signals=SIGNALS)
    xml, model = data["xml"], data["model"]
    root = ET.fromstring(xml)
    units = root.findall(f"{Q}types/{Q}pous/{Q}pou")
    assert [u.get("pouType") for u in units] == ["function", "function", "functionBlock", "program"]
    assert [u.get("name") for u in units] == ["TwicePlus", "TriplePlus", "Worker", "MAIN"]
    for unit in units:
        assert unit.find(f"{Q}body/{Q}LD/{Q}label") is not None
        assert unit.find(f"{Q}body/{Q}ST") is None
    for unit in units[:2]:
        assert unit.find(f"{Q}interface/{Q}returnType/{Q}INT") is not None
        assert unit.find(f"{Q}interface/{Q}outputVars") is None
    assert "addData" not in xml and "LDPOU" not in xml and "LDPOU" not in data["svg"]
    assert not root.findall(f".//{Q}ST") and len(ET.fromstring(data["svg"])) == len(units)
    assert model["source_sha256"] == hashlib.sha256(SOURCE.encode()).hexdigest()
    parsed = parse_ld(xml)
    assert model["reimport_sha256"] == hashlib.sha256(parsed["source"].encode()).hexdigest()
    assert parsed["inputs"] == SIGNALS["inputs"] and parsed["outputs"] == SIGNALS["outputs"]
    assert "FUNCTION TwicePlus : INT" in parsed["source"]
    assert "FUNCTION_BLOCK Worker" in parsed["source"] and "LDPOU" not in parsed["source"]
    assert not active() and not signatures() and signature("TwicePlus") is None


@pytest.mark.parametrize("source,signals,frames", [
    (SOURCE, SIGNALS, [{"Amount": i} for i in (-2, 0, 2, 3, 4, 1)]),
    (COMPOSITES, NESTED, [{"GO": i} for i in (False, True, True, False, True, False)]),
])
def test_real_matiec_multi_pou_matches_original_across_scans(source, signals, frames, real_toolchain, tmp_path):
    exported = export_flow(source, signals=signals)
    result = parse_ld(exported["xml"])
    assert result["cycle_ms"] == 20 and not result["task_defaulted"]
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")

    def run(code):
        path = tmp_path / "main.st"
        path.write_text(code, encoding="utf-8")
        built = backend.build(path, tmp_path / "build", signals=signals)
        assert built["ok"], built.get("diagnostics", str(built))[:1600]
        release = backend.deploy(built["manifest_path"], execute=True)
        replay = backend.replay(release["manifest_path"], frames)
        assert replay["ok"], replay
        return [s["values"] for s in replay["samples"]]

    original = run(source)
    imported = run(result["source"])
    assert original == imported
    if source == SOURCE:
        assert [row["Flag"] for row in imported] == [False, False, False, True, True, False]
        assert all(row["Total"] == row["ChildTotal"] == row["Amount"]*2+1 for row in imported)
    else:
        assert [row["MOTOR"] for row in imported] == [False, True, False, False, True, False]


def test_multiple_project_pous_validate_against_official_xsd_when_available(repo_root, tmp_path):
    if not (repo_root / ".plcidf/TC6_XML_V201.xsd").is_file() or not shutil.which("xmllint"):
        pytest.skip("optional XSD check requires local official schema and xmllint")
    files = []
    for i, source in enumerate((SOURCE, COMPOSITES)):
        path = tmp_path / f"pou{i}.xml"
        path.write_text(export_flow(source)["xml"], encoding="utf-8")
        files.append(path)
    run = subprocess.run([sys.executable, repo_root / "tools/check_plcopen_xsd.py", *files],
                         capture_output=True, text=True, timeout=30)
    assert run.returncode == 0, run.stderr


@pytest.mark.parametrize("before, after", [
    ("FUNCTION TwicePlus : INT", "FUNCTION TwicePlus : STRING"),
    ("FUNCTION TriplePlus : INT", "FUNCTION TwicePlus : INT"),
    ("FUNCTION TwicePlus : INT", "FUNCTION ADD : INT"),
    ("X * 2 + Offset;", "TwicePlus(X, Offset);"),
    ("X * 2 + Offset;", "TriplePlus(X, Offset);"),
    ("VAR_INPUT X : INT", "VAR_IN_OUT X : INT"),
    ("TwicePlus(Amount, 1)", "TwicePlus(Amount, TRUE)"),
    ("TwicePlus(Amount, 1)", "TwicePlus(Amount)"),
    ("First, Second : Worker", "First, Second : UnknownBlock"),
    ("First(Amount := Amount", "First(Missing := Amount"),
    ("Total => ChildTotal", "Total => Flag"),
])
def test_invalid_helper_signatures_and_recursion_do_not_leak(before, after):
    assert before in SOURCE
    with pytest.raises(ValueError):
        export_flow(SOURCE.replace(before, after, 1))
    assert not active() and not signatures()


@pytest.mark.parametrize("before, after", [
    ('name="TriplePlus" pouType="function"', 'name="TwicePlus" pouType="function"'),
    ('name="TwicePlus" pouType="function"', 'name="TwicePlus" pouType="functionBlock"'),
    ('name="Worker" pouType="functionBlock"', 'name="MAIN" pouType="functionBlock"'),
    ('<returnType>', '<returnType><BOOL />'),
    ('<returnType>', '<returnType><STRING />'),
    ('<returnType>', '<returnType>ignored'),
    ('<inputVars>', '<inputVars retain="true">'),
    ('<LD>', '<ST>Unsafe();</ST><LD>'),
    ('name="Offset"', 'name="Offset" address="%I0.0"'),
    ('typeName="TWICEPLUS"', 'typeName="UNDECLARED"'),
])
def test_unsupported_xml_helpers_cannot_hide_logic_or_corrupt_signatures(before, after):
    xml = export_flow(SOURCE)["xml"]
    assert before in xml
    with pytest.raises(ValueError):
        parse_ld(xml.replace(before, after, 1), map_io=True)
    assert not active() and not signatures()
