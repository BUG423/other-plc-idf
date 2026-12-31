"""Bounded type checking for local ST graph operands, without execution.

The overload families here follow the installed MatIEC lib/standard_functions.txt
and the precedence in stage1_2/iec_bison.yy. Only allowlisted, side-effect-free
standard functions are admitted. Unknown calls and ambiguous types stay as ST.
A graph records the original call text and never evaluates a function, an array
index or a numeric operation on behalf of the user's PLC.
"""

from __future__ import annotations

from dataclasses import dataclass

from .backends.watch import WATCH_TYPES, _WATCH_INT
from .ladder import Expr, LadderError
from .ld_functions import function_pins
from .open_contract import INTEGER_RANGES


class _Unsupported(ValueError):
    """Keep the source statement when its projection is uncertain."""


def _require(condition, message=""):
    if not condition:
        raise _Unsupported(message)


_INTS = {"INTEGER", "SINT", "USINT", "INT", "UINT", "DINT", "UDINT"}
_BITS = {"BYTE", "WORD", "DWORD"}
_REALS = {"REAL", "LREAL", "DECIMAL"}
_NUMERIC = _INTS | _REALS
_RANGES = INTEGER_RANGES | _WATCH_INT
_PRECEDENCE = {"OR": 1, "XOR": 2, "AND": 3, "&": 3, "=": 4, "<>": 4,
               "<": 5, ">": 5, "<=": 5, ">=": 5, "+": 6, "-": 6,
               "*": 7, "/": 7, "MOD": 7, "**": 8}


@dataclass(frozen=True)
class _Term:
    kind: str
    logic: Expr | None = None
    unobserved: bool = False
    integer: int | None = None


def _check_type(term, expected):
    if expected is None:
        return
    kind = term.kind
    if expected == "INTEGER":
        _require(kind in _INTS, "下标或选择值必须是整数。")
        return
    _require(kind == expected or (kind == "INTEGER" and expected in _NUMERIC | _BITS)
             or (kind == "DECIMAL" and expected in _REALS),
             f"表达式类型与 {expected} 不符。")
    if term.integer is not None and expected in _RANGES:
        lo, hi = _RANGES[expected]
        _require(lo <= term.integer <= hi, f"数值超出 {expected} 范围。")


def _literal(word):
    if word.startswith(("TIME#", "T#")):
        return _Term("TIME")
    declared = None
    if word[0].isalpha():
        declared, _, word = word.partition("#")
        _require(declared in _RANGES or declared in _REALS)
    _require(len(word) <= 64)
    if "#" in word:
        base, _, digits = word.partition("#")
        _require(base in ("2", "8", "16") and declared not in _REALS)
        number = int(digits, int(base))
    elif "." in word or "E" in word or declared in _REALS:
        _require(declared is None or declared in _REALS)
        return _Term(declared or "DECIMAL")
    else:
        number = int(word)
    term = _Term(declared or "INTEGER", integer=number)
    _check_type(term, declared)
    return term


def _common(args):
    """Select a common declared type without implicitly converting variables."""
    kinds = {arg.kind for arg in args}
    concrete = kinds - {"INTEGER", "DECIMAL"}
    _require(len(concrete) < 2, "表达式或比较两端类型不一致。")
    result = next(iter(concrete), "DECIMAL" if "DECIMAL" in kinds else "INTEGER")
    for arg in args:
        _check_type(arg, result)
    return result


def _function_kind(name, args):
    n = len(args)
    first = args[0].kind
    src, sep, dst = name.partition("_TO_")
    if sep:
        _require(n == 1 and src in WATCH_TYPES and dst in WATCH_TYPES)
        _check_type(args[0], src)
        return dst
    if name == "MOVE":
        _require(n == 1)
        return first
    if name == "ABS":
        _require(n == 1 and first in _NUMERIC)
        return first
    if name in {"SQRT", "LN", "LOG", "EXP", "SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN", "TRUNC"}:
        _require(n == 1 and first in _REALS)
        return "INTEGER" if name == "TRUNC" else first
    if name in {"SHL", "SHR", "ROL", "ROR"}:
        _require(n == 2 and first in _BITS and args[1].kind in _INTS)
        return first
    if name in {"MULTIME", "DIVTIME"}:
        _require(n == 2 and first == "TIME" and args[1].kind in _NUMERIC)
        return first
    if name == "EXPT":
        _require(n == 2 and first in _REALS and args[1].kind in _NUMERIC)
        return first
    if name == "SEL":
        _require(n == 3 and first == "BOOL")
        return _common(args[1:])
    if name == "MUX":
        _require(n >= 3 and first in _INTS)
        return _common(args[1:])
    if name in {"LIMIT", "MIN", "MAX"}:
        _require(n == 3 if name == "LIMIT" else n >= 2)
        return _common(args)
    if name in {"GT", "GE", "EQ", "LE", "LT", "NE"}:
        _require(n == 2 if name == "NE" else n >= 2)
        _common(args)
        return "BOOL"
    if name in {"ADD", "MUL", "SUB", "DIV", "MOD"}:
        _require(n >= 2 if name in {"ADD", "MUL"} else n == 2)
        kind = _common(args)
        _require(kind in (_INTS if name == "MOD" else _NUMERIC))
        return kind
    if name in {"AND", "OR", "XOR"}:
        _require(n >= 2)
        kind = _common(args)
        _require(kind in _BITS or kind == "BOOL")
        return kind
    raise _Unsupported("此函数没有已知的无副作用签名，请保留 ST 原文。")


