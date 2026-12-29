"""Offline regression tests for TC6 export shape and optional real schema checks.

The dependency-free checks always run. The official XSD is a local, optional
test input. Tests never fetch it, run generated programs or touch hardware.
"""
import json
from pathlib import Path
import shutil
import subprocess
import sys
from xml.etree import ElementTree as ET

import pytest

from plc_idf.ladder import NS, export_ladder, validate_plcopen_xml

PROJECT = Path(__file__).resolve().parents[3]
SCHEMA = PROJECT / ".plcidf/TC6_XML_V201.xsd"
SOURCE = """PROGRAM Gate
    VAR_INPUT Enable : BOOL; END_VAR
    VAR_OUTPUT Opened : BOOL; END_VAR
    Opened := NOT Enable;
    END_PROGRAM"""


@pytest.mark.parametrize("options", [{}, {"extended": True}, {"typed": True}])
def test_all_export_modes_name_the_single_rail_output_only(options):
    xml = export_ladder(SOURCE, **options)["xml"]
    root = ET.fromstring(xml)
    outputs = root.findall(f".//{{{NS}}}leftPowerRail/{{{NS}}}connectionPointOut")
    assert outputs and all(port.get("formalParameter") == "" for port in outputs)
    for tag in ("contact", "coil"):
        pins = root.findall(f".//{{{NS}}}{tag}/{{{NS}}}connectionPointOut")
        assert pins and all("formalParameter" not in port.attrib for port in pins)
    if not options.get("typed"):
        outputs[0].attrib.pop("formalParameter")
        with pytest.raises(ValueError, match="formalParameter"):
            validate_plcopen_xml(ET.tostring(root, encoding="unicode"))


@pytest.mark.skipif(not SCHEMA.is_file() or not shutil.which("xmllint"),
                    reason="optional official XSD and xmllint, see docs/usage/PLCOPEN_XSD.md")
def test_pinned_official_xsd_and_negative_control(tmp_path):
    check = [sys.executable, PROJECT / "tools/check_plcopen_xsd.py", "--schema", SCHEMA]
    run = subprocess.run(check, capture_output=True, timeout=60, check=True)
    report = json.loads(run.stdout)
    assert {"boolean", "extended", "typed-blocks", "typed-numbers", "structured-flow", "multi-pou",
            "recursive-functions", "var-in-out", "cross-jumps", "vendor-prototypes",
            "recurrence", "recurrence-loops", "inserted-call"} <= set(report["checked"])
    assert report["ok"] and not report["device_access"] and not report["vendor_import_verified"]
    invalid = tmp_path / "missing-port-name.xml"
    xml = export_ladder(SOURCE)["xml"]
    invalid.write_text(xml.replace(' formalParameter=""', ''), encoding="utf-8")
    run = subprocess.run([*check, invalid], capture_output=True, timeout=30)
    assert run.returncode and b"formalParameter" in run.stderr
