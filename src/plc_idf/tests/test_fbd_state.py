"""Ordered feedback, external pin catalogs and stateful LD/FBD exchange.

Only MatIEC memory scans are executed. The mock vendor types have no library.
"""
from xml.etree import ElementTree as ET

import pytest

from plc_idf.fbd_flow import from_ld, import_graph
from plc_idf.plcopen_ld import export_plcopen
from .test_ladder_import import BLOCK_XML, EXTERNAL, _input, _real_replay, _xml
from .test_plcopen_vendor import SOURCE, LATCH, SCALE, SEND, _catalog, vendor_scope
from .test_scan_trace import CONFIG


TIMER = """PROGRAM MAIN
VAR_INPUT Enable : BOOL; END_VAR
VAR_OUTPUT Pulse : BOOL; END_VAR
VAR Timer : TON; END_VAR
Timer(IN := Enable AND NOT Timer.Q, PT := T#40ms, Q => Pulse);
""" + CONFIG


def test_implicit_feedback(real_toolchain, tmp_path):
    xml = from_ld(export_plcopen(TIMER)["xml"])
    assert "<expression>TIMER.Q" not in xml
    doc = ET.fromstring(xml)
    timer = doc.find(".//{*}block[@instanceName='TIMER']")
    wire = doc.find(".//{*}block[@typeName='NOT']//{*}connection")
    assert wire.get("refLocalId") == timer.get("localId") and wire.get("formalParameter") == "Q"
    restored = import_graph(xml)["source"]
    assert "NOT (TIMER.Q)" in restored
    signals = {"inputs":{"Enable":"BOOL"}, "outputs":{"Pulse":"BOOL"}}
    frames = [{"Enable":v} for v in [True]*9+[False,True,True,False,True,True,True]]
    for p in ("before","after"):
        (tmp_path/p).mkdir()
    a,b = ( _real_replay(real_toolchain, tmp_path/p, s, signals, frames)
            for p,s in (("before", TIMER),("after", restored)) )
    assert a == b and len({v["Pulse"] for v in a}) == 2
    wire.set("formalParameter", "IN")
    with pytest.raises(ValueError):
        import_graph(ET.tostring(doc, encoding="unicode"))


def test_does_not_create_implicit_delay_for_combinational_cycle():
    graph = ET.fromstring(from_ld(export_plcopen(TIMER)["xml"]))
    inv = graph.find(".//{*}block[@typeName='NOT']")
    wire = inv.find(".//{*}connection")
    wire.set("refLocalId",inv.get("localId"))
    wire.set("formalParameter","OUT")
    with pytest.raises(ValueError):
        import_graph(ET.tostring(graph,encoding="unicode"))


def test_ordered_instances_can_share_current_and_previous_values():
    source = """PROGRAM MAIN VAR A,B: R_TRIG; X,Y: BOOL; END_VAR
    A(CLK:=B.Q,Q=>X); B(CLK:=A.Q,Q=>Y); """ + CONFIG
    doc = ET.fromstring(from_ld(export_plcopen(source)["xml"]))
    graph = doc.find(".//{*}FBD")
    blocks = graph.findall("{*}block")
    for dest, origin in (blocks,blocks[::-1]):
        link = dest.find(".//{*}connection")
        old = graph.find("{*}inVariable[@localId='"+link.get("refLocalId")+"']")
        graph.remove(old)
        link.set("refLocalId",origin.get("localId"))
        link.set("formalParameter","Q")
    restored = import_graph(ET.tostring(doc,encoding="unicode"))["source"]
    assert restored.index("A(CLK := B.Q") < restored.index("B(CLK := A.Q")
    for node in graph:
        node.attrib.pop("executionOrderId",None)
    with pytest.raises(ValueError):
        import_graph(ET.tostring(doc,encoding="unicode"))


def test_storage_edges_and_parallel():
    for kind in ("reset","set"):
        xml = _xml(f'<leftPowerRail localId="1"/><contact localId="2" edge="falling">{_input(1)}'
                   f'<variable>Go</variable></contact><coil localId="3" storage="{kind}">'
                   f'{_input(2)}<variable>Run</variable></coil>')
        graph = from_ld(xml)
        assert '<FBD' in graph and f'storage="{kind}"' in graph and 'edge="falling"' in graph
        assert import_graph(graph)["source"] == import_graph(xml)["source"]
    assert import_graph(from_ld(BLOCK_XML))["source"] == import_graph(BLOCK_XML)["source"]
    parallel = from_ld(EXTERNAL)
    assert '<FBD' in parallel and '<LD' not in parallel
    assert 'GO OR RUN' in import_graph(parallel)["source"]


def test_catalog_feedback_status_and_changed_pin_order():
    status = {"name":"Drive.Status","kind":"procedure","inputs":{},"outputs":{"Ok":"BOOL"}}
    source = SOURCE.replace('SetBit := Run', 'SetBit := NOT Gate.Done').replace(
        'END_PROGRAM','Drive.Status(Ok => Ready); END_PROGRAM')
    with vendor_scope(_catalog(LATCH, SCALE, SEND, status)):
        xml = export_plcopen(source)["xml"]
        fbd = from_ld(xml)
        st = import_graph(fbd)["source"]
        assert 'GATE(SETBIT := NOT (GATE.DONE)' in st and 'DRIVE.STATUS(OK => READY)' in st
        assert 'COUNT := Y' in st and 'ACK => CONFIRMED' in st
        assert import_graph(from_ld(export_plcopen(st)["xml"]))["source"] == st
    with vendor_scope(_catalog(LATCH,dict(SCALE,input_order=["Gain","X"]),SEND,status)):
        for content in (xml,fbd):
            with pytest.raises(ValueError,match="catalog mismatch"):
                import_graph(content)
