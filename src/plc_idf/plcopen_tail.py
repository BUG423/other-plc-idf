"""Optional, local translation of scalar recursion into ordinary IEC loops.

This module accepts an already supported PLCopen exchange program. It checks
every branch independently, does not inline arbitrary calls, never runs ST
and has no access to controllers or files. There is no runtime depth limit.
The result preserves termination or divergence, not stack use or scan time.
"""
from __future__ import annotations

from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
import re

from .backends.watch import WATCH_TYPES, _WATCH_INT
from .ladder import LadderError
from .ladder_import import _require
from .open_contract import INTEGER_RANGES
from .watch_logic import _Model


@dataclass(frozen=True)
class _Function:
    name: str
    result: str
    inputs: dict[str, str]
    start: int
    end: int


def _groups(words):
    """Find local call cycles without translating unrelated, nonrecursive ST."""
    starts = [i for i, w in enumerate(words[:-1]) if w == "FUNCTION"]
    names = {words[i+1] for i in starts}
    spans, reach = {}, {}
    for i in starts:
        name = words[i+1]
        try:
            end = words.index("END_FUNCTION", i+2)
        except ValueError:
            end = len(words)
        spans[name] = i, end
        calls = {words[j] for j in range(i+2, end-1) if words[j+1] == "("}
        reach.setdefault(name, set()).update(calls & names)
    try:
        TopologicalSorter(reach).prepare()
        return spans, []
    except CycleError:
        pass
    _require(len(names) <= 63, "portable conversion supports at most 63 functions")
    for middle in names:
        for descendants in reach.values():
            if middle in descendants:
                descendants.update(reach[middle])
    groups, assigned = [], set()
    for key in spans:
        if key in reach[key] and key not in assigned:
            group = [n for n in spans if n in reach[key] and key in reach[n]]
            assigned.update(group)
            groups.append(group)
    return spans, groups


def _header(parser, start, end):
    parser.at = start
    parser.take("FUNCTION")
    name = parser.take()
    parser.take(":")
    result = parser.take()
    inputs = {}
    while parser.peek() == "VAR_INPUT":
        pos = parser.at
        pins = parser._section()
        _require(not set(pins).intersection(inputs) and all(isinstance(t, str) and t in WATCH_TYPES
                         for t in pins.values()), "portable recursion requires scalar inputs")
        _require(not set(parser.words[pos:parser.at]) & {":=", "RETAIN", "NON_RETAIN", "CONSTANT"},
                 "portable recursion does not support input initializers or storage modifiers")
        inputs.update(pins)
    _require(inputs and parser.peek() == "IF", "portable recursion requires VAR_INPUT and a complete IF tree")
    return _Function(name, result, inputs, parser.at, end)


_OPERANDS = frozenset("TRUE FALSE ( ) + - * / ** MOD < <= = <> >= > AND & OR XOR NOT".split())


