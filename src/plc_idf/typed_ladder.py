"""Bounded ST to typed PLCopen LD exchange for one periodic program.

Parse declarations and expressions independently of the display projection.
Emit actual data wires and ordered blocks, never hidden ST payloads. Branch
predicates are captured once. Conditional stateful calls, unsafe speculation,
implicit numeric conversions and unsupported language constructs fail closed.
Input is text, output is XML/SVG/JSON data, with no I/O or execution. This is
the local TC6 exchange subset described in docs/usage/ST_TO_LADDER.md.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
import hashlib
import re
from xml.etree import ElementTree as ET

from .backends.watch import BLOCK_PINS
from .ladder import LadderError, NS, SVG, _node, _position
from .ladder_import import (_Field, _OUTPUTS, _SCALARS, _SCOPES, _literal,
                            _name, _require, _time_ms, parse_ld)
from .ld_functions import function_pins, function_result, function_types
from .open_contract import INTEGER_RANGES, structural_st_text, validate_signals


# Same precedence as the local ST projection. Parsing the operator tree
# directly also preserves grouping and distinguishes XOR from inclusive OR.
_OP = {"OR": (1, "OR"), "XOR": (2, "XOR"), "AND": (3, "AND"), "&": (3, "AND"),
       "=": (4, "EQ"), "<>": (4, "NE"), "<": (5, "LT"), ">": (5, "GT"),
       "<=": (5, "LE"), ">=": (5, "GE"), "+": (6, "ADD"), "-": (6, "SUB"),
       "*": (7, "MUL"), "/": (7, "DIV"), "MOD": (7, "MOD")}
_REAL = r"\d+(?:\.\d+)?(?:E[+-]?\d+)?"
_TOKEN = re.compile(rf"(?:T|TIME)#\d+(?:\.\d+)?(?:MS|S|M|H|D)|"
                    rf"BOOL#(?:TRUE|FALSE)|(?:(?:U?D?INT|REAL)#[+-]?)?{_REAL}|"
                    r"[A-Z_]\w*(?:\.[A-Z_]\w*)?|:=|=>|<>|<=|>=|\.\.|\S", re.I | re.ASCII)
_COMPARE = {"LT", "LE", "GT", "GE", "EQ", "NE"}
_LOGIC = {"AND", "OR", "XOR", "NOT"}
# Only these operations may be evaluated outside their original conditional.
_TOTAL = _COMPARE | _LOGIC | {"MOVE", "SEL", "MIN", "MAX", "LIMIT"}


@dataclass(frozen=True)
class _Term:
    token: str
    args: tuple = ()

    def speculative(self):
        return not self.args or self.token in _TOTAL and all(arg.speculative() for arg in self.args)


@dataclass(frozen=True)
class _Wire:
    key: int
    pin: str
    kind: str
    x: int
    y: int


class _Drawing:
    """Generate an LD graph and schematic from the same ordered connections."""

    def __init__(self, name):
        self.name = name
        self.root = ET.Element(f"{{{NS}}}project")
        now = datetime.now(timezone.utc).isoformat(timespec="seconds")
        _node(self.root, "fileHeader", companyName="PLC-IDF", productName="PLC-IDF",
              productVersion="1", creationDateTime=now)
        header = _node(self.root, "contentHeader", name=name, modificationDateTime=now)
        coordinate = _node(header, "coordinateInfo")
        for language in ("fbd", "ld", "sfc"):
            _node(_node(coordinate, language), "scaling", x=1, y=1)
        types = _node(self.root, "types")
        _node(types, "dataTypes")
        pou = _node(_node(types, "pous"), "pou", name=name, pouType="program")
        self.interface = _node(pou, "interface")
        self.ld = _node(_node(pou, "body"), "LD")
        self.svg = ET.Element("svg", xmlns=SVG, style="background:#fafcff")
        self.y, self.max_x = 60, 680
        self.networks = []
        self.label(22, 25, "PLC-IDF    /    " + self.name + "    ·    LD")

    def label(self, x, y, text, *, color="#16394d"):
        ET.SubElement(self.svg, "text", x=str(x), y=str(y), fill=color,
                      style="font:13px monospace").text = text

    def node(self, tag, x, y, width, height, **attrs):
        key = len(self.ld) + 1
        _require(key <= 8192, "typed LD node limit exceeded")
        if not tag.endswith("PowerRail"):
            attrs["executionOrderId"] = key
        node = _node(self.ld, tag, localId=key, width=width, height=height, **attrs)
        _position(node, x, y)
        self.max_x = max(self.max_x, x + width + 45)
        if tag.endswith("PowerRail"):
            ET.SubElement(self.svg, "path", d=f"M{x} {y}v{height}", stroke="#324e5b", **{"stroke-width":"4"})
        else:
            ET.SubElement(self.svg, "rect", x=str(x), y=str(y), width=str(width), height=str(height),
                          rx="3", stroke="#718d9a", fill="#e7eff8" if tag == "block" else "white")
        return node, key

    def link(self, node, x, y, ref, dy):
        cp = _node(node, "connectionPointIn")
        _position(cp, 0, dy, relative=True)
        conn = _node(cp, "connection", refLocalId=ref.key)
        if ref.pin:
            conn.set("formalParameter", ref.pin)
        bend = ref.x + 14
        for pos in ((x, y+dy), (bend, y+dy), (bend, ref.y), (ref.x, ref.y)):
            _position(conn, *pos)
        ET.SubElement(self.svg, "path", d=f"M{ref.x} {ref.y}H{bend}V{y+dy}H{x}",
                      fill="none", stroke="#55869a", **{"stroke-width":"1.6"})

    def leaf(self, text, kind, *, bit=False, inverse=False, reference=False):
        y, width = self.y, max(150, 8*len(text)+72)
        self.y += 58
        x = 62
        if bit:
            rail, rail_id = self.node("leftPowerRail", 24, y, 4, 34)
            # The TC6 2.01 left rail requires the attribute even when unnamed.
            _position(_node(rail, "connectionPointOut", formalParameter=""), 4, 17, relative=True)
            node, key = self.node("contact", x, y, width, 34, negated=str(inverse).lower())
            self.link(node, x, y, _Wire(rail_id, "", kind, 28, y+17), 17)
        else:
            node, key = self.node("inOutVariable" if reference else "inVariable", x, y, width, 34)
        _position(_node(node, "connectionPointOut"), width, 17, relative=True)
        _node(node, "variable" if bit else "expression").text = text
        self.label(x+12, y+22, ("|/|  " if inverse else "| |  " if bit else "") + text)
        return _Wire(key, "", kind, x+width, y+17)

    def block(self, kind, inputs, outputs, instance=None, *, inouts=()):
        """Draw a TC6 block with separately typed read/write references.

        inouts names the input wires carrying writable variable identity.
        Their output points refer to the same storage after the call. They
        do not generate another assignment or an implicit copy in ST.
        """
        x = max((w.x for w in inputs.values()), default=10) + 52
        title = kind + ("  " + instance if instance else "")
        width = max(165, 8*len(title)+28, 8*(max(map(len, inputs), default=0)+max(map(len, outputs),default=0))+72)
        height = 36+24*max(len(inputs), len(outputs)+len(inouts))
        y = max(42, self.y-62) if inputs else self.y
        self.y = y+height+22
        attrs = {"instanceName": instance} if instance else {}
        node, key = self.node("block", x, y, width, height, typeName=kind, **attrs)
        self.label(x+12, y+19, title, color="#005a9e")
        group = _node(node, "inputVariables")
        mutable = _node(node, "inOutVariables")
        for i, (name, source) in enumerate(inputs.items()):
            pin = _node(mutable if name in inouts else group, "variable", formalParameter=name)
            self.link(pin, x, y, source, 41+i*24)
            if name in inouts:
                _position(_node(pin, "connectionPointOut"), width, 41+i*24, relative=True)
            self.label(x+10, y+46+i*24, ("↔ " if name in inouts else "")+name)
        group = _node(node, "outputVariables")
        wires = {}
        # The right-hand endpoint of a reference occupies its input row.
        # Reserve it even when the corresponding wire is left unconnected.
        reserved = {i for i, name in enumerate(inputs) if name in inouts}
        rows = (i for i in range(len(outputs)+len(inouts)) if i not in reserved)
        for name, typ in outputs.items():
            i = next(rows)
            pin = _node(group, "variable", formalParameter=name)
            _position(_node(pin, "connectionPointOut"), width, 41+i*24, relative=True)
            self.label(x+width-10-8*len(name), y+46+i*24, name)
            wires[name] = _Wire(key, name, typ, x+width, y+41+i*24)
        return wires

    def write(self, name, ref, storage="none"):
        bit = ref.kind == "BOOL"
        x, y, width = ref.x+52, max(ref.y-17, self.y-58), max(144, 8*len(name)+74)
        self.y = y+78
        attrs = {"storage":storage, "negated":"false"} if bit else {}
        node, key = self.node("coil" if bit else "outVariable", x, y, width, 34, **attrs)
        self.link(node, x, y, ref, 17)
        if bit:
            _position(_node(node, "connectionPointOut"), width, 17, relative=True)
            right, _ = self.node("rightPowerRail", x+width+40, y, 4, 34)
            self.link(right, x+width+40, y, _Wire(key, "", "BOOL", x+width, y+17), 17)
        _node(node, "variable" if bit else "expression").text = name
        symbol = {"none":"( )", "set":"(S)", "reset":"(R)"}[storage] if bit else "→"
        self.label(x+12, y+22, symbol+"  "+name, color="#006b53")
        self.networks.append({"target":name, "type":ref.kind, "storage":storage, "order":key})

    def finish(self, fields, task):
        for tag, scope in _SCOPES.items():
            members = [f for f in fields.values() if f.scope == scope]
            if not members:
                continue
            group = _node(self.interface, tag)
            for field in members:
                var = _node(group, "variable", name=field.name)
                typ = _node(var, "type")
                if field.kind in _SCALARS:
                    _node(typ, field.kind)
                else:
                    _node(typ, "derived", name=field.kind)
                if field.initial is not None:
                    _node(_node(var, "initialValue"), "simpleValue", value=field.initial)
        configs = _node(_node(self.root, "instances"), "configurations")
        if task:
            cfg, resource, scan, instance, ms, priority = task
            res = _node(_node(configs, "configuration", name=cfg), "resource", name=resource)
            scheduled = _node(res, "task", name=scan, interval=f"T#{ms}ms", priority=priority)
            _node(scheduled, "pouInstance", name=instance, typeName=self.name)
        self.svg.set("width", str(self.max_x))
        self.svg.set("height", str(self.y+20))
        ET.register_namespace("", NS)
        ET.indent(self.root)
        return tuple(ET.tostring(root, encoding="unicode", xml_declaration=True)
                     for root in (self.root, self.svg))


class _TaskReader:
    """Shared token cursor for an optional single periodic task."""

    def __init__(self, suffix, original):
        self.words = _TOKEN.findall(structural_st_text(suffix, reject_strings=True))
        self.at, self.original = 0, original

    def peek(self):
        return self.words[self.at].upper() if self.at < len(self.words) else ""

    def take(self, expected=None):
        word = self.peek()
        _require(word and (expected is None or word == expected),
                 f"typed LD expected {expected or 'a token'}, found {word or 'end of input'}")
        self.at += 1
        return self.words[self.at-1]

    def task(self):
        if not self.peek():
            return None
        self.take("CONFIGURATION")
        cfg = _name(self.take())
        self.take("RESOURCE")
        resource = _name(self.take())
        self.take("ON")
        self.take("PLC")
        self.take("TASK")
        task = _name(self.take())
        for token in ("(", "INTERVAL", ":="):
            self.take(token)
        ms = _time_ms(self.take())
        for token in (",", "PRIORITY", ":="):
            self.take(token)
        priority = self.take()
        for token in (")", ";", "PROGRAM"):
            self.take(token)
        instance = _name(self.take())
        self.take("WITH")
        self.take(task.upper())
        self.take(":")
        self.take(self.original.upper())
        for token in (";", "END_RESOURCE", "END_CONFIGURATION"):
            self.take(token)
        _require(not self.peek(), "only one periodic task and one program are supported")
        return cfg, resource, task, instance, ms, priority


class _Program(_TaskReader):
    def __init__(self, source, program_name, signals):
        _require(isinstance(source, str) and 0 < len(source.encode()) <= 128*1024,
                 "typed LD expects a nonempty ST program up to 128 KiB")
        # Never interpret the whitespace left by a string as a valid empty
        # operand. Quoted text in comments is harmless.
        self.code = structural_st_text(source, reject_strings=True)
        self.words = _TOKEN.findall(self.code)
        _require(len(self.words) <= 32768, "typed LD token limit exceeded")
        self.at = 0
        self.take("PROGRAM")
        self.original = _name(self.take())
        self.graph = _Drawing(self.original if program_name is None else _name(program_name))
        self.fields, self.connections = {}, {}
        self.counter = None
        self.serial = 0
        self.declarations(signals)
        self.user_fields = set(self.fields)

    def literal(self):
        sign = self.take() if self.peek() in ("+", "-") else ""
        return sign+self.take().upper()

    def declarations(self, signals):
        while self.peek() in _SCOPES.values():
            scope = self.take().upper()
            while self.peek() != "END_VAR":
                names = [_name(self.take())]
                while self.peek() == ",":
                    self.take()
                    names.append(_name(self.take()))
                self.take(":")
                kind = self.take().upper()
                _require(kind in _SCALARS or kind in _OUTPUTS and scope=="VAR",
                         f"unsupported LD declaration {kind}")
                initial = None
                if self.peek() == ":=":
                    _require(kind in _SCALARS, "unsupported block initializer")
                    self.take()
                    initial = _literal(self.literal(), kind)
                self.take(";")
                for name in names:
                    _require(name.upper() not in self.fields, f"duplicate variable {name}")
                    self.fields[name.upper()] = _Field(name, scope, kind, initial)
            self.take()
        if signals is not None:
            for direction, entries in validate_signals(signals).items():
                scope = "VAR_INPUT" if direction == "inputs" else "VAR_OUTPUT"
                for name, typ in entries.items():
                    field = self.fields.get(name.upper())
                    _require(field and field.scope in ("VAR", scope) and field.kind == typ,
                             f"LD declaration conflicts with the interface for {name}")
                    self.fields[name.upper()] = _Field(field.name, scope, typ, field.initial)

    def expression(self, minimum=1, depth=0):
        _require(depth < 32, "expression nesting limit")
        first = self.at
        token = self.take().upper()
        if token == "(":
            term = self.expression(depth=depth+1)
            self.take(")")
        elif token == "NOT":
            term = _Term("NOT", (self.expression(8, depth+1),))
        elif token in ("+", "-"):
            value = self.take()
            _require(value[0].isdigit(), "only literal signs supported")
            term = _Term(token+value.upper())
        elif self.peek() == "(":
            self.take()
            args = [self.expression(depth=depth+1)]
            while self.peek() == ",":
                self.take()
                args.append(self.expression(depth=depth+1))
            self.take(")")
            function_pins(token, len(args))
            term = _Term(token, tuple(args))
        else:
            _require(token in self.user_fields or token.partition(".")[0] in self.user_fields
                     or token in ("TRUE", "FALSE") or token[0].isdigit() or "#" in token,
                     f"unknown or unsupported operand {token}")
            term = _Term(token)
        while self.peek() in _OP and _OP[self.peek()][0] >= minimum:
            token = self.take().upper()
            priority, name = _OP[token]
            rhs = self.expression(priority+1, depth+1)
            if token in ("/", "MOD"):
                # An IEC library call can have its own zero-divisor behavior.
                # Don't replace an infix division unless zero is impossible.
                literal = rhs.token.split("#")[-1]
                _require(not rhs.args and re.fullmatch(r"[+-]?[0-9]+", literal)
                         and len(literal) <= 15 and int(literal) != 0,
                         "infix division or MOD requires a nonzero literal integer divisor")
            term = _Term(name, (term, rhs))
            _require(self.at-first <= 128, "expression expansion limit")
        return term

    def hint(self, term):
        """Find a concrete IEC type, leaving decimal integers contextual."""
        if not term.args:
            word = term.token
            if word in self.connections:
                return self.connections[word].kind
            if word in self.fields:
                return self.fields[word].kind
            if "#" in word:
                name = word.partition("#")[0]
                return "TIME" if name == "T" else name
            if word in ("TRUE", "FALSE"):
                return "BOOL"
            return "REAL" if "." in word or "E" in word else None
        selector, choices, fixed = function_types(term.token)
        if fixed or len(choices)==1:
            return fixed or next(iter(choices))
        return self.common(term.args[bool(selector):], None)

    def common(self, args, expected):
        kinds = {kind for a in args if (kind := self.hint(a)) is not None}
        _require(len(kinds) <= 1, "LD requires explicit numeric conversions")
        return next(iter(kinds), expected)

    def emit(self, term, expected):
        name = term.token
        if term.args:
            pins = function_pins(name, len(term.args))
            selector, choices, fixed = function_types(name)
            common = self.common(term.args[bool(selector):], None if fixed else expected)
            common = common or (next(iter(choices)) if len(choices)==1 else "INT")
            kinds = (common,) * (len(pins)-bool(selector))
            if selector:
                kinds = (self.hint(term.args[0]) or ("BOOL" if name == "SEL" else "INT"), *kinds)
            _require(function_result(name, kinds) == expected, f"wrong result type for {name}")
            operand = self.fields.get(term.args[0].token)
            if name == "NOT" and not term.args[0].args and operand and operand.kind=="BOOL":
                return self.graph.leaf(operand.name, "BOOL", bit=True, inverse=True)
            inputs = {pin:self.emit(arg, typ) for pin, arg, typ in zip(pins, term.args, kinds, strict=True)}
            return self.graph.block(name, inputs, {"OUT":expected})["OUT"]
        _require(expected in _SCALARS and self.hint(term) in (None, expected),
                 f"expected a {expected} operand, got {name}")
        if name in self.connections:
            return self.connections[name]
        if name in self.fields:
            return self.graph.leaf(self.fields[name].name, expected, bit=expected=="BOOL")
        literal = _literal(name, expected)
        return self.graph.leaf(literal if expected in ("BOOL", "TIME") else expected+"#"+literal, expected)

    def assign(self, name, term, guard):
        target = self.fields.get(name)
        _require(target and name != self.counter and name in self.user_fields and target.scope != "VAR_INPUT"
                 and target.kind in _SCALARS, f"unsupported write target {name}")
        mode = "none"
        if guard:
            if term.token in ("TRUE", "FALSE") and not term.args and target.kind=="BOOL":
                mode = "set" if term.token=="TRUE" else "reset"
                term = guard
            else:
                _require(term.speculative(), "conditional operation cannot be safely evaluated on a skipped branch")
                term = _Term("SEL", (guard, _Term(name), term))
        self.graph.write(target.name, self.emit(term, target.kind), mode)

    def call(self, name):
        field = self.fields.get(name)
        _require(field and field.kind in _OUTPUTS, f"unsupported stateful block {name}")
        kind = field.kind
        pins, results = BLOCK_PINS[kind], _OUTPUTS[kind]
        inputs, outputs = {}, {}
        self.take("(")
        while self.peek() != ")":
            pin = self.take().upper()
            _require(pin in pins and pin not in inputs and pin not in outputs, f"unknown or duplicate pin {pin}")
            if pin in results:
                self.take("=>")
                outputs[pin] = self.take().upper()
            else:
                self.take(":=")
                inputs[pin] = self.emit(self.expression(), pins[pin])
            if self.peek() != ")":
                self.take(",")
                _require(self.peek() != ")", "trailing pin separator")
        self.take(")")
        _require(inputs.keys() == pins.keys()-results, "block inputs must all be explicit")
        wires = self.graph.block(kind, inputs, {k:v for k,v in pins.items() if k in results}, field.name)
        for key, wire in wires.items():
            path = name+"."+key
            _require(path not in self.connections, "one call per instance required")
            self.connections[path] = wire
        for pin, target in outputs.items():
            self.assign(target, _Term(name+"."+pin), None)

    def latch(self, term, kind="BOOL"):
        # Cache a selector or condition on entry. A branch body can overwrite
        # its operands. Re-reading them could run a second arm in one scan.
        while True:
            self.serial += 1
            name = f"LDGATE{self.serial}"
            if name not in self.fields and name != self.graph.name.upper():
                break
        self.fields[name] = _Field(name, "VAR", kind)
        self.graph.write(name, self.emit(term, kind))
        return _Term(name)

    def branch(self, parent, depth):
        previous = parent
        for _ in range(32):
            self.take()
            predicate = self.expression()
            self.take("THEN")
            if previous:
                _require(predicate.speculative(), "cannot speculate a nested IF or ELSIF expression")
            enabled = self.latch(_Term("AND", (previous, predicate)) if previous else predicate)
            self.sequence(enabled, depth+1)
            if self.peek() not in ("ELSIF", "ELSE"):
                break
            inverse = _Term("NOT", (enabled,))
            previous = self.latch(_Term("AND", (previous, inverse)) if previous else inverse)
            if self.peek() == "ELSE":
                self.take()
                self.sequence(previous, depth+1)
                break
        self.take("END_IF")

    def integer(self, kind):
        value = self.literal()
        _require(re.fullmatch(r"[+-]?[0-9]{1,10}", value), "expected decimal integer constant")
        return int(_literal(value, kind))

    def case(self, parent, depth):
        self.take("CASE")
        term = self.expression()
        self.take("OF")
        kind = self.hint(term)
        _require(kind in INTEGER_RANGES and (not parent or term.speculative()),
                 "CASE requires an unambiguous integer selector")
        selector = self.latch(term, kind)
        spans, matches = [], []
        while self.peek() not in ("ELSE", "END_CASE"):
            terms = []
            while True:
                lo = hi = self.integer(kind)
                if self.peek() == "..":
                    self.take()
                    hi = self.integer(kind)
                _require(len(spans) < 64 and hi >= lo and all(hi < a or lo > b for a,b in spans),
                         "overlapping, inverted or excessive CASE labels")
                spans.append((lo, hi))
                if lo == hi:
                    terms.append(_Term("EQ", (selector, _Term(str(lo)))))
                else:
                    terms.append(_Term("AND", (_Term("GE", (selector, _Term(str(lo)))),
                                               _Term("LE", (selector, _Term(str(hi)))))))
                if self.peek() != ",":
                    break
                self.take()
            self.take(":")
            condition = self.latch(terms[0] if len(terms)==1 else _Term("OR", tuple(terms)))
            matches.append(condition)
            enabled = _Term("AND", (parent, condition)) if parent else condition
            self.sequence(enabled, depth+1, labels=True)
        _require(matches, "empty CASE")
        if self.peek() == "ELSE":
            self.take()
            any_match = matches[0] if len(matches)==1 else _Term("OR", tuple(matches))
            other = _Term("NOT", (any_match,))
            self.sequence(_Term("AND", (parent, other)) if parent else other, depth+1)
        self.take("END_CASE")

    def repeat_constant(self):
        # Re-evaluate the body in order with the actual IEC index at each
        # iteration. The final increment is visible to subsequent statements.
        self.take("FOR")
        name = self.take().upper()
        field = self.fields.get(name)
        _require(field and name in self.user_fields and field.kind in INTEGER_RANGES,
                 "FOR index must be a declared integer variable")
        self.take(":=")
        lo = self.integer(field.kind)
        self.take("TO")
        hi = self.integer(field.kind)
        step = 1
        if self.peek() == "BY":
            self.take()
            step = self.integer(field.kind)
        self.take("DO")
        _require(step > 0 and lo <= hi and (hi-lo)//step < 32,
                 "typed LD requires a positive constant FOR step and 1..32 iterations")
        body = self.at
        for i in range(lo, hi+1, step):
            self.assign(name, _Term(str(i)), None)
            self.counter, self.at = name, body
            self.sequence(depth=1)
            self.take("END_FOR")
            self.counter = None
        self.assign(name, _Term(str(i+step)), None)

    def sequence(self, guard=None, depth=0, *, labels=False):
        _require(depth <= 16, "conditional nesting limit")
        start = self.at
        while self.peek() not in ("ELSIF", "ELSE", "END_IF", "END_CASE", "END_FOR", "END_PROGRAM"):
            name = self.peek()
            if labels and re.fullmatch(r"[0-9]+|[+-]", name):
                break
            if name == "IF":
                self.branch(guard, depth)
            elif name == "CASE":
                self.case(guard, depth)
            elif name == "FOR":
                _require(depth == 0, "nested or conditional FOR requires the ST editor")
                self.repeat_constant()
            else:
                self.take()
                if self.peek() == "(":
                    _require(guard is None and self.counter is None, "conditional or repeated block needs ST control flow")
                    self.call(name)
                else:
                    self.take(":=")
                    self.assign(name, self.expression(), guard)
            self.take(";")
        _require(self.at > start, "empty LD body or arm")



def export_typed(source: str, program_name: str | None = None, *, signals=None) -> dict:
    """Return XML, schematic SVG and a typed model, without executing ST.

    source is one UTF-8 ST program, optionally followed by its periodic task.
    program_name overrides the output POU and task binding. signals optionally
    maps the SDK's scalar input/output directions onto ordinary VAR fields.
    Unsupported or ambiguous constructs raise ValueError. Re-import checks
    connectivity and types, but is not a real compilation or a proof of
    equivalence outside the tested inputs.
    """
    program = _Program(source, program_name, signals)
    program.sequence()
    program.take("END_PROGRAM")
    task = program.task()
    graph = program.graph
    xml, svg = graph.finish(program.fields, task)
    _require(len(xml.encode()) <= 4*1024*1024, "LD XML exceeds the 4 MiB exchange limit")
    parsed = parse_ld(xml)
    model = {"schema":"plcidf.ladder.typed.v1", "program":graph.name,
             "source_sha256":hashlib.sha256(source.encode()).hexdigest(),
             "source_cycle_ms":task[4] if task else None, "task_exported":bool(task),
             "execution":"source-order", "networks":graph.networks,
             "variables":[asdict(f) for f in program.fields.values()],
             "reimport_sha256":hashlib.sha256(parsed["source"].encode()).hexdigest(),
             "vendor_import_verified":False, "device_compilation_verified":False}
    return {"xml":xml, "svg":svg, "model":model}
