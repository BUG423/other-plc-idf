"""Read-only, source-linked ladder view of a bounded ST program.

Emit networks in source order for the local MAIN program or one standalone
PROGRAM. These are structural predicates, not an execution trace. A value at
the end of the scan can differ from the value at a contact earlier in the
scan. No ST evaluation, code generation, project imports or device access.
"""

from __future__ import annotations

import re

from .backends.watch import BLOCK_PINS
from .ladder import Expr, LadderError, _paths
from .open_contract import SUPPORTED_TYPES, _RESERVED, structural_st_text


_NAME = r"[a-z_]\w*"
_NUMBER = r"\d+(?:\.\d+)?(?:e[+-]?\d+)?"
_DURATION = r"(?:time|t)\#(?:\d+(?:\.\d+)?(?:ms|s|m|h|d))+"
_TOKEN = re.compile(
    rf"{_DURATION}|{_NUMBER}|{_NAME}(?:\.{_NAME})?|:=|=>|<>|<=|>=|\S", re.I | re.ASCII)
_LITERAL = re.compile(rf"{_DURATION}|{_NUMBER}", re.I | re.ASCII)
_IDENT = re.compile(_NAME, re.I | re.ASCII)
_REFERENCE = re.compile(rf"{_NAME}(?:\.{_NAME})?", re.I | re.ASCII)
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


class _Model:
    def __init__(self, source):
        self.source = source
        self.code = structural_st_text(source)
        self.tokens = list(_TOKEN.finditer(self.code))
        self.words = [m.group().upper() for m in self.tokens]
        self.at = 0
        self.first, self.last = 0, len(self.words)
        self.declared = False
        self.types = {}
        self.comparisons = {}
        self.networks, self.warnings = [], []
        self.budget = 4096

    def references(self):
        """Keep source rows aligned, even when graphical parsing falls back."""
        rows = [[] for _ in range(self.source.count("\n") + 1)]
        row = pos = 0
        for index in range(self.first, self.last):
            word = self.words[index]
            if not _REFERENCE.fullmatch(word) or len(word) > 128:
                continue
            if self.declared:
                if word.partition(".")[0] not in self.types:
                    continue
            elif word in _RESERVED:
                continue
            # Named block arguments are pin labels, not MAIN field reads.
            if (index and index + 1 < self.last and self.words[index - 1] in ("(", ",")
                    and self.words[index + 1] in (":=", "=>")):
                continue
            start = self.tokens[index].start()
            row += self.source.count("\n", pos, start)
            pos = start
            if len(rows[row]) < 64 and word not in rows[row]:
                rows[row].append(word)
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

    def declaration(self):
        self.take()
        if self.peek() in ("CONSTANT", "RETAIN", "NON_RETAIN"):
            self.take()
        while self.peek() != "END_VAR":
            names = [self.take()]
            while self.peek() == ",":
                self.take()
                names.append(self.take())
            self.take(":")
            kind = self.take()
            for name in names:
                _require(_IDENT.fullmatch(name) and name not in self.types)
                self.types[name] = kind
            # Initial values are never used as substitutes for missing samples.
            while self.take() != ";":
                pass
        self.take("END_VAR")

    def kind(self, name):
        instance, dot, pin = name.partition(".")
        _require(len(name) <= 128 and _IDENT.fullmatch(instance))
        if not self.types and not dot:
            return None  # Bare assignment fragment without declarations.
        kind = self.types.get(instance)
        if dot:
            kind = BLOCK_PINS.get(kind, {}).get(pin)
        _require(kind in SUPPORTED_TYPES or kind == "TIME")
        return kind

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
                left_text = self.span(start, middle).upper()
                right_text = self.span(middle + 1, self.at).upper()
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
        _require(block in BLOCK_PINS)
        self.take("(")
        pins, outputs = {}, {}
        while self.peek() != ")":
            pin = self.take()
            _require(pin in BLOCK_PINS[block] and pin not in pins and pin not in outputs)
            if self.peek() == "=>":
                _require(pin in _OUTPUTS)
                self.take()
                outputs[pin] = self.take()
                self.kind(outputs[pin])
            else:
                _require(pin not in _OUTPUTS)
                self.take(":=")
                start = self.at
                self.expression()
                pins[pin] = self.span(start, self.at, original=True)
            if self.peek() != ")":
                self.take(",")
                _require(self.peek() != ")")
        self.take(")")
        return {"kind": "block", "block": block, "pins": pins,
                "inputs": [p for p in BLOCK_PINS[block] if p not in _OUTPUTS],
                "results": [p for p in BLOCK_PINS[block] if p in _OUTPUTS],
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

    def statements(self, guard=_ALWAYS, depth=0):
        _require(depth <= 16)
        while self.peek() not in ("", "END_PROGRAM", "END_IF", "ELSIF", "ELSE"):
            if self.peek() != "IF":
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
                self.statements(_and(remaining, condition), depth + 1)
                remaining = _and(remaining, Expr("not", args=(condition,)))
                if self.peek() != "ELSIF":
                    break
            if self.peek() == "ELSE":
                self.take()
                self.statements(remaining, depth + 1)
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
        while self.peek() in ("VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP"):
            self.declaration()
        self.declared = bool(self.types)
        # Never emit unconditional rungs from inside unsupported control flow.
        for word in self.words[self.at:self.last]:
            _require(word not in ("CASE", "FOR", "WHILE", "REPEAT", "RETURN", "EXIT",
                                  "JMP", "GOTO", "CONTINUE", ":"))
        self.statements()
        _require(self.networks and self.peek() == ("END_PROGRAM" if programs else ""))
        # A contact read before its own (or another later) write cannot be
        # reconstructed from the scan-end sample. Keep the symbol and label
        # but withhold its logical state, even when the coil value is known.
        later = set()
        for rung in reversed(self.networks):
            later.add(rung["target"])
            later.update(rung.get("outputs", {}).values())
            for path in rung["paths"] + rung.get("guard_paths", []):
                for contact in path:
                    if any(name.partition(".")[0] in later or name in later
                           for name in _REFERENCE.findall(contact["variable"])):
                        contact["before_write"] = True
        return {"networks": self.networks, "warnings": self.warnings}


def logic_model(source: str) -> dict:
    """Return JSON-ready networks and warnings for ST text, without I/O.

    Lines start at one. references[line - 1] lists at most 64 distinct names
    in source order, omitting comments and strings. If declarations cannot be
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
