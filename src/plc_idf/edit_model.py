"""Source-preserving ST/ladder edits for PLC-IDF's local editor.

Parse only the chosen PROGRAM (prefer MAIN). Source offsets are Unicode
character indices, end exclusive. Read-only ST islands, other POUs, comments,
configuration and declarations stay in the original string. This module
neither accesses files nor executes ST. MatIEC remains the compiler.
"""
from __future__ import annotations

import hashlib
import re

from .backends.watch import WATCH_TYPES, _WATCH_INT
from .ladder import Expr, LadderError
from .open_contract import INTEGER_RANGES, _RESERVED
from .watch_logic import _ALWAYS, _IDENT, _Model, _REFERENCE, _Unsupported, _and, _require


_CONTROLS = {"FOR": "END_FOR", "WHILE": "END_WHILE", "REPEAT": "END_REPEAT",
             "CASE": "END_CASE", "IF": "END_IF"}
_STOPS = {"END_IF", "ELSE", "ELSIF", "END_PROGRAM", ""}
_INTEGERS = INTEGER_RANGES | _WATCH_INT
_LIMIT = 128 * 1024


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _index(value, items, label):
    _check(type(value) is int and 0 <= value < len(items), f"{label}索引无效，请刷新图形。")
    return items[value]


def _sha(source):
    return hashlib.sha256(source.encode()).hexdigest()


class _Editor(_Model):
    """Retain token boundaries while reusing the watch expression grammar."""

    def __init__(self, source):
        super().__init__(source)
        self.readonly = set()
        self.body = 0
        self.scopes = []
        self.guard_ranges = []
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

    def conditional(self, parent, depth, first):
        remaining = parent
        for _ in range(32):
            self.take()
            start = self.at
            predicate = self.expression()
            _require(predicate is not None)
            guard = self.bounds(start, self.at)
            self.take("THEN")
            self.sequence(_and(remaining, predicate), depth + 1, predicate, guard, remaining, first)
            remaining = _and(remaining, Expr("not", args=(predicate,)))
            if self.peek() != "ELSIF":
                break
        if self.peek() == "ELSE":
            self.take()
            self.sequence(remaining, depth + 1, first=first)
        self.take("END_IF")
        self.take(";")

    def sequence(self, active=_ALWAYS, depth=0, direct=None, guard=None, incoming=_ALWAYS, first=None):
        _require(depth <= 16)
        scope = self.at
        while self.peek() not in _STOPS:
            start, index = self.at, len(self.networks)
            _require(index < 128)
            if self.peek() in _CONTROLS:
                if self.peek() == "IF":
                    try:
                        self.conditional(active, depth, index if first is None else first)
                        continue
                    except (_Unsupported, LadderError):
                        del self.networks[index:], self.scopes[index:], self.guard_ranges[index:]
                        self.at = start
                self.island()
                self.networks.append({"kind": "st", "target": "", "paths": []})
                self.warnings.append(f"第 {self.line(self.position(start))} 行控制结构保留为 ST。")
            else:
                self.statement(active)
            begin, last = self.bounds(start, self.at)
            n = self.networks[index]
            rhs = ""
            editable = n["kind"] != "st"
            effective = n["paths"] if editable else None
            if editable:
                if n["kind"] != "block":
                    rhs = self.span(start + 2, self.at - 1, original=True)
                    editable = self.writable(n["target"])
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
            self.scopes.append(scope)
            self.guard_ranges.append(guard)

    def line(self, pos):
        return self.source.count("\n", 0, pos) + 1

    def writable(self, name):
        if not self.types:
            return bool(_IDENT.fullmatch(name) and name not in _RESERVED)
        return bool(_REFERENCE.fullmatch(name) and name not in self.readonly
                    and self.types.get(name) in WATCH_TYPES)

    def destination(self, value, kind):
        # Static array indices and field names may contain spaces. Match
        # normalized IEC identity but write exactly the spelling supplied.
        words = _Model(value).words
        _check(len(words) == 1 and self.writable(words[0]) and self.types.get(words[0]) == kind,
               "目标须为同类型可写变量，不能写入输入、常量或功能块。")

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
        return (x["editable"] and y["editable"] and not self.source[x["end"]:y["start"]].strip()
                and not self.attached_comment(x) and not self.attached_comment(y))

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
        self.mark_writes()
        for i, n in enumerate(self.networks):
            end = n["end"]
            tail = self.source[end:].split("\n", 1)[0]
            n.update(can_up=self.adjacent(i - 1, i), can_down=self.adjacent(i, i + 1),
                     can_insert=n["editable"] and not re.search(r"//|\(\*", tail),
                     can_delete=n["editable"] and self.scopes.count(self.scopes[i]) > 1
                     and not self.attached_comment(n))
        return {"networks": self.networks, "warnings": self.warnings,
                "types": self.types, "writable": [k for k in self.types if self.writable(k)],
                "references": self.references(), "source_sha256": _sha(self.source),
                "can_insert": not self.networks}

    def mark_writes(self):
        # Preserve the watch view's scan-end uncertainty on feedback. An
        # opaque ST island can write any variable, including block members.
        last_write, opaque = {}, -1
        for n in self.networks:
            if n["kind"] == "st":
                opaque = n["id"]
            for name in (n["target"], *n.get("outputs", {}).values()):
                last_write[name] = n["id"]

        def mark(paths, start):
            for path in paths or []:
                for c in path:
                    names = _REFERENCE.findall(c["variable"])
                    if opaque >= start or any(last_write.get(k, -1) >= start or
                                              last_write.get(k.partition(".")[0], -1) >= start
                                              for k in names):
                        c["before_write"] = True

        for n in self.networks:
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
        except (_Unsupported, RecursionError):
            raise ValueError("表达式不完整、含未声明变量或超出图形编辑范围。") from None
        _check(expected is None or (expr is not None) == (expected == "BOOL"),
               f"表达式类型与 {expected} 不符。")
        if self.types:
            for comparison in parser.comparisons.values():
                sides = []
                for operand in (comparison["left"], comparison["right"]):
                    side = _Model(operand)
                    side.inherit_types(self)
                    if side.expression() is not None:
                        sides.append("BOOL")
                    elif any(token.startswith(("T#", "TIME#")) or
                             (_REFERENCE.fullmatch(token) and token != "MOD"
                              and side.kind(token) == "TIME") for token in side.words):
                        sides.append("TIME")
                    else:
                        sides.append("NUMBER")
                _check(sides[0] == sides[1], "比较两端须同属布尔、时间或数值类型。")
        if expr is None and expected:
            for word in parser.words:
                if word in ("(", ")", "+", "-", "*", "/", "MOD"):
                    continue
                is_time = word.startswith(("T#", "TIME#"))
                if _REFERENCE.fullmatch(word) and not is_time:
                    kind = parser.kind(word)
                    _check(kind == expected, f"变量 {word} 必须是 {expected}。")
                elif expected == "TIME":
                    _check(is_time, "时间引脚需要 TIME 值，例如 T#60ms。")
                else:
                    _check(not is_time, f"{expected} 不能使用 TIME 值。")
                    if expected in _INTEGERS:
                        _check(word.isdigit(), "整数引脚不能使用小数。")
            if expected in _INTEGERS and re.fullmatch(r"[+-]?\d+", value):
                lo, hi = _INTEGERS[expected]
                _check(lo <= int(value) <= hi, f"数值超出 {expected} 范围。")
        return expr

    def pin(self, n, pin, value):
        _check(n["kind"] == "block" and isinstance(pin, str), "请选择功能块引脚。")
        key = pin.upper()
        block = n["block"]
        _check(key in self.block_pins.get(block, {}), "未知的功能块引脚。")
        kind = self.block_pins[block][key]
        output = key in n["results"]
        if output:
            self.destination(value, kind)
        else:
            self.check_value(value, kind)
        tokens = _Model(n["text"])
        for i, word in enumerate(tokens.words[:-1]):
            if word == key and tokens.words[i + 1] in (":=", "=>"):
                token = tokens.tokens[i + 2]
                length = token.end() - token.start() if output else len(n["pins"][key])
                start = n["start"] + token.start()
                return self.replace(start, start + length, value)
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
    _check(tokens[-1] == ";" and tokens.count(";") == (2 if guarded else 1)
           and (not guarded or (tokens[-2] == "END_IF" and tokens.count("THEN") == 1))
           and not set(tokens).intersection({"PROGRAM", "END_PROGRAM", "ELSE", "ELSIF", "END_VAR"}),
           "只能插入一条完整赋值、功能块调用或单分支 IF 语句。")
    if item is None:
        at = model.body
        prefix = model.newline if at and not model.source[:at].endswith("\n") else ""
        return model.replace(at, at, prefix + value + model.newline)
    _check(item["can_insert"], "该位置有尾注或保留语句，请在 ST 中插入。")
    at = item["end"]
    line = model.source.rfind("\n", 0, item["start"]) + 1
    indent = re.match(r"[ \t]*", model.source[line:]).group()
    return model.replace(at, at, model.newline + indent + value)