class _Body:
    """Render a total decision tree. Only result assignment leaves are legal."""

    def __init__(self, parser, group, dest, current, future, state):
        self.p = parser
        self.group, self.dest = group, dest
        self.current, self.future, self.state = current, future, state

    def render(self, item, indent):
        self.item = item
        self.rename = dict(zip(item.inputs, self.current, strict=True))
        self.p.at = item.start
        lines = self.branch(indent)
        _require(self.p.at == item.end, "tail calls may not have a continuation")
        return lines

    def expression(self, words):
        # The original LD exporter already checked types and operator grammar.
        # Admit only inputs, literals and side-effect-free elementary operators.
        parts = []
        for w in words:
            _require(w in self.rename or w in _OPERANDS or self.p.is_literal(w),
                     "expected a pure scalar expression, recursion must be in tail position")
            parts.append(self.rename.get(w, w))
        _require(parts, "empty expression in tail-recursive function")
        return " ".join(parts)

    def branch(self, indent):
        p = self.p
        if p.peek() != "IF":
            p.take(self.item.name)
            p.take(":=")
            start = p.at
            while p.peek() != ";":
                p.take()
            words = _strip(p.words[start:p.at])
            p.take(";")
            if p.peek() == "RETURN":
                p.take()
                p.take(";")
            if (len(words) >= 4 and words[0] in self.group and words[1] == "("
                    and _close(words, 1) == len(words)-1):
                return self.transfer(words[0], words[2:-1], indent)
            return [f"{indent}{self.dest} := {self.expression(words)};", indent + "EXIT;"]
        lines = []
        while p.peek() in ("IF", "ELSIF"):
            keyword, start = p.take(), p.at
            while p.peek() != "THEN":
                p.take()
            lines.append(f"{indent}{keyword} {self.expression(p.words[start:p.at])} THEN")
            p.take("THEN")
            lines.extend(self.branch(indent + "    "))
        _require(p.peek() == "ELSE", "an explicit result is required on every branch")
        p.take()
        lines.append(indent + "ELSE")
        lines.extend(self.branch(indent + "    "))
        p.take("END_IF")
        p.take(";")
        return [*lines, indent + "END_IF;"]

    def transfer(self, target, words, indent):
        params = list(self.group[target].inputs)
        # No inner call or comma operator is allowed in an argument. Split
        # named associations before staging each value in the original frame.
        actuals = {}
        start = 0
        for end in [i for i, word in enumerate(words) if word == ","] + [len(words)]:
            arg = words[start:end]
            _require(len(actuals) < len(params), "extra tail argument")
            if arg[1:2] == [":="]:
                formal, arg = arg[0], arg[2:]
            else:
                formal = params[len(actuals)]
            _require(formal in params and formal not in actuals, "unknown or duplicate tail argument")
            depth = 0
            for token in arg:
                depth += int(token == "(") - int(token == ")")
                _require(depth >= 0, "recursive call must be the full result expression")
            _require(depth == 0, "unbalanced tail argument")
            actuals[formal] = self.expression(arg)
            start = end + 1
        _require(len(actuals) == len(params), "missing tail argument")
        lines = [f"{indent}{tmp} := {actuals[pin]};" for tmp, pin in zip(self.future, params, strict=True)]
        lines.extend(f"{indent}{slot} := {tmp};" for slot, tmp in zip(self.current, self.future, strict=True))
        if len(self.group) > 1:
            lines.append(f"{indent}{self.state} := {list(self.group).index(target)};")
        return lines


def _rewrite(parser, group, entry, prefix):
    types = list(entry.inputs.values())
    _require(all(v.result == entry.result and list(v.inputs.values()) == types for v in group.values()),
             "mutual tail calls must have identical ordered scalar types and return type")
    current = [prefix + "Arg" + str(i) for i in range(len(types))]
    future = [prefix + "Next" + str(i) for i in range(len(types))]
    state = prefix + "State"
    lines = ["VAR"]
    for a, b, kind in zip(current, future, types, strict=True):
        lines.append(f"    {a}, {b} : {kind};")
    if len(group) > 1:
        lines.append(f"    {state} : INT;")
    lines.append("END_VAR")
    lines.extend(f"{slot} := {arg};" for slot, arg in zip(current, entry.inputs, strict=True))
    if len(group) > 1:
        lines.append(f"{state} := {list(group).index(entry.name)};")
    lines.append("WHILE TRUE DO")
    body = _Body(parser, group, entry.name, current, future, state)
    for i, item in enumerate(group.values()):
        if len(group) == 1:
            lines.extend(body.render(item, "    "))
            break
        if i + 1 == len(group):
            lines.append("    ELSE")
        else:
            lines.append(f"    {'ELSIF' if i else 'IF'} {state} = {i} THEN")
        lines.extend(body.render(item, "        "))
    if len(group) > 1:
        lines.append("    END_IF;")
    lines.append("END_WHILE;")
    return "\n".join(lines) + "\n"


