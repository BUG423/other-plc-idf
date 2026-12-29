"""Read-only, source-linked ladder view of a bounded ST program.

Emit networks in source order for the local MAIN program or one standalone
PROGRAM. These are structural predicates, not an execution trace. A value at
the end of the scan can differ from the value at a contact earlier in the
scan. Static member/index paths and custom block pins are resolved from the
source declarations. No ST evaluation, project imports or device access.
"""

from __future__ import annotations

from itertools import product
import re

from .backends.watch import BLOCK_PINS, WATCH_TYPES
from .ladder import Expr, LadderError, _paths
from .open_contract import _RESERVED, structural_st_text


_NAME = r"[a-z_]\w*"
_INDEX = r"(?:[+-]\s*)?\d+(?:_\d+)*"
_SUBSCRIPT = rf"\[\s*{_INDEX}(?:\s*,\s*{_INDEX})*\s*\]"
_ACCESS = rf"{_NAME}(?:\s*(?:\.\s*{_NAME}|{_SUBSCRIPT}))*"
_NUMBER = r"\d+(?:\.\d+)?(?:e[+-]?\d+)?"
_DURATION = r"(?:time|t)\#(?:\d+(?:\.\d+)?(?:ms|s|m|h|d))+"
_TOKEN = re.compile(
    rf"{_DURATION}|\d+(?:_\d+)+|{_NUMBER}|{_ACCESS}|:=|=>|<>|<=|>=|\.\.|\S",
    re.I | re.ASCII)
_LITERAL = re.compile(rf"{_DURATION}|{_NUMBER}", re.I | re.ASCII)
_IDENT = re.compile(_NAME, re.I | re.ASCII)
_REFERENCE = re.compile(_ACCESS, re.I | re.ASCII)
_COORDINATE = re.compile(r"(?<=[\[,])[+-]?\d[\d_]*", re.ASCII)
_SECTIONS = ("VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP")
_PRECEDENCE = {"OR": 1, "XOR": 2, "AND": 3, "&": 3, "=": 4, "<>": 4,
               "<": 5, ">": 5, "<=": 5, ">=": 5, "+": 6, "-": 6,
               "*": 7, "/": 7, "MOD": 7}
_ALWAYS = Expr("literal", True)
# Output names of the supported MatIEC lib/*_st.txt standard blocks. Their
# other public pins remain inputs even if an argument is omitted at a call.
_OUTPUTS = {"Q", "Q1", "ET", "CV", "QU", "QD", "XOUT", "BUSY"}


class _Unsupported(ValueError):
    """Use ST instead of guessing a rung or a control-flow boundary."""


def _require(condition):
    if not condition:
        raise _Unsupported


def _and(left, right):
    return right if left is _ALWAYS else Expr("and", args=(left, right))


def _word(token):
    """Use runtime path spelling while retaining the token's original span."""
    word = token.group().upper()
    if "[" in word or "." in word:
        word = "".join(word.split())
        # Oversized coordinates stay unmatched. Never convert unbounded digits.
        word = _COORDINATE.sub(lambda m: str(int(m[0])) if len(m[0]) <= 24 else m[0], word)
    return word


