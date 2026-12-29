"""Trace actual indexed scalar accesses in the pinned local MatIEC output.

The generated storage address selects an IEC leaf, never the index expression
or a scan-end guess. A store tap borrows the assignment lvalue. A load tap
reads exactly once, passing the original IEC value back to the expression.
Only verified local C and SDK-generated numeric identifiers enter the hooks.
"""
from __future__ import annotations

import re

from .watch import WATCH_TYPES


HEADER = "/* PLC-IDF indexed trace v2 */\n"
_NAME = r"[a-z_]\w*"
_PART = r"[a-z0-9_#.,\s+*/()-]"
_BRACKET = rf"\[{_PART}+\]"
for _ in range(3):
    _BRACKET = rf"\[(?:{_PART}|{_BRACKET})+\]"
_ACCESS = rf"{_NAME}(?:\s*(?:\.\s*{_NAME}|{_BRACKET}))*"
STATEMENT = re.compile(r"(?:\A|;|\b(?:THEN|ELSE|DO|REPEAT)\b|:(?!=))\s*"
                       rf"({_ACCESS})\s*(:=|\()", re.I | re.ASCII)
_OPERAND = re.compile(_ACCESS, re.I | re.ASCII)
_INDICES = re.compile(_BRACKET, re.I | re.ASCII)
_LITERAL = re.compile(r"[+-]?\s*\d+(?:_\d+)*", re.ASCII)
# lib/C/accessor.h. Recheck the *actual* installed definitions before
# placing a tap. The setter tests FORCE before evaluating the assignment.
_SET = ("#define __SET_VAR(prefix, name, suffix, new_value)\\\n"
        "\tif (!(prefix name.flags & __IEC_FORCE_FLAG)) prefix name.value suffix = new_value\n")
_GET = "#define __GET_VAR(name, ...)\\\n\tname.value __VA_ARGS__\n"
_TAP = """extern void plcidf_trace_indexed(unsigned int, const void *, double);
#define plcidf_tap_set(prefix, name, suffix, new_value) \\
    if (!(prefix name.flags & __IEC_FORCE_FLAG)) \\
        *(plcidf_written = &(prefix name.value suffix)) = new_value
"""
_STORE = re.compile(r"__SET_VAR\(data__->,([A-Z_]\w*)[^;\"'{}#]*\);\n", re.ASCII)
_LOAD = re.compile(r"__GET_VAR\(data__->([A-Z_]\w*)(?:\.\w+)*?\.table\[", re.ASCII)


def _split_indices(body):
    start = depth = 0
    for pos, char in enumerate(body):
        if char in "([":
            depth += 1
        if char in ")]":
            depth -= 1
        if char == "," and depth == 0:
            yield body[start:pos].strip()
            start = pos + 1
    yield body[start:].strip()


def candidates(path, leaves):
    """Bind one computed path to authorized IEC names, or None if static.

    Keys include the instance prefix. Literal dimensions constrain the set.
    Never turn a source index expression into a runtime lookup or C code.
    """
    if "[" not in path:
        return None
    parts, start, dynamic = [], 0, False
    for indices in _INDICES.finditer(path):
        parts.append(re.escape("".join(path[start:indices.start()].split())))
        coords = []
        for coord in _split_indices(indices[0][1:-1]):
            if _LITERAL.fullmatch(coord) and len(coord) <= 24:
                coords.append(str(int("".join(coord.split()))))
            else:
                dynamic = True
                coords.append(r"-?\d+")
        parts.append(r"\[" + ",".join(coords) + r"\]")
        start = indices.end()
    if not dynamic:
        return None
    parts.append(re.escape("".join(path[start:].split())))
    pattern = re.compile("".join(parts))
    return {name: kind for name, kind in leaves.items() if pattern.fullmatch(name)}


def single_read(rhs):
    """Return the sole indexed operand eligible for a scalar-load tap.

    Restrict this to an uncomplicated RHS. Exclude unknown functions, calls
    with output bindings, index indirection and duplicated XOR operands.
    A short-circuiting Boolean expression retains its original control flow.
    """
    if "[" not in rhs or len(rhs) > 1024 or rhs.count("[") != 1:
        return None
    upper = rhs.upper()
    if re.search(r"\bXOR\b|:=|=>|\^", upper):
        return None
    for call in re.finditer(r"\b([A-Z_]\w*)\s*\(", upper, re.ASCII):
        if call[1] not in {"MAX", "MIN", "ABS", "LIMIT", "NOT", "AND", "OR", "MOD"}:
            return None
    return next((m for m in _OPERAND.finditer(rhs) if "[" in m[0]), None)


