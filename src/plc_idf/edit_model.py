"""Source-preserving ST/ladder edits for PLC-IDF's local editor.

Parse only the chosen PROGRAM (prefer MAIN). Source offsets are Unicode
character indices, end exclusive. Read-only ST islands, other POUs, comments,
configuration and declarations stay in the original string. This module
neither accesses files nor executes ST. MatIEC remains the compiler.
"""
from __future__ import annotations

import hashlib
import re

from .edit_control import _CONTROLS, _INTEGERS, _LOOPS, _STOPS, _Controls, _intervals
from .ladder import Expr, LadderError
from .open_contract import _RESERVED
from .watch_logic import _ALWAYS, _IDENT, _Model, _REFERENCE, _Unsupported, _require


_LIMIT = 128 * 1024
_LINE_SPACE = re.compile(r"[ \t]*")
_LINE_BREAK = re.compile(r"[\r\n]")
_COMMENT_MARK = re.compile(r"\(\*|\*\)")
_DECLARATIONS = frozenset("""PROGRAM END_PROGRAM CONFIGURATION END_CONFIGURATION
    RESOURCE END_RESOURCE TASK VAR VAR_INPUT VAR_OUTPUT VAR_IN_OUT VAR_TEMP VAR_GLOBAL
    VAR_EXTERNAL VAR_ACCESS VAR_CONFIG END_VAR TYPE END_TYPE STRUCT END_STRUCT
    FUNCTION END_FUNCTION FUNCTION_BLOCK END_FUNCTION_BLOCK ACTION END_ACTION
    TRANSITION END_TRANSITION""".split())
_BOUNDARIES = {*_CONTROLS, *_STOPS, "THEN", "OF", "TO", "BY", "DO", ":", "RETURN", "EXIT"}
_BRANCHES = {"label", "goto"}


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _index(value, items, label):
    _check(type(value) is int and 0 <= value < len(items), f"{label}索引无效，请刷新图形。")
    return items[value]


def _sha(source):
    return hashlib.sha256(source.encode()).hexdigest()


