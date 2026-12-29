"""Shared signatures for stateless PLCopen LD blocks and local IEC ST.

Names, input order and overloads follow the pinned MatIEC standard_functions.txt
and lib/C/iec_std_functions.h. This subset excludes implicit numeric promotions,
EN/ENO, named instances and vendor-defined operators. All functions below are
pure metadata operations. They neither evaluate a PLC expression nor access I/O.
"""
from __future__ import annotations

from .ladder import LadderError
from .open_contract import INTEGER_RANGES, SUPPORTED_TYPES

_INTS = frozenset(INTEGER_RANGES)
_NUMBERS = _INTS | {"REAL"}
_VALUES = SUPPORTED_TYPES | {"TIME"}
_LOGICAL = {"AND", "OR", "XOR", "NOT"}
_REAL = {"SQRT", "LN", "LOG", "EXP", "SIN", "COS", "TAN", "ASIN", "ACOS", "ATAN"}
_UNARY = _REAL | {"ABS", "MOVE", "NOT"}
_VARIADIC = {"ADD", "MUL", "MAX", "MIN", "AND", "OR", "XOR"}
_COMPARISONS = {"GT": ">", "GE": ">=", "LT": "<", "LE": "<=", "EQ": "=", "NE": "<>"}
_CONVERSIONS = {f"{src}_TO_{dst}": (src, dst) for src in _NUMBERS for dst in _NUMBERS if src != dst}
FUNCTION_NAMES = frozenset(_VARIADIC | _UNARY | _COMPARISONS.keys() | _CONVERSIONS.keys()
                           | {"SUB", "DIV", "MOD", "SEL", "LIMIT", "MUX", "EXPT"})


def function_pins(name: str, count: int) -> tuple[str, ...]:
    """Return canonical ordered input pins for an IEC function and total arity.

    Names are case-insensitive. count includes G or K, never the OUT pin.
    Variadic data inputs are limited to 2..32. Raise ValueError on a bad
    function name or count. Coordinates and XML child order have no effect.
    """
    if (not isinstance(name, str) or name.upper() not in FUNCTION_NAMES
            or type(count) is not int or not 1 <= count <= 33):
        raise LadderError(f"unsupported LD function or arity: {name!r}, {count!r}")
    name = name.upper()
    if name in _VARIADIC and 2 <= count <= 32:
        return tuple(f"IN{i}" for i in range(1, count + 1))
    if name == "MUX" and 3 <= count <= 33:
        return ("K", *(f"IN{i}" for i in range(count - 1)))
    if name in _UNARY or name in _CONVERSIONS:
        pins = ("IN",)
    elif name == "LIMIT":
        pins = ("MN", "IN", "MX")
    elif name == "SEL":
        pins = ("G", "IN0", "IN1")
    elif name in _COMPARISONS or name in ("SUB", "DIV", "MOD", "EXPT"):
        pins = ("IN1", "IN2")
    else:
        pins = ()
    if count != len(pins):
        raise LadderError(f"invalid input count for LD function {name}")
    return pins


def function_types(name: str) -> tuple[frozenset[str], frozenset[str], str | None]:
    """Return selector types, homogeneous data types and any fixed output type.

    Empty selector types mean every input carries data. A None output is the
    common data type. Unknown functions raise ValueError. The importer uses
    these constraints before reading untyped literals or resolving fan-out.
    """
    if not isinstance(name, str) or name.upper() not in FUNCTION_NAMES:
        raise LadderError(f"unknown LD function {name!r}")
    name = name.upper()
    selector = frozenset()
    result = None
    if name in _CONVERSIONS:
        kind, result = _CONVERSIONS[name]
        data = frozenset({kind})
    elif name in _LOGICAL:
        data = frozenset({"BOOL"})
    elif name in _REAL or name == "EXPT":
        data = frozenset({"REAL"})
    elif name == "MOD":
        data = _INTS
    elif name in _COMPARISONS:
        data = _VALUES if name in ("EQ", "NE") else _NUMBERS | {"TIME"}
        result = "BOOL"
    elif name in ("SEL", "MUX", "MOVE"):
        data = _VALUES
        if name == "SEL":
            selector = frozenset({"BOOL"})
        elif name == "MUX":
            selector = _INTS
    else:
        data = _NUMBERS
    return selector, data, result


def function_result(name: str, kinds: tuple[str, ...]) -> str:
    """Validate input types in function_pins order, returning the output type.

    Use uppercase IEC names. Raises ValueError for ambiguous, mixed or
    unsupported types. No conversion is implied by the receiving variable.
    """
    if not isinstance(kinds, (tuple, list)) or not all(isinstance(kind, str) for kind in kinds):
        raise LadderError("expected an ordered sequence of LD input types")
    function_pins(name, len(kinds))
    selector, data, result = function_types(name)
    if selector:
        if kinds[0] not in selector:
            raise LadderError(f"invalid {name} selector type")
        kinds = kinds[1:]
    if len(set(kinds)) != 1 or kinds[0] not in data:
        raise LadderError(f"unsupported or mixed types for {name}")
    return result or kinds[0]


def _expression(name: str, operands: list[str]) -> str:
    """Render already type-checked wires supplied by the importer only."""
    if name == "NOT":
        return f"NOT ({operands[0]})"
    if name in _COMPARISONS or name in _LOGICAL:
        operator = _COMPARISONS.get(name, name)
        return f" {operator} ".join(f"({arg})" for arg in operands)
    # Keep DIV/MOD as calls to the pinned IEC library, not raw C operators.
    return f"{name}({', '.join(operands)})"
