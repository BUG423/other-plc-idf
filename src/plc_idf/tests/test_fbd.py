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


@pytest.mark.parametrize("name", ["analog_hysteresis", "bindings", "boolean_ladder",
                                  "counter", "motor", "structured"])
def test_checked_graph_examples(repo_root, name):
    from plc_idf.fbd_flow import from_ld, import_graph
    from plc_idf.plcopen_ld import export_plcopen
    source = (repo_root / "examples/open_linux" / name / "main.st").read_text()
    ld = export_plcopen(source)["xml"]
    graph = from_ld(ld)
    assert "<FBD" in graph and "<LD" not in graph
    assert import_graph(graph)["source"] == import_graph(ld)["source"]
    with pytest.raises(ValueError):
        import_graph(graph.replace('refLocalId="', 'refLocalId="99999', 1))


def test_fbd_edit_and_invalid_draft(tmp_path):
    from plc_idf.editor import Document
    from plc_idf.open_project import create_open_project
    root = tmp_path/"structured"
    doc = Document(root, create_open_project(root, template="structured").manifest)
    draft = doc.read()
    graph = doc.dispatch({"action":"export_ld", "source":draft["source"]})["fbd"]
    edited = graph.replace(">3000</expression>", ">2998</expression>", 1)
    st = doc.dispatch({"action":"import", "xml":edited})["source"]
    assert "2998" in st
    pair = doc.dispatch({"action":"export_ld", "source":st})
    assert all(">2998</expression>" in pair[key] for key in ("xml","fbd"))
    with pytest.raises(ValueError):
        doc.dispatch({"action":"import", "xml":edited.replace("</FBD>", "")})
    assert doc.read() == draft


def test_fbd_scan_equivalence(tmp_path, real_toolchain):
    from plc_idf.editor import Document
    from plc_idf.open_project import create_open_project
    from plc_idf.backends.open_linux import OpenLinuxBackend
    root = tmp_path/"structured"
    doc = Document(root, create_open_project(root, template="structured").manifest,
                   OpenLinuxBackend(real_toolchain, tmp_path/"runtime"))
    result = doc.dispatch({"action":"compare", "format":"fbd", "roundtrip":True, **doc.read()})
    assert result["scans"] > 0 and result["differences"] == 0 and result["format"] == "fbd"
