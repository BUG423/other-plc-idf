"""Source-linked instruction and function pins for the interactive editor.

This is a presentation layer over the conservative ST/LD editor. Unknown
calls keep the original opaque data-flow boundary. Named associations are
syntactic evidence only, and positional arguments acquire a formal name
only from a recognized signature. No code is evaluated or imported, no
runtime values are synthesized, and no file or device is accessed.
"""
from __future__ import annotations

from copy import copy
import re

from .backends.watch import BLOCK_PINS, WATCH_TYPES
from .edit_model import _BOUNDARIES, _DECLARATIONS, _Editor, _check, _index, _read
from .ladder import Expr, LadderError
from .ld_functions import FUNCTION_NAMES, function_pins
from .open_contract import _RESERVED, structural_st_text
from .watch_expression import _Term, _check_type
from .watch_logic import (_ALWAYS, _IDENT, _Model, _REFERENCE, _SECTIONS, _Unsupported,
                          _independent_writes, _require)


INSTRUCTION_OPS = frozenset({"port", "instruction_name", "instruction_target", "instruction_rhs"})
_OPERATORS = {"AND", "OR", "XOR", "MOD"}
_COMMENT = re.compile(r"\(\*|\*\)")
_SPECIAL = re.compile(r"""//|\(\*|['"]""")
_ENDLINE = re.compile(r"[\r\n]")
_QUALIFIED = re.compile(r"[a-z_]\w*(?:\s*\.\s*[a-z_]\w*)*", re.ASCII | re.I)


def _shadow(text):
    """Keep quoted arguments as single tokens without examining their content.

    _Model masks comments and strings. Preserve a quoted port's actual extent
    with a same-width placeholder. It can never become an editable identifier.
    """
    if "'" not in text and '"' not in text:
        return text
    chars, pos = list(text), 0
    while token := _SPECIAL.search(text, pos):
        start, pos = token.span()
        if token[0] == "//":
            newline = _ENDLINE.search(text, pos)
            pos = newline.end() if newline else len(text)
        elif token[0] == "(*":
            depth = 1
            for marker in _COMMENT.finditer(text, pos):
                depth += 1 if marker[0] == "(*" else -1
                if not depth:
                    pos = marker.end()
                    break
            _require(not depth)
        else:
            while pos < len(text):
                ch = text[pos]
                pos += 1
                if ch == "$":
                    pos += 1
                elif ch == token[0]:
                    if pos == len(text) or text[pos] != ch:
                        break
                    pos += 1
            else:
                raise _Unsupported
            chars[start:pos] = "_" * (pos - start)
    return "".join(chars)


class _Functions(dict):
    """Ordered function arguments and the subset that must be writable."""

    def __init__(self):
        super().__init__()
        self.inouts = {}
        self.minimum = {}


def _functions(model):
    """Read scalar signatures prior to PROGRAM or supplied by the unit view."""
    from .plcopen_vendor import vendor_signatures

    if hasattr(model, "unit_functions"):
        return model.unit_functions
    result = _Functions()
    vendor = vendor_signatures()
    seen = set(vendor)
    for name, sig in vendor.items():
        if sig.kind == "function":
            result[name] = sig.inputs, sig.result
            result.inouts[name] = set(sig.inouts)
            if sig.min_inputs is not None:
                result.minimum[name] = sig.min_inputs
    parser = copy(model)
    for i in range(model.first):
        if model.words[i] != "FUNCTION":
            continue
        parser.at = i + 1
        try:
            name = parser.take()
            if name in seen:
                result.pop(name, None)
                result.inouts.pop(name, None)
                continue
            seen.add(name)
            parser.take(":")
            output = parser._resolve(parser.take())
            _require(isinstance(output, str) and output in WATCH_TYPES)
            inputs, refs = {}, set()
            while parser.peek() in _SECTIONS:
                section = parser.peek()
                _require(section != "VAR_OUTPUT")
                pos = parser.at
                fields = parser._section()
                if section == "VAR_IN_OUT":
                    _require(fields and not {":=", "RETAIN", "NON_RETAIN", "CONSTANT"}.intersection(
                        parser.words[pos:parser.at]))
                    refs.update(fields)
                if section in ("VAR_INPUT", "VAR_IN_OUT"):
                    for pin, spec in fields.items():
                        kind = parser._resolve(spec)
                        _require(pin not in inputs and isinstance(kind, str) and kind in WATCH_TYPES)
                        inputs[pin] = kind
            _require(parser.at < model.first and parser.peek() not in ("VAR_EXTERNAL", "VAR_GLOBAL"))
            result[name] = inputs, output
            result.inouts[name] = refs
        except _Unsupported:
            continue
    return result