class _Editor(_Controls):
    """Retain token boundaries while reusing the watch expression grammar."""

    # Large function blocks are edited one POU at a time. Keep the smaller
    # per-sample watch budget independent of offline graph construction.
    expression_depth = 72
    expression_tokens = 512

    def __init__(self, source):
        super().__init__(source)
        if "PROGRAM" in self.words and "END_PROGRAM" in self.words:
            self.network_limit = 512
        self.readonly = set()
        self.body = 0
        self.scopes = []
        self.guard_ranges = []
        self.strict_fragment = False
        self.newline = "\r\n" if "\r\n" in source else "\n"

    def position(self, token):
        return self.tokens[token].start() if token < len(self.tokens) else len(self.source)

    def bounds(self, first, last):
        return self.position(first), self.tokens[last - 1].end()

    def island(self):
        """Skip a balanced structured statement as one indivisible ST island."""
        stack = []
        while True:
            word = self.take()
            if word in _CONTROLS:
                stack.append(_CONTROLS[word])
            elif word in _CONTROLS.values():
                _require(stack and word == stack.pop())
                if not stack:
                    self.take(";")
                    return
            elif word == "END_PROGRAM":
                raise _Unsupported

    def direct_paths(self, predicate, bounds):
        """Tag source occurrences before DNF expansion, so A AND NOT A or
        A AND A do not disappear from the editor. A tag shared across multiple
        branches requires expanding the selected branch on a structural edit.
        """
        start, end = bounds
        raw = self.source[start:end]
        tokenized = _Model(raw)
        words = tokenized.words
        cursor, atoms = 0, {}

        def tag(expr):
            nonlocal cursor
            if expr.op not in ("variable", "literal"):
                return Expr(expr.op, args=tuple(tag(child) for child in expr.args))
            name = str(expr.value).upper()
            parts = _Model(name).words
            while cursor < len(words) and words[cursor:cursor+len(parts)] != parts:
                cursor += 1
            _require(cursor < len(words))
            first = tokenized.tokens[cursor].start()
            last = tokenized.tokens[cursor+len(parts)-1].end()
            atom = {"variable": name, "start": start + first, "end": start + last,
                    **self.comparisons.get(name, {})}
            if cursor and words[cursor-1] == "NOT":
                atom["not_start"] = start + tokenized.tokens[cursor-1].start()
            cursor += len(parts)
            key = str(len(atoms))
            atoms[key] = atom
            return Expr("variable", key)

        result = self.paths(tag(predicate))
        for branch in result:
            for contact in branch:
                contact.update(atoms[contact["variable"]])
        return result

    def sequence(self, active=_ALWAYS, depth=0, direct=None, guard=None, incoming=_ALWAYS,
                 first=None, case_arm=False):
        _require(depth <= 16)
        scope = self.at
        self.scope_sizes[scope] = 0
        jump_options = ["RETURN"]
        if any(c["kind"] in _LOOPS for c in self.controls):
            jump_options.append("EXIT")
        while self.peek() not in _STOPS:
            if case_arm and (re.match(r"[+\-0-9]", self.peek()) or
                             self.words[self.at + 1:self.at + 2] in ([":"], [","], [".."], ["#"])):
                # Stop even for a symbolic label. If it cannot be validated,
                # retain the entire CASE, never infer the preceding arm.
                break
            start, index = self.at, len(self.networks)
            _require(index < self.network_limit)
            self.scope_sizes[scope] += 1
            if self.peek() in _CONTROLS:
                warnings, budget = len(self.warnings), self.budget
                try:
                    self._structured(active, index if first is None else first)
                    continue
                except (_Unsupported, LadderError):
                    if self.strict_fragment:
                        raise
                    del self.networks[index:], self.scopes[index:], self.guard_ranges[index:]
                    del self.warnings[warnings:]
                    self.at, self.budget = start, budget
                self.island()
                self.networks.append({"kind": "st", "target": "", "paths": []})
                self.warnings.append(f"第 {self.line(self.position(start))} 行控制结构保留为 ST。")
            elif self.peek() in ("JMP","GOTO") and self.words[self.at+1:self.at+2] != [":="]:
                self.take()
                target = self.take()
                self.take(";")
                self.networks.append({"kind":"goto", "target":target, "paths":self.paths(active)})
            elif self.words[self.at+1:self.at+2] == [":"]:
                target = self.take()
                self.take(":")
                self.networks.append({"kind":"label", "target":target, "paths":[]})
            elif self.peek() in jump_options and self.words[self.at + 1:self.at + 2] == [";"]:
                self.networks.append({"kind": "jump", "target": self.take(),
                                      "paths": self.paths(active)})
                self.take(";")
            else:
                self.statement(active)
                if self.strict_fragment:
                    _require(not _BOUNDARIES.intersection(self.words[start:self.at]))
            begin, last = self.bounds(start, self.at)
            n = self.networks[index]
            n.update(controls=self.controls.copy(), jump_options=jump_options)
            rhs = ""
            editable = n["kind"] != "st"
            effective = n["paths"] if editable else None
            if editable:
                if n["kind"] not in ("block", "jump", "goto", "label"):
                    rhs = self.span(start + 2, self.at - 1, original=True)
                    editable = self.writable(n["target"]) and not self._counter(n, n["target"])
                if n["kind"] == "coil":
                    # The controlling IF and the value being written are
                    # independent edit sites. Do not write an implicit hold
                    # path, or an earlier ELSIF exclusion, into the RHS.
                    saved = self.at
                    self.at = start + 2
                    value = self.expression()
                    self.at = saved
                    n["paths"] = self.direct_paths(value, self.bounds(start + 2, self.at - 1))
                else:
                    n["paths"] = self.direct_paths(direct, guard) if direct is not None else [[]]
            # For an ordinary coil the visible contacts describe the RHS.
            # For S/R, moves and calls they describe this arm's own predicate,
            # so the left rail supplies only its enclosing/earlier conditions.
            supply = active if direct is None or n["kind"] == "coil" else incoming
            n.update(id=index, start=begin, end=last, line=self.line(begin),
                     end_line=self.line(last), text=self.source[begin:last],
                     rhs=rhs, guard=self.source[slice(*guard)] if guard else "",
                     guard_line=self.line(guard[0]) if guard else None,
                     conditional=depth > 0, effective_paths=effective, editable=editable,
                     supply_paths=self.paths(supply) if editable else None, _first=first)
            if not editable and n["kind"] != "st":
                self.warnings.append(f"第 {n['line']} 行目标为只读变量或循环计数器。")
            self.scopes.append(scope)
            self.guard_ranges.append(guard)

    def line(self, pos):
        return self.source.count("\n", 0, pos) + 1

    def writable(self, name):
        if not self.types:
            return bool(_IDENT.fullmatch(name) and name not in _RESERVED)
        root = re.split(r"[.\[]", name, 1)[0].strip()
        return root not in self.readonly and self.assignable_type(name) is not None

    def _counter(self, n, name):
        return any(region.get("counter") == name for region in n["controls"])

    def destination(self, n, value, kind):
        # Static array indices and field names may contain spaces. Match
        # normalized IEC identity but write exactly the spelling supplied.
        words = _Model(value).words
        _check(len(words) == 1 and self.writable(words[0]) and not self._counter(n, words[0])
               and self.assignable_type(words[0]) == kind,
               "目标须为同类型可写变量，不能写入输入、常量、功能块或当前循环计数器。")

    def attached_comment(self, n):
        # A trailing line comment, or a leading paragraph attached to this
        # statement, must not silently end up documenting another network.
        a, b = n["start"], n["end"]
        left = len(self.code[:a].rstrip())
        right = self.source.find("\n", b)
        right = len(self.source) if right < 0 else right
        return self.code[left:right] != self.source[left:right]

    def adjacent(self, a, b):
        if not (0 <= a < b < len(self.networks) and self.scopes[a] == self.scopes[b]):
            return False
        x, y = self.networks[a], self.networks[b]
        return (x["editable"] and y["editable"] and not {"jump","label","goto"}.intersection((x["kind"],y["kind"]))
                and not self.source[x["end"]:y["start"]].strip()
                and not self.attached_comment(x) and not self.attached_comment(y))

    def wrap_limits(self):
        # Unlike reordering, wrapping never changes the relative order of a
        # comment and its statement. Check *masked* gaps and actual arm IDs.
        for i in reversed(range(len(self.networks))):
            n = self.networks[i]
            n["wrap_last"] = n["wrap_end"] = None
            if not n["editable"] or len(n["controls"]) >= 16 or n["kind"] == "label":
                continue
            try:
                n["wrap_end"] = _tail_comment_end(self.source, n["end"])
            except ValueError:
                continue
            n["wrap_last"] = i
            if i + 1 < len(self.networks) and self.scopes[i] == self.scopes[i + 1]:
                other = self.networks[i + 1]
                if (n["kind"] != "jump" and other["wrap_last"] is not None
                        and not self.code[n["end"]:other["start"]].strip()):
                    n["wrap_last"] = other["wrap_last"]

    def build(self):
        _require(len(self.tokens) <= 32768)
        programs = [i for i, word in enumerate(self.words) if word == "PROGRAM"
                    and i + 2 < len(self.words) and self.words[i + 2] != "WITH"]
        if programs:
            if len(programs) > 1:
                programs = [i for i in programs if self.words[i + 1] == "MAIN"]
                self.warnings.append("仅编辑 MAIN 程序。")
            _require(len(programs) == 1)
            self.first = self.at = programs[0] + 2
            self.last = next((i for i in range(self.first, self.last)
                              if self.words[i] == "END_PROGRAM"), self.last)
        while self.peek() in ("VAR", "VAR_INPUT", "VAR_OUTPUT", "VAR_IN_OUT", "VAR_TEMP"):
            previous = set(self.types)
            protected = self.peek() == "VAR_INPUT" or self.words[self.at + 1:self.at + 2] == ["CONSTANT"]
            self.declaration()
            if protected:
                self.readonly.update(self.types.keys() - previous)
        self.declared = bool(self.types)
        self.body = self.position(self.at)
        self.sequence()
        _require(self.peek() == ("END_PROGRAM" if programs else ""))
        self.labels = {n["target"]:n["id"] for n in self.networks if n["kind"]=="label"}
        if self.labels or any(n["kind"]=="goto" for n in self.networks):
            from .plcopen_jumps import validate_jumps
            validate_jumps(self.networks)
            for n in self.networks:
                if n["kind"]=="goto":
                    n["destination"] = self.labels[n["target"]]
        self.mark_writes()
        self.wrap_limits()
        for i, n in enumerate(self.networks):
            end = n["end"]
            tail = self.source[end:].split("\n", 1)[0]
            n.update(can_up=self.adjacent(i - 1, i), can_down=self.adjacent(i, i + 1),
                     can_insert=n["editable"] and n["kind"] != "jump" and not re.search(r"//|\(\*", tail),
                     can_delete=n["editable"] and self.scope_sizes[self.scopes[i]] > 1
                     and not (n["kind"]=="label" and any(x.get("destination")==i for x in self.networks))
                     and not self.attached_comment(n))
        # A dynamic subscript cannot be bound to one element from a later
        # scan-end index. Offer its actual array as a separate group instead.
        indexed = {}
        if self.arrays:
            for word, token in zip(self.words[self.first:self.last], self.tokens[self.first:self.last]):
                if token.start() >= self.body and self.is_dynamic(word):
                    root = "".join(word.partition("[")[0].split())
                    if root in self.arrays:
                        row = indexed.setdefault(str(self.line(token.start())), [])
                        if root not in row:
                            row.append(root)
        return {"networks": self.networks, "warnings": self.warnings, "indexed": indexed,
                "types": self.types, "writable": [k for k in self.types if self.writable(k)],
                "references": self.references(), "source_sha256": _sha(self.source),
                "can_insert": not self.networks}

    def mark_writes(self):
        changed = self.write_test()

        def mark(paths, start):
            for path in paths or []:
                for c in path:
                    if changed(c["variable"], start):
                        c["before_write"] = True

        # A back-edge can revisit an earlier network. Scan-end samples alone
        # cannot prove that an incoming path was energized on any visit.
        early_return = any(n["kind"]=="goto" for n in self.networks)
        for n in self.networks:
            n["flow_unknown"] = early_return or any(c.get("uncertain") for c in n["controls"])
            if n["flow_unknown"]:
                n.update(effective_paths=None, supply_paths=None)
                n.pop("guard_paths", None)
            if n["target"] == "RETURN" or (n["kind"] == "st" and
                    {"RETURN", "JMP", "GOTO"}.intersection(_Model(n["text"]).words)):
                early_return = True
            # A branch condition is read on entry. An earlier statement of
            # that same branch can already have overwritten the tested bit.
            group = n.pop("_first")
            entry = n["id"] if group is None else group
            mark(n["paths"], n["id"] if n["kind"] == "coil" else entry)
            for key in ("supply_paths", "effective_paths", "guard_paths"):
                mark(n.get(key), entry)

    def replace(self, start, end, value):
        _check(self.source[start:end] == self.code[start:end],
               "所选范围含有注释或字符串，请在 ST 中编辑以免丢失原文。")
        return self.source[:start] + value + self.source[end:]

    def expression_bounds(self, n, guard=False):
        if guard:
            result = self.guard_ranges[n["id"]]
            _check(result, "此处没有独立的 IF 或 ELSIF 条件。")
            return result
        _check(n["rhs"], "请选择赋值网络。")
        tokens = _Model(n["text"]).tokens
        return n["start"] + tokens[2].start(), n["start"] + tokens[-2].end()

    def check_value(self, value, expected):
        parser = _Model(value)
        parser.inherit_types(self)
        _check(not (_RESERVED.intersection(parser.words)
                    - {"TRUE", "FALSE", "NOT", "AND", "OR", "XOR", "MOD"}),
               "表达式中包含保留关键字。")
        try:
            expr = parser.expression()
            _require(not parser.peek())
            parser.verify_expression(expected)
        except (_Unsupported, RecursionError) as exc:
            raise ValueError(str(exc) or "表达式不完整、含未声明变量或超出图形编辑范围。") from None
        return expr

    def pin(self, n, pin, value):
        _check(n["kind"] == "block" and isinstance(pin, str), "请选择功能块引脚。")
        key = pin.upper()
        block = n["block"]
        _check(key in self.block_pins.get(block, {}), "未知的功能块引脚。")
        kind = self.block_pins[block][key]
        output = key in n["results"]
        if output or key in n.get("inouts", {}):
            self.destination(n, value, kind)
        else:
            self.check_value(value, kind)
        if key in n["pin_ranges"]:
            return self.replace(*n["pin_ranges"][key], value)
        _check(not n["positional"], "位置参数只能原位修改，请在 ST 中增加引脚。")
        tokens = _Model(n["text"])
        at = n["start"] + tokens.tokens[-2].start()
        comma = ", " if n["pins"] or n["outputs"] else ""
        return self.replace(at, at, f"{comma}{key} {'=>' if output else ':='} {value}")

    def reorder(self, n, destination):
        i = n["id"]
        _index(destination, self.networks, "目标网络")
        lo, hi = sorted((i, destination))
        _check(all(r["can_down"] for r in self.networks[lo:hi]),
               "无法跨越注释、ST 保留区或不同控制分支移动。")
        region = self.networks[lo:hi + 1]
        entries = [r["text"] for r in region]
        entries.insert(destination - lo, entries.pop(i - lo))
        # Reuse whitespace at each source location, including CRLF.
        out = self.source
        for r, text in reversed(list(zip(region, entries))):
            out = out[:r["start"]] + text + out[r["end"]:]
        return out


