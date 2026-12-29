"""Export a deliberately bounded Boolean ST subset as LD XML and SVG.

This is an offline SDK conversion tool, not a PLC compiler or device driver.
Default mode accepts combinational BOOL assignments. Extended mode additionally
preserves scan order, supports XOR, feedback and guarded Boolean assignments.
Arithmetic, calls and loops are refused. PLCopen XML uses the public TC6 2.01
namespace. Internal structural checks do not prove XSD conformance or support
for import and compilation by a particular vendor.
See PLCopen's language-conversion FAQ and IEC 61131-10 scope in ST_TO_LADDER.md.
No device, network, CPU control or existing source file is modified.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import xml.etree.ElementTree as ET

NS = "http://www.plcopen.org/xml/tc6_0201"
SVG = "http://www.w3.org/2000/svg"
MAX_BRANCHES = 256
MAX_CONTACTS = 128
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}\Z")
_WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
_TASK_LITERAL = re.compile(r"(?:T#[0-9]{1,4}ms|0)\b", re.I | re.ASCII)
_WORDS = {"AND", "OR", "NOT", "TRUE", "FALSE", "PROGRAM", "END_PROGRAM",
          "VAR", "VAR_INPUT", "VAR_OUTPUT", "END_VAR", "BOOL"}
_EXTENDED_WORDS = _WORDS | {"XOR", "IF", "THEN", "ELSIF", "ELSE", "END_IF",
                            "CONFIGURATION", "END_CONFIGURATION", "RESOURCE",
                            "END_RESOURCE", "TASK", "WITH", "ON"}


class LadderError(ValueError):
    """Unsupported or invalid source; conversion stops before writing files."""


@dataclass(frozen=True)
class Expr:
    op: str
    value: str | bool | None = None
    args: tuple["Expr", ...] = ()


@dataclass(frozen=True)
class Variable:
    name: str
    scope: str
    initial: bool = False


@dataclass(frozen=True)
class Rung:
    target: str
    expression: Expr
    storage: str = "none"


@dataclass(frozen=True)
class LadderProgram:
    name: str
    variables: tuple[Variable, ...]
    rungs: tuple[Rung, ...]
    source_sha256: str
    extended: bool = False
    source_cycle_ms: int | None = None


def _tokens(source: str, *, extended=False) -> list[str]:
    if not isinstance(source, str) or not source.strip() or len(source.encode()) > 131072:
        raise LadderError("source must be nonempty UTF-8 text of at most 128 KiB")
    out, i = [], 0
    while i < len(source):
        if source[i].isspace():
            i += 1
        elif source.startswith("//", i):
            end = source.find("\n", i)
            i = len(source) if end < 0 else end + 1
        elif source.startswith("(*", i):
            depth, i = 1, i + 2
            while depth and i < len(source):
                if source.startswith("(*", i):
                    depth, i = depth + 1, i + 2
                elif source.startswith("*)", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            if depth:
                raise LadderError("unterminated ST comment")
        elif source.startswith(":=", i):
            out.append(":="); i += 2
        elif extended and source.startswith("<>", i):
            out.append("<>"); i += 2
        elif source[i] in ";:,()" or (extended and source[i] in "&="):
            out.append(source[i]); i += 1
        else:
            match = (extended and _TASK_LITERAL.match(source, i)) or _WORD.match(source, i)
            if not match:
                raise LadderError(f"unsupported token at character {i}: {source[i:i+12]!r}")
            word = match.group()
            if len(word) > 64:
                raise LadderError("identifiers are limited to 64 characters")
            out.append(word); i += len(word)
        if len(out) > 32768:
            raise LadderError("source exceeds token bound")
    return out


class _Parser:
    def __init__(self, source, name, *, extended=False):
        if type(extended) is not bool:
            raise LadderError("extended must be a boolean")
        self.extended = extended
        self.words = _EXTENDED_WORDS if extended else _WORDS
        self.source, self.tokens, self.at = source, _tokens(source, extended=extended), 0
        self.name = name
        self.variables: dict[str, Variable] = {}
        self.declared = False
        self.branch_budget = 32768

    def peek(self):
        return self.tokens[self.at].upper() if self.at < len(self.tokens) else ""

    def take(self, expected=None):
        if self.at >= len(self.tokens):
            raise LadderError(f"expected {expected or 'token'}, reached end of source")
        value = self.tokens[self.at]
        if expected is not None and value.upper() != expected:
            raise LadderError(f"expected {expected}, got {value!r}")
        self.at += 1
        return value

    def identifier(self):
        name = self.take()
        if not _NAME.fullmatch(name) or name.upper() in self.words:
            raise LadderError(f"expected a variable identifier, got {name!r}")
        return name

    def expr(self, depth=0):
        if depth > 64:
            raise LadderError("expression nesting exceeds 64")
        left = self.exclusive_or(depth)
        while self.peek() == "OR":
            self.take(); left = Expr("or", args=(left, self.exclusive_or(depth)))
        return left

    def exclusive_or(self, depth):
        # MatIEC stage1_2/iec_bison.yy: OR < XOR < AND < equality < NOT.
        left = self.conjunction(depth)
        while self.extended and self.peek() == "XOR":
            self.take()
            left = Expr("xor", args=(left, self.conjunction(depth)))
        return left

    def conjunction(self, depth):
        left = self.equality(depth)
        while self.peek() in ("AND", "&"):
            self.take(); left = Expr("and", args=(left, self.equality(depth)))
        return left

    def equality(self, depth):
        left = self.atom(depth)
        while self.peek() in ("=", "<>"):
            op = self.take()
            # Every operand in this subset is a BOOL.
            left = Expr("xor", args=(left, self.atom(depth)))
            if op == "=":
                left = Expr("not", args=(left,))
        return left

    def atom(self, depth):
        if depth > 64:
            raise LadderError("expression nesting exceeds 64")
        kind = self.peek()
        if kind == "NOT":
            self.take(); return Expr("not", args=(self.atom(depth + 1),))
        if kind == "(":
            self.take(); value = self.expr(depth + 1); self.take(")"); return value
        if kind in ("TRUE", "FALSE"):
            self.take(); return Expr("literal", value=kind == "TRUE")
        return Expr("variable", value=self.identifier())

    def assignment(self, gate=None):
        target = self.identifier()
        self.take(":=")
        value = self.expr()
        self.take(";")
        if gate is None:
            return Rung(target, value)
        if value.op == "literal":
            return Rung(target, gate, "set" if value.value else "reset")
        # Ordinary coils write even when open. If ST skips this write, a
        # parallel holding path must preserve the previous value instead.
        update = Expr("and", args=(gate, value))
        hold = Expr("and", args=(Expr("not", args=(gate,)), Expr("variable", target)))
        return Rung(target, Expr("or", args=(update, hold)))

    def conditional(self):
        """Lower one IF with assignment-only arms, retaining first-match priority."""
        self.take("IF")
        branches = []
        remaining = None
        guards = set()
        start = self.at
        while True:
            if self.peek() == "ELSE" and remaining is not None:
                self.take()
                gate = remaining
                last = True
            else:
                if remaining is not None:
                    self.take("ELSIF")
                test = self.expr()
                self.take("THEN")
                guards.update(name.casefold() for name in _references(test))
                gate = test if remaining is None else Expr("and", args=(remaining, test))
                failed = Expr("not", args=(test,))
                remaining = failed if remaining is None else Expr("and", args=(remaining, failed))
                last = False
            while True:
                branches.append(self.assignment(gate))
                # Previous guards reappear in each generated network. Bound
                # this before copying names and canonicalizing expressions.
                self.branch_budget -= self.at - start
                if self.branch_budget < 0:
                    raise LadderError("conditional expansion exceeds token budget")
                if len(branches) > 128:
                    raise LadderError("at most 128 networks are supported")
                if self.peek() in ("ELSIF", "ELSE", "END_IF"):
                    break
            if last or self.peek() not in ("ELSIF", "ELSE"):
                break
        self.take("END_IF")
        self.take(";")
        # Each later LD network re-reads the prior conditions. If an earlier
        # arm can change one of those operands, that can enable a second arm.
        if any(r.target.casefold() in guards for r in branches[:-1]):
            raise LadderError("earlier IF assignments cannot modify a branch condition")
        return branches

    def configuration(self):
        """Recognize the SDK's single-task suffix exactly. Export the POU only."""
        for expected in ("CONFIGURATION CONFIG0 RESOURCE RES0 ON PLC TASK SCAN "
                         "( INTERVAL :=").split():
            self.take(expected)
        interval = self.take().upper()
        if not re.fullmatch(r"T#[0-9]{1,4}MS", interval) or not 1 <= int(interval[2:-2]) <= 1000:
            raise LadderError("open-linux scan interval must be T#1ms through T#1000ms")
        for expected in (", PRIORITY := 0 ) ; PROGRAM INSTANCE0 WITH SCAN : MAIN ; "
                         "END_RESOURCE END_CONFIGURATION").split():
            self.take(expected)
        return int(interval[2:-2])

    def parse(self):
        wrapped = self.peek() == "PROGRAM"
        if wrapped:
            self.take(); declared_name = self.identifier()
            self.name = self.name or declared_name
        self.name = self.name or "Main"
        if not isinstance(self.name, str) or not _NAME.fullmatch(self.name) or self.name.upper() in self.words:
            raise LadderError("program name must be an IEC identifier")
        while self.peek() in ("VAR", "VAR_INPUT", "VAR_OUTPUT"):
            scope = self.take().upper(); self.declared = True
            while self.peek() != "END_VAR":
                names = [self.identifier()]
                while self.peek() == ",":
                    self.take(); names.append(self.identifier())
                self.take(":"); self.take("BOOL")
                initial = False
                if self.peek() == ":=":
                    self.take(); literal = self.take().upper()
                    if literal not in ("TRUE", "FALSE"):
                        raise LadderError("BOOL initializers must be TRUE or FALSE")
                    initial = literal == "TRUE"
                self.take(";")
                for name in names:
                    if name.casefold() in self.variables:
                        raise LadderError(f"duplicate variable {name}")
                    self.variables[name.casefold()] = Variable(name, scope, initial)
            self.take("END_VAR")
        rungs = []
        while self.peek() and self.peek() != "END_PROGRAM":
            if self.extended and self.peek() == "IF":
                rungs.extend(self.conditional())
            else:
                rungs.append(self.assignment())
            if len(rungs) > 128:
                raise LadderError("at most 128 networks are supported")
        cycle = None
        if wrapped:
            self.take("END_PROGRAM")
            if self.extended and declared_name.upper() == "MAIN" and self.peek() == "CONFIGURATION":
                cycle = self.configuration()
        if self.peek():
            raise LadderError("unexpected source after program body")
        if not rungs:
            raise LadderError("at least one BOOL assignment is required")
        targets = [r.target.casefold() for r in rungs]
        if not self.extended and len(targets) != len(set(targets)):
            raise LadderError("multiple assignments to one coil are not supported")
        refs = {name.casefold() for rung in rungs for name in _references(rung.expression)}
        if not self.extended and refs.intersection(targets):
            raise LadderError("stateful/write-read networks require function-block design; not converted")
        for name in [r.target for r in rungs] + [n for r in rungs for n in _references(r.expression)]:
            if self.declared and name.casefold() not in self.variables:
                raise LadderError(f"undeclared variable {name}")
            if name.casefold() not in self.variables:
                self.variables[name.casefold()] = Variable(name, "VAR_OUTPUT" if name.casefold() in targets else "VAR_INPUT")
        for rung in rungs:
            if self.variables[rung.target.casefold()].scope == "VAR_INPUT":
                raise LadderError("a coil cannot write a VAR_INPUT in this subset")
        def canonical(expr):
            return Expr(expr.op, self.variables[str(expr.value).casefold()].name if expr.op == "variable" else expr.value,
                        tuple(canonical(arg) for arg in expr.args))
        program = LadderProgram(self.name, tuple(self.variables.values()),
            tuple(Rung(self.variables[r.target.casefold()].name, canonical(r.expression), r.storage)
                  for r in rungs),
            hashlib.sha256(self.source.encode()).hexdigest(), self.extended, cycle)
        # Enforce expansion bounds before building any export artifact.
        paths = contacts = 0
        for rung in program.rungs:
            branches = _paths(rung.expression)
            paths += len(branches)
            contacts += sum(map(len, branches))
            if paths > 1024 or contacts > 4096:
                raise LadderError("program expansion exceeds 1024 paths or 4096 contacts")
        return program