def _describe(model, functions, call, name):
    """Describe only known formal mappings. Never infer types from actuals."""
    ports = call["ports"]
    named = any(p["direction"] != "arg" for p in ports)
    outputs, refs = set(), set()
    result = None
    if name in functions:
        kind = "function"
        pins, result = functions[name]
        refs = functions.inouts.get(name, set())
    elif (call["role"] == "statement" and call["parent"] is None
          and (model.types.get(name) in model.block_pins or name in model.procedures)):
        kind = "block"
        block = name if name in model.procedures else model.types[name]
        pins = model.block_pins[block]
        outputs = model.block_outputs[block]
        refs = model.block_inouts.get(block, set())
    elif name not in model.user_functions and name not in model.types:
        try:
            pins = dict.fromkeys(function_pins(name, len(ports)))
        except LadderError:
            return
        kind = "standard"
    else:
        return
    if named:
        formals = [p["name"].upper() for p in ports]
        if any(key not in pins or p["direction"] != ("out" if key in outputs else "in")
               for key, p in zip(formals, ports)):
            return
    else:
        formals = [key for key in pins if key not in outputs]
        if len(ports) > len(formals):
            return
    call["kind"] = kind
    if result:
        call["result_type"] = result
    for port, key in zip(ports, formals):
        port["formal"] = key
        if key in refs:
            port["direction"] = "inout"
        if pins[key]:
            port["type"] = pins[key]


class _Calls:
    """Parse balanced call sites in one expression, retaining absolute spans."""

    def __init__(self, model, functions, calls, a, b, role):
        _require(0 < b - a <= 8192)
        self.model, self.functions, self.calls = model, functions, calls
        self.offset, self.role = a, role
        source = model.source[a:b]
        parser = _Model(_shadow(source), dynamic=False)
        self.words, self.tokens = parser.words, parser.tokens
        _require(len(self.words) <= 2048)
        self.close, self.commas = {}, {}
        stack = []
        for i, word in enumerate(self.words):
            _require(word not in _BOUNDARIES and word not in _DECLARATIONS and word not in (";", "{", "}"))
            if word in ("(", "["):
                _require(len(stack) < 32)
                stack.append(i)
                self.commas[i] = []
            elif word in (")", "]"):
                _require(stack)
                left = stack.pop()
                _require((self.words[left], word) in (("(", ")"), ("[", "]")))
                self.close[left] = i
            elif word == ",":
                _require(stack)
                self.commas[stack[-1]].append(i)
        _require(not stack)

    def bounds(self, start, end):
        _require(start < end)
        a = self.offset + self.tokens[start].start()
        b = self.offset + self.tokens[end - 1].end()
        return dict(start=a, end=b, line=self.model.line(a), end_line=self.model.line(b))

    def scan(self, start=0, end=None, parent=None, depth=0):
        end = len(self.words) if end is None else end
        _require(depth <= 12)
        roots = []
        i = start
        while i < end:
            word = self.words[i]
            _require(word not in (":=", "=>"))
            if (i + 1 < end and self.words[i + 1] == "(" and _REFERENCE.fullmatch(word)
                    and word not in _RESERVED - _OPERATORS
                    and (word not in _OPERATORS or i == start or self.words[i-1] == "(")):
                _require(i == start or self.words[i-1] != ".")
                last = self.close[i + 1]
                roots.append(self._call(i, last, parent, depth))
                i = last + 1
            else:
                i += 1
        return roots

    def _call(self, i, last, parent, depth):
        _require(len(self.calls) < 64)
        name = self.tokens[i].group()
        start = self.offset + self.tokens[i].start()
        _require(len(name) <= 128 and self.model.source[start:start+len(name)] == name)
        index = len(self.calls)
        call = dict(id=index, name=name, role=self.role, depth=depth, parent=parent,
                    kind="unknown", ports=[], renamable=False, **self.bounds(i, last + 1))
        self.calls.append(call)
        begin = i + 2
        labels = set()
        if begin != last:
            for end in [*self.commas[i+1], last]:
                _require(begin < end and len(call["ports"]) < 64)
                direction, label = "arg", "#" + str(len(call["ports"]) + 1)
                if begin + 1 < end and self.words[begin + 1] in (":=", "=>"):
                    label = self.tokens[begin].group()
                    _require(_IDENT.fullmatch(label) and label.upper() not in labels)
                    labels.add(label.upper())
                    direction = "in" if self.words[begin + 1] == ":=" else "out"
                    begin += 2
                span = self.bounds(begin, end)
                a, b = span["start"], span["end"]
                value = self.model.source[a:b]
                editable = value == self.model.code[a:b] and len(value) <= 2048
                port = dict(name=label, direction=direction, value=value, editable=editable, **span)
                if begin + 1 == end and editable and self.model.types:
                    variable = self.words[begin]
                    if self.model._type(variable, self.model.types) in WATCH_TYPES:
                        port["variable"] = variable
                children = self.scan(begin, end, index, depth + 1)
                if children:
                    port["children"] = children
                    nested = self.calls[children[0]]
                    if nested["start"] == a and nested["end"] == b:
                        port["child"] = children[0]
                call["ports"].append(port)
                begin = end + 1
        _describe(self.model, self.functions, call, self.words[i])
        return index


