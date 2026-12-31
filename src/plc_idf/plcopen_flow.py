"""Structured ST ↔ ordered PLCopen LD control transfers.

The intermediate list describes real label, jump, return and data operations,
not an auxiliary copy in the XML. Conditions are evaluated at their original
control points. Back-edges execute within the same scan. Only reducible,
checked regions are lifted back to ST. No execution, I/O or PLC access here.
See the PLCopen TC6 v2.01 fbdObjects group shared by LD and FBD.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

from .edit_control import _intervals
from .ladder import LadderError
from .ladder_import import _require
from .ld_functions import function_pins
from .watch_expression import _PRECEDENCE
from .watch_logic import _Model

_SYMBOLS = {"+":"ADD", "-":"SUB", "*":"MUL", "/":"DIV", "=":"EQ", "<>":"NE",
            "<":"LT", "<=":"LE", ">":"GT", ">=":"GE", "**":"EXPT", "&":"AND"}
_BINARY = {v:k for k,v in _SYMBOLS.items() if k != "&"}
_BINARY.update({k:k for k in ("AND", "OR", "XOR", "MOD")})
_SHIFT = {"SHL", "SHR", "ROL", "ROR", "MULTIME", "DIVTIME"}


def pins(name, count):
    """Return ordered IEC pin names for a pure function, or raise ValueError."""
    from .plcopen_pous import signature
    sig = signature(name)
    if sig:
        _require(sig.kind == "function" and sig.accepts(count), "invalid user function signature")
        return tuple(sig.inputs)[:count]
    if name in _SHIFT and count == 2:
        return ("IN", "N") if name in {"SHL","SHR","ROL","ROR"} else ("IN1","IN2")
    if count == 1 and (name == "TRUNC" or re.fullmatch(r"[A-Z0-9]+_TO_[A-Z0-9]+", name)):
        return ("IN",)
    if name in ("LT","LE","GT","GE","EQ") and 2 < count <= 32:
        return tuple(f"IN{i}" for i in range(1,count+1))
    return function_pins(name, count)


@dataclass(frozen=True)
class Term:
    """Expression tree. A leaf carries a single checked IEC operand."""
    name: str
    args: tuple = ()
    function: bool = False

    def text(self):
        if not self.args and not self.function:
            return self.name
        parts = [child.text() for child in self.args]
        if self.name == "NOT":
            return f"NOT ({parts[0]})"
        if self.name == "-":
            return f"-({parts[0]})"
        if not self.function and self.name in _BINARY and len(parts) == 2:
            return f"({parts[0]} {_BINARY[self.name]} {parts[1]})"
        if self.name in ("OR", "AND", "XOR") and len(parts)>2:
            return "(" + (" "+self.name+" ").join(parts) + ")"
        return self.name + "(" + ", ".join(parts) + ")"

    def inverse(self):
        return self.args[0] if self.name == "NOT" and self.args else Term("NOT", (self,))


class _Tree(_Model):
    def parse(self, minimum=1, depth=0):
        _require(depth <= 72, "LD expression depth exceeded")
        token = self.take()
        if token == "(":
            term = self.parse(depth=depth+1)
            self.take(")")
        elif token in ("NOT", "+", "-"):
            child = self.parse(9, depth+1)
            if token == "NOT":
                term = Term("NOT", (child,))
            elif token == "+":
                term = child
            elif not child.args and re.fullmatch(r"[0-9][0-9_.Ee+-]*", child.name):
                term = Term("-" + child.name)
            else:
                term = Term("-", (child,))
        elif self.peek() == "(":
            self.take()
            args, named = [], {}
            if self.peek() == ")":
                # A diagnostic function with zero inputs is still a call.
                # Require explicit external metadata, never a bare operand.
                from .plcopen_vendor import vendor_signature
                sig = vendor_signature(token)
                _require(sig and sig.min_inputs == 0, "undeclared zero-input function")
            while self.peek() != ")":
                if self.words[self.at+1:self.at+2] == [":="]:
                    name = self.take()
                    self.take(":=")
                    _require(name not in named, "duplicate LD formal")
                    named[name] = len(args)
                args.append(self.parse(depth=depth+1))
                if self.peek() != ",":
                    break
                self.take()
                _require(self.peek() != ")", "trailing comma in LD call")
            self.take(")")
            order = pins(token, len(args))
            if named:
                _require(named.keys() == set(order), "mixed or unknown named LD arguments")
                args = [args[named[key]] for key in order]
            term = Term(token, tuple(args), function=not args or (token in _BINARY and len(args)==2))
        else:
            term = Term(token)
        while (level := _PRECEDENCE.get(self.peek(), 0)) >= minimum:
            operator = self.take()
            right = self.parse(level+1, depth+1)
            term = Term(_SYMBOLS.get(operator, operator), (term, right))
        return term


def expression(text):
    """Split a validated ST expression into connected data operations."""
    parser = _Tree(text)
    tree = parser.parse()
    _require(not parser.peek(), "trailing tokens in LD expression")
    return tree


@dataclass(frozen=True)
class Step:
    """One observable action or control node in execution order."""
    kind: str
    name: str = ""
    value: Term | None = None
    inputs: tuple = ()
    outputs: tuple = ()


def same_flow(before, after):
    """Compare two checked ordered LD programs without executing either.

    Matching every action, transfer target and conditional expression in
    sequence fixes both taken and fall-through edges. Keep label identities
    so a subsequent edit can still select the same destination. Permit IEC
    case differences and the parser's grouping of multi-input Boolean wires.
    """
    if len(before) != len(after):
        return False

    def operand(term):
        return None if term is None else expression(term.text())

    def identity(step):
        return (step.kind, step.name.upper(), operand(step.value),
                tuple((pin.upper(), operand(arg)) for pin, arg in step.inputs),
                tuple((pin.upper(), value.upper()) for pin, value in step.outputs))

    return all(left == right or identity(left) == identity(right)
               for left, right in zip(before, after, strict=True))


def _match(selector, labels):
    model = _Model(labels)
    intervals = _intervals(model)
    _require(not model.peek(), "only numeric CASE labels can be exchanged")
    result = None
    for low, high in intervals:
        item = Term("EQ", (selector, Term(str(low)))) if low == high else Term("AND", (
            Term("GE", (selector, Term(str(low)))), Term("LE", (selector, Term(str(high))))))
        result = Term("OR", (result, item)) if result else item
    return result


class Lower:
    """Translate native structured graph records to executable LD steps."""

    def __init__(self, graph):
        self.networks = graph["networks"]
        self.controls = graph["controls"]
        self.reserved = {n["target"].upper() for n in self.networks if n["kind"] == "label"}
        self.items = []
        for tag, index, *rest in graph["flow"]:
            if tag == "syntax":
                self.items.append((index.upper(), None))
            elif tag == "field":
                self.items.append((rest[0], self.controls[index]["fields"][rest[0]]))
            else:
                self.items.append((tag, index))
        self.i = self.serial = 0
        self.steps = []

    def peek(self):
        return self.items[self.i][0] if self.i < len(self.items) else ""

    def take(self, key):
        _require(self.peek() == key, f"expected {key} in structured flow")
        self.i += 1
        return self.items[self.i-1][1]

    def fresh(self, prefix):
        while True:
            self.serial += 1
            name = f"{prefix.upper()}{self.serial}"
            if name not in self.reserved:
                return name

    def add(self, *args):
        self.steps.append(Step(*args))

    def branch(self, end_loop):
        # Direct inverse of explicit_body's conditional transfers. Avoid
        # manufacturing a second pair of labels on each XML round trip.
        if self.reserved and [tag for tag, _ in self.items[self.i:self.i+5]] == [
                "IF", "condition", "THEN", "network", "END_IF"]:
            row = self.networks[self.items[self.i+3][1]]
            if row["kind"] == "goto" or (row["kind"] == "jump" and row["target"].upper() == "RETURN"):
                test = expression(self.items[self.i+1][1])
                if row["kind"] == "goto":
                    self.add("jump", row["target"].upper(), test)
                else:
                    self.add("return", "", test)
                self.i += 5
                return
        case = self.peek() == "CASE"
        if case:
            self.take("CASE")
            selector = expression(self.take("selector"))
            # Expressions are validated as pure. No effect may intervene
            # between failed tests. A matching arm jumps past all other tests.
            self.take("OF")
        finish = self.fresh("CaseEnd" if case else "IfEnd")
        while self.peek() in ("IF", "ELSIF", "labels"):
            skip = self.fresh("CaseNext" if case else "IfNext")
            if case:
                test = _match(selector, self.take("labels"))
                self.take(":")
            else:
                self.take(self.peek())
                test = expression(self.take("condition"))
                self.take("THEN")
            self.add("jump", skip, Term("NOT", (test,)))
            self.sequence(end_loop)
            self.add("jump", finish)
            self.add("label", skip)
            if self.peek() not in ("ELSIF", "labels"):
                break
        if self.peek() == "ELSE":
            self.take("ELSE")
            self.sequence(end_loop)
        self.add("label", finish)
        self.take("END_CASE" if case else "END_IF")

    def loop(self):
        kind = self.peek()
        self.take(kind)
        head, end = self.fresh(kind.title()+"Head"), self.fresh("LoopEnd")
        if kind == "FOR":
            counter = self.take("counter").upper()
            self.take(":=")
            first = expression(self.take("from"))
            self.take("TO")
            stop = expression(self.take("to"))
            step = Term("1")
            if self.peek() == "BY":
                self.take("BY")
                step = expression(self.take("by"))
            _require(not step.args and re.fullmatch(r"[+-]?\d{1,16}", step.name) and int(step.name),
                     "PLCopen FOR requires a nonzero integer step")
            self.add("write", counter, first)
            condition = Term("LE" if int(step.name)>0 else "GE", (Term(counter), stop))
        elif kind == "WHILE":
            condition = expression(self.take("condition"))
        self.add("label", head)
        if kind != "REPEAT":
            self.take("DO")
            self.add("jump", end, Term("NOT", (condition,)))
        self.sequence(end)
        if kind == "FOR":
            self.add("write", counter, Term("ADD", (Term(counter), step)))
        if kind == "REPEAT":
            self.take("UNTIL")
            self.add("jump", head, Term("NOT", (expression(self.take("condition")),)))
        else:
            self.add("jump", head)
        self.add("label", end)
        self.take("END_"+kind)

    def sequence(self, end_loop=None):
        while self.peek() in ("network", "IF", "CASE", "FOR", "WHILE", "REPEAT"):
            if self.peek() == "network":
                row = self.networks[self.take("network")]
                _require(row["kind"] != "st", "unresolved instructions require a declared IEC signature")
                target = row["target"].upper()
                if row["kind"] in ("label", "goto"):
                    self.add("label" if row["kind"] == "label" else "jump", target)
                elif row["kind"] == "jump":
                    if target == "RETURN":
                        self.add("return")
                    else:
                        _require(end_loop, "EXIT outside a loop")
                        self.add("jump", end_loop)
                elif row["kind"] == "block":
                    self.add("call", target, None,
                             tuple((pin, expression(val)) for pin,val in row["pins"].items()),
                             tuple(row["outputs"].items()))
                else:
                    self.add("write", target, expression(row["rhs"]))
            else:
                if self.peek() in ("IF", "CASE"):
                    self.branch(end_loop)
                else:
                    self.loop()
                self.take(";")

    def lower(self):
        """Return ordered steps, rejecting incomplete program flows."""
        self.sequence()
        _require(self.i == len(self.items) and self.steps, "incomplete LD flow")
        if self.reserved or any(n["kind"] == "goto" for n in self.networks):
            from .plcopen_jumps import validate_steps
            validate_steps(self.steps)
        return self.steps


def _case_labels(test):
    """Recognize disjunctions of singleton and inclusive-range matches."""
    if test.function:
        return None
    if test.name == "OR" and len(test.args) == 2:
        a, b = map(_case_labels, test.args)
        if a and b and a[0] == b[0]:
            return a[0], a[1] + ", " + b[1]
    if test.name == "EQ" and len(test.args) == 2:
        selector, low = test.args
        high = low
    elif test.name == "AND" and len(test.args) == 2:
        a, b = test.args
        # GE/LE can be IEC comparison chains. A range describes exactly
        # two binary comparisons and may never drop a third operand.
        if ((a.name, b.name) != ("GE", "LE") or a.function or b.function
                or len(a.args) != 2 or len(b.args) != 2 or a.args[0] != b.args[0]):
            return None
        selector, low, high = a.args[0], a.args[1], b.args[1]
    else:
        return None
    if all(not v.args and re.fullmatch(r"-?\d{1,16}", v.name) for v in (low, high)):
        return selector.text(), low.name if low == high else low.name+".."+high.name
    return None


class Lift:
    """Reconstruct structured control by actual branch targets and back-edges.

    Label spelling may suggest a CASE or FOR, but cannot override a changed
    predicate or edge. Irreducible/crossing jumps are rejected, not dropped.
    """
    def __init__(self, steps):
        self.steps = steps
        self.labels, self.back = {}, {}
        for i, step in enumerate(steps):
            if step.kind == "label":
                _require(step.name not in self.labels, "duplicate LD label")
                self.labels[step.name] = i
        for i, step in enumerate(steps):
            if step.kind == "jump":
                _require(step.name in self.labels, "missing LD jump target")
                target = self.labels[step.name]
                if target < i:
                    _require(target not in self.back, "multiple back edges to one label")
                    self.back[target] = i

    def _arms(self, i, stop, depth, exit_to):
        arms, finish = [], None
        while i < stop:
            test = self.steps[i]
            if test.kind != "jump" or not test.value:
                break
            label = self.labels[test.name]
            if not i+1 < label < (finish if finish is not None else stop):
                break
            tail = self.steps[label-1]
            if tail.kind != "jump" or tail.value or not label < self.labels[tail.name] < stop:
                break
            if finish is not None and finish != self.labels[tail.name]:
                break
            finish = self.labels[tail.name]
            arms.append((test.value.inverse(), i+1, label-1))
            i = label+1
        if not arms:
            return None
        matches = [_case_labels(test) for test, _, _ in arms]
        case = (self.steps[finish].name.startswith("CASEEND") and all(matches)
                and len({m[0] for m in matches}) == 1)
        lines = ["CASE "+matches[0][0]+" OF"] if case else []
        for pos,(test, first, last) in enumerate(arms):
            if case:
                lines.append("    "+matches[pos][1]+":")
            else:
                lines.append(("ELSIF " if pos else "IF ")+test.text()+" THEN")
            lines.extend(self._body(first, last, depth, exit_to, indent=8 if case else 4))
        if i < finish:
            lines.append("ELSE")
            lines.extend(self._body(i, finish, depth, exit_to))
        lines.append("END_CASE;" if case else "END_IF;")
        return lines, finish+1

    def _loop(self, i, stop, depth, init):
        last = self.back[i]
        _require(i+1 < last < stop, "back edge crosses a control region")
        after = last+1
        end = None
        if after < stop and self.steps[after].kind == "label" and after not in self.back:
            end = self.steps[after].name
        back, gate = self.steps[last], self.steps[i+1]
        if back.value:
            lines = ["REPEAT", *self._body(i+1, last, depth, end),
                     "UNTIL "+back.value.inverse().text()+" END_REPEAT;"]
        else:
            _require(end and gate.kind == "jump" and gate.name == end and gate.value,
                     "unconditional backward jump without a matching exit test")
            condition = gate.value.inverse()
            add = self.steps[last-1]
            is_for = (self.steps[i].name.startswith("FORHEAD") and init and init.kind == "write"
                      and add.kind == "write" and add.name == init.name
                      and add.value.name == "ADD" and not add.value.function and len(add.value.args) == 2
                      and add.value.args[0] == Term(init.name) and len(condition.args) == 2
                      and not condition.function
                      and condition.args[0] == Term(init.name)
                      and not add.value.args[1].args and re.fullmatch(r"-?\d{1,16}", add.value.args[1].name))
            if is_for:
                step = int(add.value.args[1].name)
                _require(step and condition.name == ("LE" if step>0 else "GE"),
                         "inconsistent FOR increment or test")
                extra = "" if step == 1 else " BY "+str(step)
                header = f"FOR {init.name} := {init.value.text()} TO {condition.args[1].text()}{extra} DO"
                lines = [header, *self._body(i+2, last-1, depth, end), "END_FOR;"]
                return lines, after+1, True
            lines = ["WHILE "+condition.text()+" DO", *self._body(i+2,last,depth,end), "END_WHILE;"]
        return lines, after+int(end is not None), False

    def _body(self, first, stop, depth, exit_to, indent=4):
        _require(first < stop and depth < 16, "empty or overly nested LD region")
        result = self._sequence(first, stop, depth+1, exit_to)
        _require(result, "empty LD region")
        return [" "*indent+line for line in result]

    def _sequence(self, i, stop, depth, exit_to):
        lines = []
        while i < stop:
            step = self.steps[i]
            if step.kind == "label":
                if i in self.back:
                    init = self.steps[i-1] if lines and i>0 and self.steps[i-1].kind == "write" else None
                    block, i, folded = self._loop(i, stop, depth, init)
                    if folded:
                        lines.pop()
                    lines.extend(block)
                    continue
                # Only earlier jumps resolving to this position could consume
                # a label. Any unstructured forward branch is handled below.
            elif step.kind == "write":
                lines.append(f"{step.name} := {step.value.text()};")
            elif step.kind == "call":
                pins_in = [f"{k} := {v.text()}" for k,v in step.inputs]
                pins_out = [f"{k} => {v}" for k,v in step.outputs]
                lines.append(step.name+"("+", ".join(pins_in+pins_out)+");")
            elif step.kind == "return" or step.name == exit_to:
                jump = "RETURN;" if step.kind == "return" else "EXIT;"
                lines.append(f"IF {step.value.text()} THEN {jump} END_IF;" if step.value else jump)
            elif step.kind == "jump":
                compound = self._arms(i, stop, depth, exit_to)
                if compound:
                    block, i = compound
                    lines.extend(block)
                    continue
                label = self.labels[step.name]
                _require(step.value and i+1 < label < stop and label not in self.back,
                         "unsupported crossing or unconditional jump")
                lines += ["IF "+step.value.inverse().text()+" THEN",
                          *self._body(i+1, label, depth, exit_to), "END_IF;"]
                i = label
            else:
                raise LadderError("invalid LD action")
            i += 1
        return lines

    def source(self):
        """Return a checked ST statement sequence without declarations."""
        return "\n".join(self._sequence(0, len(self.steps), 0, None))