def _modify(model, n, edit, value):
    op, i = edit["op"], n["id"]
    _check(n["editable"], "此网络保留为只读 ST，请直接编辑源码。")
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
        model.destination(value, model.types.get(n["target"]))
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
        model.check_value(value, model.types.get(n["target"]))
        return model.replace(*model.expression_bounds(n), value)
    raise ValueError("不支持的图形编辑操作。")


def apply_edit(source: str, edit: dict) -> str:
    """Apply a single operation to ST text and return a new source string.

    edit uses zero-based network, path and contact IDs from analyze(). An
    optional source_sha256 rejects stale edits. See docs/usage/EDIT_MODEL.md
    for operations and limitations. Invalid/ambiguous edits raise ValueError
    before returning any text. No I/O, device commands or compiler calls.
    """
    _check(isinstance(edit, dict) and isinstance(edit.get("op"), str), "编辑请求格式无效。")
    model, graph = _read(source)
    _check(edit.get("source_sha256", graph["source_sha256"]) == graph["source_sha256"],
           "源码已变化，请刷新后重新编辑。")
    op, i = edit["op"], edit.get("network")
    value = edit.get("value", "")
    if op in ("replace", "series", "parallel", "pin", "target", "coil", "rhs", "guard", "insert"):
        _check(isinstance(value, str) and 0 < len(value.strip()) <= 2048,
               "请输入有效值，最长 2048 个字符。")
        value = value.strip()
        _check(value == _Model(value).code and not re.search(r"[{}\x00]|\*\)", value)
               and (op == "insert" or ";" not in value),
               "图形编辑不接受注释、指令、字符串或额外语句。")
    networks = model.networks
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
        if added["guard"]:
            new.check_value(added["guard"], "BOOL")
        if added["kind"] == "block":
            for pin, arg in {**added["pins"], **added["outputs"]}.items():
                new.pin(added, pin, arg)
        else:
            new.check_value(added["rhs"], new.types.get(added["target"]))
    return result