class _Expressions:
    """Mixin for the shared source tokenizer and type namespace in _Model."""

    expression_depth = 32
    expression_tokens = 256

    def _call_expression(self, name, start, depth):
        _require(name not in self.types and name not in self.user_functions and name not in self.block_pins)
        self.take("(")
        args, labels = [], {}
        while True:
            _require(len(args) < 32)
            if self.words[self.at+1:self.at+2] == [":="]:
                label = self.take()
                self.take(":=")
                _require(label not in labels)
                labels[label] = len(args)
            args.append(self._expression(1, depth + 1))
            if self.peek() != ",":
                break
            self.take()
        self.take(")")
        if labels:
            # Bind by declared formals only for type checking. The graph and
            # edits retain the original source order, even for named calls.
            try:
                pins = function_pins(name, len(args))
            except LadderError as exc:
                raise _Unsupported from exc
            _require(labels.keys() == set(pins))
            args = [args[labels[pin]] for pin in pins]
        kind = _function_kind(name, args)
        label = self.span(start, self.at).upper()
        _require(len(label) <= 512)
        if kind == "BOOL":
            self.comparisons[label] = {"unobserved": True}
            return _Term(kind, Expr("variable", label), True)
        return _Term(kind, unobserved=True)

    def _atom(self, start, depth):
        word = self.take()
        if word == "(":
            arg = self._expression(1, depth + 1)
            self.take(")")
            return arg
        if word in ("NOT", "-", "+"):
            arg = self._expression(9, depth + 1)
            if word == "NOT":
                if arg.kind in _BITS:
                    return arg
                _require(arg.logic is not None)
                return _Term("BOOL", Expr("not", args=(arg.logic,)), arg.unobserved)
            _require(arg.kind in _NUMERIC)
            number = arg.integer
            if number is not None and word == "-":
                number = -number
            return _Term(arg.kind, unobserved=arg.unobserved, integer=number)
        if word in ("TRUE", "FALSE"):
            return _Term("BOOL", Expr("literal", word == "TRUE"))
        if self.is_literal(word):
            return _literal(word)
        if self.peek() == "(":
            return self._call_expression(word, start, depth)
        kind = self.kind(word)
        dynamic = self.is_dynamic(word)
        if kind in (None, "BOOL"):
            if dynamic:
                self.comparisons[word] = {"unobserved": True}
            return _Term(kind or "UNKNOWN", Expr("variable", word), dynamic)
        return _Term(kind, unobserved=dynamic)

    def _expression(self, minimum, depth):
        # Graph import makes the association of long OR/AND chains explicit.
        _require(depth <= self.expression_depth)
        start = self.at
        left = self._atom(start, depth)
        while (priority := _PRECEDENCE.get(self.peek(), 0)) >= minimum:
            middle = self.at
            op = self.take()
            right = self._expression(priority + 1, depth + 1)
            _require(self.at - start <= self.expression_tokens)
            uncertain = left.unobserved or right.unobserved
            if priority <= 3:
                if left.kind in _BITS:
                    _require(_common([left, right]) in _BITS)
                    left = _Term(left.kind, unobserved=True)
                else:
                    _require(left.logic is not None and right.logic is not None)
                    expr = Expr("and" if op == "&" else op.lower(), args=(left.logic, right.logic))
                    left = _Term("BOOL", expr, uncertain)
            elif priority <= 5:
                if self.types:
                    try:
                        _common([left, right])
                    except _Unsupported:
                        raise _Unsupported("比较两端类型不一致。") from None
                a = self._operand(start, middle)
                b = self._operand(middle + 1, self.at)
                label = f"{a} {op} {b}"
                _require(len(label) <= 512)
                metadata = {"left": a, "op": op, "right": b}
                if uncertain:
                    metadata["unobserved"] = True
                self.comparisons[label] = metadata
                left = _Term("BOOL", Expr("variable", label), uncertain)
            else:
                if not self.types and "UNKNOWN" in (left.kind, right.kind):
                    result = "UNKNOWN"
                elif op == "**":
                    result = _function_kind("EXPT", [left, right])
                elif left.kind == "TIME" and op in ("*", "/") and right.kind in _NUMERIC:
                    result = "TIME"
                else:
                    result = _common([left, right])
                    _require(result in _NUMERIC or (result == "TIME" and op in ("+", "-")))
                    _require(op != "MOD" or result in _INTS)
                left = _Term(result, unobserved=uncertain or op in ("/", "**"))
        return left

    def expression(self, minimum=1, depth=0):
        """Advance over one expression, returning a Boolean graph or None."""
        term = self._expression(minimum, depth)
        self._term = term
        self.expression_type = term.kind
        return term.logic

    def verify_expression(self, expected):
        """Check the previous expression against an IEC type or INTEGER.

        Raises ValueError on an incompatible type or out-of-range integer
        literal. Does not compute the expression, invoke functions or read I/O.
        """
        if not self.types and self._term.kind == "UNKNOWN":
            return
        _check_type(self._term, expected)