class _Shape(_Model):
    """Check the syntax between opaque calls without inventing return types."""

    def kind(self, name):
        _require(_REFERENCE.fullmatch(name) or self.is_dynamic(name))
        return None


def _instruction(model, row, calls, collect):
    parser = _Model(_shadow(row["text"]))
    words = parser.words
    _require(len(words) >= 4 and words[-1] == ";" and words.count(";") == 1)
    a, b = row["start"], row["start"] + parser.tokens[-2].end()
    projected = dict(row)
    if words[1] == ":=":
        target = words[0]
        _require(_REFERENCE.fullmatch(target) or model.assignable_type(target))
        _require(target not in _RESERVED and parser.tokens[0].start() == 0)
        start = a + parser.tokens[2].start()
        roots = collect(start, b, "rhs")
        _require(roots)
        # Only accept one complete RHS. A second unrelated statement on
        # the same line must not disappear behind a valid nested call.
        text, pos = [], start
        for index in roots:
            child = calls[index]
            text.extend((model.code[pos:child["start"]], " _result_ "))
            pos = child["end"]
        shape = _Shape("".join(text) + model.code[pos:b])
        shape.expression()
        _require(not shape.peek())
        projected.update(target=target, rhs=model.source[start:b])
        if model.is_dynamic(target):
            projected["dynamic_target"] = True
    else:
        roots = collect(a, b, "statement")
        _require(len(roots) == 1 and calls[roots[0]]["start"] == a and calls[roots[0]]["end"] == b)
    for call in calls:
        call["renamable"] = True
    projected.update(kind="instruction", editable=True, flow_unknown=True,
                     supply_paths=None, effective_paths=None, can_insert=False, can_delete=False,
                     can_up=False, can_down=False, wrap_last=None, wrap_end=None)
    return projected


