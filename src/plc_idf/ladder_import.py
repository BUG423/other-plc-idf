"""Offline, graph-based PLCopen TC6 LD import for a single program.

Input is XML text. Output is editable Structured Text with one local task.
Only checked identifiers, supported literals and known operations enter ST.
No adapter, device, compiler or file is accessed. This is a bounded importer,
not a complete XSD validator. See docs/usage/LD_IMPORT.md for the wire and
execution-order conventions and the limits of cross-vendor equivalence.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass
from decimal import Decimal
import re
import xml.etree.ElementTree as ET

from .backends.watch import BLOCK_PINS
from .ladder import LadderError, NS
from .ld_functions import FUNCTION_NAMES, _expression, function_pins, function_result, function_types
from .open_contract import SUPPORTED_TYPES, _RESERVED, validate_value


MAX_XML_BYTES = 8 * 1024 * 1024
_MAX_SOURCE = 512 * 1024
_LOCAL_TASK = ("Config0", "Res0", "scan", "instance0", 0)
_SCOPES = {"inputVars": "VAR_INPUT", "outputVars": "VAR_OUTPUT", "localVars": "VAR"}
_SCALARS = SUPPORTED_TYPES | {"TIME"}
# Public pin names/types follow the pinned MatIEC lib/C/iec_std_FB.h. An
# explicit output partition avoids treating an instance's inputs as outputs.
_OUTPUTS = {
    "R_TRIG": {"Q"}, "F_TRIG": {"Q"}, "SR": {"Q1"}, "RS": {"Q1"},
    "TON": {"Q", "ET"}, "TOF": {"Q", "ET"}, "TP": {"Q", "ET"},
    "CTU": {"Q", "CV"}, "CTD": {"Q", "CV"}, "CTUD": {"QU", "QD", "CV"},
    "HYSTERESIS": {"Q"}, "DERIVATIVE": {"XOUT"}, "INTEGRAL": {"Q", "XOUT"},
    "PID": {"XOUT"}, "RAMP": {"BUSY", "XOUT"}, "SEMA": {"BUSY"},
}
for _counter in ("CTU", "CTD", "CTUD"):
    for _width in ("DINT", "UDINT"):
        _OUTPUTS[f"{_counter}_{_width}"] = _OUTPUTS[_counter]
_RESERVED_NAMES = _RESERVED | {"ON", "WITH", "VAR_TEMP", "NON_RETAIN", "PERSISTENT"}
_NODES = {"leftPowerRail", "rightPowerRail", "contact", "coil", "block",
          "inVariable", "outVariable", "connector", "continuation"}


def _require(condition, message):
    if not condition:
        raise LadderError(message)


def _id(value):
    _require(isinstance(value, str) and re.fullmatch(r"[0-9]{1,20}", value)
             and int(value) < 2**64, "invalid or missing LD integer ID")
    return int(value)


def _name(value):
    _require(isinstance(value, str) and re.fullmatch(r"[a-zA-Z_][a-zA-Z_0-9]{0,63}", value)
             and value.upper() not in _RESERVED_NAMES and "__" not in value and not value.endswith("_"),
             f"unsupported IEC identifier {value!r}")
    return value


def _one(parent, tag, *, optional=False):
    found = parent.findall(tag)
    if optional and not found:
        return None
    _require(len(found) == 1, f"expected one {tag} in {parent.tag}")
    return found[0]


def _only(parent, *tags):
    for child in parent:
        _require(child.tag in tags, f"unsupported {child.tag} in {parent.tag}")


def _text(node, tag):
    item = _one(node, tag)
    _require(not len(item) and item.text and len(item.text) <= 256, f"invalid LD {tag}")
    return item.text.strip()


def _bool(value):
    _require(value.upper() in ("TRUE", "FALSE", "1", "0"), f"invalid BOOL {value!r}")
    return value.upper() in ("TRUE", "1")


def _time_ms(text):
    match = re.fullmatch(r"(?:T|TIME)#([0-9]{1,12}(?:\.[0-9]{1,9})?)(MS|S|M|H|D)", text.upper())
    _require(match, "expected an IEC duration literal with one time unit")
    value = Decimal(match[1]) * {"MS": 1, "S": 1000, "M": 60000,
                                 "H": 3600000, "D": 86400000}[match[2]]
    _require(0 <= value <= 2**31 - 1 and value == int(value),
             "duration must be a whole number of milliseconds in 0..2147483647")
    return int(value)


def _literal(text, kind):
    _require(isinstance(text, str) and 0 < len(text) <= 96, f"missing or oversized {kind} literal")
    if kind == "TIME":
        return f"T#{_time_ms(text)}ms"
    text = text.upper().removeprefix(kind + "#")
    if kind == "BOOL":
        return "TRUE" if _bool(text) else "FALSE"
    if kind == "REAL":
        _require(re.fullmatch(r"[+-]?[0-9]+(?:\.[0-9]+)?(?:E[+-]?[0-9]{1,3})?", text),
                 "invalid REAL literal")
        validate_value(float(text), kind)
        _require(float(text) != 0 or Decimal(text) == 0, "REAL literal underflow")
        mantissa, sep, exponent = text.partition("E")
        return mantissa + ("" if "." in mantissa else ".0") + sep + exponent
    _require(re.fullmatch(r"[+-]?[0-9]+", text), f"invalid {kind} literal")
    return str(validate_value(int(text), kind))


def _project(xml):
    _require(isinstance(xml, str) and 0 < len(xml.encode()) <= MAX_XML_BYTES,
             "LD XML must be nonempty Unicode text at most 8 MiB")
    _require("\0" not in xml and not re.search(r"<!\s*(DOCTYPE|ENTITY)", xml, re.I),
             "DTD, entities and NUL bytes are forbidden")
    try:
        root = ET.fromstring(xml)
    except ET.ParseError as exc:
        raise LadderError(f"invalid PLCopen XML: {exc}") from exc
    prefixes = (f"{{{NS}}}", "{http://www.plcopen.org/xml/tc6_0200}")
    _require(root.tag in (prefix + "project" for prefix in prefixes), "expected TC6 2.0/2.01 project")
    prefix = root.tag[:-len("project")]
    from .plcopen_vendor import catalog_hash, vendor_signatures
    for header in root.findall(prefix+"fileHeader"):
        stamp = header.get("contentDescription", "")
        if stamp.startswith("plcidf.vendor.v1:"):
            _require(stamp == "plcidf.vendor.v1:"+catalog_hash(vendor_signatures()),
                     "vendor catalog mismatch: supply the same declared signatures")
    # Ignore layout and documentation, never evaluate vendor extensions. In
    # particular, handleUnknown=implementation can carry executable logic.
    pending = [(root, 0)]
    count = 0
    while pending:
        node, depth = pending.pop()
        count += 1
        _require(count <= 100000 and depth <= 48, "LD XML size or nesting limit exceeded")
        _require(node.tag.startswith(prefix), "foreign namespace in LD structure")
        node.tag = node.tag[len(prefix):]
        for child in list(node):
            if child.tag == prefix + "addData":
                _require(all(item.tag == prefix + "data" and item.get("handleUnknown") == "discard"
                             for item in child), "unsupported vendor-specific LD implementation")
                node.remove(child)
            elif child.tag in (prefix + "documentation", prefix + "position", prefix + "relPosition",
                               prefix + "fileHeader", prefix + "contentHeader", prefix + "comment"):
                node.remove(child)
            else:
                pending.append((child, depth + 1))
    # Only after namespace, depth and vendor-extension checks. Shared
    # TC6 variable nodes carry the same edge/storage attributes as LD.
    for graph in root.findall("types/pous/pou/body/FBD"):
        _normalize_fbd(graph)
    _only(root, "types", "instances")
    types = _one(root, "types")
    _only(types, "dataTypes", "pous")
    if types.find("dataTypes") is not None:
        _only(_one(types, "dataTypes"), "dataType")
    pous = _one(types, "pous")
    _only(pous, "pou")
    programs = [node for node in pous if node.get("pouType") == "program"]
    _require(len(programs) == 1 and len(pous) <= 64 and
             all(node.get("pouType") in ("program", "function", "functionBlock") for node in pous),
             "expected a single program and optional function or function block POUs")
    pou = programs[0]
    _only(pou, "interface", "body")
    body = _one(pou, "body")
    _only(body, "LD")
    return root, pou, _one(body, "LD")


def _normalize_fbd(graph):
    """Lower sanitized FBD edge inputs and stateful outputs to LD equivalents."""
    graph.tag = "LD"
    used = {_id(n.get("localId")) for n in graph}
    used.update(_id(c.get("refLocalId")) for c in graph.iter("connection"))
    rail = 1
    while rail in used:
        rail += 1
    needs_power = False
    for node in graph:
        _require(node.tag not in ("coil","contact","leftPowerRail","rightPowerRail"),
                 "unexpected LD element in FBD")
        if node.get("edge","none")=="none" and node.get("storage","none")=="none":
            continue
        if node.tag=="outVariable":
            _only(node, "expression", "connectionPointIn")
            node.tag = "coil"
        elif node.tag=="inVariable":
            _only(node, "expression", "connectionPointOut")
            node.tag = "contact"
            needs_power = True
            ET.SubElement(ET.SubElement(node, "connectionPointIn"), "connection", refLocalId=str(rail))
        else:
            continue
        _one(node,"expression").tag = "variable"
    if needs_power:
        ET.SubElement(graph, "leftPowerRail", localId=str(rail))


def _state_link(ld):
    """Route links back to named FB outputs to the ordered instance reader."""
    blocks = {_id(n.get("localId")): _id(n.get("executionOrderId","0"))
              for n in ld.findall("block") if n.get("instanceName")}
    for block in ld.findall("block"):
        order = _id(block.get("executionOrderId","0"))
        for link in block.findall("inputVariables/variable/connectionPointIn/connection"):
            key = _id(link.get("refLocalId"))
            if key in blocks and (key == _id(block.get("localId")) or order and order <= blocks[key]):
                return True
    return False


def _task(root, name, cycle_ms):
    """Preserve one periodic task. Only absent configurations get SDK names."""
    instances = _one(root, "instances", optional=True)
    settings = _LOCAL_TASK
    task_ms = None
    if instances is not None:
        _only(instances, "configurations")
        configs = _one(instances, "configurations", optional=True)
        if configs is not None and len(configs):
            _only(configs, "configuration")
            config = _one(configs, "configuration")
            _only(config, "resource")
            resource = _one(config, "resource")
            _only(resource, "task")
            task = _one(resource, "task")
            _only(task, "pouInstance")
            instance = _one(task, "pouInstance")
            _only(instance)
            _require(instance.get("typeName", "").upper() == name.upper(), "task POU binding mismatch")
            _require("single" not in task.attrib, "triggered tasks are unsupported")
            priority = _id(task.get("priority", "0"))
            _require(priority <= 65535, "invalid task priority")
            task_ms = _time_ms(task.get("interval", ""))
            settings = (*(_name(item.get("name")) for item in (config, resource, task, instance)), priority)
    _require(cycle_ms is None or type(cycle_ms) is int, "cycle_ms must be an integer")
    _require(cycle_ms is None or task_ms is None or cycle_ms == task_ms, "cycle_ms conflicts with XML task")
    ms = cycle_ms if cycle_ms is not None else task_ms if task_ms is not None else 20
    _require(1 <= ms <= 1000, "scan period must be in 1..1000 ms")
    return settings, ms, task_ms is None


@dataclass(frozen=True)
class _Field:
    name: str
    scope: str
    kind: str
    initial: str | None = None


def _fields(interface, map_io):
    fields = {}
    mappings = {}
    locations = set()
    _only(interface, *_SCOPES)
    for group in interface:
        _only(group, "variable")
        for flag in ("retain", "constant", "persistent"):
            _require(not _bool(group.get(flag, "false")), f"unsupported {flag} declaration")
        for item in group:
            _only(item, "type", "initialValue")
            _require(not set(item.attrib) - {"name", "globalId", "address"}, "modified variable unsupported")
            name = _name(item.get("name"))
            _require(name.upper() not in fields, f"duplicate IEC variable {name}")
            typ = _one(item, "type")
            _require(len(typ) == 1 and not len(typ[0]), f"invalid type for {name}")
            kind = typ[0].tag
            if kind == "derived":
                kind = typ[0].get("name", "").upper()
                _require(kind in _OUTPUTS and group.tag == "localVars", "unsupported local block type")
            else:
                _require(kind in _SCALARS, f"unsupported variable type {kind}")
            value = _one(item, "initialValue", optional=True)
            initial = None
            if value is not None:
                _require(kind in _SCALARS, "block initializers unsupported")
                _only(value, "simpleValue")
                initial = _literal(_one(value, "simpleValue").get("value"), kind)
            scope = _SCOPES[group.tag]
            if "address" in item.attrib:
                _require(map_io, "located variable requires explicit --map-io for offline memory signals")
                # OpenPLC Editor can use localVars for BOOL I/O, omitting X
                # in a bit address. Match just that subset. No hardware map
                # is generated and two names may not alias one source bit.
                address = item.attrib["address"]
                bit = re.fullmatch(r"%([IQ])X?([0-9]{1,5})\.([0-7])", address, re.I | re.ASCII)
                _require(kind == "BOOL" and bit and int(bit[2]) <= 65535,
                         "only BOOL %I[X]byte.bit or %Q[X]byte.bit can be mapped to memory")
                location = (bit[1].upper(), int(bit[2]), int(bit[3]))
                _require(location not in locations, "aliased I/O addresses cannot be mapped to memory")
                locations.add(location)
                direction = "VAR_INPUT" if location[0] == "I" else "VAR_OUTPUT"
                _require(scope in ("VAR", direction), "I/O scope conflicts with address")
                scope = direction
                mappings[name] = address
            fields[name.upper()] = _Field(name, scope, kind, initial)
    _require(1 <= len(fields) <= 4096, "expected 1..4096 variables")
    return fields, mappings


def _refs(node):
    refs = []
    points = node.findall("connectionPointIn")
    _require(points and (node.tag == "rightPowerRail" or len(points) == 1),
             f"missing or duplicate connectionPointIn on {node.tag}")
    for point in points:
        _only(point, "connection")
        _require(len(point), f"disconnected {node.tag}")
        for connection in point:
            _only(connection)
            pin = connection.get("formalParameter", "").upper()
            refs.append((_id(connection.get("refLocalId")), pin))
    return refs


def _modifier(node, *, edge=False, storage=False):
    inverse = _bool(node.get("negated", "false"))
    transition = node.get("edge", "none")
    mode = node.get("storage", "none")
    _require(transition == "none" or (edge and transition in ("rising", "falling")),
             "unsupported LD edge")
    _require(mode == "none" or (storage and mode in ("set", "reset")), "unsupported LD storage")
    _require(sum((inverse, transition != "none", mode != "none")) <= 1,
             "ambiguous combination of LD modifiers")
    return inverse, transition, mode


class _WireTypes:
    """Unify constraints on every connected group of same-typed data pins.

    Types flow both ways: a destination can type an arithmetic expression
    made of literals, while a comparison's BOOL output cannot type its inputs.
    Use an iterative traversal so a long sequence of shared wires stays linear.
    """
    def __init__(self):
        self.allowed = defaultdict(lambda: _SCALARS)
        self.neighbors = defaultdict(list)

    def limit(self, key, kinds):
        self.allowed[key] = self.allowed[key].intersection(kinds)

    def equal(self, left, right):
        self.neighbors[left].append(right)
        self.neighbors[right].append(left)

    def resolve(self):
        result = {}
        for start in list(self.allowed):
            if start in result:
                continue
            stack, seen, choices = [start], {start}, _SCALARS
            while stack:
                key = stack.pop()
                choices = choices & self.allowed[key]
                for other in self.neighbors[key]:
                    if other not in seen:
                        seen.add(other)
                        stack.append(other)
            _require(choices, f"LD type mismatch near {start}")
            _require(len(choices) == 1, f"ambiguous LD type near {start}, use an IEC typed literal")
            result.update(dict.fromkeys(seen, next(iter(choices))))
        return result


def _literal_types(text):
    upper = text.upper()
    if "#" in upper:
        prefix = upper.split("#", 1)[0]
        return {"TIME" if prefix == "T" else prefix}
    if upper in ("TRUE", "FALSE"):
        return {"BOOL"}
    if "." in upper or "E" in upper:
        return {"REAL"}
    # IEC also permits 0 and 1 in a BOOL context. The final _literal() call
    # verifies syntax and range once an actual pin type has been selected.
    return SUPPORTED_TYPES if upper in ("0", "1") else SUPPORTED_TYPES - {"BOOL"}


def _function(node):
    """Check a stateless block and normalize named pins independently of layout."""
    name = node.get("typeName", "").upper()
    _require(not node.get("instanceName"), "a standard function cannot have an instance")
    group = _one(node, "inputVariables")
    pins = function_pins(name, len(group))
    ordered = {}
    for variable in group:
        _only(variable, "connectionPointIn")
        pin = variable.get("formalParameter", "").upper()
        if len(pins) == 1 and pin in ("", "IN1"):
            pin = "IN"
        _require(pin in pins and pin not in ordered, f"invalid or duplicate {name} input {pin}")
        ordered[pin] = variable
    outputs = _one(node, "outputVariables")
    _only(outputs, "variable")
    output = _one(outputs, "variable")
    _only(output, "connectionPointOut")
    _require(output.get("formalParameter", "").upper() in ("", "OUT"),
             f"expected one OUT for {name}")
    return name, [ordered[pin] for pin in pins], output


class _Graph:
    """Resolve power by localId wires, never by screen proximity or tag text."""

    def __init__(self, ld, fields):
        self.fields = fields
        self.nodes, self.links, self.order = {}, {}, {}
        self.functions, connectors, continuations = {}, {}, {}
        self.uses = Counter()
        self.outputs, self.statements, self.called = {}, [], set()
        self.generated = set()
        self.size = 0
        _require(1 <= len(ld) <= 8192, "expected 1..8192 LD elements")
        _only(ld, *_NODES)
        for node in ld:
            key = _id(node.get("localId"))
            _require(key not in self.nodes, "duplicate LD localId")
            self.nodes[key] = node
            order = _id(node.get("executionOrderId", "0"))
            if "executionOrderId" in node.attrib:
                self.order[key] = order
            if node.tag == "block":
                _only(node, "inputVariables", "outputVariables", "inOutVariables")
                _require(_modifier(node) == (False, "none", "none"), "unsupported block modifier")
                io = _one(node, "inOutVariables", optional=True)
                _require(io is None or not len(io), "in-out block parameters unsupported")
                pins = _one(node, "inputVariables")
                _only(pins, "variable")
                links = [link for pin in pins for link in _refs(pin)]
                if node.get("typeName", "").upper() in FUNCTION_NAMES:
                    self.functions[key] = _function(node)
            elif node.tag in ("connector", "continuation"):
                name = _name(node.get("name")).upper()
                _require(_modifier(node) == (False, "none", "none"), "unsupported connector modifier")
                if node.tag == "connector":
                    _require(name not in connectors, "duplicate LD connector name")
                    connectors[name] = key
                    _only(node, "connectionPointIn")
                    links = _refs(node)
                else:
                    _only(node, "connectionPointOut")
                    continuations[key] = name
                    links = []
            elif node.tag in ("leftPowerRail", "inVariable"):
                _only(node, "connectionPointOut", *(() if node.tag == "leftPowerRail" else ("expression",)))
                links = []
            else:
                extra = {"contact": ("variable", "connectionPointOut"),
                         "coil": ("variable", "connectionPointOut"), "outVariable": ("expression",),
                         "rightPowerRail": ()}
                _only(node, "connectionPointIn", *extra[node.tag])
                links = _refs(node)
            self.links[key] = links
            self.uses.update(ref for ref, _ in links)
        for key, name in continuations.items():
            _require(name in connectors, "unresolved LD continuation")
            source = connectors[name]
            self.links[key] = [(source, "")]
            self.uses[source] += 1
        _require(not self.uses.keys() - self.nodes.keys(), "dangling LD connection")
        _require(sum(self.uses.values()) <= 16384, "too many LD connections")
        if not any(self.order.values()):
            self.order.clear()  # Some tools emit zero on every element.

    def _sequence(self):
        sinks = [key for key, node in self.nodes.items() if node.tag in ("coil", "outVariable")]
        _require(sinks and len(sinks) <= 512, "expected 1..512 LD assignments")
        rails = []
        for key, node in self.nodes.items():
            if node.tag == "rightPowerRail":
                for ref, pin in self.links[key]:
                    _require(not pin and self.nodes[ref].tag == "coil", "right rail must reference coils")
                    rails.append(ref)
        _require(not rails or (len(set(rails)) == len(rails) and set(rails) == {
            key for key in sinks if self.nodes[key].tag == "coil"}), "incomplete or duplicate right rail links")
        operators = {k for k, n in self.nodes.items() if n.tag not in ("leftPowerRail", "rightPowerRail")}
        computations = {k for k in operators if self.nodes[k].tag not in ("connector", "continuation")}
        calls = {k for k in computations if self.nodes[k].tag == "block"}
        _require(not self.order.keys() - operators, "execution order on a power rail is unsupported")
        if self.order:
            _require(set(self.order) in (operators, computations, set(sinks) | calls, set(sinks)),
                     "partial execution order")
            _require(len(set(self.order.values())) == len(self.order), "duplicate LD execution order")
            roots = sorted(self.order, key=self.order.get)
        else:
            # In the no-ID profile, right-rail references drive coil order.
            # Non-coil sinks use document order; reject conflicting orders.
            coil_order = [key for key in sinks if self.nodes[key].tag == "coil"]
            _require(not rails or len(sinks) == len(rails) or rails == coil_order,
                     "ambiguous coil and output ordering")
            roots = rails if rails and len(sinks) == len(rails) else sinks
        done, visiting, result = set(), set(), []

        def visit(key, depth=0):
            if key in done:
                return
            _require(depth <= 256 and key not in visiting, "cyclic or excessively deep LD connection graph")
            visiting.add(key)
            for ref, _ in self.links[key]:
                _require(self.nodes[ref].tag not in ("coil", "outVariable", "rightPowerRail"),
                         "unsupported LD connection from an output")
                _require(self.nodes[ref].tag != "connector" or self.nodes[key].tag == "continuation",
                         "use a named continuation to read an LD connector")
                if key in self.order and ref in self.order:
                    _require(self.order[ref] < self.order[key], "connection contradicts LD execution order")
                _require(ref not in self.order or ref in done,
                         "dependency contradicts LD execution order through a wire")
                visit(ref, depth + 1)
            visiting.remove(key)
            done.add(key)
            result.append(key)

        for key in roots:
            visit(key)
        _require(operators <= done and all(self.uses[key] for key in operators - set(sinks)),
                 "orphan LD element")
        _require(all(self.uses[k] for k, n in self.nodes.items() if n.tag == "leftPowerRail"),
                 "unused left power rail")
        return result, len(sinks)

    def _field(self, name):
        field = self.fields.get(name.upper())
        _require(field is not None and name.upper() not in self.generated,
                 f"undeclared LD operand {name!r}")
        return field

    def _infer(self, sequence):
        types, fb_outputs = _WireTypes(), {}

        def source(ref, pin):
            if ref in fb_outputs:
                pins = fb_outputs[ref]
                if not pin and len(pins) == 1:
                    pin = next(iter(pins))
                _require(pin in pins, "missing or unknown FB output pin")
                return (ref, pin)
            _require(not pin or (ref in self.functions and pin == "OUT"),
                     "unexpected LD output pin")
            return ref

        def constrain(links, choices, shared=None):
            for ref, pin in links:
                token = source(ref, pin)
                types.limit(token, choices if len(links) == 1 else choices & {"BOOL"})
                if shared is not None:
                    types.equal(token, shared)

        for key in sequence:
            node = self.nodes[key]
            if node.tag == "inVariable":
                operand = _text(node, "expression")
                field = self.fields.get(operand.upper())
                types.limit(key, {field.kind} if field else _literal_types(operand))
            elif node.tag in ("leftPowerRail", "contact"):
                types.limit(key, {"BOOL"})
                constrain(self.links[key], {"BOOL"})
            elif node.tag in ("connector", "continuation"):
                types.limit(key, _SCALARS)
                constrain(self.links[key], _SCALARS, key)
            elif node.tag in ("outVariable", "coil"):
                target = self._field(_text(node, "variable" if node.tag == "coil" else "expression"))
                constrain(self.links[key], {target.kind})
            elif key in self.functions:
                name, inputs, _ = self.functions[key]
                selector, choices, result = function_types(name)
                # A comparison or cast has distinct input and output types.
                shared = (key, "data") if result else key
                types.limit(key, {result} if result else choices)
                for i, pin in enumerate(inputs):
                    if selector and i == 0:
                        constrain(_refs(pin), selector)
                    else:
                        constrain(_refs(pin), choices, shared)
            else:
                name = node.get("typeName", "").upper()
                _require(name in _OUTPUTS, "unsupported LD function or function block")
                fb_outputs[key] = set()
                for group, output in (("inputVariables", False), ("outputVariables", True)):
                    for variable in _one(node, group):
                        pin = variable.get("formalParameter", "").upper()
                        _require(pin in BLOCK_PINS[name] and (pin in _OUTPUTS[name]) == output,
                                 f"invalid {name} pin {pin}")
                        kind = BLOCK_PINS[name][pin]
                        if output:
                            fb_outputs[key].add(pin)
                            types.limit((key, pin), {kind})
                        else:
                            constrain(_refs(variable), {kind})
        return types.resolve()

    def _temporary(self, key, kind, role):
        candidate = f"Ld{role}{key}"
        while candidate.upper() in self.fields:
            candidate += "X"
        self.fields[candidate.upper()] = _Field(candidate, "VAR", kind)
        self.generated.add(candidate.upper())
        return candidate

    def _emit(self, statement):
        self.size += len(statement) + 1
        _require(self.size <= _MAX_SOURCE, "LD statement expansion limit exceeded")
        self.statements.append(statement)

    def _modified(self, key, node, text, kind, *, edge=False, storage=False):
        inverse, transition, mode = _modifier(node, edge=edge, storage=storage)
        if kind != "BOOL":
            _require(not inverse and transition == mode == "none", "modifier requires a BOOL operand")
        if transition != "none":
            # Edge contacts sample the operand independently of incoming power.
            # Edge coils sample the incoming rung. One instance per LD element
            # runs exactly once per scan, even when the output fans out.
            block = "R_TRIG" if transition == "rising" else "F_TRIG"
            instance = self._temporary(key, block, "Edge")
            self._emit(f"{instance}(CLK := {text});")
            text = instance + ".Q"
        elif inverse:
            text = f"NOT {text}" if re.fullmatch(r"[A-Za-z_][A-Za-z_0-9.]*", text) else f"NOT ({text})"
        return text, mode

    def _read(self, links, kind):
        _require(links and (kind == "BOOL" or len(links) == 1),
                 "only BOOL inputs accept multiple parallel sources")
        terms = []
        size = 0
        for ref, pin in links:
            outputs = self.outputs[ref]
            if not pin and len(outputs) == 1:
                pin = next(iter(outputs))
            _require(pin in outputs, "missing or unknown output pin on LD connection")
            term, actual = outputs[pin]
            _require(actual == kind, f"LD type mismatch: {actual} feeding {kind}")
            size += len(term) + 4
            _require(size <= _MAX_SOURCE, "LD expression expansion limit exceeded")
            terms.append(term)
        return terms[0] if len(terms) == 1 else "(" + " OR ".join(terms) + ")"

    def _call(self, key, types):
        name, pins, output = self.functions[key]
        selector, _, result = function_types(name)
        data_kind = types[(key, "data")] if result else types[key]
        arguments, kinds = [], []
        for i, pin in enumerate(pins):
            links = _refs(pin)
            kind = data_kind
            if i == 0 and selector:
                ref, port = links[0]
                if not port and len(self.outputs[ref]) == 1:
                    port = next(iter(self.outputs[ref]))
                kind = self.outputs[ref][port][1]
            text = self._read(links, kind)
            text, _ = self._modified(key, pin, text, kind)
            arguments.append(text)
            kinds.append(kind)
        kind = function_result(name, tuple(kinds))
        expression = _expression(name, arguments)
        expression, _ = self._modified(key, output, expression, kind)
        # One typed assignment per block fixes evaluation order, operator
        # width, intermediate rounding and fan-out before any later writes.
        wire = self._temporary(key, kind, "Value")
        self._emit(f"{wire} := {expression};")
        self.outputs[key] = {"OUT": (wire, kind)}

    def _block(self, key, node):
        instance = self._field(_name(node.get("instanceName")))
        kind = node.get("typeName", "").upper()
        _require(kind in _OUTPUTS and instance.kind == kind, "unsupported or mismatched block instance")
        _require(instance.name not in self.called, "duplicate call of the same block instance")
        self.called.add(instance.name)
        inputs, outputs = {}, {}
        for group, dest, allowed in (
                ("inputVariables", inputs, BLOCK_PINS[kind].keys() - _OUTPUTS[kind]),
                ("outputVariables", outputs, _OUTPUTS[kind])):
            variables = _one(node, group)
            _only(variables, "variable")
            for variable in variables:
                param = variable.get("formalParameter", "").upper()
                _require(param in allowed and param not in dest, f"invalid or duplicate {kind} pin {param}")
                pin_type = BLOCK_PINS[kind][param]
                if dest is inputs:
                    _only(variable, "connectionPointIn")
                    text = self._read(_refs(variable), pin_type)
                else:
                    _only(variable, "connectionPointOut")
                    text = f"{instance.name}.{param}"
                text, _ = self._modified(key, variable, text, pin_type)
                dest[param] = (text, pin_type)
        _require(set(inputs) == BLOCK_PINS[kind].keys() - _OUTPUTS[kind] and outputs,
                 f"{kind} requires all inputs and at least one output")
        arguments = ", ".join(f"{pin} := {value}" for pin, (value, _) in inputs.items())
        self._emit(f"{instance.name}({arguments});")
        self.outputs[key] = outputs

    def render(self):
        sequence, count = self._sequence()
        types = self._infer(sequence)
        # A value read before another network writes may no longer be equal
        # when consumed. Materialize these wires, plus shared subgraphs, once.
        epoch, phase, save = 0, {}, set()
        for key in sequence:
            phase[key] = epoch
            for ref, _ in self.links[key]:
                if self.uses[ref] > 1 or phase[ref] != epoch:
                    save.add(ref)
            if self.nodes[key].tag in ("coil", "outVariable", "block"):
                epoch += 1
        for key in sequence:
            node = self.nodes[key]
            if key in self.functions:
                self._call(key, types)
                continue
            if node.tag == "block":
                self._block(key, node)
                continue
            if node.tag == "leftPowerRail":
                self.outputs[key] = {"": ("TRUE", "BOOL")}
                continue
            if node.tag == "inVariable":
                operand = _text(node, "expression")
                if operand.upper() in self.fields:
                    field = self._field(operand)
                    _require(field.kind in _SCALARS, "block instance is not a scalar")
                    text, kind = field.name, field.kind
                else:
                    # Context types a literal such as 0. No arbitrary ST
                    # expression from XML is inserted into the output.
                    kind = types[key]
                    text = _literal(operand, kind)
                    save.discard(key)  # Immutable constants survive any later assignment.
                    if kind not in ("TIME", "BOOL"):
                        text = kind + "#" + text
                    _require(_modifier(node) == (False, "none", "none"),
                             "modifiers on input literals unsupported")
            elif node.tag in ("connector", "continuation"):
                kind = types[key]
                text = self._read(self.links[key], kind)
            elif node.tag == "contact":
                field = self._field(_text(node, "variable"))
                _require(field.kind == "BOOL", "LD contact requires BOOL")
                kind = "BOOL"
                upstream = self._read(self.links[key], kind)
                term, _ = self._modified(key, node, field.name, kind, edge=True)
                text = term if upstream == "TRUE" else f"{upstream} AND {term}"
            else:
                target = self._field(_text(node, "variable" if node.tag == "coil" else "expression"))
                _require(target.scope != "VAR_INPUT" and target.kind in _SCALARS, "invalid LD write target")
                _require(node.tag != "coil" or target.kind == "BOOL", "LD coil requires BOOL")
                incoming = self._read(self.links[key], target.kind)
                text, mode = self._modified(key, node, incoming, target.kind, edge=True, storage=True)
                if mode == "none":
                    self._emit(f"{target.name} := {text};")
                else:
                    literal = "TRUE" if mode == "set" else "FALSE"
                    self._emit(f"IF {text} THEN\n    {target.name} := {literal};\nEND_IF;")
                continue
            if node.tag == "inVariable" and kind is not None:
                text, _ = self._modified(key, node, text, kind)
            if key in save and kind is not None:
                wire = self._temporary(key, kind, "Wire")
                self._emit(f"{wire} := {text};")
                text = wire
            self.outputs[key] = {"": (text, kind)}
        return count


def parse_ld(xml: str, *, program_name: str | None = None, cycle_ms: int | None = None,
             map_io: bool = False) -> dict:
    """Convert one PLCopen program into editable ST and an interface summary.

    xml is decoded text, at most 8 MiB. program_name explicitly rebinds the POU
    and its instance. Requesting MAIN also targets the local SDK task names
    and priority, recording any adjustment in task_adapted and original_task.
    cycle_ms must match a present task, defaulting to 20 ms for an
    unconfigured project. map_io explicitly converts non-aliased BOOL I/Q
    bits to memory signals. memory_mappings gives original addresses by name.
    Returns source, original and output names,
    I/O and local type maps, assignment count, period and task_defaulted.
    Raises ValueError for unsupported XML or semantics. Performs no external I/O.
    """
    _require(type(map_io) is bool, "map_io must be a boolean")
    root, pou, ld = _project(xml)
    original = _name(pou.get("name"))
    name = original if program_name is None else _name(program_name)
    settings, period, missing = _task(root, original, cycle_ms)
    local = program_name is not None and name.upper() == "MAIN"
    config, resource, task, instance, priority = _LOCAL_TASK if local else settings
    interface = _one(pou, "interface")
    multiple = len(root.findall("types/pous/pou")) > 1
    from .plcopen_vendor import vendor_signature
    flow = (multiple or _state_link(ld) or any(node.tag in {"label", "jump", "return", "inOutVariable"} for node in ld)
            or interface.find("inOutVars") is not None
            or any(vendor_signature(node.get("typeName", "")) for node in ld.findall("block"))
            or bool(root.findall("types/dataTypes/dataType"))
            or interface.find(".//array") is not None)
    if multiple:
        from .plcopen_pous import read_pous
        header, fields, mappings, statements, count = read_pous(root, pou, ld, name, map_io)
    elif flow:
        from .plcopen_ld import read_flow
        header, fields, mappings, statements, count = read_flow(root, pou, ld, name, map_io)
    else:
        fields, mappings = _fields(interface, map_io)
        graph = _Graph(ld, fields)
        count = graph.render()
        statements = graph.statements
    _require(name.upper() not in fields, "POU name collides with a variable")
    lines = [f"(* PLCopen LD import. {period} ms scan, logical signals only, no RETAIN or physical mapping. *)",
             f"PROGRAM {name}"]
    result = {"name": name, "original_name": original, "cycle_ms": period,
              "memory_mappings": mappings,
              "task_defaulted": missing, "networks": count,
              "task_adapted": local and settings != _LOCAL_TASK,
              "original_task": None if missing else dict(zip(
                  ("configuration", "resource", "name", "instance", "priority"), settings),
                  cycle_ms=period)}
    for label, scope in (("inputs", "VAR_INPUT"), ("outputs", "VAR_OUTPUT"), ("locals", "VAR")):
        members = [v for v in fields.values() if v.scope == scope]
        result[label] = {v.name: v.kind for v in members}
        if not members or flow:
            continue
        lines.append(scope)
        for field in members:
            initial = "" if field.initial is None else " := " + field.initial
            lines.append(f"    {field.name} : {field.kind}{initial};")
        lines.append("END_VAR")
    if flow:
        lines = [header.rstrip()]
    lines.extend(["", *statements, "END_PROGRAM", "",
                  f"CONFIGURATION {config}", f"RESOURCE {resource} ON PLC",
                  f"    TASK {task} (INTERVAL := T#{period}ms, PRIORITY := {priority});",
                  f"    PROGRAM {instance} WITH {task} : {name};",
                  "END_RESOURCE", "END_CONFIGURATION", ""])
    result["source"] = "\n".join(lines)
    if multiple:
        from .plcopen_pous import recursive_functions
        recursive = recursive_functions(root)
        if recursive:
            result["recursive_functions"] = recursive
    if flow and re.search(r"^\s*(?:IF .* THEN )?JMP\s+\w+;", result["source"], re.MULTILINE):
        result["explicit_jumps"] = True
    _require(len(result["source"]) <= _MAX_SOURCE, "generated ST exceeds 512 KiB")
    return result


def import_ld(xml: str, *, program_name: str | None = None, cycle_ms: int | None = None,
              map_io: bool = False) -> str:
    """Return a complete ST program and task from decoded PLCopen XML.

    Arguments and ValueError conditions follow parse_ld. No file writes,
    compiler, adapter, network or hardware access.
    """
    return parse_ld(xml, program_name=program_name, cycle_ms=cycle_ms, map_io=map_io)["source"]
