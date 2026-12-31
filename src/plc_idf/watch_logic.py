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
from .watch_expression import _Expressions, _Unsupported, _require


_NAME = r"[a-z_]\w*"
_INDEX = r"(?:[+-]\s*)?\d+(?:_\d+)*"
_SUBSCRIPT = rf"\[\s*{_INDEX}(?:\s*,\s*{_INDEX})*\s*\]"
_ACCESS = rf"{_NAME}(?:\s*(?:\.\s*{_NAME}|{_SUBSCRIPT}))*"
_DECIMAL = r"\d+(?:_\d+)*(?:\.\d+)?(?:e[+-]?\d+)?"
_RADIX = r"(?:2\#[01]+(?:_[01]+)*|8\#[0-7]+(?:_[0-7]+)*|16\#[a-f0-9]+(?:_[a-f0-9]+)*)"
_NUMBER = rf"(?:(?:u?[sd]?int|byte|d?word|l?real)\#[+-]?)?(?:{_RADIX}|{_DECIMAL})"
_DURATION = r"(?:time|t)\#(?:\d+(?:\.\d+)?(?:ms|s|m|h|d))+"
_TOKEN = re.compile(rf"{_DURATION}|{_NUMBER}|{_ACCESS}|:=|=>|<>|<=|>=|\.\.|\*\*|\S",
                    re.I | re.ASCII)
# Fold a computed subscript into a single source span for precise text edits.
# Keep the original lexer for source-row links and type declaration bounds.
_INDEX_CHAR = r"[a-z0-9_#.,\s+\-*/()]"
_BRACKET = rf"\[{_INDEX_CHAR}+\]"
for _ in range(3):
    _BRACKET = rf"\[(?:{_INDEX_CHAR}|{_BRACKET})+\]"
_COMPONENT = re.compile(rf"\s*(?:\.\s*({_NAME})|({_BRACKET}))", re.I | re.ASCII)
_PATH = rf"(?!ARRAY\b){_NAME}(?:{_COMPONENT.pattern})*"
_EXPANDED = re.compile(rf"{_DURATION}|{_NUMBER}|{_PATH}|{_NAME}|:=|=>|<>|<=|>=|\.\.|\*\*|\S",
                       re.I | re.ASCII)
_LITERAL = re.compile(rf"{_DURATION}|{_NUMBER}", re.I | re.ASCII)
_IDENT = re.compile(_NAME, re.I | re.ASCII)
_REFERENCE = re.compile(_ACCESS, re.I | re.ASCII)
_COORDINATE = re.compile(r"(?<=[\[,])[+-]?\d[\d_]*", re.ASCII)
_SECTIONS = ("VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP")
_ALWAYS = Expr("literal", True)
# Output names of the supported MatIEC lib/*_st.txt standard blocks. Their
# other public pins remain inputs even if an argument is omitted at a call.
_OUTPUTS = {"Q", "Q1", "ET", "CV", "QU", "QD", "XOUT", "BUSY"}


def _and(left, right):
    return right if left is _ALWAYS else Expr("and", args=(left, right))


def _word(token):
    """Use runtime path spelling while retaining the token's original span."""
    word = token.group().upper()
    if ("[" in word or "." in word) and _REFERENCE.fullmatch(word):
        word = "".join(word.split())
        # Oversized coordinates stay unmatched. Never convert unbounded digits.
        word = _COORDINATE.sub(lambda m: str(int(m[0])) if len(m[0]) <= 24 else m[0], word)
    return word


