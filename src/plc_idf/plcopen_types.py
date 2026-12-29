"""Typed PLCopen declarations for a single periodic ST program.

Read and write the TC6 2.01 dataTypes and interface elements, independently
of the task and LD graph. Scalar initializers and IEC storage qualifiers are
preserved. No arbitrary ST expressions, vendor type extensions, address
bindings or FB bodies are embedded. No I/O, compiler or device is involved.
"""
from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
import math
import re
import struct
import xml.etree.ElementTree as ET

from .backends.watch import BLOCK_PINS, WATCH_TYPES, _WATCH_INT
from .ladder import LadderError, NS
from .ladder_import import _Field, _SCOPES, _bool, _fields, _literal, _name, _one, _only, _require
from .open_contract import INTEGER_RANGES, structural_st_text, validate_signals
from .watch_logic import _Model, _Unsupported

_GROUPS = {**_SCOPES, "inOutVars": "VAR_IN_OUT"}
_TAGS = {scope: tag for tag, scope in _GROUPS.items()}
_FLAGS = {"RETAIN": "retain", "NON_RETAIN": "nonretain", "CONSTANT": "constant"}
_INTS = INTEGER_RANGES | _WATCH_INT
_MAX = 128 * 1024


def _identifier(value):
    name = _name(value)
    _require(name.upper() not in WATCH_TYPES | BLOCK_PINS.keys() | {"TYPE", "END_TYPE"},
             f"reserved IEC declaration name {name}")
    return name


def _scalar(text, kind):
    """Validate one elementary initializer and return an unambiguous ST literal."""
    _require(isinstance(text, str) and 0 < len(text) <= 96 and text.isascii(),
             "invalid scalar initializer")
    if kind in ("BOOL", "TIME"):
        return _literal(text, kind)
    number = text.upper().removeprefix(kind + "#")
    if kind in _INTS:
        if re.fullmatch(r"[+-]?[0-9]+(?:_[0-9]+)*", number):
            value = int(number)
        else:
            match = re.fullmatch(r"(2|8|16)#([0-9A-F]+(?:_[0-9A-F]+)*)", number)
            _require(match, f"invalid {kind} initializer")
            value = int(match[2], int(match[1]))
        low, high = _INTS[kind]
        _require(low <= value <= high, f"{kind} initializer out of range")
        if kind in ("BYTE", "WORD", "DWORD"):
            return f"16#{value:X}"
        return str(value)
    _require(kind in ("REAL", "LREAL") and re.fullmatch(
        r"[+-]?[0-9]+(?:_[0-9]+)*(?:\.[0-9]+)?(?:E[+-]?[0-9]{1,3})?", number),
        f"unsupported initializer for {kind}")
    number = number.replace("_", "")
    value = float(number)
    if kind == "REAL":
        try:
            value = struct.unpack("!f", struct.pack("!f", value))[0]
        except OverflowError as error:
            raise LadderError("REAL initializer out of range") from error
    _require(math.isfinite(value) and (value != 0 or Decimal(number) == 0),
             f"{kind} initializer out of range")
    mantissa, sep, exponent = number.removeprefix("+").partition("E")
    return mantissa + ("" if "." in mantissa else ".0") + sep + exponent


def _attrs(node, *allowed):
    _require(not node.attrib.keys() - {"globalId", *allowed}, f"unsupported {node.tag} attributes")
    _require(not (node.text or "").strip() and all(not (c.tail or "").strip() for c in node),
             f"unexpected text in {node.tag}")


def _initial(item, kind):
    value = _one(item, "initialValue", optional=True)
    if value is None:
        return None
    _attrs(value)
    _only(value, "simpleValue")
    simple = _one(value, "simpleValue")
    _attrs(simple, "value")
    _only(simple)
    return _scalar(simple.get("value"), kind)


