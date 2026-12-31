"""Typed call insertion for the MAIN ladder editor, with no disk or runtime I/O.

Use the same project declarations and input order as the XML writer. The
browser supplies values only. It cannot introduce a new external declaration,
an instance, a path or an implementation. All changes are draft-only.
"""
from __future__ import annotations

from .backends.watch import WATCH_TYPES
from .edit_instructions import TypedEditor, _validate_input
from .edit_model import _LIMIT, _check, _index, _insert
from .open_contract import structural_st_text
from .plcopen_vendor import vendor_signature
from .watch_logic import _IDENT, _Model, _Unsupported


def _typed(source):
    model = TypedEditor(source)
    try:
        graph = model.build()
    except (_Unsupported, RecursionError) as error:
        raise ValueError(str(error) or "无法解析指令或声明，请检查 ST 和调用参数。") from None
    # CONFIGURATION can contain PROGRAM instance WITH task : type.
    # That resource binding is not a second editable program definition.
    programs = [i for i, word in enumerate(model.words) if word == "PROGRAM"
                and model.words[i+2:i+3] != ["WITH"]]
    _check(model.first >= 2 and programs == [model.first-2]
           and model.words[model.last:model.last+1] == ["END_PROGRAM"]
           and model.words.count("END_PROGRAM") == 1, "请提供一个完整的 PROGRAM 声明。")
    return model, graph


def _context(source, edit, protected):
    _check(isinstance(source, str) and len(source.encode()) <= _LIMIT, "指令编辑上限为 128 KiB。")
    _check(source.strip() and "\x00" not in source, "ST 源码不能为空或包含 NUL。")
    _check(type(edit) is dict, "指令编辑请求无效。")
    model, graph = _typed(source)
    _check(edit.get("source_sha256") == graph["source_sha256"], "源码已变化，请刷新后再插入。")
    model.readonly.update(name.upper() for name in protected)
    pos = edit.get("network")
    empty = not model.networks and type(pos) is int and pos == -1
    row = None if empty else _index(pos, model.networks, "网络")
    _check(empty or row["can_insert"], "所选网络不支持插入，请选择其他位置。")
    return model, row


def _choices(model):
    # A block type alone cannot be inserted. It must resolve to an actual
    # instance in the selected program. Procedures have no stored instance.
    for name, kind in model.types.items():
        if (kind in model.block_pins and kind not in model.procedures
                and name not in model.readonly and _IDENT.fullmatch(name)):
            yield name, kind, "block"
    for name in sorted(model.procedures):
        if name not in model.types:
            yield name, name, "procedure"
    for name, (inputs, _) in model.functions.items():
        if (inputs or model.functions.minimum.get(name) == 0) and name not in model.types:
            yield name, name, "function"


def call_palette(source: str, edit: dict, *, protected=()) -> dict:
    """List callable MAIN instances, procedures and scalar functions.

    source is the complete ST draft, edit identifies the network after which
    to insert and the exact source_sha256. protected is the manifest's input
    name collection. Return JSON-ready signatures and possible writable
    destinations. Invalid sources or stale selections raise ValueError.
    """
    model, row = _context(source, edit, protected)
    items = []
    for name, kind, role in _choices(model):
        sig = model.signatures[kind]
        if not sig["inputs"] and not sig["outputs"]:
            continue
        items.append({"name":name, "type":kind, "kind":role, "external":bool(vendor_signature(kind)),
                      **({"min_inputs":sig["min_inputs"]} if "min_inputs" in sig else {}),
                      "inputs":sig["inputs"], "inouts":sig.get("inouts", {}),
                      "outputs":{} if role=="function" else sig["outputs"],
                      "result":model.functions[name][1] if role=="function" else None})
    targets = [k for k, t in model.types.items() if t in WATCH_TYPES and model.writable(k)
               and not (row and model._counter(row, k))]
    return {"items":items, "writable":targets}


def insert_call(source: str, edit: dict, *, protected=()) -> str:
    """Return a new ST draft with one declaration-checked call in MAIN.

    edit adds name, inputs (including writable reference pins), optional
    outputs and a function result destination to call_palette's selection.
    Only static writable scalar outputs are allowed. No effect on error.
    Invalid bindings, duplicate destinations, unsafe fragments, stale
    drafts and unexpected changes to neighboring networks raise ValueError.
    """
    model, row = _context(source, edit, protected)
    name = edit.get("name")
    choice = next((c for c in _choices(model) if c[0] == name), None)
    _check(choice, "请选择已声明的指令或实例。")
    _, kind, role = choice
    sig = model.signatures[kind]
    inputs, outputs = edit.get("inputs"), edit.get("outputs", {})
    dest = edit.get("result")
    required = sig.get("min_inputs", len(sig["inputs"]))
    _check(type(inputs) is dict and required <= len(inputs)
           and inputs.keys() == set(list(sig["inputs"])[:len(inputs)]),
           "请连接所有输入及双向引脚，只有末尾的可选输入可留空。")
    _check(type(outputs) is dict and outputs.keys() <= sig["outputs"].keys(), "输出引脚无效。")
    _check((role == "function" and not outputs and dest) or (role != "function" and dest is None),
           "函数需要一个结果变量，功能块及过程只允许按引脚连接输出。")
    _check(inputs or outputs or role == "function", "只读状态指令至少需要连接一个输出。")
    writes = set()

    def target(value, expected):
        _check(type(value) is str and 0 < len(value) <= 2048 and value == structural_st_text(value),
               "请选择可写的标量变量。")
        model.destination(row or {"controls":[]}, value, expected)
        key, = _Model(value).words
        _check(not model.is_dynamic(key) and key not in writes, "请为每个写入端口选择不同的静态变量。")
        writes.add(key)
        return key

    args = []
    for pin, typ in sig["inputs"].items():
        if pin not in inputs:
            continue
        value = inputs[pin]
        if pin in sig.get("inouts", {}):
            value = target(value, typ)
        else:
            # A nested stateful function would hide an additional write,
            # possibly to a loop counter or to another port's destination.
            parser = _validate_input(model, value, typ)
            _check(not any(next_word == "(" and model.signatures.get(word, {}).get("inouts")
                           for word, next_word in zip(parser.words, parser.words[1:])),
                   "带双向引脚的函数必须单独赋值，不能嵌入输入表达式。")
            value = value.strip()
        args.append(value if role=="function" else f"{pin} := {value}")
    for pin, typ in sig["outputs"].items():
        if pin in outputs:
            args.append(f"{pin} => {target(outputs[pin], typ)}")
    lhs = target(dest, model.functions[name][1]) + " := " if role == "function" else ""
    statement = f"{lhs}{name}({', '.join(args)});"
    result = _insert(model, row, statement)
    _check(len(result.encode()) <= _LIMIT, "新增指令后超过图形编辑容量。")
    checked, _ = _typed(result)
    index = edit["network"] + 1
    rows = checked.networks
    _check(len(rows) == len(model.networks)+1 and rows[index]["kind"]!="st"
           and rows[index]["text"] == statement
           and [n["text"] for n in rows[:index]+rows[index+1:]] == [n["text"] for n in model.networks],
           "新增调用无法独立解析，请核对引脚及网络边界。")
    return result
