"""Offline PLCopen FBD export for the stateless Boolean ST subset of ladder.

Uses the same parsed expressions and declarations as LD. Never reads hardware.
No feedback, function instances, structured flow or vendor import is assumed.
"""
import argparse
from pathlib import Path
from xml.etree import ElementTree as ET

from .ladder import NS, _node, _position, parse_boolean_st, to_plcopen_xml


def export_fbd(source: str) -> str:
    """Return TC6 2.01 XML for ST text or raise ValueError before any file I/O."""
    program = parse_boolean_st(source)
    project = ET.fromstring(to_plcopen_xml(program))
    project.find(f"{{{NS}}}fileHeader").set("productName", "PLC-IDF Boolean FBD")
    body = project.find(f".//{{{NS}}}body")
    body.clear()
    graph = _node(body, "FBD")
    row = 0

    def place(kind, x, y, **attrs):
        element = _node(graph, kind, localId=len(graph)+1, **attrs)
        _position(element, x, y)
        return element

    def wire(pin, source_node, offset=0):
        point = _node(pin, "connectionPointIn")
        _position(point, 0, offset, relative=True)
        attrs = {"refLocalId": source_node.get("localId")}
        if source_node.tag == f"{{{NS}}}block":
            attrs["formalParameter"] = "OUT"
        _node(point, "connection", **attrs)

    def emit(expr):
        nonlocal row
        if expr.op in ("literal", "variable"):
            row += 80
            item = place("inVariable", 20, row)
            _position(_node(item, "connectionPointOut"), 140, 0, relative=True)
            _node(item, "expression").text = (str(expr.value).upper() if expr.op == "literal"
                                               else expr.value)
            return item, 20, row
        if expr.op not in ("and", "or", "not"):
            raise ValueError("unsupported FBD operation")
        children = [emit(arg) for arg in expr.args]
        x = max(c[1] for c in children)+200
        y = sum(c[2] for c in children)//len(children)
        block = place("block", x, y, typeName=expr.op.upper())
        inputs = _node(block, "inputVariables")
        for i, child in enumerate(children):
            name = "IN" if len(children) == 1 else f"IN{i+1}"
            wire(_node(inputs, "variable", formalParameter=name), child[0], 20+i*20)
        _node(block, "inOutVariables")
        out = _node(_node(block, "outputVariables"), "variable", formalParameter="OUT")
        _position(_node(out, "connectionPointOut"), 100, 20, relative=True)
        return block, x, y

    for rung in program.rungs:
        node, x, y = emit(rung.expression)
        output = place("outVariable", x+200, y)
        wire(output, node)
        _node(output, "expression").text = rung.target
        row += 60
    return ET.tostring(project, encoding="unicode")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--flow", action="store_true", help="lower structured ST through checked LD networks")
    parser.add_argument("--vendor", type=Path, help="explicit PLC-IDF vendor signature catalog")
    args = parser.parse_args()
    source = args.source.read_text(encoding="utf-8-sig")
    if args.flow:
        from .plcopen_ld import export_plcopen
        from .fbd_flow import from_ld
        from .plcopen_vendor import load_vendor, vendor_scope
        with vendor_scope(load_vendor(args.vendor) if args.vendor else None):
            xml = from_ld(export_plcopen(source)["xml"])
    else:
        if args.vendor:
            parser.error("--vendor requires --flow")
        xml = export_fbd(source)
    with args.destination.open("x", encoding="utf-8") as stream:
        stream.write(xml)
