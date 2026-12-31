"""Translate PLC-IDF's ordered TC6 LD networks to editable FBD and back.

Only direct rail contacts and unlatched sinks can be lowered without extra
state. Data links, pins, execution order, labels and jumps retain their IDs.
No file or device I/O. The ordinary import validator checks the resulting graph.
"""
import re
from xml.etree import ElementTree as ET

from .ladder import NS, LadderError
from .ladder_import import parse_ld

_P = "{"+NS+"}"


def _parse(xml):
    if (not isinstance(xml, str) or len(xml.encode()) > 4*1024*1024 or "\0" in xml
            or re.search(r"<!\s*(DOCTYPE|ENTITY)", xml, re.I)):
        raise LadderError("Invalid or oversized exchange XML")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise LadderError(str(exc)) from exc
    stack = [(root, 0)]
    for index, (node, depth) in enumerate(stack):
        if depth > 48 or index >= 100000:
            raise LadderError("XML complexity limit exceeded")
        stack.extend((child, depth+1) for child in node)
    return root


def _serialize(root):
    ET.register_namespace("", NS)
    return ET.tostring(root, encoding="unicode")


def import_graph(xml, **options):
    """Read LD or FBD text using the same task and I/O checks as parse_ld."""
    root = _parse(xml)
    graphs = root.findall(f".//{_P}body/{_P}FBD")
    if not graphs:
        return parse_ld(xml, **options)
    for graph in graphs:
        if any(node.tag in {_P+t for t in ("contact","coil","leftPowerRail","rightPowerRail")}
               for node in graph):
            raise LadderError("LD elements in FBD")
        graph.tag = _P+"LD"
    return parse_ld(_serialize(root), **options)


def from_ld(xml):
    """Lower checked PLC-IDF LD XML. Reject unsupported state or changed ST."""
    original = parse_ld(xml)
    root = _parse(xml)
    for graph in root.findall(f".//{_P}body/{_P}LD"):
        graph.tag = _P+"FBD"
        rails = {e.get("localId") for e in graph.findall(_P+"leftPowerRail")}
        for node in list(graph):
            if node.tag in (_P+"leftPowerRail", _P+"rightPowerRail"):
                graph.remove(node)
                continue
            if node.tag not in (_P+"coil", _P+"contact"):
                continue
            if node.get("storage","none") != "none" or node.get("edge","none") != "none":
                raise LadderError("FBD requires explicit state for edge or storage")
            contact = node.tag == _P+"contact"
            if contact:
                refs = node.findall(f"{_P}connectionPointIn/{_P}connection")
                if len(refs)!=1 or refs[0].get("refLocalId") not in rails:
                    raise LadderError("Unsupported series contact")
            node.tag = _P+("inVariable" if contact else "outVariable")
            node.attrib.pop("storage", None)
            node.attrib.pop("edge", None)
            side = node.find(_P+("connectionPointIn" if contact else "connectionPointOut"))
            if side is not None:
                node.remove(side)
            node.find(_P+"variable").tag = _P+"expression"
    result = _serialize(root)
    if import_graph(result)["source"] != original["source"]:
        raise LadderError("FBD round-trip changed the program")
    return result