def _read(source):
    _check(isinstance(source, str), "ST 源码必须是文本。")
    _check(len(source.encode()) <= _LIMIT, "图形编辑上限为 128 KiB，请使用 ST 文本。")
    model = _Editor(source)
    try:
        result = model.build()
    except (_Unsupported, LadderError, RecursionError):
        line = model.line(model.position(model.at))
        raise ValueError(f"第 {line} 行附近结构不完整、范围不明或图形超出容量，请检查 ST。") from None
    if model.labels:
        # Validate the full graph after each edit. A redirect can close the
        # last exit of a loop even if the new edge alone is conditional.
        # The basic editor treats typed helper calls as ST until the call
        # projection, so recheck with all project signatures in scope.
        from .plcopen_jumps import lower_jumps
        lower_jumps(source)
    return model, result


def analyze(source: str) -> dict:
    """Return a JSON-ready graph with 1-based lines and 0-based spans and IDs.

    Input is one ST source string. Unknown statements stay as read-only ST.
    Unbalanced/oversized programs return a diagnostic with editing disabled.
    No execution, compilation or filesystem effects.
    """
    try:
        return _read(source)[1]
    except ValueError as error:
        return {"networks": [], "warnings": [str(error)], "references": [],
                "types": {}, "writable": [], "can_insert": False,
                "source_sha256": _sha(source) if isinstance(source, str) else None}


