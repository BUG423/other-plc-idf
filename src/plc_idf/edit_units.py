"""Select a source-declared FUNCTION or FUNCTION_BLOCK for local editing.

The MAIN declaration graph establishes instance identity. The runtime may
not sample every declared path. No value, execution event or device binding
is inferred here. Edits affect the one shared FB definition in the full ST
draft. This module has no filesystem, compiler or device side effects.
"""

from __future__ import annotations

from copy import copy

from .backends.watch import WATCH_TYPES
from .edit_instructions import INSTRUCTION_OPS, _Input, _functions, apply_instruction, project_instructions
from .edit_model import _check, _read, analyze, apply_edit
from .watch_logic import _IDENT, _SECTIONS, _Unsupported, _require


_POU_MARKERS = {"PROGRAM", "END_PROGRAM", "FUNCTION_BLOCK", "FUNCTION", "END_FUNCTION"}


def _bound_functions(model, signatures):
    """Project mutable function interfaces only for checked caller bindings."""
    candidates = {key for key, pins in signatures.inouts.items() if pins}
    bound = set()
    if not candidates:
        return bound
    parser = _Input("")
    parser.inherit_types(model)
    parser.source, parser.code, parser.tokens, parser.words = model.source, model.code, model.tokens, model.words
    parser.functions, parser.function_result, parser.writable = signatures, None, model.writable
    for i in range(model.first, model.last - 1):
        name = model.words[i]
        if name not in candidates or model.words[i + 1] != "(":
            continue
        parser.at = i + 1
        try:
            parser._call_expression(name, i, 0)
        except _Unsupported:
            continue
        bound.add(name)
        candidates.discard(name)
        if not candidates:
            break
    return bound


def _function_ranges(model):
    """Find scalar functions with unambiguous definitions and writable pins."""
    signatures, ranges = _functions(model), {}
    if not signatures:
        return ranges
    parser = copy(model)
    bound = _bound_functions(model, signatures)
    first = None
    for i in range(model.first):
        word = model.words[i]
        if word == "FUNCTION":
            first = i
        elif word == "END_FUNCTION" and first is not None:
            start, first = first, None
            name = model.words[start + 1]
            if name not in signatures or len(name) > 127 or not _IDENT.fullmatch(name):
                continue
            if signatures.inouts.get(name) and name not in bound:
                continue
            # The return variable will be injected into a local parser view.
            # Reject any declaration that could shadow this or bind external
            # storage. There is no persistent runtime instance for a function.
            parser.at = start + 4
            declared = {name}
            try:
                while parser.peek() in _SECTIONS:
                    _require(parser.peek() in ("VAR", "VAR_INPUT", "VAR_TEMP", "VAR_IN_OUT"))
                    _require(parser.words[parser.at+1:parser.at+2] not in (["RETAIN"], ["NON_RETAIN"]))
                    fields = parser._section()
                    _require(declared.isdisjoint(fields))
                    declared.update(fields)
                    for spec in fields.values():
                        kind = parser._resolve(spec)
                        _require(isinstance(kind, str) and kind in WATCH_TYPES)
                _require(parser.at < i and parser.peek() not in (
                    "VAR_EXTERNAL", "VAR_GLOBAL", "VAR_ACCESS", "VAR_CONFIG"))
            except _Unsupported:
                continue
            ranges[name] = start, i, signatures[name][1]
        elif word in _POU_MARKERS or word == "END_FUNCTION_BLOCK":
            first = None
    return ranges