def _references(expr):
    if expr.op == "variable":
        yield expr.value
    for arg in expr.args:
        yield from _references(arg)


def parse_boolean_st(source: str, program_name: str | None = None, *, extended=False) -> LadderProgram:
    """Parse the documented Boolean subset; reject unsupported semantics.

    Source may be one PROGRAM with BOOL declarations or assignment statements.
    Set extended=True to opt into ordered networks and S/R coils. An optional
    program_name overrides the exported POU name, never the source task binding.
    No files/devices are accessed. Raises LadderError before any export write.
    """
    try:
        return _Parser(source, program_name, extended=extended).parse()
    except RecursionError as error:
        raise LadderError("expression is too complex") from error


def _paths(expr, negated=False):
    """NNF/DNF contacts; parallel paths implement OR, series contacts AND."""
    # XOR needs both polarities of each input. Re-use each XOR result within
    # this expansion so even a long chain of cancelling terms stays bounded.
    cache = {}

    def expand(node, inverse):
        if node.op == "literal":
            return [()] if bool(node.value) != inverse else []
        if node.op == "variable":
            return [((str(node.value), inverse),)]
        if node.op == "not":
            return expand(node.args[0], not inverse)
        left, right = node.args
        if node.op == "xor":
            key = (id(node), inverse)
            if key not in cache:
                first = _combine(expand(left, False), expand(right, not inverse), series=True)
                second = _combine(expand(left, True), expand(right, inverse), series=True)
                cache[key] = _combine(first, second, series=False)
            return cache[key]
        if node.op not in ("and", "or"):
            raise LadderError(f"unsupported Boolean operation {node.op!r}")
        return _combine(expand(left, inverse), expand(right, inverse),
                        series=(node.op == "and") != inverse)

    return expand(expr, negated)


