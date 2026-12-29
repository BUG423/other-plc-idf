"""Structured ST control regions for the local source editor.

Parse control headers and their ordered child statements on the same token
stream as the watch expression parser. Preserve exact field offsets for a
single local replacement. Loops are never unrolled. Their execution count,
opaque predicates and control transfers require real trace evidence.
No file, compiler or device access.
"""
from __future__ import annotations

import re

from .backends.watch import _WATCH_INT
from .ladder import Expr, LadderError
from .open_contract import INTEGER_RANGES, _RESERVED
from .watch_logic import _IDENT, _Model, _Unsupported, _and, _require


_CONTROLS = {"FOR": "END_FOR", "WHILE": "END_WHILE", "REPEAT": "END_REPEAT",
             "CASE": "END_CASE", "IF": "END_IF"}
_LOOPS = {"FOR", "WHILE", "REPEAT"}
_STOPS = {*_CONTROLS.values(), "UNTIL", "ELSE", "ELSIF", "END_PROGRAM", ""}
_INTEGERS = INTEGER_RANGES | {kind: _WATCH_INT[kind] for kind in ("SINT", "USINT")}
_LABELS = {"condition": "条件", "selector": "选择表达式", "labels": "分支标签",
           "from": "起始值", "to": "终止值", "by": "步长"}


def _intervals(parser, kind=None, *, allow_symbols=False):
    """Keep a symbolic label opaque and never enumerate a large range."""
    def endpoint():
        if not allow_symbols or not _IDENT.fullmatch(parser.peek()):
            return parser._bound()
        name = parser.take()
        if parser.peek() == "#":
            parser.take()
            if _IDENT.fullmatch(parser.peek()):
                parser.take()
            else:
                parser._bound()
        else:
            _require(name not in _RESERVED)
        return None

    result = []
    while True:
        lo = hi = endpoint()
        if parser.peek() == "..":
            parser.take()
            hi = endpoint()
        _require(len(result) < 64)
        if lo is None or hi is None:
            result.append(None)
        else:
            _require(lo <= hi)
            if kind in _INTEGERS:
                left, right = _INTEGERS[kind]
                _require(left <= lo <= hi <= right)
            _require(all(not pair or hi < pair[0] or lo > pair[1] for pair in result))
            result.append((lo, hi))
        if parser.peek() != ",":
            return result
        parser.take()


