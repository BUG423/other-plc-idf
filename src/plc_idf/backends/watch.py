"""Read-only, end-of-scan observations for a local MatIEC MAIN instance.

Watch values are separate from the project's writable input image and
asserted outputs. Additional scalar leaves in composite memory are handled
by watch_layout. No device I/O is inferred.
"""
from __future__ import annotations

import re
import sys

from plc_idf.open_contract import SUPPORTED_TYPES, validate_value


# Public pins in the pinned MatIEC lib/C/iec_std_FB.h, cross-checked against
# that header in test_watch_runtime. Exclude implicit EN/ENO, internal state,
# nested blocks and 64-bit integer counters (lossy in browser JSON numbers).
_EDGE = {"CLK": "BOOL", "Q": "BOOL"}
_TIMER = {"IN": "BOOL", "PT": "TIME", "Q": "BOOL", "ET": "TIME"}
_WATCH_NAME = re.compile(r"[A-Z_][A-Z0-9_]*(?:\.[A-Z_][A-Z0-9_]*|\[-?\d+(?:,-?\d+)*\])*", re.ASCII)
_WATCH_INT = {"SINT": (-128, 127), "USINT": (0, 255), "BYTE": (0, 255),
              "WORD": (0, 65535), "DWORD": (0, 4294967295)}
WATCH_TYPES = SUPPORTED_TYPES | {"TIME", "LREAL", *_WATCH_INT}
BLOCK_PINS = {
    "R_TRIG": _EDGE, "F_TRIG": _EDGE,
    "TON": _TIMER, "TOF": _TIMER, "TP": _TIMER,
    "SR": {"S1": "BOOL", "R": "BOOL", "Q1": "BOOL"},
    "RS": {"S": "BOOL", "R1": "BOOL", "Q1": "BOOL"},
    "HYSTERESIS": {"XIN1": "REAL", "XIN2": "REAL", "EPS": "REAL", "Q": "BOOL"},
    "DERIVATIVE": {"RUN": "BOOL", "XIN": "REAL", "CYCLE": "TIME", "XOUT": "REAL"},
    "INTEGRAL": {"RUN": "BOOL", "R1": "BOOL", "XIN": "REAL", "X0": "REAL",
                 "CYCLE": "TIME", "Q": "BOOL", "XOUT": "REAL"},
    "PID": {"AUTO": "BOOL", "PV": "REAL", "SP": "REAL", "X0": "REAL", "KP": "REAL",
            "TR": "REAL", "TD": "REAL", "CYCLE": "TIME", "XOUT": "REAL"},
    "RAMP": {"RUN": "BOOL", "X0": "REAL", "X1": "REAL", "TR": "TIME", "CYCLE": "TIME",
             "BUSY": "BOOL", "XOUT": "REAL"},
    "SEMA": {"CLAIM": "BOOL", "RELEASE": "BOOL", "BUSY": "BOOL"},
}
for _suffix, _kind in (("", "INT"), ("_DINT", "DINT"), ("_UDINT", "UDINT")):
    BLOCK_PINS["CTU" + _suffix] = {"CU": "BOOL", "R": "BOOL", "PV": _kind, "Q": "BOOL", "CV": _kind}
    BLOCK_PINS["CTD" + _suffix] = {"CD": "BOOL", "LD": "BOOL", "PV": _kind, "Q": "BOOL", "CV": _kind}
    BLOCK_PINS["CTUD" + _suffix] = {
        "CU": "BOOL", "CD": "BOOL", "R": "BOOL", "LD": "BOOL",
        "PV": _kind, "QU": "BOOL", "QD": "BOOL", "CV": _kind,
    }


def plan_watch(members, signals):
    """Reproduce the original direct-field watch layout to verify old bundles.

    members contains (VAR/FB, type, name) triples from generated MAIN only.
    signals is a normalized input/output mapping. Never accept C paths from
    user metadata. Each standard block fits in full or is omitted in full.
    """
    io = {name.upper() for group in signals.values() for name in group}
    # Spend only spare room in a 12 KiB frame, for the 32 KiB partial-line
    # monitor window and 10,000 frames under the 128 MiB replay limit. Reserve
    # 1 KiB for metadata, 32 bytes per I/O for delimiters and %.17g, and
    # another 16 for each watch type entry, plus both ASCII key occurrences.
    remaining = 11 * 1024 - sum(len(name) + 32 for name in io)
    types, omitted = {}, 0
    for category, kind, name in members:
        if category == "FB":
            fields = {f"{name}.{pin}": typ for pin, typ in BLOCK_PINS.get(kind, {}).items()}
        elif category == "VAR" and name not in io and (kind in SUPPORTED_TYPES or kind == "TIME"):
            fields = {name: kind}
        else:
            continue
        cost = sum(2 * len(key) + 48 for key in fields)
        if cost > remaining:
            omitted += len(fields)
            continue
        types.update(fields)
        remaining -= cost
    return {"watch_types": types, "watch_omitted": omitted}


def validate_watch(sample, watch_types):
    """Check one scan against its bound watch map, raising ValueError on error.

    Old bundles (watch_types=None) have no such fields. TIME uses milliseconds.
    A non-finite *local* REAL is null, never zero or an inferred output. This
    does not invalidate the independent I/O assertions in sample['values'].
    """
    if watch_types is None:
        if "watch" in sample or "watch_types" in sample:
            raise ValueError("sample contains unbound watch fields")
        return
    values = sample.get("watch")
    if (not isinstance(watch_types, dict) or sample.get("watch_types") != watch_types
            or not isinstance(values, dict) or values.keys() != watch_types.keys()):
        raise ValueError("runtime watch fields do not match the build")
    for name, kind in watch_types.items():
        if (not isinstance(name, str) or not _WATCH_NAME.fullmatch(name)
                or not isinstance(kind, str) or kind not in WATCH_TYPES):
            raise ValueError("invalid watch name or type")
        value = values[name]
        if kind == "TIME":
            # MatIEC iec_types.h uses signed 64-bit seconds plus nanoseconds.
            if type(value) not in (int, float) or not (abs(value) <= (2 ** 63) * 1000):
                raise ValueError("invalid TIME observation in milliseconds")
        elif kind in _WATCH_INT:
            lo, hi = _WATCH_INT[kind]
            if type(value) is not int or not lo <= value <= hi:
                raise ValueError("invalid watch integer")
        elif kind == "LREAL":
            if value is not None and (type(value) not in (int, float) or not (abs(value) <= sys.float_info.max)):
                raise ValueError("invalid LREAL observation")
        elif kind != "REAL" or value is not None:
            validate_value(value, kind)