def _combine(first, second, *, series):
    if not series:
        result = first + second
    else:
        if len(first) * len(second) > MAX_BRANCHES:
            raise LadderError("parallel expansion exceeds 256 branches; use a function block")
        result = []
        for left in first:
            for right in second:
                merged = dict(left)
                if any(name in merged and merged[name] != inv for name, inv in right):
                    continue
                merged.update(right)
                if len(merged) > MAX_CONTACTS:
                    raise LadderError("a branch exceeds 128 contacts")
                result.append(tuple(merged.items()))
    result = list(dict.fromkeys(result))
    if len(result) > MAX_BRANCHES:
        raise LadderError("parallel expansion exceeds 256 branches; use a function block")
    return [()] if () in result else result


def evaluate_program(program: LadderProgram, values: dict[str, bool]) -> dict[str, bool]:
    """Evaluate one ordered Boolean scan for offline verification.

    Variable names are case-insensitive; omitted variables use declared BOOL
    initial values (FALSE by default). Values must be explicit bool instances.
    Unknown names, duplicate spellings or invalid values raise LadderError.
    Returns all targeted coils (including locals). To carry state, merge that
    result with the next scan's inputs. No caller values or devices are changed.
    """
    environment = {v.name.casefold(): v.initial for v in program.variables}
    seen = set()
    for name, value in values.items():
        key = name.casefold()
        if key not in environment or key in seen or type(value) is not bool:
            raise LadderError("values require unique declared names and explicit booleans")
        environment[key] = value; seen.add(key)
    def run(expr):
        if expr.op == "variable": return environment[str(expr.value).casefold()]
        if expr.op == "literal": return bool(expr.value)
        if expr.op == "not": return not run(expr.args[0])
        if expr.op == "and": return run(expr.args[0]) and run(expr.args[1])
        if expr.op == "xor": return run(expr.args[0]) != run(expr.args[1])
        return run(expr.args[0]) or run(expr.args[1])
    coils = {}
    for rung in program.rungs:
        key = rung.target.casefold()
        power = run(rung.expression)
        # An open set/reset network leaves the coil untouched, including any
        # write earlier in this scan. A normal coil always writes its result.
        if rung.storage == "none":
            environment[key] = power
        elif power:
            environment[key] = rung.storage == "set"
        coils[rung.target] = environment[key]
    return coils