def _operand(value, inverted=False):
    simple = _REFERENCE.fullmatch(value)
    return ("NOT " if inverted else "") + (value if simple else f"({value})")


def _contacts(model, n, edit, value):
    op, paths = edit["op"], n["paths"]
    start, end = model.expression_bounds(n, n["kind"] != "coil")
    if op in ("replace", "series", "parallel"):
        model.check_value(value, "BOOL")
    if op == "parallel":
        return model.replace(end, end, " OR " + _operand(value))
    row, col = edit.get("path"), edit.get("contact")
    branch = _index(row, paths, "分支")
    atom = _index(col, branch, "触点")
    a, b = atom["start"], atom["end"]
    raw = model.source[a:b]
    unique = sum(c["start"] == a for path in paths for c in path) == 1
    if unique and op in ("toggle", "replace"):
        # An outer De Morgan inversion stays outside the replaced span. A
        # direct NOT token is removed separately to retain intervening comments.
        direct = "not_start" in atom
        if op == "toggle":
            if not direct:
                return (model.source[:a] + _operand(raw, True) + model.source[b:])
            changed = model.source
        else:
            changed = model.replace(a, b, _operand(value, atom["negated"] != direct))
        if direct:
            at = atom["not_start"]
            skip = a if changed[at+3:a].isspace() and "\n" not in changed[at+3:a] else at + 3
            changed = changed[:at] + changed[skip:]
        return changed
    if unique and op == "series" and atom["negated"] == ("not_start" in atom):
        # Inserting inside a NOT (...) would reverse AND/OR. Restrict this fast
        # path to flat expressions and use the explicit paths for other cases.
        if "(" not in model.code[start:end] and "XOR" not in model.code[start:end].upper():
            return model.replace(b, b, " AND " + _operand(value))
    if (unique and op == "remove" and "(" not in model.code[start:end]
            and not re.search(r"\bNOT\s+NOT\b", model.code[start:end], re.I)):
        # Flat series and parallel spans can be deleted without reformatting
        # neighbours. Complex grouping uses the branch reconstruction below.
        if len(branch) > 1:
            previous = branch[col-1] if col else None
            following = branch[col+1] if col+1 < len(branch) else None
            separator = r"\s*(?:AND|&)\s*"
        else:
            previous = paths[row-1][-1] if row else None
            following = paths[row+1][0] if row+1 < len(paths) else None
            separator = r"\s*OR\s*"
        first = atom.get("not_start", a)
        if following:
            boundary = following.get("not_start", following["start"])
            if re.fullmatch(separator, model.code[b:boundary], re.I):
                return model.replace(first, boundary, "")
        if previous and re.fullmatch(separator, model.code[previous["end"]:first], re.I):
            return model.replace(previous["end"], b, "")
    # Only the selected path changes if the same source token appears on
    # several parallel branches. Rebuild this expression, never its neighbours.
    _check(not any(c.get("unobserved") for path in paths for c in path),
           "展开会重复求值动态访问或函数，请直接修改表达式。")
    terms = [[_operand(model.source[c["start"]:c["end"]], c["negated"]) for c in p] for p in paths]
    if op == "remove":
        terms[row].pop(col)
        if not terms[row]:
            terms.pop(row)
        _check(terms, "不能隐式删除最后一个触点，请明确选择 TRUE 或 FALSE。")
    elif op == "series":
        terms[row].insert(col + 1, _operand(value))
    elif op == "toggle":
        terms[row][col] = _operand(raw, not atom["negated"])
    else:
        terms[row][col] = _operand(value)
    return model.replace(start, end, " OR ".join(" AND ".join(p) for p in terms))