def _units(model, functions):
    """Offer bound FB instances and unambiguous FUNCTION definitions."""
    first = model.first
    name = model.words[first - 1] if first else "MAIN"
    line = model.line(model.position(first - 2)) if first else 1
    units = [{"id": "", "name": name, "prefix": "", "line": line,
              "end_line": model.line(model.position(model.last))}]
    if not first or name != "MAIN":
        return units
    for function, (start, end, _) in functions.items():
        identity = "@" + function
        units.append({"id": identity, "name": function, "kind": "function", "prefix": identity + ".",
                      "line": model.line(model.position(start)), "end_line": model.line(model.position(end))})
    for block, instances in model.instances.items():
        start, end, _ = model.fb_ranges[block]
        # Do not project malformed nested POUs or unbound definitions.
        if (model.words[start-2:start] != ["FUNCTION_BLOCK", block]
                or model.words[end] != "END_FUNCTION_BLOCK"
                or not _POU_MARKERS.isdisjoint(model.words[start:end])):
            continue
        line = model.line(model.position(start - 2))
        end_line = model.line(model.position(end))
        for path in instances:
            if model.block_inouts.get(block) and not any(
                    row.get("inouts") and row.get("target") == path for row in model.networks):
                continue
            units.append({"id": path, "name": block, "prefix": path + ".", "line": line,
                          "end_line": end_line})
    return units


def _view(model, units, functions, unit):
    """Use the ordinary PROGRAM editor without changing the original draft.

    Retain earlier TYPE and FUNCTION_BLOCK declarations and all FUNCTION
    names, including potential shadows of library functions. Mask other
    PROGRAM markers. A FUNCTION receives one synthetic output declaration
    on the header line. Its size is subtracted from subsequent positions.
    """
    _check(isinstance(unit, str) and len(unit) <= 128 and unit.isascii(), "程序单元标识无效。")
    identity = unit.upper()
    selected = next((item for item in units if item["id"] == identity), None)
    _check(selected is not None, "无法确认函数定义或功能块实例，请刷新图形。")
    function = selected.get("kind") == "function"
    if function:
        opening, end, result = functions[selected["name"]]
    else:
        start, end, _ = model.fb_ranges[selected["name"]]
        opening = start - 2
    chars = list(model.source)

    def substitute(i, word):
        token = model.tokens[i]
        chars[token.start():token.end()] = word.ljust(token.end() - token.start())

    for i, word in enumerate(model.words):
        if word == "PROGRAM":
            substitute(i, "")
    substitute(opening, "PROGRAM")
    substitute(end, "END_PROGRAM")
    shift = 0
    if function:
        substitute(opening + 2, "")
        substitute(opening + 3, "")
        at = model.tokens[opening + 3].end()
        declaration = f" VAR_OUTPUT {selected['name']} : {result}; END_VAR "
        chars[at:at] = declaration
        shift = len(declaration)
    view = "".join(chars)
    projected, graph = _read(view)
    # Keep self and mutually recursive call signatures available without
    # duplicating a FUNCTION declaration or shifting source offsets.
    projected.unit_functions = _functions(model)
    projected.function_result = selected["name"] if function else None
    projected.user_functions.update(projected.unit_functions)
    _check(projected.position(projected.last) == model.position(end) + shift
           and projected.position(projected.first - 2) == model.position(opening),
           "无法确认程序单元声明边界。")
    return selected, projected, graph, shift


def _original_offsets(value, shift):
    """Rebuild JSON objects to avoid shifting a shared control header twice."""
    if isinstance(value, list):
        return [_original_offsets(child, shift) for child in value]
    if not isinstance(value, dict):
        return value
    result = {}
    for key, child in value.items():
        if key in ("start", "end", "not_start", "wrap_end") and type(child) is int:
            result[key] = child - shift
        elif key == "pin_ranges":
            result[key] = {pin: [a - shift, b - shift] for pin, (a, b) in child.items()}
        else:
            result[key] = _original_offsets(child, shift)
    return result