def _independent_writes(names):
    """Check normalized destinations of one call, without evaluating subscripts.

    A copy-out to A[I] can overlap a reference to A[0]. Even if the two
    locations differ, writing I in that call could change which A element
    receives the result. Keep disjoint paths and stable indices usable.
    """
    if len(names) != len(set(names)):
        return False
    if len(names) < 2 or not any(_Model.is_dynamic(name) for name in names):
        return True

    def address(name, dependencies):
        root = _IDENT.match(name)
        _require(root)
        parts = [root[0]]
        for part in _COMPONENT.finditer(name, root.end()):
            if part[1]:
                parts.append(part[1])
                continue
            indices = part[2][1:-1]
            # A computed coordinate may select any legal element. Track
            # its reads separately, including nested array subscripts.
            coordinate, depth = [], 0
            for token in _EXPANDED.finditer(indices + ","):
                item = _word(token)
                depth += (item == "(") - (item == ")")
                if item == "," and not depth:
                    raw = "".join(coordinate)
                    parts.append(int(raw) if len(raw) <= 24 and re.fullmatch(_INDEX, raw) else None)
                    coordinate = []
                else:
                    coordinate.append(item)
                    if _IDENT.match(item):
                        dependencies.append(address(item, dependencies))
        return parts

    def overlaps(left, right):
        return len(left) == len(right) and all(a is None or b is None or a == b
                                               for a, b in zip(left, right))

    reads = [[] for _ in names]
    slots = [address(name, deps) for name, deps in zip(names, reads)]
    return not any(i != j and (overlaps(slot, other) or any(overlaps(r, other) for r in reads[i]))
                   for i, slot in enumerate(slots) for j, other in enumerate(slots))


