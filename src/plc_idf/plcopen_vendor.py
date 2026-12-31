"""Per-project, declarative IEC prototypes for external library blocks.

The explicit JSON catalog carries only signatures and never executable
implementations, paths, commands or code. This context controls local graph
translation only. It cannot load a library, bind I/O or evaluate a function.
TC6 external type names are kept in the LD itself. A receiver must supply
the matching library declarations to resolve them.
"""
from __future__ import annotations

from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re

from .backends.watch import WATCH_TYPES
from .ladder import LadderError
from .ladder_import import _name, _require
from .plcopen_pous import Signature, _identity


SCHEMA = "plcidf.vendor.v1"
MAX_BYTES = 256 * 1024
_CATALOG: ContextVar[dict[str, Signature] | None] = ContextVar("plcopen_vendor", default=None)
_FIELDS = {"name", "kind", "inputs", "outputs", "result", "aliases", "input_order", "inouts",
           "min_inputs", "variadic"}
# Bare names also share the namespace of the typed LD operators. A project
# prototype must not reinterpret e.g. an ADD_UINT emitted for an ADD call.
_TYPED = re.compile(r"(ADD|SUB|MUL|DIV|MOD|EXPT|LT|GT|LE|GE|EQ|NE)_[A-Z0-9]+")
_RESERVED = {"JMP", "GOTO", "LABEL", "CONTINUE", "VAR_CONFIG", "VAR_ACCESS", "VAR_STAT",
             "ACTION", "END_ACTION", "TRANSITION", "END_TRANSITION", "TYPE", "END_TYPE"}


def vendor_signatures() -> dict[str, Signature]:
    """Return a snapshot of this conversion's uppercase external declarations."""
    return dict(_CATALOG.get() or {})


def vendor_signature(name: str) -> Signature | None:
    """Resolve one external IEC declaration in the active project, or None."""
    return (_CATALOG.get() or {}).get(name.upper())


def _pairs(pairs):
    fields = {}
    for key, value in pairs:
        _require(key not in fields, "duplicate vendor catalog field")
        fields[key] = value
    return fields


def _identifier(raw):
    name = _name(raw).upper()
    _require(name not in _RESERVED and name not in WATCH_TYPES, "reserved vendor identifier")
    return name


def _qualified(raw):
    _require(type(raw) is str and len(raw) <= 128 and raw.count(".") <= 7,
             "invalid vendor instruction name")
    name = ".".join(_identifier(part) for part in raw.split("."))
    if "." not in name:
        _identity(name)
        _require(not _TYPED.fullmatch(name), "vendor name collides with a typed LD operator")
    return name


def _type(raw):
    _require(type(raw) is str and raw.isascii() and raw.upper() in WATCH_TYPES,
             "expected an elementary vendor pin type")
    return raw.upper()


def _pins(mapping):
    _require(type(mapping) is dict and len(mapping) <= 64, "invalid vendor pin map")
    result = {}
    for raw, kind in mapping.items():
        name = _identifier(raw)
        _require(name not in result, "duplicate vendor pin")
        result[name] = _type(kind)
    return result


def _parse(entry, catalog):
    _require(type(entry) is dict and not entry.keys() - _FIELDS, "invalid vendor instruction fields")
    kind = entry.get("kind")
    _require(kind in ("function", "functionBlock", "procedure"), "invalid vendor instruction kind")
    inputs = _pins(entry.get("inputs"))
    outputs = _pins(entry.get("outputs", {}))
    inouts = _pins(entry.get("inouts", {}))
    # Read-only status blocks and diagnostic procedures may only publish
    # outputs. An empty declaration still cannot identify an invocation.
    _require((inputs or (kind != "function" and outputs)
              or (kind == "function" and ("variadic" in entry or "min_inputs" in entry)))
             and not inputs.keys() & outputs.keys(),
             "missing or conflicting vendor inputs")
    _require(inouts.items() <= inputs.items(), "inouts must be an identically typed subset of inputs")
    if "input_order" in entry:
        order = entry["input_order"]
        _require(type(order) is list and len(order) == len(inputs), "incomplete vendor input order")
        labels = [_identifier(label) for label in order]
        _require(set(labels) == inputs.keys(), "vendor input order must name each pin exactly once")
        inputs = {label: inputs[label] for label in labels}
    minimum = None
    if "min_inputs" in entry or "variadic" in entry:
        _require(kind == "function", "variable arity requires a scalar function")
        if "variadic" in entry:
            tail = entry["variadic"]
            _require("min_inputs" not in entry and type(tail) is dict
                     and set(tail) == {"prefix", "type", "min", "max"}, "invalid variadic fields")
            low, high = tail["min"], tail["max"]
            _require(type(low) is int and type(high) is int and 0 <= low < high <= 64-len(inputs),
                     "invalid variadic bounds")
            minimum = len(inputs) + low
            prefix, typ = _identifier(tail["prefix"]), _type(tail["type"])
            for number in range(1, high+1):
                pin = _identifier(f"{prefix}{number}")
                _require(pin not in inputs, "duplicate variadic pin")
                inputs[pin] = typ
        else:
            minimum = entry["min_inputs"]
        _require(type(minimum) is int and 0 <= minimum <= len(inputs)
                 and (minimum < len(inputs) or not inputs)
                 and inouts.keys() <= set(list(inputs)[:minimum]), "invalid optional vendor pins")
    result = None
    if kind == "function":
        _require(not outputs, "a vendor function uses result, not output mappings")
        _require("OUT" not in inputs, "OUT is reserved for the scalar function result")
        result = _type(entry.get("result"))
    else:
        _require("result" not in entry, "a vendor block or procedure cannot return a scalar")
    aliases = entry.get("aliases", [])
    _require(type(aliases) is list and len(aliases) <= 16, "invalid vendor aliases")
    for raw in (entry.get("name"), *aliases):
        name = _qualified(raw)
        _require(name not in catalog and len(catalog) < 256, "duplicate or excessive vendor names")
        catalog[name] = Signature(name, kind, inputs.copy(), outputs.copy(), result,
                                  inouts=inouts.copy(), min_inputs=minimum)