class _Declarations(_Model):
    """Keep source spelling and initial values while reusing the editor lexer."""

    def identifier(self):
        self.take()
        return _identifier(self.tokens[self.at - 1].group())

    def write_spec(self, dest, depth=0):
        _require(depth <= 12, "excessive type nesting")
        kind = self.peek()
        if kind == "ARRAY":
            self.take()
            self.take("[")
            array = ET.SubElement(dest, "array")
            while True:
                low = self._bound()
                self.take("..")
                high = self._bound()
                ET.SubElement(array, "dimension", lower=str(low), upper=str(high))
                if self.peek() != ",":
                    break
                self.take()
            self.take("]")
            self.take("OF")
            self.write_spec(ET.SubElement(array, "baseType"), depth + 1)
        elif kind == "STRUCT":
            _require(dest.tag == "baseType" and depth == 0, "declare a named STRUCT type")
            self.take()
            self.members(ET.SubElement(dest, "struct"), "END_STRUCT")
        elif kind in WATCH_TYPES:
            ET.SubElement(dest, self.take())
        else:
            self.take()
            ET.SubElement(dest, "derived", name=self.tokens[self.at - 1].group())

    def members(self, parent, end):
        tag, typename = ("dataType", "baseType") if end == "END_TYPE" else ("variable", "type")
        start = self.at
        while self.peek() != end:
            names = [self.identifier()]
            while self.peek() == "," and end != "END_TYPE":
                self.take()
                names.append(self.identifier())
            self.take(":")
            item = ET.Element(tag)
            self.write_spec(ET.SubElement(item, typename))
            if self.peek() == ":=":
                self.take()
                first = self.at
                while self.peek() != ";":
                    self.take()
                    _require(self.at - first <= 5, "only simple scalar initializers are supported")
                value = self.span(first, self.at)
                if value.startswith(("-", "+")):
                    value = value[0] + value[1:].lstrip()
                ET.SubElement(ET.SubElement(item, "initialValue"), "simpleValue", value=value)
            self.take(";")
            for name in names:
                self.remaining -= 1
                _require(self.remaining >= 0, "too many PLCopen declarations")
                child = deepcopy(item)
                child.set("name", name)
                parent.append(child)
        _require(self.at != start, "empty IEC declaration list")
        self.take(end)

    def parse_header(self, signals):
        root = ET.Element("project")
        definitions = ET.SubElement(ET.SubElement(root, "types"), "dataTypes")
        self.remaining = 4096
        while self.peek() == "TYPE":
            self.take()
            self.members(definitions, "END_TYPE")
        self.take("PROGRAM")
        original = self.identifier()
        pou = ET.Element("pou")
        interface = ET.SubElement(pou, "interface")
        directions = {}
        if signals is not None:
            for key, names in validate_signals(signals).items():
                direction = "inputVars" if key == "inputs" else "outputVars"
                directions.update({name.upper(): (direction, kind) for name, kind in names.items()})
        while self.peek() in _TAGS:
            tag = _TAGS[self.take()]
            flags = {_FLAGS[self.take()]: "true"} if self.peek() in _FLAGS else {}
            group = ET.Element(tag)
            self.members(group, "END_VAR")
            current = None
            for variable in group:
                target = tag
                name = variable.get("name")
                if name.upper() in directions:
                    target, kind = directions.pop(name.upper())
                    _require(tag in (target, "localVars") and variable.find("type")[0].tag == kind,
                             f"signal type or direction mismatch for {name}")
                if current is None or current.tag != target:
                    current = ET.SubElement(interface, target, flags)
                current.append(variable)
        _require(not directions, "undeclared signal in project interface")
        _require(self.peek() and self.peek() not in {"VAR_GLOBAL", "VAR_TEMP", "VAR_EXTERNAL",
                                                     "VAR_ACCESS", "VAR_IN_OUT", "VAR_CONFIG", "END_VAR"},
                 "unsupported program variable section")
        return original, root, pou