def analyze_unit(source: str, unit: str = "") -> dict:
    """Return an editable graph for MAIN, a function or a bound FB instance.

    source is a complete ST draft. unit is an IEC path such as WRAP.EMBED,
    a function ID such as @TWICEPLUS, or empty for MAIN. The result adds
    units and the selected unit ID. Lines are 1-based. All offsets are
    0-based Unicode character positions in the original draft, end exclusive.
    Names in graph elements, types and writable are relative to the selected
    POU. Source row references are absolute instance paths. Invalid selections
    raise ValueError. The default view keeps analyze()'s diagnostic behavior.
    """
    try:
        model, main = _read(source)
    except ValueError:
        if unit != "":
            raise
        return {**analyze(source), "units": [], "unit": ""}
    functions = _function_ranges(model)
    units = _units(model, functions)
    if unit == "":
        return {**project_instructions(model, main), "units": units, "unit": ""}
    selected, projected, graph, shift = _view(model, units, functions, unit)
    graph = project_instructions(projected, graph)
    if shift:
        # Locals and arguments are invocation-specific. Never show a MAIN
        # variable with the same spelling as a sampled function parameter.
        graph["networks"] = _original_offsets(graph["networks"], shift)
        graph["references"] = [[] for _ in graph["references"]]
        graph["indexed"] = {}
        return {**graph, "source_sha256": main["source_sha256"], "units": units, "unit": selected["id"]}
    # A projection can include a nested FB definition used in this POU.
    # Qualify these rows too, without exposing siblings or MAIN names.
    prefix = selected["prefix"]
    refs = model.block_inouts.get(selected["name"], set())
    graph["references"] = [
        [prefix + name for name in row if name not in refs and model._type(prefix + name, model.private) is not None]
        for row in graph["references"]
    ]
    return {**graph, "source_sha256": main["source_sha256"],
            "units": units, "unit": selected["id"]}


def apply_unit_edit(source: str, edit: dict, unit: str = "") -> str:
    """Return a complete ST draft after one selected network edit.

    Ordinary operations delegate to apply_edit(). For a function, custom FB or a
    source-linked instruction pin, name or target operation,
    edit must include the full draft source_sha256 from analyze_unit().
    The selected instance identifies a shared source definition. All of its
    instances will use the change on the next build. Raise ValueError on a
    stale draft, unknown unit, invalid operation or declaration-boundary
    change. Never persist, build or run the result.
    """
    instruction = (isinstance(edit, dict) and isinstance(edit.get("op"), str)
                   and edit["op"] in INSTRUCTION_OPS)
    if unit == "" and not instruction:
        return apply_edit(source, edit)
    model, main = _read(source)
    _check(isinstance(edit, dict) and edit.get("source_sha256") == main["source_sha256"],
           "缺少完整草稿哈希或源码已变化，请刷新后重新编辑。")
    if unit == "":
        return apply_instruction(model, main, edit)
    functions = _function_ranges(model)
    selected, projected, graph, shift = _view(model, _units(model, functions), functions, unit)
    local = {**edit, "source_sha256": graph["source_sha256"]}
    changed = (apply_instruction(projected, graph, local) if instruction
               else apply_edit(projected.source, local))
    # Only splice the statement region back. The declaration and all other
    # POUs, configuration, comments and original newlines must stay intact.
    begin, end = projected.body, projected.position(projected.last)
    tail = projected.source[end:]
    stop = len(changed) - len(tail)
    _check(stop >= begin and changed.startswith(projected.source[:begin]) and changed.endswith(tail),
           "修改超出了程序单元语句范围。")
    result = source[:begin-shift] + changed[begin:stop] + source[end-shift:]
    checked, _ = _read(result)
    # Inserting/deleting lines changes end_line. Check the stable binding
    # and actual terminator offset, never equality of stale line numbers.
    block = selected["name"]
    if shift:
        updated = _function_ranges(checked)
        _check(block in updated and checked.position(updated[block][1]) == stop - shift,
               "修改后无法确认原函数定义。")
        return result
    _check(selected["id"] in checked.instances.get(block, ())
           and checked.position(checked.fb_ranges[block][1]) == stop,
           "修改后无法确认原功能块实例。")
    return result