_INTEGER = INTEGER_RANGES | {k: _WATCH_INT[k] for k in ("SINT", "USINT")}
_REVERSE = {"<": ">", "<=": ">=", ">": "<", ">=": "<="}
_INVERSE = {"<": ">=", "<=": ">", ">": "<=", ">=": "<"}


def _close(words, left):
    """Find the matching parenthesis of a previously checked expression."""
    depth = 0
    for pos in range(left, len(words)):
        depth += int(words[pos] == "(") - int(words[pos] == ")")
        if not depth:
            return pos
    raise LadderError("unbalanced recursive expression")


def _strip(words):
    while words and words[0] == "(" and _close(words, 0) == len(words)-1:
        words = words[1:-1]
    return words


def _integer(words, kind):
    tokens = _strip(words)
    sign = 1
    if tokens and tokens[0] in ("+", "-"):
        sign = -1 if tokens[0] == "-" else 1
        tokens = tokens[1:]
    _require(len(tokens) == 1, "recurrence requires a literal integer bound and step")
    raw = tokens[0].removeprefix(kind + "#")
    _require(re.fullmatch(r"[+-]?[0-9]+(?:_[0-9]+)*", raw) and len(raw) <= 30,
             "recurrence requires a decimal integer bound and step")
    value = sign * int(raw)
    lo, hi = _INTEGER[kind]
    _require(lo <= value <= hi, "recurrence bound or step outside its IEC type")
    return value


def _recurrence(parser, entry, prefix):
    """Detect one reversible self-call in an integer IF/ELSE recurrence.

    A monotone step terminating before wraparound has a unique predecessor.
    Reconstructing those predecessors avoids a stack and any depth cutoff.
    Return None for other shapes so only the strict tail parser can accept them.
    """
    w = parser.words[entry.start:entry.end]
    if (len(entry.inputs) != 1 or entry.result not in _INTEGER or
            any(w.count(k) != 1 for k in ("IF", "THEN", "ELSE", "END_IF"))
            or w[-2:] != ["END_IF", ";"]):
        return None
    arg, kind = next(iter(entry.inputs.items()))
    if kind not in _INTEGER:
        return None
    then, otherwise = w.index("THEN"), w.index("ELSE")
    condition = _strip(w[1:then])
    branches = []
    for arm in (w[then+1:otherwise], w[otherwise+1:-2]):
        if arm[-2:] == ["RETURN", ";"]:
            arm = arm[:-2]
        if arm[:2] != [entry.name, ":="] or arm[-1:] != [";"] or arm.count(";") != 1:
            return None
        branches.append(_strip(arm[2:-1]))
    if sum(expr.count(entry.name) for expr in branches) != 1:
        return None
    first = entry.name in branches[0]
    recursive, base = branches if first else branches[::-1]
    start = recursive.index(entry.name)
    if recursive[start+1:start+2] != ["("]:
        return None
    end = _close(recursive, start+1)
    if start == 0 and end == len(recursive)-1:
        return None

    comparisons = [i for i, word in enumerate(condition) if word in _REVERSE]
    _require(len(comparisons) == 1, "recurrence requires one ordered integer boundary")
    pos = comparisons[0]
    left, op, right = _strip(condition[:pos]), condition[pos], _strip(condition[pos+1:])
    if right == [arg]:
        left, op, right = right, _REVERSE[op], left
    _require(left == [arg], "recurrence boundary must compare the input with an integer")
    bound = _integer(right, kind)
    # Express the condition in the direction that enters the recursive arm.
    op = op if first else _INVERSE[op]
    actual = recursive[start+2:end]
    if actual[:2] == [arg, ":="]:
        actual = actual[2:]
    actual = _strip(actual)
    down = op in (">", ">=")
    forward, backward = ("-", "+") if down else ("+", "-")
    _require(actual[:2] == [arg, forward], "recurrence must step toward its base case")
    step = _integer(actual[2:], kind)
    _require(step > 0, "recurrence requires a positive integer step")
    # Only the last step can pass the stopping boundary. Even for a strict
    # comparison and a non-unit stride, it must stay inside the argument type.
    lo, hi = _INTEGER[kind]
    if down:
        _require(bound + int(op == ">") - step >= lo, "recurrence step could underflow")
    else:
        _require(bound - int(op == "<") + step <= hi, "recurrence step could overflow")

    cursor, value = prefix + "Cursor", prefix + "Value"

    def render(words):
        # The common LD type checker validated the expression. Retain each
        # operator and parenthesis. Never reassociate a chain of calculations.
        _require(all(x in (arg, value, "(", ")", "+", "-", "*") or
                     re.fullmatch(r"(?:[A-Z]+#)?[+-]?[0-9]+(?:_[0-9]+)*", x) for x in words),
                 "recurrence uses unsupported operations outside the recursive call")
        return " ".join(cursor if x == arg else x for x in words)

    combine = render([*recursive[:start], value, *recursive[end+1:]])
    lines = ["VAR", f"    {cursor} : {kind};", f"    {value} : {entry.result};", "END_VAR",
             f"{cursor} := {arg};",
             f"WHILE {cursor} {op} {bound} DO", f"    {cursor} := {cursor} {forward} {step};",
             "END_WHILE;", f"{value} := {render(base)};",
             f"WHILE {cursor} <> {arg} DO", f"    {cursor} := {cursor} {backward} {step};",
             f"    {value} := {combine};", "END_WHILE;", f"{entry.name} := {value};"]
    return "\n".join(lines) + "\n"