def _project_row(model, functions, row):
    calls = []

    def collect(a, b, role):
        if "(" not in model.code[a:b]:
            return []
        return _Calls(model, functions, calls, a, b, role).scan()

    projected = dict(row)
    try:
        if row["kind"] == "st":
            projected = _instruction(model, row, calls, collect)
        elif row["kind"] == "block":
            for a, b in row["pin_ranges"].values():
                collect(a, b, "pin")
        elif row["rhs"]:
            collect(*model.expression_bounds(row), "rhs")
    except _Unsupported:
        calls.clear()
    for region in row["controls"]:
        for field in region["fields"]:
            if field["key"] != "labels" and not field.get("implicit"):
                count = len(calls)
                try:
                    collect(field["start"], field["end"], field["key"])
                except _Unsupported:
                    del calls[count:]
    if calls:
        projected["calls"] = calls
    return projected


def project_instructions(model, graph):
    """Return an enriched graph from an existing _Editor and its graph.

    Only unambiguous calls gain pins. On unsupported or excessive expressions
    the original row stays intact. No mutation of the base graph or I/O.
    """
    functions = _functions(model)
    rows, warnings = [], list(graph["warnings"])
    budget = 4096
    for row in graph["networks"]:
        try:
            projected = _project_row(model, functions, row)
            cost = sum(1 + len(c["ports"]) for c in projected.get("calls", []))
            _require(cost <= budget)
            budget -= cost
        except (_Unsupported, LadderError, RecursionError):
            projected = row
        if projected["kind"] == "instruction":
            old = f"第 {row['line']} 行保留 ST 原文，未推导通路。"
            if old in warnings:
                warnings[warnings.index(old)] = f"第 {row['line']} 行按调用实参展示，未推导执行效果。"
        rows.append(projected)
    return {**graph, "networks": rows, "warnings": warnings}


def _destination(model, row, value, expected=None):
    words = _Model(value).words
    _check(len(words) == 1, "请选择单一可写目标。")
    model.destination(row, value, expected or model.assignable_type(words[0]))


class _DeclaredCalls:
    """Resolve scalar calls by signature without evaluating the implementation."""

    def _call_expression(self, name, start, depth):
        if name not in self.functions:
            return super()._call_expression(name, start, depth)
        _require(name not in self.types or name == self.function_result)
        inputs, result = self.functions[name]
        refs = self.functions.inouts.get(name, set())
        self.take("(")
        order, used, bound = list(inputs), set(), set()
        named = self.words[self.at+1:self.at+2] == [":="]
        while self.peek() != ")":
            _require(len(used) < len(inputs))
            if named:
                formal = self.take()
                self.take(":=")
            else:
                formal = order[len(used)]
            _require(formal in inputs and formal not in used)
            if formal in refs:
                variable = self.take()
                _require(_REFERENCE.fullmatch(variable) and self.writable(variable)
                         and self.assignable_type(variable) == inputs[formal] and variable not in bound
                         and not any(r.get("counter") == variable for r in getattr(self, "controls", ())),
                         "VAR_IN_OUT 必须绑定同类型、无别名的可写变量。")
                bound.add(variable)
            else:
                _check_type(self._expression(1, depth + 1), inputs[formal])
            used.add(formal)
            if self.peek() != ")":
                self.take(",")
                _require(self.peek() != ")")
        self.take(")")
        minimum = self.functions.minimum.get(name, len(inputs))
        _require(len(used) >= minimum and used == set(order[:len(used)]),
                 "函数参数缺失，只有声明的末尾可选引脚可以省略。")
        logic = None
        if result == "BOOL":
            label = self.span(start, self.at).upper()
            self.comparisons[label] = {"unobserved": True}
            logic = Expr("variable", label)
        return _Term(result, logic, unobserved=True)


class _Input(_DeclaredCalls, _Model):
    """Typed expression and call parser for an existing program's declarations."""
    expression_depth = _Editor.expression_depth
    expression_tokens = _Editor.expression_tokens


def _input_parser(model, text):
    parser = _Input(text)
    parser.inherit_types(model)
    parser.functions = model.functions if isinstance(model, TypedEditor) else _functions(model)
    parser.function_result = getattr(model, "function_result", None)
    parser.writable = model.writable
    return parser