def _insert(model, item, value):
    tokens = _Model(value).words
    guarded = tokens[0] == "IF"
    _check((len(tokens)==2 and tokens[-1]==":") or tokens[-1] == ";" and tokens.count(";") == (2 if guarded else 1)
           and (not guarded or (tokens[-2] == "END_IF" and tokens.count("THEN") == 1))
           and not set(tokens).intersection({"PROGRAM", "END_PROGRAM", "ELSE", "ELSIF", "END_VAR"}),
           "只能插入一条完整赋值、功能块调用、合法跳转或单分支 IF 语句。")
    if item is None:
        at = model.body
        prefix = model.newline if at and not model.source[:at].endswith("\n") else ""
        return model.replace(at, at, prefix + value + model.newline)
    _check(item["can_insert"], "该位置有尾注、跳转或保留语句，请在 ST 中插入。")
    at = item["end"]
    line = model.source.rfind("\n", 0, item["start"]) + 1
    indent = re.match(r"[ \t]*", model.source[line:]).group()
    return model.replace(at, at, model.newline + indent + value)


def _wrap_headers(model, rows, kind, fields, indent):
    """Generate only the new control tokens. Validate before interpolating."""
    _check(type(kind) is str and kind in _CONTROLS and type(fields) is dict,
           "请选择有效的控制结构和字段。")
    required = ({"counter", "from", "to"} if kind == "FOR" else
                {"selector", "labels"} if kind == "CASE" else {"condition"})
    _check(fields.keys() == required or (kind == "FOR" and fields.keys() == required | {"by"}),
           "控制字段缺失或多余。")
    _check(all(type(value) is str and 0 < len(value.strip()) <= 2048 for value in fields.values()),
           "控制字段不能为空且最长 2048 个字符。")
    values = {key: value.strip() for key, value in fields.items()}
    for value in values.values():
        _check(value == _Model(value).code and not re.search(r"[{};\x00]|\*\)", value),
               "控制字段不能包含注释、指令、字符串或附加语句。")
    if kind in _LOOPS:
        _check(not any(n["target"] == "EXIT" for n in rows), "新增循环会改变现有 EXIT 的退出层级。")
    if kind == "FOR":
        name = values["counter"].upper()
        integer = model.assignable_type(name)
        _check(_IDENT.fullmatch(name) and name not in _RESERVED and integer in _INTEGERS
               and model.writable(name) and not model._counter(rows[0], name),
               "FOR 计数器须为已声明的可写整数，且不能重用外层计数器。")
        _check(all(name not in (n["target"], *n.get("outputs", {}).values()) for n in rows),
               "所选网络会写入 FOR 计数器。")
        for key in values.keys() - {"counter"}:
            model.check_value(values[key], integer)
        step = ""
        if "by" in values:
            parser = _Model(values["by"])
            parser.inherit_types(model)
            parser.expression()
            _check(parser._term.integer not in (None, 0), "FOR 步长须为非零整数字面量。")
            step = " BY " + values["by"]
        header = f"FOR {values['counter']} := {values['from']} TO {values['to']}{step} DO"
        return header, "END_FOR;"
    if kind == "CASE":
        model.check_value(values["selector"], "INTEGER")
        parser = _Model(values["labels"])
        try:
            _intervals(parser)
            _require(not parser.peek())
        except _Unsupported:
            raise ValueError("CASE 标签须为互不重叠的整数或有序区间。") from None
        return f"CASE {values['selector']} OF{model.newline}{indent}{values['labels']}:", "END_CASE;"
    condition = values["condition"]
    model.check_value(condition, "BOOL")
    if kind == "REPEAT":
        return "REPEAT", f"UNTIL {condition} END_REPEAT;"
    return (f"IF {condition} THEN", "END_IF;") if kind == "IF" else (
        f"WHILE {condition} DO", "END_WHILE;")