def _as_double(kind, expression):
    if kind == "TIME":
        return f"(double)({expression}).tv_sec * 1000.0 + ({expression}).tv_nsec / 1e6"
    return f"(double)({expression})"


def _hooks(hooks, sites, *, read):
    return [(sites[number-1], receiver) for number, receiver in hooks
            if (sites[number-1]["kind"] == "read") == read]


def _dispatch(hooks, pointer, expression):
    return "".join(
        f"    if (data__ == &{receiver}) plcidf_trace_indexed({site['site']}, {pointer}, {expression});\n"
        for site, receiver in hooks)


def _kind(hooks):
    kinds = {kind for site, _ in hooks for kind in site["types"].values()}
    if len(kinds) != 1 or not kinds <= WATCH_TYPES:
        raise ValueError("ambiguous indexed trace type")
    return next(iter(kinds))


def _load_tap(statement, hooks):
    # The matched __GET_VAR is an lvalue. Taking its address preserves the
    # generated index expression and evaluates it exactly once. The typed
    # helper returns its one local copy; formatting uses that same copy.
    matches = list(_LOAD.finditer(statement))
    if len(matches) != 1:
        raise ValueError("cannot identify a unique indexed load in generated C")
    match, depth = matches[0], 0
    for end in range(match.start(), len(statement)):
        char = statement[end]
        depth += (char == "(") - (char == ")")
        if char == ")" and depth == 0:
            break
    else:
        raise ValueError("unterminated generated load")
    kind = _kind(hooks)
    function = f"plcidf_load_{hooks[0][0]['site']}"
    definition = (
        f"static inline IEC_{kind} {function}(const void *data__, const IEC_{kind} *p) {{\n"
        f"    IEC_{kind} v = *p;\n"
        + _dispatch(hooks, "p", _as_double(kind, "v"))
        + "    return v;\n}\n")
    original = statement[match.start():end+1]
    tapped = statement[:match.start()] + f"{function}(data__, &({original}))" + statement[end+1:]
    return definition, tapped


def add_taps(annotated, marker, offsets, sites, library):
    """Return instrumented C for an already byte-verified probe.

    Reject a changed accessor contract, unrecognized immediate statement or
    ambiguous indexed access. No generated application source is evaluated.
    """
    accessor = (library / "C/accessor.h").read_text()
    if _SET not in accessor or _GET not in accessor:
        raise ValueError("unsupported MatIEC accessor definitions for indexed tracing")
    definitions = [_TAP]
    output, previous = [], 0
    for mark in marker.finditer(annotated):
        hooks = offsets[int(mark[2]) - 1][1]
        writes = _hooks(hooks, sites, read=False)
        reads = _hooks(hooks, sites, read=True)
        segment = annotated[previous:mark.start()]
        previous = mark.end()
        indexed = writes[0][0].get("dynamic")
        if indexed or reads:
            pad = mark[1]
            # Adjacent marked stores may leave no preceding line in segment.
            begin = ("\n" + segment).rfind("\n" + pad + "__SET_VAR(")
            statement = segment[begin+len(pad):]
            if begin < 0 or not _STORE.fullmatch(statement):
                raise ValueError("cannot verify indexed assignment in generated C")
            if reads:
                definition, statement = _load_tap(statement, reads)
                definitions.append(definition)
            # Keep both original occurrences of name (the FORCE test
            # and lvalue). A forced variable leaves written NULL. No
            # event is emitted unless the assignment actually ran.
            kind = _kind(writes)
            capture = (_dispatch(writes, "plcidf_written", _as_double(kind, "*plcidf_written"))
                       if indexed else _static_dispatch(writes, "    "))
            statement = (
                "do {\n"
                f"    IEC_{kind} *plcidf_written = NULL;\n"
                + statement.replace("__SET_VAR(", "    plcidf_tap_set(", 1)
                + "    if (plcidf_written) {\n"
                + capture
                + "    }\n} while (0);\n")
            segment = segment[:begin+len(pad)] + statement
        output.append(segment)
        if not indexed and not reads:
            output.append(_static_dispatch(writes, mark[1]))
    output.append(annotated[previous:])
    return "".join(definitions + output)


def _static_dispatch(hooks, pad):
    return "".join(f"{pad}if (data__ == &{address}) plcidf_trace({site['site']});\n"
                   for site, address in hooks)
