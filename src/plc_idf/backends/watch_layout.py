"""Project typed leaves of the pinned MatIEC POUS.h onto read-only paths.

Only C members produced by MatIEC are addressable. Source text supplies IEC
array lower bounds, which POUS.h loses. Unknown or inconsistent dimensions,
located/pointer fields, strings and unrecognised representations are omitted.
The generated C declarations and accessor.h are local-host evidence only.
"""
from __future__ import annotations

import itertools
import re

from plc_idf.open_contract import structural_st_text
from .watch import BLOCK_PINS, WATCH_TYPES


_MEMBER = re.compile(r"__DECLARE_(VAR|FB|COMPLEX_VAR|STRUCT_VAR|ARRAY_VAR)\(\s*(\w+)\s*,\s*(\w+)\s*\)", re.ASCII)
# Declarations on these lines are macro calls in generated POUS.h. The
# closing parenthesis sits on its own line even for a single-field block.
_GROUP = re.compile(r"^__DECLARE_(STRUCT|FB|PROGRAM)_TYPE\((\w+),\s*(.*?)^\)", re.M | re.S | re.ASCII)
_ARRAY = re.compile(r"^__DECLARE_ARRAY(_OF_COMPLEX)?_TYPE\((\w+),(\w+),((?:__DIM\(\d+\))+)\)", re.M | re.ASCII)
_BOUNDS = re.compile(r"\b(\w+(?:\s*,\s*\w+)*)\s*:\s*ARRAY\s*\[([^\]]+)\]\s*OF\b", re.ASCII)
_RANGE = re.compile(r"\s*([+-]?\d[\d_]*)\s*\.\.\s*([+-]?\d[\d_]*)\s*", re.ASCII)


def _bounds(source):
    """Recover literal IEC bounds per declaring scope, never from comments."""
    text = structural_st_text(source).upper()
    result = {}

    def collect(scope, body):
        for names, bounds in _BOUNDS.findall(body):
            dimensions = []
            for item in bounds.split(","):
                match = _RANGE.fullmatch(item)
                if not match or len(item) > 96:
                    break
                dimensions.append(tuple(int(n.replace("_", "")) for n in match.groups()))
            else:
                for name in names.split(","):
                    result[scope, name.strip()] = dimensions

    for body in re.findall(r"\bTYPE\b(.*?)\bEND_TYPE\b", text, re.S):
        for kind, fields in re.findall(r"\b(\w+)\s*:\s*STRUCT\b(.*?)\bEND_STRUCT\b", body, re.S):
            collect(kind, fields)
        collect("", re.sub(r"\bSTRUCT\b.*?\bEND_STRUCT\b", " ", body, flags=re.S))
    for kind, fields in re.findall(r"\b(?:PROGRAM|FUNCTION_BLOCK)\s+(\w+)\b(.*?)\bEND_(?:PROGRAM|FUNCTION_BLOCK)\b",
                                   text, re.S):
        collect(kind, fields)
    return result


def layout(header, source, signals, *, trace=False, inventory=None):
    """Return watch metadata, private C leaf expressions and block instances.

    header and source are corresponding generated POUS.h / normalized ST text.
    signals is a checked scalar contract. Reserve trace space when requested.
    An optional output dict gets the full bounded leaf inventory for indexed
    taps, including fields omitted only due to the end-of-scan byte budget.
    Visits are bounded independently of dimensions. A clipped traversal sets
    watch_limited, so watch_omitted is then a lower bound, never a total.
    """
    groups = {name: (category, _MEMBER.findall(body)) for category, name, body in _GROUP.findall(header)}
    if "MAIN" not in groups:
        raise ValueError("missing MAIN observation layout")
    arrays = {name: (complex_, base, tuple(map(int, re.findall(r"\d+", dimensions))))
              for complex_, name, base, dimensions in _ARRAY.findall(header)}
    aliases = dict(re.findall(r"^__DECLARE_(?:ARRAY_)?DERIVED_TYPE\((\w+),(\w+)\)", header, re.M | re.ASCII))
    bounds = _bounds(source) if arrays else {}
    io = {name.upper() for fields in signals.values() for name in fields}
    # 12 KiB per row leaves room in the monitor tail and for 10,000 replays.
    remaining = 11 * 1024 - sum(len(name) + 32 for name in io) - (4096 if trace else 0)
    addresses, types, instances = {}, {}, {}
    omitted, visits, limited = 0, 0, False

    def include(fields):
        nonlocal omitted, remaining
        if inventory is not None:
            inventory.update({name: (kind, address) for name, kind, address in fields})
        cost = sum(2 * len(name) + 48 for name, _, _ in fields)
        if cost > remaining:
            omitted += len(fields)
            return
        for name, kind, address in fields:
            types[name] = kind
            addresses[name] = address
        remaining -= cost

    def walk(kind, name, address, scope, member, depth):
        nonlocal visits, limited
        visits += 1
        if depth > 12 or visits > 4096 or len(name) > 256:
            limited = True
            return
        base = aliases.get(kind, kind)
        if base in WATCH_TYPES:
            if name not in io:
                include([(name, base, address)])
        elif base in BLOCK_PINS:
            include([(f"{name}.{pin}", typ, f"{address}.{pin}.value")
                     for pin, typ in BLOCK_PINS[base].items()])
        elif base in groups:
            shape, fields = groups[base]
            if shape in ("PROGRAM", "FB"):
                instances.setdefault(base, []).append((name, address))
            for category, child, field in fields:
                if field in ("EN", "ENO"):
                    continue
                # In lib/C/accessor.h VAR, ARRAY_VAR and STRUCT_VAR use a
                # flags/value wrapper. FB and COMPLEX_VAR embed the type.
                suffix = "" if category in ("FB", "COMPLEX_VAR") else ".value"
                walk(child, f"{name}.{field}" if name else field,
                     f"{address}.{field}{suffix}", base, field, depth + 1)
                if visits > 4096:
                    break
        elif base in arrays:
            complex_, element, shape = arrays[base]
            limits = bounds.get(("", kind)) if kind != base else bounds.get((scope, member))
            if (not limits or len(limits) > 8
                    or tuple(hi - lo + 1 for lo, hi in limits) != shape):
                limited = True
                return
            # product() materializes each range; cap before constructing it.
            for point in itertools.product(*(range(min(4097, n)) for n in shape)):
                label = ",".join(str(lo + index) for index, (lo, _) in zip(point, limits))
                offset = "".join(f"[{index}]" for index in point)
                suffix = "" if complex_ else ".value"
                walk(element, f"{name}[{label}]", f"{address}.table{offset}{suffix}",
                     base, "", depth + 1)
                if visits > 4096:
                    break

    walk("MAIN", "", "RES0__INSTANCE0", "", "", 0)
    return {"watch_layout": 2, "watch_types": types, "watch_omitted": omitted,
            "watch_limited": limited}, addresses, instances