class _Reader:
    def __init__(self):
        self.known = {}
        self.remaining = 4096

    def spec(self, node, *, definition=False, allow_block=False, depth=0):
        _require(depth <= 12 and len(node) == 1, "missing, duplicate or deeply nested IEC type")
        _attrs(node)
        child = node[0]
        if child.tag in WATCH_TYPES:
            _attrs(child)
            _only(child)
            return child.tag
        if child.tag == "derived":
            from .plcopen_pous import signature

            _attrs(child, "name")
            _only(child)
            raw = child.get("name", "")
            name = ".".join(_name(part).upper() for part in raw.split("."))
            earlier = signature(name)
            if name in BLOCK_PINS or earlier and earlier.kind == "functionBlock":
                _require(allow_block, "FB instances must be local program variables")
                return name
            _require(name in self.known, f"unknown or forward IEC type {name}")
            return self.known[name]
        _attrs(child)
        if child.tag == "array":
            _only(child, "dimension", "baseType")
            dims = child.findall("dimension")
            _require(1 <= len(dims) <= 8, "expected 1..8 array dimensions")
            parts, size = [], 1
            for dim in dims:
                _attrs(dim, "lower", "upper")
                _only(dim)
                limits = [dim.get(k, "") for k in ("lower", "upper")]
                _require(all(re.fullmatch(r"[+-]?[0-9]{1,10}", x) for x in limits),
                         "array bounds must be integer constants")
                low, high = map(int, limits)
                size *= high - low + 1
                _require(-(2**31) <= low <= high < 2**31 and size <= 4096, "invalid or oversized array")
                parts.append(f"{low}..{high}")
            base = self.spec(_one(child, "baseType"), depth=depth + 1)
            return f"ARRAY[{', '.join(parts)}] OF {base}"
        _require(definition and child.tag == "struct", f"unsupported PLCopen type {child.tag}")
        _only(child, "variable")
        _require(len(child), "empty structure")
        members, names = ["STRUCT"], set()
        for variable in child:
            field = self.member(variable, "STRUCT")
            _require(field.name.upper() not in names, "duplicate structure member")
            names.add(field.name.upper())
            members.append("        " + _declaration(field))
        return "\n".join([*members, "    END_STRUCT"])

    def member(self, variable, scope):
        self.remaining -= 1
        _require(self.remaining >= 0, "too many PLCopen declarations")
        _only(variable, "type", "initialValue")
        _attrs(variable, "name", *(() if scope == "STRUCT" else ("address",)))
        name = _identifier(variable.get("name"))
        kind = self.spec(_one(variable, "type"), allow_block=scope == "VAR")
        return _Field(name, scope, kind, _initial(variable, kind))


def _declaration(field):
    initial = "" if field.initial is None else " := " + field.initial
    return f"{field.name} : {field.kind}{initial};"