def _validate_input(model, value, expected):
    _check(type(value) is str and 0 < len(value) <= 2048 and value == structural_st_text(value)
           and not re.search(r"[{};\x00]|\*\)", value), "需要单个无注释、无指令的表达式。")
    parser = _input_parser(model, value)
    _check(not ((_RESERVED | _DECLARATIONS).intersection(parser.words)
                - {"TRUE", "FALSE", "NOT", *_OPERATORS}), "实参不能包含声明或控制关键字。")
    try:
        parser.expression()
        _require(not parser.peek())
        parser.verify_expression(expected)
        return parser
    except (_Unsupported, RecursionError) as exc:
        raise ValueError(str(exc) or "实参不是完整的表达式，或函数签名无法确认。") from None


def _validate_instruction(model, row):
    """Recheck the complete declared call when ordinary projection fell back.

    A nested declared function can cause a valid FB or procedure statement
    to be displayed as an instruction. Validating the edited argument alone
    would miss writes through another argument of the enclosing call.
    """
    if row["kind"] != "instruction":
        return
    body = [call for call in row["calls"] if call["role"] in ("rhs", "statement")]
    parser = _input_parser(model, row["text"])
    parser.controls = row["controls"]
    names = [_Model(call["name"]).words[0] for call in body]
    for name, call in zip(names, body):
        if name in parser.functions or name in model.block_pins or model.types.get(name) in model.block_pins:
            _check(call["kind"] != "unknown", "调用参数与已声明的引脚不匹配。")
    if not row["rhs"]:
        if body[0]["kind"] == "unknown":
            return
        _check(body[0]["kind"] == "block", "函数调用需要接收返回值。")
        try:
            parser.call(parser.take(), _ALWAYS)
            parser.take(";")
            _require(not parser.peek())
        except (_Unsupported, RecursionError):
            raise ValueError("功能块或过程的参数无效，请检查引脚类型和读写目标。") from None
    elif all(call["kind"] != "unknown" for call in body):
        target = row["target"]
        model.destination(row, target, model.assignable_type(target))
        _validate_input(model, structural_st_text(row["rhs"]), model.assignable_type(target))


class TypedEditor(_DeclaredCalls, _Editor):
    """Strict LD translation environment for a declared or virtual PROGRAM.

    After build(), signatures maps uppercase POU names to kind, inputs and
    outputs. Prior declarations and the current exchange's scoped signatures
    must agree. The ordinary editor remains conservative for opaque effects.
    """

    def __init__(self, source):
        super().__init__(source)
        self.functions = _Functions()
        self.function_result = None
        self.signatures = {}

    def _header(self):
        from .plcopen_pous import owner, signatures
        from .plcopen_vendor import vendor_signatures

        super()._header()
        owner_info = owner()
        if owner_info and owner_info.result:
            self.function_result = owner_info.name
        _require(not self.user_functions.intersection(vendor_signatures()), "vendor function name conflict")
        self.functions = _functions(self)
        for name, sig in signatures().items():
            _require(name not in self.definitions and name not in BLOCK_PINS)
            if sig.kind == "function":
                _require(not sig.outputs and sig.result in WATCH_TYPES and name not in self.block_pins)
                if name in self.functions:
                    inputs, result = self.functions[name]
                    _require(list(inputs.items()) == list(sig.inputs.items()) and result == sig.result
                             and self.functions.inouts.get(name, set()) == set(sig.inouts))
                self.functions[name] = dict(sig.inputs), sig.result
                self.functions.inouts[name] = set(sig.inouts)
            else:
                _require(sig.kind in ("functionBlock", "procedure") and not sig.inputs.keys() & sig.outputs.keys())
                fields = {**sig.inputs, **sig.outputs}
                if name in self.block_pins:
                    _require(fields == self.block_pins[name] and set(sig.outputs) == self.block_outputs[name]
                             and set(sig.inouts) == self.block_inouts.get(name, set()))
                self.block_pins[name] = fields
                self.block_outputs[name] = set(sig.outputs)
                self.block_inouts[name] = set(sig.inouts)
                if sig.kind == "procedure":
                    self.procedures.add(name)
        for name, fields in self.block_pins.items():
            outputs = self.block_outputs[name]
            self.signatures[name] = dict(kind="block",
                inputs={k: t for k, t in fields.items() if k not in outputs},
                outputs={k: t for k, t in fields.items() if k in outputs})
            if self.block_inouts.get(name):
                self.signatures[name]["inouts"] = {k: t for k, t in fields.items() if k in self.block_inouts[name]}
        for name, (inputs, result) in self.functions.items():
            _require(name not in self.block_pins and name not in FUNCTION_NAMES
                     and name not in WATCH_TYPES and name not in _RESERVED)
            self.signatures[name] = dict(kind="function", inputs=inputs, outputs={"OUT": result})
            if name in self.functions.minimum:
                self.signatures[name]["min_inputs"] = self.functions.minimum[name]
            if self.functions.inouts.get(name):
                self.signatures[name]["inouts"] = {k: t for k, t in inputs.items() if k in self.functions.inouts[name]}
        self.user_functions.update(self.functions)

    def validate_expression(self, text, expected=None):
        """Return the expression's IEC type, or INTEGER/DECIMAL for literals.

        text is a single ST expression. expected optionally constrains its
        result. Invalid expressions or unsupported signatures raise ValueError.
        Does not run the code, access files or affect parser position.
        """
        return _validate_input(self, text, expected).expression_type

    def check_value(self, value, expected):
        """Validate one typed ST value, returning Boolean algebra or None.

        Same constraints and errors as validate_expression. Used by the LD
        writer and reader. No compiler or runtime effects.
        """
        return _validate_input(self, value, expected)._term.logic