class _Model(_Expressions):
    network_limit = 128

    def __init__(self, source, *, dynamic=True):
        self.source = source
        self.code = structural_st_text(source)
        self.dynamic = dynamic
        self.tokens = list((_EXPANDED if dynamic else _TOKEN).finditer(self.code))
        self.words = [_word(m) for m in self.tokens]
        self.at = 0
        self.first, self.last = 0, len(self.words)
        self.declared = False
        self.types = {}
        self.arrays = {}
        self.user_functions = {self.words[i+1] for i, word in enumerate(self.words[:-1])
                               if word == "FUNCTION"}
        self.block_pins = dict(BLOCK_PINS)
        self.block_outputs = {name: _OUTPUTS.intersection(pins) for name, pins in BLOCK_PINS.items()}
        self.block_inouts = {}
        self.procedures = set()
        # External declarations are scoped to one file conversion / HTTP
        # request. They describe pins only and never import a vendor library.
        from .plcopen_vendor import vendor_signatures
        for name, sig in vendor_signatures().items():
            if sig.kind == "function":
                continue
            if sig.kind == "procedure":
                self.procedures.add(name)
            self.block_pins[name] = {**sig.inputs, **sig.outputs}
            self.block_outputs[name] = set(sig.outputs)
            self.block_inouts[name] = set(sig.inouts)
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
        self.arrays = parent.arrays
        self.user_functions = parent.user_functions
        self.block_pins = parent.block_pins
        self.block_outputs = parent.block_outputs
        self.block_inouts = parent.block_inouts
        self.procedures = parent.procedures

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
            if first >= end:
                continue
            tokens = list(_TOKEN.finditer(self.code, self.tokens[first].start(), self.tokens[end-1].end()))
            words = [_word(m) for m in tokens]
            for index, word in enumerate(words):
                if len(word) > 128 or not _REFERENCE.fullmatch(word):
                    continue
                previous = words[index - 1] if index else ""
                after = words[index + 1] if index + 1 < len(words) else ""
                # A dynamic index cannot identify a scalar. Pin labels are
                # not reads, even if they shadow another local field.
                if after == "[" or previous == "." or (
                        previous in ("(", ",") and after in (":=", "=>")):
                    continue
                start = tokens[index].start()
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
        _require(_IDENT.fullmatch(kind) or kind in self.block_pins)
        _require(kind not in self.procedures)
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
                pins, outputs, inouts, members = {}, set(), set(), {}
                supported = True
                while self.peek() in _SECTIONS:
                    section = self.peek()
                    fields = self._section()
                    _require(not members.keys() & fields.keys())
                    members.update(fields)
                    if section == "VAR_IN_OUT":
                        inouts.update(fields)
                    if section in ("VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT"):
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
                    self.block_inouts[block] = inouts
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
            if scope is self.types:
                self.arrays[name] = dimensions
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

    @staticmethod
    def is_dynamic(name):
        return "[" in name and not _REFERENCE.fullmatch(name)

    @staticmethod
    def is_literal(word):
        return _LITERAL.fullmatch(word)

    def _indexed_type(self, name):
        """Check every index without ever deriving a runtime address or value."""
        root = _IDENT.match(name)
        _require(self.dynamic and root and len(name) <= 512)
        key = root[0]
        cursor = root.end()
        while cursor < len(name):
            part = _COMPONENT.match(name, cursor)
            _require(part is not None)
            cursor = part.end()
            if part[1]:
                key += "." + part[1]
                continue
            dimensions = self.arrays.get(key)
            _require(dimensions)
            indices = _Model(part[2][1:-1])
            indices.inherit_types(self)
            shape = []
            for number, (lo, hi) in enumerate(dimensions):
                if number:
                    indices.take(",")
                indices.expression()
                indices.verify_expression("INTEGER")
                if indices._term.integer is not None:
                    _require(lo <= indices._term.integer <= hi)
                # All elements share their IEC type. Use the schema at the
                # lower bound solely to look up the next dimension or field.
                shape.append(str(lo))
            _require(not indices.peek())
            key += "[" + ",".join(shape) + "]"
        return self.types.get(key)

    def assignable_type(self, name):
        """Return a declared scalar type, excluding FB pins and unknown paths.

        Input and constant protection remains the editor's responsibility.
        This only validates shape and index types. A computed subscript can
        still be out of range at runtime.
        """
        try:
            kind = self._indexed_type(name) if self.is_dynamic(name) else self.types.get(name)
        except _Unsupported:
            return None
        return kind if kind in WATCH_TYPES else None

    def kind(self, name):
        if self.is_dynamic(name):
            kind = self._indexed_type(name)
        else:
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

    def paths(self, predicate):
        # Boolean simplification must not silently turn two unresolved
        # reads (e.g. a[i] AND NOT a[i]) into a measured constant.
        unresolved = {}

        def separate(expr):
            if expr.op == "variable" and self.comparisons.get(expr.value, {}).get("unobserved"):
                tag = f"#{len(unresolved)}"
                unresolved[tag] = expr.value
                return Expr("variable", tag)
            if expr.args:
                return Expr(expr.op, args=tuple(separate(arg) for arg in expr.args))
            return expr

        branches = _paths(separate(predicate) if self.comparisons else predicate)
        self.budget -= sum(1 + len(branch) for branch in branches)
        _require(self.budget >= 0)

        def restore(key, negated):
            name = unresolved.get(key, key)
            return {"variable": name, "negated": negated, **self.comparisons.get(name, {})}

        return [[restore(key, negated) for key, negated in branch] for branch in branches]

    def assignment(self, target, guard):
        kind = self.kind(target)
        self.take(":=")
        start = self.at
        value = self.expression()
        self.verify_expression(kind)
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
        procedure = target in self.procedures
        _require(not procedure or target not in self.types)
        block = target if procedure else self.types.get(target)
        _require(block in self.block_pins)
        fields, results = self.block_pins[block], self.block_outputs[block]
        refs = self.block_inouts.get(block, set())
        bound, observed = {}, {}
        self.take("(")
        pins, outputs, ranges = {}, {}, {}
        inputs = [p for p in fields if p not in results]
        positional = self.peek() != ")" and self.words[self.at + 1:self.at + 2] not in ([":="], ["=>"])
        while self.peek() != ")":
            if positional:
                _require(len(pins) < len(inputs))
                pin = inputs[len(pins)]
            else:
                pin = self.take()
                _require(pin in fields and pin not in pins and pin not in outputs)
                self.take("=>" if pin in results else ":=")
            start = self.at
            if pin in results:
                outputs[pin] = self.take()
                _require(self.assignable_type(outputs[pin]) == fields[pin]
                         and not any(r.get("counter") == outputs[pin] for r in getattr(self, "controls", ())))
                _require(not hasattr(self, "writable") or self.writable(outputs[pin]))
                observed[pin] = outputs[pin]
            elif pin in refs:
                # An IN_OUT is one writable variable shared with the caller,
                # never an expression evaluated twice, a constant or a guess.
                word = self.take()
                _require(self.assignable_type(word)==fields[pin] and not self.is_dynamic(word)
                         and word not in bound.values() and
                         not any(r.get("counter")==word for r in getattr(self,"controls",())))
                _require(not hasattr(self,"writable") or self.writable(word))
                pins[pin] = self.span(start, self.at, original=True)
                bound[pin] = observed[pin] = word
            else:
                self.expression()
                self.verify_expression(fields[pin])
                pins[pin] = self.span(start, self.at, original=True)
                if self.at == start+1 and self.assignable_type(self.words[start]):
                    observed[pin] = self.words[start]
            ranges[pin] = [self.tokens[start].start(), self.tokens[self.at - 1].end()]
            if self.peek() != ")":
                self.take(",")
                _require(self.peek() != ")")
        self.take(")")
        _require(bound.keys() == refs and _independent_writes((*bound.values(), *outputs.values())))
        if procedure:
            _require(set(pins)==set(inputs))
        self.budget -= len(fields)
        _require(self.budget >= 0)
        return {"kind": "block", "block": block, "pins": pins, "inputs": inputs,
                **({"inouts":bound} if bound else {}),
                **({"procedure":True,"observed":observed} if procedure else {}),
                "pin_types": fields.copy(), "pin_ranges": ranges, "positional": positional,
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
        if self.is_dynamic(target) or any(map(self.is_dynamic, rung.get("outputs", {}).values())):
            rung["dynamic_target"] = True
        self.networks.append(dict(rung, line=line, target=target,
                                  text=self.span(start, self.at, original=True)))
        _require(len(self.networks) <= self.network_limit)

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

    def write_test(self):
        """Return a predicate over contact text and entry network index.

        True means the scan-end sample cannot prove that contact's earlier
        value. A computed target may overwrite any member of its array, but
        it need not hide unrelated inputs. Opaque ST can affect any operand.
        """
        writes, arrays, opaque = {}, {}, -1
        for index, rung in enumerate(self.networks):
            if rung["kind"] == "st":
                opaque = index
            for region in rung.get("controls", []):
                if "counter" in region:
                    writes[region["counter"]] = index
                if any(field.get("opaque") for field in region.get("fields", [])):
                    opaque = index
            if rung.get("procedure"):
                opaque = index
            for name in (rung["target"], *rung.get("outputs", {}).values(), *rung.get("inouts", {}).values()):
                if self.is_dynamic(name):
                    arrays[re.sub(r"\s", "", name.partition("[")[0])] = index
                elif name:
                    writes[name] = index

        def changed(text, entry):
            if opaque >= entry:
                return True
            for match in _REFERENCE.finditer(text):
                name = _word(match)
                if (writes.get(name, -1) >= entry or writes.get(name.rpartition(".")[0], -1) >= entry
                        or arrays.get(name.partition("[")[0], -1) >= entry):
                    return True
            return False

        return changed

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
        # Even an assignment earlier in the same branch can overwrite a guard.
        changed = self.write_test()
        for entry, rung in zip(self.entries, self.networks, strict=True):
            for path in rung["paths"] + rung.get("guard_paths", []):
                for contact in path:
                    if changed(contact["variable"], entry):
                        contact["before_write"] = True
        return {"networks": self.networks, "warnings": self.warnings}


def logic_model(source: str, *, dynamic=False) -> dict:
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
    TypeError. Input over 128 KiB stays in the source view alone. Set dynamic
    to retain computed subscripts as unobserved operands and targets.
    """
    if not isinstance(source, str):
        raise TypeError("ST source must be text")
    if len(source.encode()) > 131072:
        return {"networks": [], "references": [], "warnings": ["源码超过 128 KiB，请查看 ST 原文。"]}
    model = _Model(source, dynamic=dynamic)
    try:
        result = model.parse()
    except (_Unsupported, LadderError, RecursionError):
        networks = ([{"kind": "st", "text": source, "line": 1, "target": "", "paths": []}]
                    if source.strip() else [])
        result = {"networks": networks, "warnings": ["控制流或规模超出图形预览范围，请查看 ST 原文。"]}
    return {**result, "references": model.references()}
