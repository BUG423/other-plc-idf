"""Compare PLCopen FBD connections with the Boolean LD example truth table."""
from itertools import product
from xml.etree import ElementTree as ET

import pytest
from plc_idf.fbd import export_fbd
from plc_idf.ladder import NS


def test_boolean_graph():
    xml = export_fbd("PROGRAM Demo Run := A AND (B OR NOT C); END_PROGRAM")
    graph = ET.fromstring(xml).find(f".//{{{NS}}}FBD")
    for a, b, c in product((False, True), repeat=3):
        values = {}
        for node in graph:
            inputs = [values[p.get("refLocalId")] for p in node.iter(f"{{{NS}}}connection")]
            op = node.get("typeName")
            name = node.findtext(f"{{{NS}}}expression")
            if name == "Run":
                assert inputs == [a and (b or not c)]
            else:
                values[node.get("localId")] = ({"A": a, "B": b, "C": c}[name] if name else
                    {"AND": all, "OR": any, "NOT": lambda x: not x[0]}[op](inputs))
        assert name == "Run"


def test_no_feedback():
    with pytest.raises(ValueError):
        export_fbd("PROGRAM Demo Run := Run OR A; END_PROGRAM")
