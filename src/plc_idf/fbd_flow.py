"""Translate PLC-IDF's ordered TC6 LD networks to editable FBD and back.

Preserve ordered data links, storage and edge modifiers. Series networks are
first reconstructed as checked statements. Feedback requires named state.
No file or device I/O. The ordinary import validator checks the resulting graph.
"""
from collections import Counter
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
    return parse_ld(xml, **options)


def _feedback(graph):
    """Link unique instance outputs inside one straight-line sequence.

    Walk backwards from value inputs only, through scalar operators. A read
    before the source call uses stored state, a later read uses its result.
    Never infer storage for a stateless cycle or collapse a reference pin.
    The importer must independently reconstruct the exact checked source.
    """
    counts = Counter(n.get("instanceName", "").upper() for n in graph)
    nodes, instances, region = {}, {}, {}
    uses = Counter(link.get("refLocalId") for link in graph.iter(_P+"connection"))
    segment = 0
    for node in graph:
        if node.tag in (_P+"label", _P+"jump", _P+"return"):
            segment += 1
        key = node.get("localId")
        nodes[key], region[node] = node, segment
        instance = node.get("instanceName", "").upper()
        if instance and counts[instance] == 1 and node.tag == _P+"block":
            instances[instance] = node

    def inputs(block):
        return block.findall(f"{_P}inputVariables/{_P}variable/{_P}connectionPointIn/{_P}connection")

    removed, lanes = set(), {}
    for target in instances.values():
        pending = inputs(target)
        visited = set()
        while pending:
            link = pending.pop()
            key = link.get("refLocalId")
            operand = nodes.get(key)
            if operand is None or key in visited or region[operand] != region[target]:
                continue
            visited.add(key)
            if operand.tag == _P+"block" and not operand.get("instanceName"):
                pending.extend(inputs(operand))
                continue
            if (operand.tag != _P+"inVariable" or uses[key] != 1
                    or operand.get("negated", "false") not in ("false", "0")
                    or operand.get("edge", "none") != "none"):
                continue
            name, _, pin = operand.findtext(_P+"expression", "").upper().partition(".")
            origin = instances.get(name)
            if origin is None or not pin or region[origin] != region[target]:
                continue
            output = next((v for v in origin.findall(f"{_P}outputVariables/{_P}variable")
                           if v.get("formalParameter", "").upper() == pin), None)
            if output is None:
                continue
            link.set("refLocalId", origin.get("localId"))
            link.set("formalParameter", pin)
            lane = lanes.setdefault((name, pin), len(lanes))
            _route(link, origin, output, lane)
            removed.add(operand)
    graph[:] = [node for node in graph if node not in removed]


def _route(link, block, output, lane):
    """Share a left-side route for fan-out from the same instance pin."""
    points = link.findall(_P+"position")
    pos = block.find(_P+"position")
    rel = output.find(f"{_P}connectionPointOut/{_P}relPosition")
    if not points or pos is None or rel is None:
        return
    try:
        x, y = int(pos.get("x")), int(pos.get("y"))
        bottom = y + int(block.get("height")) + 8 + (lane % 4)*3
        ox, oy = x+int(rel.get("x")), y+int(rel.get("y"))
        ix, iy = int(points[0].get("x")), int(points[0].get("y"))
    except (ValueError, TypeError):
        return
    for point in points[1:]:
        link.remove(point)
    # The SDK reserves 62 units before ordinary leaves. Wrap line lanes
    # in dense drawings without moving or reordering any executing nodes.
    left = max(0, min(ix-12, 10 + (lane % 8)*6))
    for px, py in ((left, iy), (left, bottom), (ox+16, bottom), (ox+16, oy), (ox, oy)):
        ET.SubElement(link,_P+"position", x=str(px), y=str(py))


def from_ld(xml):
    """Lower checked PLC-IDF LD XML. Reject unsupported state or changed ST."""
    original = parse_ld(xml)
    root = _parse(xml)
    graphs = root.findall(f".//{_P}body/{_P}LD")
    if not root.findall(".//{*}body/{*}LD"):
        raise LadderError("Expected an LD program")
    def needs_logic(graph):
        rails = {r.get("localId") for r in graph.findall(_P+"leftPowerRail")}
        for contact in graph.findall(_P+"contact"):
            links = list(contact.iter(_P+"connection"))
            if len(links)!=1 or links[0].get("refLocalId") not in rails:
                return True
        return False

    if not graphs or any(needs_logic(g) for g in graphs):
        # First make series/parallel branches and pre-write copies explicit.
        # TC6 2.00 is also normalized here, never returned as unchanged LD.
        from .plcopen_ld import export_plcopen
        canonical = export_plcopen(original["source"])["xml"]
        original = parse_ld(canonical)
        root = _parse(canonical)
    for graph in root.findall(f".//{_P}body/{_P}LD"):
        graph.tag = _P+"FBD"
        rails = {e.get("localId") for e in graph.findall(_P+"leftPowerRail")}
        for node in list(graph):
            if node.tag in (_P+"leftPowerRail", _P+"rightPowerRail"):
                graph.remove(node)
                continue
            if node.tag not in (_P+"coil", _P+"contact"):
                continue
            contact = node.tag == _P+"contact"
            if contact:
                refs = node.findall(f"{_P}connectionPointIn/{_P}connection")
                if len(refs)!=1 or refs[0].get("refLocalId") not in rails:
                    raise LadderError("Unsupported series contact")
            node.tag = _P+("inVariable" if contact else "outVariable")
            side = node.find(_P+("connectionPointIn" if contact else "connectionPointOut"))
            if side is not None:
                node.remove(side)
            node.find(_P+"variable").tag = _P+"expression"
    result = _serialize(root)
    for graph in root.findall(f".//{_P}body/{_P}FBD"):
        _feedback(graph)
    linked = _serialize(root)
    if linked != result:
        try:
            if import_graph(linked)["source"] == original["source"]:
                return linked
        except LadderError:
            # The explicit instance read below must independently round-trip.
            pass
    if import_graph(result)["source"] != original["source"]:
        raise LadderError("FBD round-trip changed the program")
    return result