def portable_recursion_info(source: str) -> tuple[str, dict]:
    """Return ST plus booleans tail_calls_translated and recurrences_translated.

    The input is a complete Unicode ST draft. Accept total IF/ELSIF/ELSE
    trees of direct tail calls, or single reversible integer recurrences.
    Unsupported recursive shapes raise ValueError. No source, XML, files or
    runtime state are changed. Termination and scan time remain unproved.
    """
    from .plcopen_ld import export_flow

    flags = {"tail_calls_translated": False, "recurrences_translated": False}
    _require(isinstance(source, str), "expected ST text")
    if "FUNCTION" not in source.upper():
        return source, flags
    parser = _Model(source, dynamic=False)
    spans, groups = _groups(parser.words)
    if not groups:
        return source, flags
    original = export_flow(source)
    _require({n for g in groups for n in g} == set(original["model"].get("recursive_functions", [])),
             "inconsistent recursive call graph")
    suffix = 0
    while any(w.startswith(f"LDTAIL{suffix}") for w in parser.words):
        suffix += 1
    prefix = f"LDTail{suffix}"
    edits = []
    try:
        for names in groups:
            group = {name: _header(parser, *spans[name]) for name in names}
            for entry in group.values():
                start = parser.tokens[entry.start].start()
                end = parser.tokens[entry.end].start()
                text = _recurrence(parser, entry, prefix) if len(group) == 1 else None
                if text is None:
                    text = _rewrite(parser, group, entry, prefix)
                    flags["tail_calls_translated"] = True
                else:
                    flags["recurrences_translated"] = True
                edits.append((start, end, text))
                _require(sum(len(edit[2]) for edit in edits) <= 128 * 1024, "portable ST exceeds editor size")
    except (ValueError, IndexError, RecursionError) as error:
        raise LadderError(str(error) or "unsupported recursive function") from None
    for start, end, replacement in sorted(edits, reverse=True):
        source = source[:start] + replacement + source[end:]
    checked = export_flow(source)
    _require(not checked["model"].get("recursive_functions"), "portable ST still contains recursion")
    return source, flags


def portable_recursion(source: str) -> str:
    """Return a nonrecursive ST copy, preserving nonrecursive text unchanged.

    Accepts the same programs as portable_recursion_info. Raises ValueError
    for unsupported recursion. Does not read files, write or execute code.
    """
    return portable_recursion_info(source)[0]