class _Model:
    def __init__(self, source):
        self.source = source
        self.code = structural_st_text(source)
        self.tokens = list(_TOKEN.finditer(self.code))
        self.words = [_word(m) for m in self.tokens]
        self.at = 0
        self.first, self.last = 0, len(self.words)
        self.declared = False
        self.types = {}
        self.block_pins = dict(BLOCK_PINS)
        self.block_outputs = {name: _OUTPUTS.intersection(pins) for name, pins in BLOCK_PINS.items()}
        self.fb_ranges, self.instances, self.private = {}, {}, {}
        self.definitions = {}
        self.header_read = False
        self.fields_left = 4096
        self.comparisons = {}
        self.networks, self.warnings, self.entries = [], [], []
        self.budget = 4096

    def inherit_types(self, parent):
        """Read an expression using an already parsed program's source types."""
        self.types = parent.types
        self.block_pins = parent.block_pins
        self.block_outputs = parent.block_outputs

    def _type(self, name, scope):
        if name in scope:
            return scope[name]
        instance, _, pin = name.rpartition(".")
        return self.block_pins.get(scope.get(instance), {}).get(pin)

    def references(self):
        """Keep source rows aligned, even when graphical parsing falls back."""
        rows = [[] for _ in range(self.source.count("\n") + 1)]
        row = pos = 0
        remaining = 32768
        # A shared FB definition can have several live instances. Use every
        # distinct qualified name, never bind a local to an unrelated MAIN
        # variable of the same spelling. Keep private fields out of MAIN's
        # expression/type namespace, including when editing graphically.
        scopes = [(start, end, self.instances[block][:64], self.private)
                  for block, (start, end, _) in self.fb_ranges.items()
                  if block in self.instances and self.declared]
        scopes.append((self.first, self.last, [""], self.types))
        for first, end, instances, scope in scopes:
            for index in range(first, end):
                word = self.words[index]
                if len(word) > 128 or not _REFERENCE.fullmatch(word):
                    continue
                previous = self.words[index - 1] if index > first else ""
                after = self.words[index + 1] if index + 1 < end else ""
                # A dynamic index cannot identify a scalar. Pin labels are
                # not reads, even if they shadow another local field.
                if after == "[" or previous == "." or (
                        previous in ("(", ",") and after in (":=", "=>")):
                    continue
                start = self.tokens[index].start()
                row += self.source.count("\n", pos, start)
                pos = start
                for prefix in instances:
                    if len(rows[row]) >= 64 or (prefix and not remaining):
                        break
                    name = f"{prefix}.{word}" if prefix else word
                    if self.declared:
                        if self._type(name, scope) is None:
                            continue
                    elif word in _RESERVED:
                        continue
                    if name not in rows[row]:
                        rows[row].append(name)
                        if prefix:
                            remaining -= 1
        return rows

    def peek(self):
        return self.words[self.at] if self.at < len(self.words) else ""

    def take(self, expected=None):
        word = self.peek()
        _require(word and (expected is None or word == expected))
        self.at += 1
        return word

    def span(self, start, end, *, original=False):
        _require(start < end)
        code = self.source if original else self.code
        return code[self.tokens[start].start():self.tokens[end - 1].end()]

    def _bound(self):
        sign = self.take() if self.peek() in ("+", "-") else ""
        number = self.take()
        _require(len(number) <= 23 and re.fullmatch(r"\d+(?:_\d+)*", number, re.ASCII))
        return int(sign + number)

    def _spec(self, depth):
        """Read one IEC field type, without executing an initializer."""
        _require(depth <= 12)
        kind = self.take()
        _require(_IDENT.fullmatch(kind))
        if kind == "STRUCT":
            return self._fields("END_STRUCT", depth + 1)
        if kind != "ARRAY":
            return kind
        self.take("[")
        dimensions = []
        while True:
            lo = self._bound()
            self.take("..")
            hi = self._bound()
            _require(lo <= hi and len(dimensions) < 8)
            dimensions.append((lo, hi))
            if self.peek() != ",":
                break
            self.take()
        self.take("]")
        self.take("OF")
        return dimensions, self._spec(depth + 1)

    def _fields(self, terminator, depth=0):
        fields = {}
        while self.peek() != terminator:
            names = [self.take()]
            while self.peek() == ",":
                self.take()
                names.append(self.take())
            self.take(":")
            kind = self._spec(depth)
            for name in names:
                _require(_IDENT.fullmatch(name) and name not in fields)
                fields[name] = kind
            # Initial values are never used as substitutes for missing samples.
            if self.peek() == ":=":
                while self.take() != ";":
                    _require(self.peek() != terminator)
            else:
                self.take(";")
        self.take(terminator)
        return fields

    def _section(self):
        self.take()
        if self.peek() in ("CONSTANT", "RETAIN", "NON_RETAIN"):
            self.take()
        return self._fields("END_VAR")

    def _resolve(self, spec):
        for _ in range(12):
            if not isinstance(spec, str) or spec not in self.definitions:
                return spec
            spec = self.definitions[spec]
        raise _Unsupported

    def _header(self):
        """Bind types and FB signatures before the selected PROGRAM only."""
        saved, self.at = self.at, 0
        while self.at < self.first:
            word = self.take()
            if word == "TYPE":
                types = self._fields("END_TYPE")
                _require(all(name not in WATCH_TYPES and name not in self.definitions
                             and name not in self.block_pins and name not in self.fb_ranges
                             for name in types))
                self.definitions.update(types)
            elif word == "FUNCTION_BLOCK":
                block = self.take()
                _require(_IDENT.fullmatch(block) and block not in self.definitions
                         and block not in self.block_pins and block not in self.fb_ranges
                         and block not in WATCH_TYPES)
                start = self.at
                pins, outputs, members = {}, set(), {}
                supported = True
                while self.peek() in _SECTIONS:
                    section = self.peek()
                    fields = self._section()
                    _require(not members.keys() & fields.keys())
                    members.update(fields)
                    if section == "VAR_IN_OUT":
                        supported = False
                    if section in ("VAR_INPUT", "VAR_OUTPUT"):
                        for name, spec in fields.items():
                            kind = self._resolve(spec)
                            if isinstance(kind, str) and kind in WATCH_TYPES:
                                pins[name] = kind
                            else:
                                supported = False
                        if section == "VAR_OUTPUT":
                            outputs.update(fields)
                if self.peek() in ("VAR_EXTERNAL", "VAR_GLOBAL"):
                    supported = False
                while self.take() != "END_FUNCTION_BLOCK":
                    _require(self.at < self.first)
                self.fb_ranges[block] = (start, self.at - 1, members)
                if supported:
                    self.block_pins[block] = pins
                    self.block_outputs[block] = outputs
        self.at = saved
        self.header_read = True

    def _bind(self, scope, name, spec, depth=0):
        """Expand only bounded, statically indexed fields. No offset guessing."""
        self.fields_left -= 1
        _require(self.fields_left >= 0 and len(name) <= 128 and depth <= 12)
        _require(name not in scope)
        kind = self._resolve(spec)
        if isinstance(kind, str):
            scope[name] = kind
            if kind in self.fb_ranges and kind in self.block_pins:
                self.instances.setdefault(kind, []).append(name)
                for field, child in self.fb_ranges[kind][2].items():
                    self._bind(self.private, f"{name}.{field}", child, depth + 1)
        elif isinstance(kind, dict):
            scope[name] = spec if isinstance(spec, str) else "STRUCT"
            for field, child in kind.items():
                self._bind(scope, f"{name}.{field}", child, depth + 1)
        else:
            scope[name] = spec if isinstance(spec, str) else "ARRAY"
            dimensions, child = kind
            size = 1
            for lo, hi in dimensions:
                size *= hi - lo + 1
            # product() materializes its ranges. Check their size first.
            _require(size <= self.fields_left)
            for indices in product(*(range(lo, hi + 1) for lo, hi in dimensions)):
                key = ",".join(map(str, indices))
                self._bind(scope, f"{name}[{key}]", child, depth + 1)

    def declaration(self):
        if not self.header_read:
            self._header()
        for name, spec in self._section().items():
            self._bind(self.types, name, spec)

    def kind(self, name):
        _require(len(name) <= 128 and _REFERENCE.fullmatch(name))
        if not self.types and _IDENT.fullmatch(name):
            return None  # Bare assignment fragment without declarations.
        kind = self._type(name, self.types)
        _require(kind in WATCH_TYPES)
        return kind

    def _operand(self, start, end):
        # A lone structured operand must match the normalized observation
        # key. Larger arithmetic expressions stay as source text.
        return self.words[start] if end == start + 1 else self.span(start, end).upper()

    def expression(self, minimum=1, depth=0):
        """Build Boolean algebra only. Numeric subexpressions stay as text."""
        _require(depth <= 32)
        start = self.at
        word = self.take()
        if word == "(":
            value = self.expression(depth=depth + 1)
            self.take(")")
        elif word in ("NOT", "-", "+"):
            arg = self.expression(8, depth + 1)
            _require((word == "NOT") == (arg is not None))
            value = Expr("not", args=(arg,)) if word == "NOT" else None
        elif word in ("TRUE", "FALSE"):
            value = Expr("literal", word == "TRUE")
        elif _LITERAL.fullmatch(word):
            value = None
        else:
            value = Expr("variable", word) if self.kind(word) in (None, "BOOL") else None
        while (priority := _PRECEDENCE.get(self.peek(), 0)) >= minimum:
            middle = self.at
            op = self.take()
            right = self.expression(priority + 1, depth + 1)
            _require(self.at - start <= 256)
            if priority <= 3:
                _require(value is not None and right is not None)
                value = Expr("and" if op == "&" else op.lower(), args=(value, right))
            elif priority <= 5:
                left_text = self._operand(start, middle)
                right_text = self._operand(middle + 1, self.at)
                label = f"{left_text} {op} {right_text}"
                _require(len(label) <= 256)
                self.comparisons[label] = {"left": left_text, "op": op, "right": right_text}
                value = Expr("variable", label)
            else:
                _require(not self.types or (value is None and right is None))
                value = None
        return value

    def paths(self, predicate):
        branches = _paths(predicate)
        self.budget -= sum(1 + len(branch) for branch in branches)
        _require(self.budget >= 0)
        return [[{"variable": name, "negated": negated, **self.comparisons.get(name, {})}
                 for name, negated in branch] for branch in branches]

    def assignment(self, target, guard):
        kind = self.kind(target)
        self.take(":=")
        start = self.at
        value = self.expression()
        _require(kind is None or (kind == "BOOL") == (value is not None))
        if value is None:
            return {"kind": "move", "expression": self.span(start, self.at, original=True),
                    "paths": self.paths(guard)}
        if guard is not _ALWAYS and value.op == "literal":
            return {"kind": "set" if value.value else "reset", "paths": self.paths(guard)}
        rung = {"kind": "coil", "paths": self.paths(_and(guard, value))}
        if guard is not _ALWAYS:
            # A skipped conditional assignment keeps the previous variable.
            # A false RHS with its guard enabled writes FALSE.
            rung["guard_paths"] = self.paths(guard)
        return rung

    def call(self, target, guard):
        block = self.types.get(target)
        _require(block in self.block_pins)
        fields, results = self.block_pins[block], self.block_outputs[block]
        self.take("(")
        pins, outputs = {}, {}
        while self.peek() != ")":
            pin = self.take()
            _require(pin in fields and pin not in pins and pin not in outputs)
            if self.peek() == "=>":
                _require(pin in results)
                self.take()
                outputs[pin] = self.take()
                _require(self.kind(outputs[pin]) == fields[pin])
            else:
                _require(pin not in results)
                self.take(":=")
                start = self.at
                value = self.expression()
                _require((value is not None) == (fields[pin] == "BOOL"))
                if value is None and self.at == start + 1:
                    word = self.words[start]
                    if _REFERENCE.fullmatch(word):
                        _require(self.kind(word) == fields[pin])
                    else:
                        _require(word.startswith(("T#", "TIME#")) == (fields[pin] == "TIME"))
                pins[pin] = self.span(start, self.at, original=True)
            if self.peek() != ")":
                self.take(",")
                _require(self.peek() != ")")
        self.take(")")
        self.budget -= len(fields)
        _require(self.budget >= 0)
        return {"kind": "block", "block": block, "pins": pins,
                "inputs": [p for p in fields if p not in results],
                "results": [p for p in fields if p in results],
                "outputs": outputs, "paths": self.paths(guard)}

    def statement(self, guard):
        start = self.at
        line = self.source.count("\n", 0, self.tokens[start].start()) + 1
        target = self.take()
        try:
            rung = (self.assignment(target, guard) if self.peek() == ":="
                    else self.call(target, guard))
            self.take(";")
        except (_Unsupported, LadderError):
            self.at = start
            while self.take() != ";":
                pass
            target, rung = "", {"kind": "st", "paths": []}
            self.warnings.append(f"第 {line} 行保留 ST 原文，未推导通路。")
        self.networks.append(dict(rung, line=line, target=target,
                                  text=self.span(start, self.at, original=True)))
        _require(len(self.networks) <= 128)

    def statements(self, guard=_ALWAYS, depth=0, entry=None):
        _require(depth <= 16)
        while self.peek() not in ("", "END_PROGRAM", "END_IF", "ELSIF", "ELSE"):
            first = len(self.networks) if entry is None else entry
            if self.peek() != "IF":
                self.entries.append(first)
                self.statement(guard)
                continue
            # Each ELSIF excludes *all* earlier matches. Preserve the parent's
            # condition for nested IFs without reordering the statements.
            remaining = guard
            for _ in range(32):
                self.take()
                condition = self.expression()
                _require(condition is not None)
                self.take("THEN")
                self.statements(_and(remaining, condition), depth + 1, first)
                remaining = _and(remaining, Expr("not", args=(condition,)))
                if self.peek() != "ELSIF":
                    break
            if self.peek() == "ELSE":
                self.take()
                self.statements(remaining, depth + 1, first)
            self.take("END_IF")
            self.take(";")

    def parse(self):
        _require(len(self.tokens) <= 32768)
        programs = [i for i, word in enumerate(self.words) if word == "PROGRAM"
                    and i + 2 < len(self.words) and self.words[i + 2] != "WITH"]
        if programs:
            if len(programs) > 1:
                programs = [i for i in programs if self.words[i + 1] == "MAIN"]
                self.warnings.append("仅展示 MAIN 程序。")
            _require(len(programs) == 1)
            self.first = self.at = programs[0] + 2
            self.last = next((i for i in range(self.first, self.last)
                              if self.words[i] == "END_PROGRAM"), self.last)
        while self.peek() in _SECTIONS:
            self.declaration()
        self.declared = bool(self.types)
        # Never emit unconditional rungs from inside unsupported control flow.
        for word in self.words[self.at:self.last]:
            _require(word not in ("CASE", "FOR", "WHILE", "REPEAT", "RETURN", "EXIT",
                                  "JMP", "GOTO", "CONTINUE", ":"))
        self.statements()
        _require(self.networks and self.peek() == ("END_PROGRAM" if programs else ""))
        # Test from the outer IF entry, since even an earlier assignment
        # in the same branch can overwrite a guard. A dynamic array write
        # or another opaque ST statement may affect any later scan value.
        writes, opaque = {}, -1
        for index, rung in enumerate(self.networks):
            if rung["kind"] == "st":
                opaque = index
            else:
                writes[rung["target"]] = index
                for output in rung.get("outputs", {}).values():
                    writes[output] = index
        for entry, rung in zip(self.entries, self.networks, strict=True):
            for path in rung["paths"] + rung.get("guard_paths", []):
                for contact in path:
                    names = _REFERENCE.findall(contact["variable"])
                    if opaque >= entry or any(writes.get(name, -1) >= entry or
                                              writes.get(name.rpartition(".")[0], -1) >= entry
                                              for name in names):
                        contact["before_write"] = True
        return {"networks": self.networks, "warnings": self.warnings}