def read_types(root, pou, name: str, map_io=False):
    """Convert namespace-stripped TC6 declarations to a bounded ST header.

    The returned tuple contains the ST header through END_VAR, uppercase-keyed
    root fields and original addresses by name. map_io explicitly remaps only
    non-aliased BOOL I/Q bits to memory. Invalid input raises ValueError.
    Input elements are not modified. No file, compiler or controller access.
    """
    from .plcopen_pous import owner, signature

    _require(type(map_io) is bool, "map_io must be boolean")
    name = _identifier(name)
    _require(not signature(name), "program name conflicts with an instruction")
    reader, fields, lines = _Reader(), {}, []
    definitions = _one(_one(root, "types"), "dataTypes", optional=True)
    if definitions is not None:
        _attrs(definitions)
    if definitions is not None and len(definitions):
        _only(definitions, "dataType")
        lines.append("TYPE")
        for definition in definitions:
            _attrs(definition, "name")
            _only(definition, "baseType")
            identity = _identifier(definition.get("name"))
            _require(identity.upper() not in reader.known and identity.upper() != name.upper()
                     and signature(identity) is None,
                     "duplicate or conflicting IEC type")
            desc = reader.spec(_one(definition, "baseType"), definition=True)
            lines.append(f"    {identity} : {desc};")
            reader.known[identity.upper()] = identity
        lines.append("END_TYPE\n")
    lines.append("PROGRAM " + name)
    interface = _one(pou, "interface")
    _attrs(interface)
    _only(interface, *_GROUPS)
    # Delegate physical bit address interpretation and alias checks to the
    # existing importer. Unlocated fields may use wider or aggregate types.
    located = ET.Element("interface")
    for group in interface:
        members = [item for item in group if "address" in item.attrib]
        if members:
            ET.SubElement(located, group.tag, group.attrib).extend(members)
    bound, mappings = _fields(located, map_io) if len(located) else ({}, {})
    for group in interface:
        _attrs(group, "name", *_FLAGS.values(), "persistent", "nonpersistent")
        _only(group, "variable")
        _require(not any(_bool(group.get(k, "false")) for k in ("persistent", "nonpersistent")),
                 "unsupported persistent qualifier")
        flags = [flag for flag, attr in _FLAGS.items() if _bool(group.get(attr, "false"))]
        _require(len(flags) <= 1 and (flags != ["CONSTANT"] or group.tag == "localVars"),
                 "unsupported or conflicting variable qualifiers")
        if group.tag == "inOutVars":
            _require(owner() and not flags and len(group), "VAR_IN_OUT requires an unqualified helper interface")
        current = None
        for item in group:
            address = bound.get(item.get("name", "").upper())
            scope = address.scope if address else _GROUPS[group.tag]
            field = reader.member(item, scope)
            key = field.name.upper()
            if signature(key):
                _require(owner() and owner().name == key and scope == "VAR_OUTPUT"
                         and owner().result == field.kind, "variable conflicts with an instruction")
            if scope == "VAR_IN_OUT":
                _require(field.initial is None and owner().inouts.get(key) == field.kind,
                         "invalid VAR_IN_OUT type or initializer")
            _require(key not in fields and key != name.upper() and key not in reader.known,
                     "duplicate or conflicting IEC variable")
            fields[key] = field
            if current != scope:
                if current is not None:
                    lines.append("END_VAR")
                lines.append(" ".join([scope, *flags]))
                current = scope
            lines.append("    " + _declaration(field))
        if current is not None:
            lines.append("END_VAR")
    _require(fields, "at least one program variable required")
    header = "\n".join(lines) + "\n"
    _require(len(header.encode()) <= _MAX, "IEC header exceeds 128 KiB")
    # Share the editor's declaration expansion limits and element shape.
    parsed = _Model(header)
    parsed.first = parsed.words.index("PROGRAM")
    parsed.at = parsed.first + 2
    try:
        while parsed.peek():
            _require(parsed.peek() in _TAGS, "invalid reconstructed declaration")
            parsed.declaration()
    except _Unsupported as exc:
        raise LadderError("unsupported, recursive or excessive IEC declaration") from exc
    return header, fields, mappings


def write_types(source: str, drawing, signals=None):
    """Write TC6 types and interface into a fresh drawing, returning name and header.

    source contains one PROGRAM, optionally preceded by TYPE declarations and
    followed by task configuration. The graph writer handles the body and task.
    signals may assign memory directions to ordinary scalar variables. Reject
    missing, ambiguous or unsupported declarations with ValueError before
    mutating the drawing. No controller, file or network operations.
    """
    _require(isinstance(source, str) and 0 < len(source.encode()) <= _MAX, "invalid ST source size")
    code = structural_st_text(source, reject_strings=True)
    model = _Declarations(code)
    _require(model.words.count("PROGRAM") >= 1 and model.words.count("END_PROGRAM") == 1,
             "expected one program POU")
    try:
        original, root, pou = model.parse_header(signals)
    except _Unsupported as exc:
        raise LadderError("malformed or unsupported IEC declaration") from exc
    header, _, _ = read_types(root, pou, drawing.name)
    definitions = drawing.root.find(f"{{{NS}}}types/{{{NS}}}dataTypes")
    _require(definitions is not None and not len(definitions) and not len(drawing.interface),
             "expected fresh PLCopen declaration elements")
    for target, group in ((definitions, root.find("types/dataTypes")), (drawing.interface, pou.find("interface"))):
        for item in group:
            for child in item.iter():
                child.tag = f"{{{NS}}}" + child.tag
            target.append(item)
    return original, header