def _tail_comment_end(source, end):
    """Keep a same-line comment on its original statement, even for nested (* *)."""
    while True:
        pos = _LINE_SPACE.match(source, end).end()
        if source.startswith("//", pos):
            match = _LINE_BREAK.search(source, pos)
            return match.start() if match else len(source)
        if not source.startswith("(*", pos):
            return end
        depth = 0
        for token in _COMMENT_MARK.finditer(source, pos):
            depth += 1 if token[0] == "(*" else -1
            if not depth:
                end = token.end()
                break
        else:
            raise ValueError("尾注没有闭合，请先检查 ST。")


def _wrap(model, n, edit):
    first, last = n["id"], edit.get("last", n["id"])
    _check(n["wrap_last"] is not None and type(last) is int and first <= last <= n["wrap_last"],
           "仅可包裹同层连续可编辑语句，不能跨越分支、保留区或层数上限。")
    rows = model.networks[first:last + 1]
    source, nl = model.source, model.newline
    a, b = n["start"], rows[-1]["wrap_end"]
    indent = re.match(r"[ \t]*", source[source.rfind("\n", 0, a) + 1:a]).group()
    unit = "\t" if "\t" in indent else " " * (len(indent) if 0 < len(indent) < 4 else 4)
    kind = edit.get("kind")
    header, footer = _wrap_headers(model, rows, kind, edit.get("fields"), indent + unit)
    extra = unit * (2 if kind == "CASE" else 1)
    # Insert indentation only before a statement, never inside its original
    # text, a multiline comment or a quoted literal. Preserve same-line gaps.
    body = [n["text"]]
    for previous, current in zip(rows, rows[1:]):
        gap = source[previous["end"]:current["start"]]
        body.append(gap)
        if "\n" in gap and not gap.rsplit("\n", 1)[1].strip():
            body.append(extra)
        body.append(current["text"])
    body.append(source[rows[-1]["end"]:b])
    result = source[:a] + header + nl + indent + extra + "".join(body) + nl + indent + footer + source[b:]

    updated, _ = _read(result)
    _check(len(model.networks) == len(updated.networks), "无法确认包裹后的网络边界或控制字段。")
    for old, new in zip(model.networks, updated.networks, strict=True):
        inside = first <= old["id"] <= last
        expected = [c["kind"] for c in old["controls"]] + ([kind] if inside else [])
        _check(new["text"] == old["text"] and [c["kind"] for c in new["controls"]] == expected,
               "新增结构改变了原语句或相邻分支，请检查范围和字段。")
        if inside:
            _check(new["editable"] and all(f["editable"] for f in new["controls"][-1]["fields"]),
                   "新增结构包含无法验证的控制字段或写入目标。")
    return result