def _node(parent, tag, **attrs):
    return ET.SubElement(parent, f"{{{NS}}}{tag}", {key: str(value) for key, value in attrs.items()})


def _position(parent, x, y, *, relative=False):
    return _node(parent, "relPosition" if relative else "position", x=x, y=y)


def _connect(parent, previous, start, end):
    connection = _node(parent, "connection", refLocalId=previous)
    # Orthogonal bend points are layout only, never additional logic.
    _position(connection, *end); _position(connection, start[0] + 15, end[1])
    _position(connection, start[0] + 15, start[1]); _position(connection, *start)


def _layout(program):
    y, networks = 80, []
    width = max(650, (len(program.name) + 18) * 13)
    for rung in program.rungs:
        paths = _paths(rung.expression)
        # A 12 px monospace label needs roughly 8 px per ASCII character.
        # Keep the spacing local so a long tag widens just its own network.
        longest = max((len(n) for path in paths for n, _ in path), default=0)
        pitch = max(140, 24 + 8 * max(len(rung.target), longest))
        columns = max(map(len, paths), default=1)
        coil = 70 + columns * pitch + pitch // 2
        right = coil + pitch // 2
        networks.append((rung, paths, y, pitch, coil, right))
        width = max(width, right + 32, 40 + (len(rung.target) + 5) * 10)
        y += max(1, len(paths)) * 72 + 100
    return networks, width, y


