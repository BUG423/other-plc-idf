"""Single-project TC6 exchange for source-defined functions and function blocks.

Only ordered, scalar signatures are accepted. Each body is processed through
the regular LD control-flow converter under a transaction-local signature
table. No monkey-patching of standard pins, ST payloads, compiler or device
access. Unknown dependencies, recursion and implicit state are rejected.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from copy import deepcopy
from dataclasses import dataclass
import hashlib
import xml.etree.ElementTree as ET

from .backends.watch import BLOCK_PINS, WATCH_TYPES
from .ladder import NS, SVG
from .ladder_import import _bool, _name, _one, _only, _require
from .ld_functions import FUNCTION_NAMES
from .open_contract import structural_st_text
from .plcopen_types import _attrs
from .watch_logic import _Model


@dataclass(frozen=True)
class Signature:
    """One checked uppercase signature, with ordered input/output pin types."""
    name: str
    kind: str
    inputs: dict[str, str]
    outputs: dict[str, str]
    result: str | None = None


_UNITS: ContextVar[dict[str, Signature] | None] = ContextVar("plcopen_pous", default=None)


def active() -> bool:
    """True inside a single-project multi-POU import or export operation."""
    return _UNITS.get() is not None


def signatures() -> dict[str, Signature]:
    """Return a snapshot of earlier declarations in the current transaction."""
    return dict(_UNITS.get() or {})


def signature(name: str) -> Signature | None:
    """Look up a previous IEC declaration by name, ignoring identifier case."""
    return (_UNITS.get() or {}).get(name.upper())


@contextmanager
def _transaction():
    _require(not active(), "nested multi-POU conversion")
    registry = {}
    token = _UNITS.set(registry)
    try:
        yield registry
    finally:
        _UNITS.reset(token)


def _identity(value):
    name = _name(value)
    extra = {"TYPE", "END_TYPE", "SHL", "SHR", "ROL", "ROR", "TRUNC", "MULTIME", "DIVTIME"}
    src, _, dst = name.upper().partition("_TO_")
    _require(name.upper() not in WATCH_TYPES | BLOCK_PINS.keys() | FUNCTION_NAMES | extra
             and not (src in WATCH_TYPES and dst in WATCH_TYPES),
             f"unsupported POU name or shadowed library function {name}")
    return name


def _parts(source):
    """Split only at top-level lexer tokens, never inside comments or literals."""
    _require(isinstance(source, str) and 0 < len(source.encode()) <= 128 * 1024, "invalid ST size")
    clean = structural_st_text(source, reject_strings=True)
    model = _Model(clean)
    words = model.words
    _require(0 < len(words) <= 32768, "invalid POU source size")

    def mark():
        return model.tokens[model.at].start() if model.at < len(words) else len(source)

    def until(word):
        while model.peek() and model.peek() != word:
            _require(model.peek() not in {"PROGRAM", "FUNCTION", "FUNCTION_BLOCK",
                                         "END_PROGRAM", "END_FUNCTION", "END_FUNCTION_BLOCK"},
                     "nested or unterminated POU")
            model.take()
        _require(model.peek() == word, f"missing {word}")
        offset = mark()
        model.take()
        return offset

    while model.peek() == "TYPE":
        model.take()
        until("END_TYPE")
    prefix = source[:mark()]
    units = []
    while model.peek() in {"FUNCTION", "FUNCTION_BLOCK"}:
        _require(len(units) < 63, "at most 63 auxiliary POUs")
        keyword = model.take()
        model.take()
        name = _identity(model.tokens[model.at-1].group())
        result = None
        if keyword == "FUNCTION":
            model.take(":")
            result = model.take()
            _require(result in WATCH_TYPES, "only elementary FUNCTION return types are supported")
        begin = mark()
        end = until("END_" + keyword)
        units.append((name, result, source[begin:end]))
    _require(units and model.peek() == "PROGRAM", "expected helper POUs followed by a single PROGRAM")
    return prefix, units, source[mark():], set(words)


def _virtual(names):
    # The temporary PROGRAM name is internal. A function result is a writable
    # variable with the function's actual name, not the PROGRAM identifier.
    i = 1
    while f"LDPOU{i}" in names:
        i += 1
    return f"LDPOU{i}"


def _signature(pou, registered):
    """Read scalar signatures from a namespace-stripped, checked TC6 POU."""
    name = _identity(pou.get("name")).upper()
    kind = pou.get("pouType")
    _require(name not in registered and kind in ("function", "functionBlock"),
             "duplicate or unsupported auxiliary POU")
    _only(pou, "interface", "body")
    interface = _one(pou, "interface")
    _only(interface, "returnType", "inputVars", "outputVars", "localVars")
    _require(not interface.findall(".//variable[@address]"), "no physical I/O in auxiliary POUs")
    fields, outputs = {}, {}
    for group in interface:
        if group.tag not in ("inputVars", "outputVars"):
            continue
        dest = fields if group.tag == "inputVars" else outputs
        for variable in group:
            formal = _name(variable.get("name")).upper()
            _require(formal not in fields and formal not in outputs and formal != name,
                     "duplicate or conflicting POU pin")
            typ = _one(variable, "type")
            _require(len(typ) == 1 and typ[0].tag in WATCH_TYPES, "custom POU pins must be elementary")
            dest[formal] = typ[0].tag
    _require(1 <= len(fields) <= 64 and len(outputs) <= 64, "expected 1..64 scalar POU inputs")
    returned = _one(interface, "returnType", optional=True)
    result = None
    if kind == "function":
        _require(not outputs and returned is not None and len(returned) == 1 and not returned.attrib
                 and returned[0].tag in WATCH_TYPES and not len(returned[0]) and not returned[0].attrib,
                 "FUNCTION must return one scalar and have no VAR_OUTPUT")
        _attrs(returned)
        _attrs(returned[0])
        _require(not any(_bool(group.get(flag, "false")) for group in interface
                         for flag in ("retain", "nonretain")), "no retention qualifiers in FUNCTION")
        result = returned[0].tag
        for var in interface.findall("localVars/variable/type/derived"):
            ref = var.get("name", "").upper()
            _require(ref not in BLOCK_PINS and ref not in registered, "stateful FB inside FUNCTION")
    else:
        _require(returned is None, "FUNCTION_BLOCK cannot have a returnType")
    body = _one(pou, "body")
    _only(body, "LD")
    ld = _one(body, "LD")
    if result:
        _require(any((target.text or "").strip().upper() == name
                     for path in ("outVariable/expression", "coil/variable")
                     for target in ld.findall(path)), "missing assignment to function result")
    return Signature(name, kind, fields, outputs, result)


def _return_field(name, result):
    return f"VAR_OUTPUT\n    {name} : {result};\nEND_VAR\n"


def _restore_helper(pou, name, result):
    """Remove the virtual result declaration, replacing it by TC6 returnType."""
    q = f"{{{NS}}}"
    pou.set("pouType", "function" if result else "functionBlock")
    pou.set("name", name)
    if result:
        interface = _one(pou, q + "interface")
        first = interface[0]
        _require(first.tag == q + "outputVars" and len(first) == 1 and first[0].get("name") == name,
                 "invalid function result field")
        interface.remove(first)
        return_type = ET.Element(q + "returnType")
        ET.SubElement(return_type, q + result)
        interface.insert(0, return_type)
    bare = deepcopy(pou)
    for element in bare.iter():
        element.tag = element.tag.removeprefix(q)
    return bare


def _picture(pages):
    """Stack trusted generated schematics without mixing POU-local wire IDs."""
    svg = ET.Element("svg", xmlns=SVG, style="background:#fafcff")
    top = width = 0
    for name, page in pages:
        root = ET.fromstring(page)
        width = max(width, int(root.get("width")))
        group = ET.SubElement(svg, "g", transform=f"translate(0 {top})")
        for node in root.iter():
            node.tag = node.tag.removeprefix(f"{{{SVG}}}")
        title = root.find("text")
        if title is not None:
            title.text = "PLC-IDF    /    " + name + "    ·    LD"
        group.extend(root)
        top += int(root.get("height")) + 12
    svg.set("width", str(width))
    svg.set("height", str(top))
    return ET.tostring(svg, encoding="unicode", xml_declaration=True)


def export_pous(source: str, program_name=None, *, signals=None):
    """Convert ordered auxiliary POUs plus one PROGRAM to XML, SVG and a model.

    program_name and signals affect only the final program. Functions expose
    a single elementary returnType. Blocks have scalar inputs and outputs.
    Raises ValueError on unsupported declarations, calls or size. Purely local.
    """
    from .plcopen_ld import export_flow
    from .ladder_import import parse_ld

    prefix, units, main, occupied = _parts(source)
    virtual = _virtual(occupied)
    children, pages, networks = [], [], []
    total = 0
    with _transaction() as registry:
        for name, result, body in units:
            stub = _return_field(name, result) if result else ""
            wrapped = prefix + f"PROGRAM {virtual}\n" + stub + body + "\nEND_PROGRAM"
            exported = export_flow(wrapped)
            total += len(exported["xml"].encode())
            _require(total <= 4*1024*1024, "auxiliary LD XML exceeds 4 MiB")
            project = ET.fromstring(exported["xml"])
            child = project.find(f".//{{{NS}}}pou")
            info = _signature(_restore_helper(child, name, result), registry)
            registry[info.name] = info
            children.append(child)
            pages.append((name, exported["svg"]))
            networks.extend(dict(row, pou=name) for row in exported["model"]["networks"])
        exported = export_flow(prefix + main, program_name, signals=signals)
        model = exported["model"]
        _require(model["program"].upper() not in registry, "program name conflicts with an auxiliary POU")
        pages.append((model["program"], exported["svg"]))
        networks.extend(dict(row, pou=model["program"]) for row in model["networks"])
        project = ET.fromstring(exported["xml"])
        pous = project.find(f".//{{{NS}}}pous")
        pous[:0] = children
    ET.register_namespace("", NS)
    ET.indent(project)
    xml = ET.tostring(project, encoding="unicode", xml_declaration=True)
    _require(len(xml.encode()) <= 4 * 1024 * 1024, "LD XML exceeds 4 MiB")
    parsed = parse_ld(xml)
    model.update(source_sha256=hashlib.sha256(source.encode()).hexdigest(), networks=networks,
                 reimport_sha256=hashlib.sha256(parsed["source"].encode()).hexdigest(),
                 pous=[{"name": p.get("name"), "kind": p.get("pouType")} for p in pous])
    return {"xml": xml, "svg": _picture(pages), "model": model}


def read_pous(root, pou, ld, name, map_io=False):
    """Decode sanitized ordered helper POUs and the selected PROGRAM.

    Match read_flow's result shape: declaration prefix, MAIN fields, logical
    address map, body lines and total network count. Only the program may
    request explicit offline map_io. Reject ambiguous types or ordering with
    ValueError. The supplied XML nodes are never changed.
    """
    from .plcopen_ld import read_flow

    helpers = [unit for unit in root.findall("types/pous/pou") if unit is not pou]
    _require(1 <= len(helpers) <= 63, "expected 1..63 auxiliary POUs")
    names = {item.get("name", "").upper() for item in root.iter()}
    type_names = {item.get("name", "").upper() for item in root.findall("types/dataTypes/dataType")}
    virtual = _virtual(names)
    units, count = [], 0
    with _transaction() as registry:
        for child in helpers:
            info = _signature(child, registry)
            _require(info.name not in type_names | {name.upper(), pou.get("name", "").upper()},
                     "POU name conflicts with type or program")
            original = child.get("name")
            copy = deepcopy(child)
            interface = _one(copy, "interface")
            marker = "FUNCTION_BLOCK"
            if info.result:
                marker = "FUNCTION"
                interface.remove(_one(interface, "returnType"))
                group = ET.Element("outputVars")
                out = ET.SubElement(group, "variable", name=original)
                ET.SubElement(ET.SubElement(out, "type"), info.result)
                interface.insert(0, group)
            helper_ld = _one(_one(copy, "body"), "LD")
            header, _, _, body, size = read_flow(root, copy, helper_ld, virtual)
            _, sep, declarations = header.partition("PROGRAM " + virtual + "\n")
            _require(sep, "missing internal program declaration")
            result = ""
            if info.result:
                stub = _return_field(original, info.result)
                _require(declarations.startswith(stub), "invalid return type declaration")
                declarations = declarations[len(stub):]
                result = " : " + info.result
            unit = (f"{marker} {original}{result}\n" + declarations
                    + "\n".join(body) + f"\nEND_{marker}\n\n")
            units.append(unit)
            count += size
            _require(sum(map(len, units)) <= 512 * 1024, "auxiliary units exceed 512 KiB")
            registry[info.name] = info
        header, fields, mappings, statements, size = read_flow(root, pou, ld, name, map_io)
        types, mark, declarations = header.partition("PROGRAM " + name + "\n")
        _require(mark, "missing final program")
        return types + "".join(units) + mark + declarations, fields, mappings, statements, size + count