def parse_vendor(text: str) -> dict[str, Signature]:
    """Validate one UTF-8 JSON catalog and return ordered, case-folded prototypes.

    Accepts at most 256 KiB of text. Raises ValueError for malformed JSON,
    ambiguous names, executable fields, unsupported types or invalid pin maps.
    Preserves input declaration order unless input_order explicitly sets it.
    No external state is installed until vendor_scope is entered.
    """
    _require(type(text) is str and 0 < len(text.encode()) <= MAX_BYTES, "invalid vendor catalog size")
    try:
        obj = json.loads(text.removeprefix("\ufeff"), object_pairs_hook=_pairs)
    except (json.JSONDecodeError, RecursionError) as error:
        raise LadderError("invalid vendor catalog JSON") from error
    _require(type(obj) is dict and set(obj) == {"schema", "instructions"} and obj["schema"] == SCHEMA,
             "expected a plcidf.vendor.v1 catalog")
    entries = obj["instructions"]
    _require(type(entries) is list and 1 <= len(entries) <= 256,
             "vendor catalog requires 1..256 instructions")
    catalog = {}
    for entry in entries:
        _parse(entry, catalog)
    return catalog


def load_vendor(path: str | Path) -> dict[str, Signature]:
    """Read one explicit regular UTF-8 JSON file of at most 256 KiB.

    No companion files or implicit dependencies are followed. Symbolic file
    links are rejected. File errors raise OSError, invalid content raises
    ValueError. Nothing is written or registered by this call.
    """
    from .verification import _read

    file = Path(path)
    _require(not file.is_symlink(), "vendor catalog cannot be a symbolic link")
    return parse_vendor(_read(file, MAX_BYTES).decode("utf-8-sig"))


def catalog_hash(catalog: dict[str, Signature]) -> str:
    """Return the SHA-256 of normalized prototypes, preserving parameter order.

    Aliases count as separate declarations. Pin order and types are part of
    the digest. No files are accessed. This does not identify library code.
    """
    # Keep existing fixed-signature XML readable with its original digest.
    rows = []
    for key, sig in sorted(catalog.items()):
        row = (key, sig.kind, list(sig.inputs.items()), list(sig.outputs.items()),
               sig.result, sorted(sig.inouts.items()))
        rows.append(row if sig.min_inputs is None else (*row, sig.min_inputs))
    return hashlib.sha256(json.dumps(rows, separators=(",", ":")).encode()).hexdigest()


@contextmanager
def vendor_scope(catalog: dict[str, Signature] | None):
    """Limit project prototypes to one local analysis or conversion.

    Pass the mapping returned by parse_vendor/load_vendor, or None to disable
    external prototypes. Nested scopes, failures and concurrent requests do
    not replace the outer caller's active declarations. No library is loaded.
    """
    # A Signature is frozen, but the pin dictionaries are mutable. Isolate
    # them so changing a caller's mapping cannot swap registers mid-request.
    scoped = {key: replace(sig, inputs=dict(sig.inputs), outputs=dict(sig.outputs),
                           inouts=dict(sig.inouts)) for key, sig in (catalog or {}).items()}
    token = _CATALOG.set(scoped)
    try:
        yield
    finally:
        _CATALOG.reset(token)


def project_catalog(root: Path) -> dict[str, Signature]:
    """Load optional project prototypes for local edit/watch, never a library.

    root is the manifest directory. Return an empty mapping when absent.
    Present but invalid or linked files raise as in load_vendor().
    """
    path = root / "plcopen-vendor.json"
    return load_vendor(path) if path.is_symlink() or path.exists() else {}