def to_plcopen_xml(program: LadderProgram) -> str:
    """Build a PLCopen-TC6 LD exchange candidate; vendor import is unverified."""
    ET.register_namespace("", NS)
    project = ET.Element(f"{{{NS}}}project")
    now = datetime.now(timezone.utc).isoformat(timespec="seconds")
    _node(project, "fileHeader", companyName="PLC-IDF", productName="PLC-IDF Boolean LD Export",
          productVersion="1", creationDateTime=now)
    header = _node(project, "contentHeader", name=program.name, modificationDateTime=now)
    coordinate = _node(header, "coordinateInfo")
    for language in ("fbd", "ld", "sfc"):
        _node(_node(coordinate, language), "scaling", x=1, y=1)
    types = _node(project, "types"); _node(types, "dataTypes")
    pou = _node(_node(types, "pous"), "pou", name=program.name, pouType="program")
    interface = _node(pou, "interface")
    variables = list(program.variables)
    false_name, suffix = "_plcidf_false", 0
    while any(v.name.casefold() == false_name.casefold() for v in variables):
        suffix += 1; false_name = f"_plcidf_false_{suffix}"
    if any(not _paths(r.expression) for r in program.rungs): variables.append(Variable(false_name, "VAR", False))
    for scope, tag in (("VAR_INPUT", "inputVars"), ("VAR_OUTPUT", "outputVars"), ("VAR", "localVars")):
        selected = [v for v in variables if v.scope == scope]
        if not selected: continue
        group = _node(interface, tag)
        for variable in selected:
            item = _node(group, "variable", name=variable.name)
            _node(_node(item, "type"), "BOOL")
            _node(_node(item, "initialValue"), "simpleValue", value="true" if variable.initial else "false")
    body = _node(_node(pou, "body"), "LD")
    local_id = 0
    def next_id():
        nonlocal local_id
        local_id += 1
        return local_id
    for rung, raw_paths, y, pitch, coil_center, right_x in _layout(program)[0]:
        paths = raw_paths or [((false_name, False),)]
        height = max(1, len(paths)) * 72
        rail_id = next_id()
        rail = _node(body, "leftPowerRail", localId=rail_id, width=4, height=height)
        _position(rail, 20, y)
        # TC6 2.01 ldObjects extends only the left rail's output with a
        # required string. This rail has a single, unnamed power output.
        _position(_node(rail, "connectionPointOut", formalParameter=""), 4, height // 2, relative=True)
        incoming = []
        for branch, path in enumerate(paths):
            previous, point = rail_id, (24, y + height // 2)
            for column, (variable, negated) in enumerate(path):
                ident = next_id()
                x, cy = 70 + column * pitch + pitch // 2 - 24, y + branch * 72 + 20
                contact = _node(body, "contact", localId=ident, width=48, height=32, negated=str(negated).lower())
                # TC6 XML 2.01 contact/coil executionOrderId and coil storage
                # are documented in ST_TO_LADDER.md. localId is assigned in
                # source order here. Rails leave harmless gaps in that order.
                if program.extended:
                    contact.set("executionOrderId", str(ident))
                _position(contact, x, cy)
                cp = _node(contact, "connectionPointIn"); _position(cp, 0, 16, relative=True)
                _connect(cp, previous, point, (x, cy + 16))
                _position(_node(contact, "connectionPointOut"), 48, 16, relative=True)
                _node(contact, "variable").text = variable
                previous, point = ident, (x + 48, cy + 16)
            incoming.append((previous, point))
        x = coil_center - 24
        cy, coil_id = y + height // 2 - 16, next_id()
        coil = _node(body, "coil", localId=coil_id, width=48, height=32,
                     negated="false", storage=rung.storage)
        if program.extended:
            coil.set("executionOrderId", str(coil_id))
        _position(coil, x, cy)
        cp = _node(coil, "connectionPointIn"); _position(cp, 0, 16, relative=True)
        for previous, point in incoming: _connect(cp, previous, point, (x, cy + 16))
        _position(_node(coil, "connectionPointOut"), 48, 16, relative=True)
        _node(coil, "variable").text = rung.target
        right = _node(body, "rightPowerRail", localId=next_id(), width=4, height=height)
        _position(right, right_x, y)
        cp = _node(right, "connectionPointIn"); _position(cp, 0, height // 2, relative=True)
        _connect(cp, coil_id, (x + 48, cy + 16), (right_x, y + height // 2))
    _node(_node(project, "instances"), "configurations")
    ET.indent(project)
    xml = ET.tostring(project, encoding="unicode", xml_declaration=True)
    validate_plcopen_xml(xml)
    return xml


def validate_plcopen_xml(xml: str) -> dict:
    """Check generated LD structure/BOOL references, not the official full XSD.

    Raises LadderError on malformed XML, missing elements, duplicate IDs or
    broken connections. The result never asserts vendor import/compilation.
    """
    if "<!DOCTYPE" in xml.upper() or len(xml.encode()) > 8 * 1024 * 1024:
        raise LadderError("DOCTYPE or oversized LD XML is unsupported")
    try: project = ET.fromstring(xml)
    except ET.ParseError as error: raise LadderError("invalid LD XML") from error
    if project.tag != f"{{{NS}}}project": raise LadderError("unexpected PLCopen namespace/root")
    pous = project.findall(f"{{{NS}}}types/{{{NS}}}pous/{{{NS}}}pou")
    if len(pous) != 1 or pous[0].get("pouType") != "program": raise LadderError("one program POU is required")
    pou = pous[0]
    declarations = pou.findall(f"{{{NS}}}interface/*/{{{NS}}}variable")
    variables = {x.get("name") for x in declarations}
    if None in variables or len(variables) != len(declarations): raise LadderError("variable declarations must be unique")
    if any(x.find(f"{{{NS}}}type/{{{NS}}}BOOL") is None for x in declarations): raise LadderError("only BOOL declarations are supported")
    body = pou.find(f"{{{NS}}}body/{{{NS}}}LD")
    if body is None: raise LadderError("LD body required")
    elements = list(body); ids = [e.get("localId") for e in elements]
    if not ids or None in ids or len(ids) != len(set(ids)): raise LadderError("LD local IDs must be unique")
    operators = [e for e in elements if e.tag in (f"{{{NS}}}contact", f"{{{NS}}}coil")]
    if any("executionOrderId" in e.attrib for e in operators):
        previous = 0
        for operator in operators:
            order = operator.get("executionOrderId", "")
            if not re.fullmatch(r"[0-9]{1,20}", order) or not previous < int(order) < 2**64:
                raise LadderError("missing or inconsistent LD execution order")
            previous = int(order)
    for element in elements:
        if element.tag not in {f"{{{NS}}}{name}" for name in ("contact","coil","leftPowerRail","rightPowerRail")}:
            raise LadderError("unsupported LD element")
        if element.find(f"{{{NS}}}position") is None: raise LadderError("LD element position missing")
        if element.tag == f"{{{NS}}}leftPowerRail" and any(
                "formalParameter" not in pin.attrib for pin in element.findall(f"{{{NS}}}connectionPointOut")):
            raise LadderError("left power rail output requires a formalParameter")
        variable = element.find(f"{{{NS}}}variable")
        if element.tag in (f"{{{NS}}}contact", f"{{{NS}}}coil") and (
                variable is None or variable.text not in variables):
            raise LadderError("missing or undeclared LD variable")
        if element.tag == f"{{{NS}}}coil" and element.get("storage", "none") not in ("none", "set", "reset"):
            raise LadderError("unsupported coil storage")
        for connection in element.findall(f".//{{{NS}}}connection"):
            if connection.get("refLocalId") not in ids: raise LadderError("broken LD connection")
    coils = [e for e in elements if e.tag == f"{{{NS}}}coil"]
    if not coils: raise LadderError("at least one coil required")
    # Local references must form an acyclic power-flow graph.
    edges = {e.get("localId"): [x.get("refLocalId") for x in e.findall(f".//{{{NS}}}connection")] for e in elements}
    visiting, done = set(), set()
    def visit(ident):
        if ident in visiting: raise LadderError("cyclic LD connection")
        if ident in done: return
        visiting.add(ident)
        for source in edges[ident]: visit(source)
        visiting.remove(ident); done.add(ident)
    for ident in ids: visit(ident)
    return {"ok": True, "kind": "internal-structure", "network_count": len(coils),
            "official_xsd_validated": False, "vendor_import_verified": False}


def to_svg(program: LadderProgram) -> str:
    """Render contacts, series/parallel wires and coils; no scripts/resources."""
    ET.register_namespace("", SVG)
    networks, width, height = _layout(program)
    root = ET.Element(f"{{{SVG}}}svg", {"viewBox": f"0 0 {width} {height}", "role": "img"})
    ET.SubElement(root, f"{{{SVG}}}title").text = f"{program.name}: Boolean ladder diagram"
    ET.SubElement(root, f"{{{SVG}}}desc").text = "Limited Boolean ST export; SVG preview is not a compiled PLC application."
    def element(tag, **attributes): return ET.SubElement(root, f"{{{SVG}}}{tag}", {k: str(v) for k,v in attributes.items()})
    def line(x1,y1,x2,y2): element("line", x1=x1,y1=y1,x2=x2,y2=y2,stroke="#263746",**{"stroke-width":2})
    def text(x, y, label, size=14, *, anchor="start"):
        element("text", x=x, y=y, fill="#172b3a", **{
            "font-family": "monospace", "font-size": size, "text-anchor": anchor}).text = label
    element("rect",x=0,y=0,width=width,height=height,fill="#fff")
    text(20,30,f"{program.name} · Boolean LD",20)
    for number, (rung, paths, y, pitch, coil, rail) in enumerate(networks, 1):
        display = paths or [(("FALSE",False),)]
        rows = len(display)
        right, join = coil - 22, coil - pitch // 2
        center = y+rows*72/2
        text(20,y-15,f"{number}. {rung.target}")
        line(24,y,24,y+rows*72);line(rail,y,rail,y+rows*72)
        line(24,center,70,center);line(70,y+36,70,y+(rows-1)*72+36)
        line(join,y+36,join,y+(rows-1)*72+36)
        for branch,path in enumerate(display):
            cy=y+branch*72+36;previous=70
            for column,(variable,negated) in enumerate(path):
                x = 70 + column * pitch + pitch // 2 - 16
                line(previous,cy,x,cy);line(x,cy-16,x,cy+16);line(x+32,cy-16,x+32,cy+16)
                if negated:line(x-4,cy+20,x+36,cy-20)
                text(x+16,cy-25,variable,12,anchor="middle");previous=x+32
            line(previous,cy,join,cy)
        line(join,center,right+2,center)
        element("path",d=f"M {right+12} {center-17} Q {right-8} {center} {right+12} {center+17}",fill="none",stroke="#263746",**{"stroke-width":2})
        element("path",d=f"M {right+32} {center-17} Q {right+52} {center} {right+32} {center+17}",fill="none",stroke="#263746",**{"stroke-width":2})
        text(coil, center-27, rung.target, 12, anchor="middle")
        if rung.storage != "none":
            text(coil, center+5, "S" if rung.storage == "set" else "R", 16, anchor="middle")
        line(right+42,center,rail,center)
    return ET.tostring(root,encoding="unicode",xml_declaration=True)


def export_ladder(source_text: str, program_name: str | None = None, *, extended=False, typed=False, plcopen=False) -> dict:
    """Return XML, SVG and a JSON model without writing files or contacting a PLC.

    Default/extended modes follow parse_boolean_st. Typed mode uses the
    separate scalar/block exporter with re-import checks. Modes are mutually
    exclusive. plcopen preserves structured transfers and typed data.
    Unsupported syntax, operands or expansion raise ValueError.
    """
    if plcopen:
        if extended or typed:
            raise LadderError("choose only one LD export profile")
        from .plcopen_ld import export_plcopen
        return export_plcopen(source_text, program_name)
    if typed:
        if extended:
            raise LadderError("choose either typed or extended LD")
        from .typed_ladder import export_typed
        return export_typed(source_text, program_name)
    program = parse_boolean_st(source_text, program_name, extended=extended)
    model = {"schema":"plcidf.ladder.boolean.v1","program":program.name,"source_sha256":program.source_sha256,
        "variables":[{"name":v.name,"scope":v.scope,"initial":v.initial} for v in program.variables],
        "networks":[{"target":r.target,"paths":[[{"variable":n,"negated":neg} for n,neg in p] for p in _paths(r.expression)]} for r in program.rungs],
        "validation":"Boolean subset with internal XML structural checks",
        "vendor_import_verified":False,"device_compilation_verified":False}
    if extended:
        model.update(schema="plcidf.ladder.boolean.v2", source_cycle_ms=program.source_cycle_ms,
                     task_exported=False, execution="source-order")
        for number, (network, rung) in enumerate(zip(model["networks"], program.rungs), 1):
            network.update(order=number, storage=rung.storage)
    return {"xml":to_plcopen_xml(program),"svg":to_svg(program),"model":model}


def export_files(source_path: str | Path, output_dir: str | Path, *,
                 program_name=None, extended=False, typed=False, plcopen=False) -> dict:
    """Create three new offline artifacts; never overwrite source or old output.

    program_name, extended, typed and plcopen follow export_ladder. Validates the complete
    source/export before creating the output directory.
    Returns paths and explicit capability limits. Invalid source/path raises;
    execution never talks to a PLC or claims an application has been compiled.
    """
    source,output=Path(source_path),Path(output_dir)
    if output.exists() or output.is_symlink() or not output.parent.is_dir():
        raise FileExistsError("output-dir must be new under an existing parent")
    result = export_ladder(source.read_text(encoding="utf-8-sig"), program_name, extended=extended, typed=typed, plcopen=plcopen)
    output.mkdir()
    outputs={}
    for filename,content in (("program.ld.xml",result["xml"]),("program.ld.svg",result["svg"]),
                             ("ladder.json",json.dumps(result["model"],ensure_ascii=False,indent=2)+"\n")):
        path=output/filename
        with path.open("x",encoding="utf-8") as stream:stream.write(content)
        outputs[filename]=str(path)
    report = {"ok":True,"status":"exported-offline-boolean-ld","source":str(source),"outputs":outputs,
              "network_count":len(result["model"]["networks"]),"vendor_import_verified":False,
              "device_compilation_verified":False,"device_access":False}
    if extended:
        report.update(extended=True, task_exported=False, source_cycle_ms=result["model"]["source_cycle_ms"])
    if typed or plcopen:
        report.update(status="exported-offline-typed-ld", typed=True, task_exported=result["model"]["task_exported"],
                      source_cycle_ms=result["model"]["source_cycle_ms"], reimport_checked=True)
    if plcopen:
        report.update(status="exported-offline-plcopen-ld", profile=result["model"]["schema"])
        for key in ("recursive_functions", "explicit_jumps"):
            if result["model"].get(key):
                report[key] = result["model"][key]
    return report


def main(argv=None):
    parser=argparse.ArgumentParser(description=__doc__)
    sub=parser.add_subparsers(dest="command",required=True)
    export=sub.add_parser("export");export.add_argument("source",type=Path)
    export.add_argument("--output-dir",type=Path,required=True);export.add_argument("--program-name")
    export.add_argument("--extended", action="store_true",
                        help="Allow ordered Boolean networks, feedback, XOR and conditional set/reset")
    args=parser.parse_args(argv)
    try:
        result = export_files(args.source, args.output_dir, program_name=args.program_name,
                              extended=args.extended)
    except (OSError,ValueError) as error:
        print(json.dumps({"ok":False,"status":"not-exported","error":str(error),"device_access":False},ensure_ascii=False));return 1
    print(json.dumps(result,ensure_ascii=False,indent=2));return 0


if __name__=="__main__":raise SystemExit(main())