def _replace_island(model, n, value):
    """Validate a standalone statement list, then reparse it in its actual arm.

    A retained ST unit may become several graphical statements. Offset checks
    on both neighbours and the enclosing headers prevent a new delimiter or
    unterminated comment from silently changing what belongs to another arm.
    Opaque expressions still need the actual compiler for semantic checks.
    """
    _check(n["kind"] == "st", "请选择保留的 ST 块。")
    _check(isinstance(value, str) and 0 < len(value.strip()) <= _LIMIT and "\x00" not in value,
           "ST 块不能为空或超出容量。")
    value = value.strip()
    a, b = n["start"], n["end"]
    result = model.source[:a] + value + model.source[b:]
    _check(len(result.encode()) <= _LIMIT, "修改后源码超过 128 KiB。")
    lexical = _Model(value, dynamic=False)
    _check(lexical.words and lexical.words[-1] == ";" and lexical.tokens[-1].end() == len(value)
           and not _DECLARATIONS.intersection(lexical.words)
           and not re.search(r"[{}]|\*\)", lexical.code),
           "ST 块须以完整语句结束，不能插入声明、配置、指令或未闭合的注释和字符串。")
    delimiters = []
    for word in lexical.words:
        if word in ("(", "["):
            delimiters.append(")" if word == "(" else "]")
        elif word in (")", "]"):
            _check(delimiters and delimiters.pop() == word, "ST 块括号不匹配。")
        elif word == ";":
            _check(not delimiters, "ST 块存在未闭合的括号。")

    fragment = _Editor(value)
    fragment.inherit_types(model)
    fragment.readonly = model.readonly
    fragment.controls = n["controls"].copy()
    fragment.strict_fragment = True
    try:
        fragment.sequence(depth=len(fragment.controls))
        _require(not fragment.peek() and fragment.networks)
    except (_Unsupported, LadderError, RecursionError):
        raise ValueError("ST 块控制结构不完整或越过了当前分支。") from None

    updated, _ = _read(result)
    shift = len(value) - (b - a)
    i, count = n["id"], len(fragment.networks)
    inserted = updated.networks[i:i + count]
    outside = updated.networks[:i] + updated.networks[i + count:]
    _check(len(inserted) == count and len(outside) == len(model.networks) - 1
           and updated.code[:a] == model.code[:a] and updated.code[b + shift:] == model.code[b:],
           "ST 块修改影响了相邻语句的边界。")

    def headers(row, original=False):
        return [(c["kind"], c["text"], c["start"] + (shift if original and c["start"] >= b else 0))
                for c in row["controls"]]

    parent = headers(n)
    for row in inserted:
        _check(a <= row["start"] < row["end"] <= b + shift
               and headers(row)[:len(parent)] == parent
               and (row["editable"] or row["kind"] == "st"),
               "ST 块越过当前控制区域或包含只读写入。")
    unchanged = model.networks[:i] + model.networks[i + 1:]
    for old, new in zip(unchanged, outside, strict=True):
        offset = shift if old["start"] >= b else 0
        _check(old["start"] + offset == new["start"] and old["text"] == new["text"]
               and old["kind"] == new["kind"] and headers(old, True) == headers(new),
               "ST 块修改影响了其他网络或控制分支。")
    return result


