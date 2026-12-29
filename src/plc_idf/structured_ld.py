"""Lossless PLC-IDF structured ladder interchange for one local ST program.

Networks own assignments, jump targets, block connections or an opaque ST
statement. Control nodes own reusable predicates and loop/branch parameters.
The ordered flow refers to these objects and preserves IEC syntax and trivia.
Only declarations and configuration stay outside the graph. No hidden source
copy, execution, compiler, PLCopen conversion, filesystem or device access.
"""
from __future__ import annotations

from bisect import bisect_left
import json

from .edit_model import _DECLARATIONS, _Editor, _LIMIT
from .ladder import LadderError
from .open_contract import structural_st_text
from .watch_logic import _Model, _Unsupported


SCHEMA = "plcidf.structured-ld.v1"
_KEYWORDS = frozenset("""IF THEN ELSIF ELSE END_IF CASE OF END_CASE FOR TO BY DO
    END_FOR WHILE END_WHILE REPEAT UNTIL END_REPEAT := : ;""".split())


def _check(ok, message="结构化梯形图格式、节点引用或语句边界无效。"):
    if not ok:
        raise ValueError(message)


def _json(graph):
    """Bound decoded size and nesting before expanding any graph references."""
    remaining = 65536

    def visit(item, depth=0):
        nonlocal remaining
        remaining -= 1
        _check(remaining >= 0 and depth <= 10)
        if isinstance(item, dict):
            for key, child in item.items():
                _check(type(key) is str)
                visit(key, depth + 1)
                visit(child, depth + 1)
        elif isinstance(item, list):
            for child in item:
                visit(child, depth + 1)
        elif isinstance(item, str):
            _check(len(item) <= _LIMIT)
            remaining -= len(item) // 16
        else:
            _check(item is None or type(item) is bool or (type(item) is int and 0 <= item <= 32768))

    visit(graph)
    data = json.dumps(graph, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
    _check(len(data.encode()) <= 1024 * 1024, "结构化梯形图超过 1 MiB。")
    return data


def _tokens(n):
    """Generate a network's IEC tokens exclusively from its graphical fields."""
    kind = n["kind"]
    if kind == "st":
        yield n["st"]
        return
    if kind == "goto":
        _check(n["keyword"].upper() in ("JMP","GOTO"))
        yield n["keyword"]
    yield n["target"]
    if kind == "label":
        yield ":"
        return
    if kind == "block":
        yield "("
        for i, name in enumerate(n["order"]):
            if i:
                yield ","
            key = name.upper()
            pin = key in n["pins"]
            if not n["positional"]:
                yield name
                yield ":=" if pin else "=>"
            yield n["pins" if pin else "outputs"][key]
        yield ")"
    elif kind not in ("jump","goto"):
        _check(kind in ("move", "coil", "set", "reset"))
        yield ":="
        yield n["rhs"]
    yield ";"


def _parse(source, editor=_Editor):
    _check(type(source) is str and "\x00" not in source and len(source.encode()) <= _LIMIT,
           "ST 必须是 128 KiB 内的文本。")
    _check(structural_st_text(source + "\n__end__").endswith("__end__"), "ST 注释或字符串未闭合。")
    model = editor(source)
    model.strict_fragment = True
    try:
        model.build()
    except (_Unsupported, LadderError, RecursionError):
        raise ValueError("无法确认 ST 控制结构或语句边界，请检查源文件。") from None
    _check(model.networks, "需要至少一个可定位的 ST 网络。")
    # Opaque vendor calls may bypass expression parsing. Their delimiters
    # must still close in this statement, including inside a dynamic index.
    body = source[model.body:model.position(model.last)]
    stack = []
    for word in _Model(body, dynamic=False).words:
        _check(word not in _DECLARATIONS and word not in ("{", "}"), "程序体不能包含声明或指令。")
        if word in ("(", "["):
            stack.append(")" if word == "(" else "]")
        elif word in (")", "]"):
            _check(stack and stack.pop() == word, "语句括号不匹配。")
        elif word == ";":
            _check(not stack, "语句括号未闭合。")
    _check(not stack)
    # Do not let another executable program hide in a declaration/format field.
    if model.first:
        offset = 0
        while offset < model.first - 2:
            kind = model.words[offset]
            _check(kind in ("FUNCTION_BLOCK", "FUNCTION", "TYPE"), "只支持单个 PROGRAM 及前置类型和函数声明。")
            offset = model.words.index("END_" + kind, offset + 1) + 1
        _check(offset == model.first - 2)
        tail = model.words[model.last + 1:]
        _check(not tail or (tail[0] == "CONFIGURATION" and tail[-1] == "END_CONFIGURATION"
                            and tail.count("END_CONFIGURATION") == 1))
    return model


def export_graph(source: str) -> dict:
    """Return a JSON-ready native graph for ST text, preserving exact spelling.

    One PROGRAM or a statement fragment is supported. Unsupported expressions
    may remain inside an explicit ST network. Ambiguous structures and limits
    raise ValueError. Does not compile or read/write a file.
    """
    return _export_graph(source)


def _export_graph(source, editor=_Editor):
    """Use the requested declaration environment for internal LD translation."""
    model = _parse(source, editor)
    starts = [token.start() for token in model.tokens] + [len(source)]
    nodes, controls, flow = [], [], []
    slots, ids = {}, {}

    def control(kind, origin, parent, fields):
        key = kind, origin
        if key not in ids:
            index = ids[key] = len(controls)
            values = {}
            for name, start, end in fields:
                _check(start not in slots and end > start)
                values[name] = source[start:end]
                slots[start] = end, ["field", index, name]
            controls.append({"kind": kind, "parent": parent, "fields": values})
        return ids[key]

    for row in model.networks:
        parent = None
        for region in row["controls"]:
            kind, origin = region["kind"], region["start"]
            _check(not any(f.get("opaque") for f in region["fields"]),
                   "控制表达式超出原生图的可验证范围。")
            fields = [(f["key"], f["start"], f["end"]) for f in region["fields"]
                      if not f.get("implicit")]
            if kind == "CASE":
                selector = fields.pop(0)
                parent = control("CASE", selector[1], parent, [selector])
                kind = "MATCH" if fields else "DEFAULT"
            if kind == "FOR":
                counter = model.tokens[bisect_left(starts, origin) + 1]
                fields.insert(0, ("counter", counter.start(), counter.end()))
            parent = control(kind, origin, parent, fields)

        kind, start, end = row["kind"], row["start"], row["end"]
        _check(row["editable"] or kind == "st", "网络写入了只读变量或循环计数器。")
        node = {"kind": kind, "parent": parent, "gaps": []}
        if kind == "st":
            node["st"] = row["text"]
            _check(len(_Model(row["text"]).words) > 1, "不支持空语句。")
        else:
            node["target"] = model.tokens[bisect_left(starts, start)].group()
            if kind == "goto":
                node["keyword"] = node["target"]
                node["target"] = model.tokens[bisect_left(starts, start)+1].group()
            elif kind == "block":
                _check(all(model.writable(v) and not model._counter(row, v)
                           for v in row["outputs"].values()), "功能块映射目标不可写。")
                node.update(block=row["block"], order=[], positional=row["positional"],
                            pins={}, outputs={})
                for key, (a, b) in sorted(row["pin_ranges"].items(), key=lambda pair: pair[1][0]):
                    name = key if row["positional"] else model.tokens[bisect_left(starts, a)-2].group()
                    node["order"].append(name)
                    node["pins" if key in row["pins"] else "outputs"][key] = source[a:b]
            elif kind not in ("jump","label"):
                node["rhs"] = row["rhs"]
        pos = start
        for i, token in enumerate(_tokens(node)):
            if i:
                after = starts[bisect_left(starts, pos)]
                _check(not model.code[pos:after].strip())
                node["gaps"].append(source[pos:after])
                pos = after
            _check(source.startswith(token, pos))
            pos += len(token)
        _check(pos == end and start not in slots)
        slots[start] = end, ["network", len(nodes)]
        nodes.append(node)

    pos = model.body
    stop = starts[model.last]
    while pos < stop:
        if pos in slots:
            end, item = slots.pop(pos)
        else:
            token = model.tokens[bisect_left(starts, pos)]
            _check(token.group().upper() in _KEYWORDS, "控制结构含无法可靠定位的标记。")
            end, item = token.end(), ["syntax", token.group()]
        pos = starts[bisect_left(starts, end)]
        _check(pos <= stop and not model.code[end:pos].strip())
        flow.append([*item, source[end:pos]])
    _check(not slots)
    graph = dict(schema=SCHEMA, prefix=source[:model.body], suffix=source[stop:],
                 networks=nodes, controls=controls, flow=flow)
    _json(graph)
    return graph


def _render(graph):
    pieces = []
    size = 0

    def put(value, *, gap=False):
        nonlocal size
        _check(type(value) is str)
        size += len(value.encode())
        _check(size <= _LIMIT, "展开后的 ST 超过 128 KiB。")
        if gap and value:
            _check(not structural_st_text(value, reject_strings=True).strip(),
                   "间隔只允许空白与注释。")
        pieces.append(value)

    put(graph["prefix"])
    for item in graph["flow"]:
        tag, index, *rest = item
        if tag == "syntax":
            _check(index.upper() in _KEYWORDS)
            put(index)
        elif tag == "field":
            put(graph["controls"][index]["fields"][rest[0]])
        elif tag == "network":
            node = graph["networks"][index]
            for i, token in enumerate(_tokens(node)):
                if i:
                    put(node["gaps"][i-1], gap=True)
                put(token)
        else:
            raise ValueError("未知的梯形图流程节点。")
        put(rest[-1], gap=True)
    put(graph["suffix"])
    return "".join(pieces)


def import_graph(graph: dict) -> str:
    """Generate ST from native nodes and verify the reconstructed topology.

    The graph can be edited externally. An incompatible schema, excessive
    size, ambiguous syntax, injected statements or changed node boundaries
    raise ValueError. Successful reconstruction is not a compilation result.
    No file, execution or device side effects.
    """
    _check(type(graph) is dict and graph.get("schema") == SCHEMA, "不支持的结构化梯形图版本。")
    original = _json(graph)
    try:
        source = _render(graph)
        canonical = export_graph(source)
    except (IndexError, KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("结构化梯形图节点或字段格式错误。") from None
    # Re-derive every parent, pin, connector, syntax slot and declaration
    # boundary. Do not trust metadata to hide or split executable statements.
    _check(_json(canonical) == original, "重建后图元或边界不一致，请检查控制层级、表达式和引脚。")
    return source