class _Controls(_Model):
    """Add scoped control headers to each leaf network emitted by the editor."""

    def __init__(self, source):
        super().__init__(source)
        self.controls = []
        self.scope_sizes = {}
        self.case_intervals = {}

    def _field(self, key, start, end, **extra):
        a, b = self.bounds(start, end)
        value = self.source[a:b]
        _require(len(value) <= 2048)
        return dict(key=key, label=_LABELS[key], value=value, start=a, end=b,
                    line=self.line(a), end_line=self.line(b),
                    editable=value == self.code[a:b], **extra)

    def _region(self, kind, start, fields, **extra):
        a, b = self.bounds(start, self.at)
        return dict(kind=kind, text=self.source[a:b], start=a, line=self.line(a),
                    fields=fields, **extra)

    def _children(self, region, parent, first, **kwargs):
        # Regions are shared until the end offset is known. Each leaf still
        # gets its own snapshot of the nesting stack, outermost first.
        count = len(self.networks)
        self.controls.append(region)
        try:
            self.sequence(parent, len(self.controls), first=first, **kwargs)
            _require(len(self.networks) > count)
        finally:
            self.controls.pop()
        self._close(region)

    def _close(self, region):
        end = self.tokens[self.at - 1].end()
        region.update(end=end, end_line=self.line(end))

    def _expression_field(self, key, stops):
        """Keep a balanced opaque header when only its operand is unsupported."""
        start = self.at
        try:
            predicate = self.expression()
            _require(self.peek() in stops)
            self.verify_expression("BOOL" if key == "condition" else "INTEGER")
            _require(predicate is not None or key != "condition")
            field = self._field(key, start, self.at)
            return field, predicate
        except (_Unsupported, LadderError):
            self.at = start
        nesting = []
        while nesting or self.peek() not in stops:
            word = self.take()
            _require(word not in _STOPS and word not in _CONTROLS and word != ";")
            if word in ("(", "["):
                nesting.append(")" if word == "(" else "]")
            elif word in (")", "]"):
                _require(nesting and nesting.pop() == word)
        field = self._field(key, start, self.at)
        field.update(editable=False, opaque=True)
        self.warnings.append(f"第 {field['line']} 行的控制表达式保留为 ST，未推导通路。")
        return field, None

    def _conditional(self, parent, first):
        remaining, unknown = parent, False
        for _ in range(32):
            start = self.at
            kind = self.take()
            field, predicate = self._expression_field("condition", {"THEN"})
            self.take("THEN")
            unknown |= predicate is None
            region = self._region(kind, start, [field], uncertain=unknown)
            if predicate is None:
                # A distinct literal preserves conditional set/reset semantics
                # internally. No inferred path is exported for an opaque arm.
                self._children(region, Expr("literal", True), first)
            else:
                guard = field["start"], field["end"]
                self._children(region, _and(remaining, predicate), first, direct=predicate,
                               guard=guard, incoming=remaining)
                remaining = _and(remaining, Expr("not", args=(predicate,)))
            if self.peek() != "ELSIF":
                break
        if self.peek() == "ELSE":
            start = self.at
            self.take()
            self._children(self._region("ELSE", start, [], uncertain=unknown), remaining, first)
        self.take("END_IF")
        self.take(";")

    def _loop(self, first):
        start = self.at
        kind = self.take()
        fields, options = [], {}
        if kind == "FOR":
            name = self.take()
            _require(_IDENT.fullmatch(name) and name not in _RESERVED)
            integer = self.types.get(name)
            _require(not self.types or (integer in _INTEGERS and self.writable(name)))
            _require(all(c.get("counter") != name for c in self.controls))
            options.update(counter=name)
            self.take(":=")
            fields.append(self._expression_field("from", {"TO"})[0])
            self.take("TO")
            fields.append(self._expression_field("to", {"BY", "DO"})[0])
            if self.peek() == "BY":
                self.take()
                fields.append(self._expression_field("by", {"DO"})[0])
            else:
                # Anchor the implicit step directly before DO so intervening
                # whitespace and comments remain at their source positions.
                pos = self.position(self.at)
                line = self.line(pos)
                fields.append(dict(key="by", label=_LABELS["by"], value="1", start=pos, end=pos,
                                   line=line, end_line=line, editable=True, implicit=True))
            self.take("DO")
        elif kind == "WHILE":
            fields.append(self._expression_field("condition", {"DO"})[0])
            self.take("DO")
        region = self._region(kind, start, fields, uncertain=True, **options)
        self._children(region, Expr("literal", True), first)
        if kind == "REPEAT":
            self.take("UNTIL")
            field, _ = self._expression_field("condition", {"END_REPEAT"})
            field["label"] = "退出条件"
            fields.append(field)
            region["text"] += " … UNTIL " + field["value"]
        self.take(_CONTROLS[kind])
        self.take(";")
        self._close(region)

    def _case_path(self, selector, intervals, otherwise=False):
        """CASE compares a single selector. Build disjoint intervals, including
        the gaps for ELSE, to avoid an exponential product of negated ranges.
        """
        def compare(op, number):
            label = f"{selector} {op} {number}"
            self.comparisons[label] = dict(left=selector, op=op, right=str(number))
            return Expr("variable", label)

        if otherwise:
            ordered = sorted(intervals)
            result = compare("<", ordered[0][0])
            for (_, prev), (lo, _) in zip(ordered, ordered[1:]):
                if prev + 1 < lo:
                    between = _and(compare(">", prev), compare("<", lo))
                    result = Expr("or", args=(result, between))
            return Expr("or", args=(result, compare(">", ordered[-1][1])))
        result = None
        for lo, hi in intervals:
            test = compare("=", lo) if lo == hi else _and(compare(">=", lo), compare("<=", hi))
            result = Expr("or", args=(result, test)) if result else test
        return result

    def _case(self, parent, first):
        start = self.at
        self.take("CASE")
        selector, _ = self._expression_field("selector", {"OF"})
        name = self.words[start + 1] if self.at == start + 2 else None
        kind = None if selector.get("opaque") else self.expression_type
        uncertain = bool(selector.get("opaque") or not name or self.is_dynamic(name) or
                         (kind not in _INTEGERS if self.types else not _IDENT.fullmatch(name)))
        self.take("OF")
        title = self.span(start, self.at, original=True)
        seen, regions = [], []
        while self.peek() not in _STOPS:
            label_start = self.at
            labels = _intervals(self, kind, allow_symbols=True)
            _require(len(seen) + len(labels) <= 64 and
                     all(not x or not y or x[1] < y[0] or x[0] > y[1] for x in labels for y in seen))
            seen.extend(labels)
            uncertain |= None in labels
            field = self._field("labels", label_start, self.at)
            self.case_intervals[field["start"]] = kind, labels, seen
            self.take(":")
            region = self._region("CASE", label_start, [selector, field], uncertain=uncertain)
            regions.append(region)
            region["text"] = title + " · " + region["text"]
            active = (Expr("literal", True) if uncertain else
                      _and(parent, self._case_path(name, labels)))
            self._children(region, active, first, case_arm=True)
        _require(seen)
        if None in seen:
            # Unknown constants can alias other arms. Even a numeric arm
            # parsed earlier must stop inferring power for this whole CASE.
            for region in regions:
                region.update(uncertain=True)
                for field in region["fields"]:
                    field.update(editable=False)
            self.warnings.append(f"第 {selector['line']} 行 CASE 含符号标签，选择和标签保留为 ST。")
        if self.peek() == "ELSE":
            label_start = self.at
            self.take()
            region = self._region("CASE", label_start, [selector], uncertain=uncertain)
            region["text"] = title + " · ELSE"
            active = (Expr("literal", True) if uncertain else
                      _and(parent, self._case_path(name, seen, otherwise=True)))
            self._children(region, active, first)
        self.take("END_CASE")
        self.take(";")

    def _structured(self, parent, first):
        if self.peek() == "IF":
            self._conditional(parent, first)
        elif self.peek() == "CASE":
            self._case(parent, first)
        else:
            self._loop(first)

    def _control_edit(self, n, edit, value):
        level = edit.get("level")
        if type(level) is not int or not 0 <= level < len(n["controls"]):
            raise ValueError("控制层级无效，请刷新图形。")
        region = n["controls"][level]
        key = edit.get("field")
        field = next((f for f in region["fields"] if f["key"] == key), None)
        if not field or not field["editable"]:
            raise ValueError("控制字段不存在、含注释或仅可在 ST 中修改。")
        if key == "labels":
            parser = _Model(value)
            kind, old, seen = self.case_intervals[field["start"]]
            try:
                labels = _intervals(parser, kind)
                _require(not parser.peek())
                _require(all(b < c or a > d for a, b in labels for c, d in seen if (c, d) not in old))
            except _Unsupported:
                raise ValueError("CASE 标签须为类型范围内的整数或有序区间，不能与其他分支重叠。") from None
        else:
            expected = "BOOL" if key == "condition" else self.types.get(region.get("counter"), "INTEGER")
            self.check_value(value, expected)
            if key == "by":
                if re.fullmatch(r"[\s()+\-0_]+", value):
                    raise ValueError("FOR 步长不能为零。")
                if field.get("implicit"):
                    value = f"BY {value} "
        return self.replace(field["start"], field["end"], value)
