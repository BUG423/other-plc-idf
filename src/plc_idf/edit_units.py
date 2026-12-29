"""Select an instance of a source-declared FUNCTION_BLOCK for local editing.

The MAIN declaration graph establishes instance identity. The runtime may
not sample every declared path. No value, execution event or device binding
is inferred here. Edits affect the one shared FB definition in the full ST
draft. This module has no filesystem, compiler or device side effects.
"""

from __future__ import annotations

from .edit_model import _check, _read, analyze, apply_edit


_POU_MARKERS = {"PROGRAM", "END_PROGRAM", "FUNCTION_BLOCK", "FUNCTION", "END_FUNCTION"}


def _units(model):
    """Only offer custom FBs reached through declarations of the MAIN POU."""
    first = model.first
    name = model.words[first - 1] if first else "MAIN"
    line = model.line(model.position(first - 2)) if first else 1
    units = [{"id": "", "name": name, "prefix": "", "line": line,
              "end_line": model.line(model.position(model.last))}]
    if not first or name != "MAIN":
        return units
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
            units.append({"id": path, "name": block, "prefix": path + ".", "line": line,
                          "end_line": end_line})
    return units


def _view(model, units, unit):
    """Use the ordinary PROGRAM editor with unchanged character positions.

    Retain earlier TYPE and FUNCTION_BLOCK declarations and all FUNCTION
    names, including potential shadows of library functions. Mask other
    PROGRAM markers, without touching comments, strings or line breaks.
    """
    _check(isinstance(unit, str) and len(unit) <= 128 and unit.isascii(), "功能块实例标识无效。")
    identity = unit.upper()
    selected = next((item for item in units if item["id"] == identity), None)
    _check(selected is not None, "无法从 MAIN 绑定此功能块实例，请刷新图形。")
    start, end, _ = model.fb_ranges[selected["name"]]
    chars = list(model.source)

    def substitute(i, word):
        token = model.tokens[i]
        chars[token.start():token.end()] = word.ljust(token.end() - token.start())

    for i, word in enumerate(model.words):
        if word == "PROGRAM":
            substitute(i, "")
    substitute(start - 2, "PROGRAM")
    substitute(end, "END_PROGRAM")
    view = "".join(chars)
    projected, graph = _read(view)
    _check(projected.position(projected.last) == model.position(end)
           and projected.position(projected.first) == model.position(start),
           "无法确认功能块声明边界。")
    return selected, projected, graph


def analyze_unit(source: str, unit: str = "") -> dict:
    """Return an editable graph for MAIN or an explicitly bound FB instance.

    source is a complete ST draft. unit is an IEC path such as WRAP.EMBED,
    or the empty string for the existing program editor. The result adds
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
    units = _units(model)
    if unit == "":
        return {**main, "units": units, "unit": ""}
    selected, _, graph = _view(model, units, unit)
    # A projection can include a nested FB definition used in this POU.
    # Qualify these rows too, without exposing siblings or MAIN names.
    prefix = selected["prefix"]
    graph["references"] = [
        [prefix + name for name in row if model._type(prefix + name, model.private) is not None]
        for row in graph["references"]
    ]
    return {**graph, "source_sha256": main["source_sha256"],
            "units": units, "unit": selected["id"]}


def apply_unit_edit(source: str, edit: dict, unit: str = "") -> str:
    """Return a complete ST draft after one selected network edit.

    The empty unit delegates to apply_edit() unchanged. For a custom FB,
    edit must include the full draft source_sha256 from analyze_unit().
    The selected instance identifies a shared source definition. All of its
    instances will use the change on the next build. Raise ValueError on a
    stale draft, unknown unit, invalid operation or declaration-boundary
    change. Never persist, build or run the result.
    """
    if unit == "":
        return apply_edit(source, edit)
    model, main = _read(source)
    _check(isinstance(edit, dict) and edit.get("source_sha256") == main["source_sha256"],
           "缺少完整草稿哈希或源码已变化，请刷新后重新编辑。")
    selected, projected, graph = _view(model, _units(model), unit)
    changed = apply_edit(projected.source, {**edit, "source_sha256": graph["source_sha256"]})
    # Only splice the statement region back. The declaration and all other
    # POUs, configuration, comments and original newlines must stay intact.
    begin, end = projected.body, projected.position(projected.last)
    tail = projected.source[end:]
    stop = len(changed) - len(tail)
    _check(stop >= begin and changed.startswith(projected.source[:begin]) and changed.endswith(tail),
           "修改超出了功能块语句范围。")
    result = source[:begin] + changed[begin:stop] + source[end:]
    checked, _ = _read(result)
    # Inserting/deleting lines changes end_line. Check the stable binding
    # and actual terminator offset, never equality of stale line numbers.
    block = selected["name"]
    _check(selected["id"] in checked.instances.get(block, ())
           and checked.position(checked.fb_ranges[block][1]) == stop,
           "修改后无法确认原功能块实例。")
    return result