def apply_instruction(model, graph, edit):
    """Change one call name, assignment target or argument in a local draft.

    Inputs are a parsed _Editor, its unmodified graph and an operation with
    that text's digest. Return replacement ST only after checking the full
    statement and control boundaries again. Invalid operations raise ValueError.
    No function call is executed and no compiler, file or device is involved.
    """
    _check(edit.get("source_sha256") == graph["source_sha256"], "需要匹配的源码摘要，请刷新图形。")
    rows = project_instructions(model, graph)["networks"]
    index = edit.get("network")
    row = _index(index, rows, "网络")
    op, value = edit.get("op"), edit.get("value")
    _check(type(value) is str and 0 < len(value.strip()) <= 2048, "请输入 1 至 2048 个字符。")
    value = value.strip()
    _check(value == structural_st_text(value) and not re.search(r"[{};\x00]|\*\)", value),
           "调用编辑不接受注释、字符串、指令或附加语句。")
    validate_call = None
    if op == "instruction_rhs":
        _check(row["kind"] == "instruction" and row["rhs"], "此处没有独立的赋值表达式。")
        _validate_input(model, value, model.assignable_type(row["target"]))
        a, b = model.expression_bounds(row)
    elif op == "instruction_target":
        _check(row["kind"] == "instruction" and row["target"], "该指令没有独立赋值目标。")
        _destination(model, row, value, model.assignable_type(row["target"]))
        a = row["start"]
        b = a + _Model(row["text"]).tokens[0].end()
    else:
        call = _index(edit.get("call"), row.get("calls", []), "调用")
        if op == "instruction_name":
            _check(call["renamable"] and len(value) <= 128 and _QUALIFIED.fullmatch(value)
                   and not set(re.split(r"\s*\.\s*", value.upper())).intersection(_RESERVED | _DECLARATIONS),
                   "调用名无效或此处不能改名。")
            a, b = call["start"], call["start"] + len(call["name"])
            name = _Model(value).words[0]
            functions = _functions(model)
            previous = _Model(call["name"]).words[0]
            if name in model.types and name != getattr(model, "function_result", None):
                _check(call["role"] == "statement" and call["parent"] is None
                       and model.types[name] in model.block_pins, "调用名与变量名称冲突。")
                validate_call = "block"
            elif name in model.block_pins:
                _check(name in model.procedures and call["role"] == "statement"
                       and call["parent"] is None, "过程只能作为独立语句，功能块须使用实例名。")
                validate_call = "block"
            elif name in FUNCTION_NAMES or name in model.user_functions or name in functions:
                _check(call["role"] == "rhs" or call["parent"] is not None,
                       "函数需要用在表达式中。")
                validate_call = "expression"
            else:
                _check(previous not in functions and previous not in model.block_pins,
                       "请先声明目标指令的引脚和类型。")
        else:
            _check(op == "port", "未知的调用编辑操作。")
            port = _index(edit.get("port"), call["ports"], "端口")
            _check(port["editable"], "此参数包含注释、字符串或超过长度限制，请编辑 ST。")
            if port["direction"] in ("out", "inout"):
                _destination(model, row, value, port.get("type"))
                if port["direction"] == "inout":
                    _check(_REFERENCE.fullmatch(_Model(value).words[0]), "VAR_IN_OUT 需要静态可写变量。")
                    _check(not any(other is not port and other["direction"] == "inout"
                                   and _Model(other["value"]).words == _Model(value).words
                                   for other in call["ports"]), "VAR_IN_OUT 不允许别名。")
            else:
                _validate_input(model, value, port.get("type"))
            a, b = port["start"], port["end"]
    result = model.replace(a, b, value)
    if validate_call == "expression":
        expression = result[a:call["end"] + len(value) - (b - a)]
        expected = model.assignable_type(row["target"]) if row["rhs"] == model.source[a:call["end"]] else None
        _validate_input(model, structural_st_text(expression), expected)
    checked, after = _read(result)
    if hasattr(model, "unit_functions"):
        checked.unit_functions = model.unit_functions
    fresh = project_instructions(checked, after)["networks"]
    _check(len(rows) == len(fresh), "调用编辑改变了网络边界。")
    for old, new in zip(rows, fresh, strict=True):
        _check([r["kind"] for r in old["controls"]] == [r["kind"] for r in new["controls"]]
               and (old["id"] == index or old["text"] == new["text"]),
               "调用编辑改变了相邻网络或控制结构。")
        for left, right in zip(old["controls"], new["controls"]):
            _check(all(p.get("opaque") or not q.get("opaque")
                       for p, q in zip(left["fields"], right["fields"])),
                   "修改后无法验证原有控制条件。")
    changed = fresh[index]
    _validate_instruction(model, changed)
    if op == "instruction_name" and call["kind"] == "function":
        # A plain argument may also happen to be writable. A name-only
        # edit must not silently turn that read into a reference write.
        renamed = next((c for c in changed.get("calls", []) if c["start"] == a), None)
        _check(renamed and [p["direction"] == "inout" for p in call["ports"]]
               == [p["direction"] == "inout" for p in renamed["ports"]],
               "改名会改变 VAR_IN_OUT 参数的读写方向，请在 ST 中明确修改调用。")
    for known in changed.get("calls", []):
        mutable = [pin for pin in known["ports"] if pin["direction"] == "inout"]
        if mutable and known["kind"] == "function":
            _check(known["parent"] is None and changed.get("rhs") == result[known["start"]:known["end"]],
                   "带 VAR_IN_OUT 的函数须独立赋值。")
            _validate_input(model, structural_st_text(changed["rhs"]), model.assignable_type(changed["target"]))
            bindings = [_Model(port["value"]).words[0] for port in mutable]
            _check(_independent_writes((changed["target"], *bindings))
                   and not any(model._counter(changed, item) for item in bindings),
                   "函数结果和 VAR_IN_OUT 须分别绑定独立目标，不能改写循环计数器。")
    if validate_call == "block":
        _check(changed["kind"] == "block", "改名后功能块签名与现有实参不匹配。")
    preserved_body = row["kind"] == changed["kind"] == "st" and row["text"] == changed["text"]
    _check(preserved_body or (changed["editable"] and (row["kind"] == "instruction"
                                                      or changed["kind"] != "instruction")),
           "修改后无法确认原有调用或类型。")
    return result