def _modify(model, n, edit, value):
    op, i = edit["op"], n["id"]
    if op == "control":
        return model._control_edit(n, edit, value)
    _check(n["editable"], "此网络保留为只读 ST，请直接编辑源码。")
    if op in ("rename_label", "redirect"):
        label = value.upper()
        _check(_IDENT.fullmatch(label) and label not in _RESERVED, "标签名无效。")
        if op == "redirect":
            _check(n["kind"]=="goto" and label in model.labels, "请选择已声明的跳转目标。")
            targets = [n]
        else:
            _check(n["kind"]=="label" and (label not in model.labels or label==n["target"]),
                   "标签名称重复或选择的不是标签。")
            targets = [node for node in model.networks if node["kind"] in _BRANCHES and node["target"]==n["target"]]
        # Only rewrite references in this POU. Never touch identically named
        # variables, strings, comments, or labels in sibling definitions.
        result = model.source
        for item in reversed(targets):
            tok = _Model(item["text"]).tokens[int(item["kind"]=="goto")]
            result = result[:item["start"]+tok.start()] + value + result[item["start"]+tok.end():]
        return result
    if n["kind"] in _BRANCHES:
        if n["kind"] == "goto" and n["guard"] and op in ("toggle","replace","series","parallel","remove"):
            return _contacts(model, n, edit, value)
        _check(op=="delete" or n["kind"]=="goto" and op=="guard", "请使用标签或跳转编辑操作。")
    if op == "jump":
        _check(n["kind"] == "jump" and value.upper() in n["jump_options"], "跳转类型无效，EXIT 只能用于循环。")
        return model.replace(n["start"], n["start"] + len(n["target"]), value)
    _check(n["kind"] != "jump" or op in ("delete", "guard"), "跳转不可移动或用作普通赋值。")
    if op in ("up", "down", "move"):
        return model.reorder(n, edit.get("to") if op == "move" else i + (1 if op == "down" else -1))
    if op == "delete":
        _check(n["can_delete"], "不能删除分支中唯一的语句或带注释的网络。")
        return model.replace(n["start"], n["end"], "")
    if op in ("toggle", "replace", "series", "parallel", "remove"):
        return _contacts(model, n, edit, value)
    if op == "pin":
        return model.pin(n, edit.get("pin"), value)
    if op == "target":
        model.destination(n, value, model.assignable_type(n["target"]))
        width = _Model(n["text"]).tokens[0].end()
        return model.replace(n["start"], n["start"] + width, value)
    if op == "coil":
        _check(value in ("set", "reset") and n["kind"] in ("set", "reset", "coil"),
               "置位或复位只能用于 BOOL 赋值。")
        flag = "TRUE" if value == "set" else "FALSE"
        if n["kind"] == "coil":
            target = n["text"][:_Model(n["text"]).tokens[0].end()]
            return model.replace(n["start"], n["end"], f"IF {n['rhs']} THEN {target} := {flag}; END_IF;")
        return model.replace(*model.expression_bounds(n), flag)
    if op == "guard":
        model.check_value(value, "BOOL")
        if not n["guard"]:
            return model.replace(n["start"], n["end"], f"IF {value} THEN {n['text']} END_IF;")
        return model.replace(*model.expression_bounds(n, True), value)
    if op == "rhs":
        model.check_value(value, model.assignable_type(n["target"]))
        return model.replace(*model.expression_bounds(n), value)
    raise ValueError("不支持的图形编辑操作。")


def apply_edit(source: str, edit: dict) -> str:
    """Apply a single operation to ST text and return a new source string.

    edit uses zero-based network, path and contact IDs from analyze(). An
    optional source_sha256 rejects stale edits (required for retained ST
    replacements and wrapping a range). See docs/usage/EDIT_MODEL.md
    for operations and limitations. Invalid/ambiguous edits raise ValueError
    before returning any text. No I/O, device commands or compiler calls.
    """
    _check(isinstance(edit, dict) and isinstance(edit.get("op"), str), "编辑请求格式无效。")
    model, graph = _read(source)
    _check(edit.get("source_sha256", graph["source_sha256"]) == graph["source_sha256"],
           "源码已变化，请刷新后重新编辑。")
    op, i = edit["op"], edit.get("network")
    value = edit.get("value", "")
    if op in ("replace", "series", "parallel", "pin", "target", "coil", "rhs", "guard", "insert",
              "jump", "control", "rename_label", "redirect"):
        _check(isinstance(value, str) and 0 < len(value.strip()) <= 2048,
               "请输入有效值，最长 2048 个字符。")
        value = value.strip()
        _check(value == _Model(value).code and not re.search(r"[{}\x00]|\*\)", value)
               and (op == "insert" or ";" not in value),
               "图形编辑不接受注释、指令、字符串或额外语句。")
    networks = model.networks
    if op == "wrap":
        _check("source_sha256" in edit, "新增控制结构需要原始源码摘要，请刷新图形。")
        return _wrap(model, _index(i, networks, "网络"), edit)
    if op == "island":
        _check("source_sha256" in edit, "替换 ST 块需要原始源码摘要，请刷新图形。")
        return _replace_island(model, _index(i, networks, "网络"), value)
    if op == "insert":
        empty = not networks and type(i) is int and i == -1
        result = _insert(model, None if empty else _index(i, networks, "网络"), value)
    else:
        result = _modify(model, _index(i, networks, "网络"), edit, value)

    # Reparse the entire candidate in its actual context, including declarations
    # and surrounding guards. A successful parse must not conceal an ST fallback.
    new, _ = _read(result)
    delta = 1 if op == "insert" else -1 if op == "delete" else 0
    _check(len(new.networks) == len(networks) + delta
           and [x["text"] for x in networks if not x["editable"]]
           == [x["text"] for x in new.networks if not x["editable"]],
           "修改导致未声明变量、类型不匹配或不支持的结构，请检查 ST。")
    if op == "insert":
        added = new.networks[i + 1]
        if _Model(value).words[0] == "IF":
            _check(added["guard"], "新分支需要明确的布尔条件。")
            new.check_value(added["guard"], "BOOL")
        if added["kind"] == "block":
            for pin, arg in {**added["pins"], **added["outputs"]}.items():
                new.pin(added, pin, arg)
        elif added["kind"] not in ("jump", "goto", "label"):
            new.check_value(added["rhs"], new.assignable_type(added["target"]))
    return result