def logic_model(source: str) -> dict:
    """Return JSON-ready networks and warnings for ST text, without I/O.

    Lines start at one. references[line - 1] lists at most 64 distinct names
    in source order, omitting comments and strings. FB body references include
    instance prefixes. Only scalar input/output pins and statically bounded
    fields (4096 nodes, 12 levels) are resolved. If declarations cannot be
    read these are lexical candidates only. Match against observed keys before
    annotating any line. Paths are parallel lists of series contacts, [] means
    FALSE and [[]] means TRUE. Comparison operands are strings, never executable
    code. Unsupported statements keep their source. Ambiguous control flow or
    expansion limits fall back to ST for the entire program. Non-text raises
    TypeError. Input over 128 KiB stays in the source view alone.
    """
    if not isinstance(source, str):
        raise TypeError("ST source must be text")
    if len(source.encode()) > 131072:
        return {"networks": [], "references": [], "warnings": ["源码超过 128 KiB，请查看 ST 原文。"]}
    model = _Model(source)
    try:
        result = model.parse()
    except (_Unsupported, LadderError, RecursionError):
        networks = ([{"kind": "st", "text": source, "line": 1, "target": "", "paths": []}]
                    if source.strip() else [])
        result = {"networks": networks, "warnings": ["控制流或规模超出图形预览范围，请查看 ST 原文。"]}
    return {**result, "references": model.references()}
