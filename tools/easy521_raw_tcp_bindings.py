#!/usr/bin/env python3
"""Generate an offline Easy521 raw-TCP external-call metadata candidate.

Inputs are an existing symbol.sym, an explicit reserved D-word map, and the
hash-pinned public AutoShop4.10.1.1 static reference directory. Outputs are a
new symbol.sym, a C header and provenance JSON. No PE, compiler, transport or
device is executed. Physical firmware compatibility is NOT established here.

Evidence: H530Converter.dll 0x101219d0 serializes external records;
0x1006f4c0 emits count/8-byte operands/array-count; 0x1006cfcd..0x1006cff4
explicitly zeroes eight bytes then copies the ordinary address's low DWORD.
CompileSystem.dll 0x6a746fa0 loads this table; cmd_group.dll ld_tcp_* consumes
the listed operands. These are preferred PE VAs for the pinned files below,
not PLC addresses. Only direct, non-array D operands are generated. Constants,
indirection, indexed arrays, other variable types and generic SDK support are
out of scope. The v2 segment is accepted only when its entire normalized
content equals v1, as observed in the current Easy521 read-back baseline.
The inherited 20-byte ST metadata is preserved, not recomputed or certified.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
import struct

try:
    from tools.inspect_easy521_foid import _read_stable
except ImportError:
    from inspect_easy521_foid import _read_stable

SCHEMA = "plcidf.easy521-raw-tcp-bindings.v1"
PROFILE = "easy521-four-raw-tcp-ordinary-d-candidate-v1"
MAX_SYMBOL_BYTES = 4 * 1024 * 1024
REFERENCE_SHA256 = {
    "H530Converter.dll": "46458e43445e353ec73c45a49d701adeb20d0ff85856c102e3b311b0b1162baf",
    "Simulator/CompileSystem.dll": "d6be22c7aca076309fa683f9e4615df9afeef9252e2d242cf6120cf01976f78a",
    "Simulator/cmd_group.dll": "0430ffc565da8ee56f4e8bb0e3bac776e023aba9786f340b2ac8afe6a7d77e72",
    "Simulator/public.dll": "6c310196647f1bd328dd34f21ac5248521337b0fee837018d5a569720aeb18dd",
    "Simulator/userprog_public.dll": "4aadd902b8fecb65ae3f001d6480e8fdd97c7a7b1ac402ab55c559b768593201",
    "Simulator/main_task.dll": "29b49e9e9e7b00e917465c495f13b3fb66e8b52a47a5617d2ab6a004c1934aa4",
}
# Tuple order is the vendor wrapper's operand index, including EN at index0.
OPERANDS = {
    "TCP_CONNECT": ("en", "socket", "remote_ip", "remote_port", "done", "busy", "error", "error_id"),
    "TCP_SEND": ("en", "socket", "tx_buffer", "length", "done", "busy", "transferred", "error", "error_id"),
    "TCP_RECEIVE": ("en", "socket", "rx_buffer", "length", "done", "busy", "transferred", "error", "error_id"),
    "TCP_CLOSE": ("en", "socket", "done", "busy", "error", "error_id"),
}
SHARED_WORDS = {"socket": 20, "tx_buffer": 32, "rx_buffer": 32}
BOOL_FIELDS = frozenset(("en", "done", "busy", "error"))
# Explicit coordinator allocation, not a discovered firmware command number.
# ID is the caller token; key is a distinct LS-object namespace. Never use the
# token as an opcode or a function address. Reject collisions rather than move
# them silently away from the generated native application's fixed contract.
CALL_IDS = {name: 0x62010001 + index for index, name in enumerate(OPERANDS)}
OBJECT_KEYS = {name: 1 + index for index, name in enumerate(OPERANDS)}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _uint(value, maximum: int, label: str) -> int:
    if type(value) is not int or not 0 <= value <= maximum:
        raise ValueError(f"{label} must be an integer in 0..{maximum}")
    return value


def _records(data: bytes, *, variables: bool = False) -> tuple[dict, ...]:
    """Bounded table parser; preserve raw records and enforce exact EOF."""
    if len(data) < 4:
        raise ValueError("truncated table count")
    count, = struct.unpack_from("<I", data)
    if count > 4096:
        raise ValueError("table record budget exceeded")
    pos, records, ids = 4, [], set()
    for _ in range(count):
        start = pos
        if variables:
            if pos + 6 > len(data):
                raise ValueError("truncated variable record")
            call_id, size = struct.unpack_from("<IH", data, pos)
            pos += 6
        else:
            if pos + 2 > len(data):
                raise ValueError("truncated external name length")
            size, = struct.unpack_from("<H", data, pos)
            pos += 2
        if not 1 <= size <= 4096 or pos + size > len(data):
            raise ValueError("invalid or truncated name")
        name_bytes = data[pos:pos + size]
        if name_bytes[-1:] != b"\0" or b"\0" in name_bytes[:-1]:
            raise ValueError("name must have exactly one terminal NUL")
        try:
            name = name_bytes[:-1].decode("ascii")
        except UnicodeDecodeError as exc:
            raise ValueError("non-ASCII symbol name is outside this profile") from exc
        if not name:
            raise ValueError("empty symbol name")
        pos += size
        if variables:
            record = {"name": name, "call_id": call_id}
        else:
            if pos + 10 > len(data):
                raise ValueError("truncated external record fields")
            call_id, object_key, blob_size = struct.unpack_from("<IIH", data, pos)
            pos += 10
            if pos + blob_size > len(data):
                raise ValueError("truncated operand/code blob")
            record = {"name": name, "call_id": call_id, "object_key": object_key,
                      "blob": data[pos:pos + blob_size]}
            pos += blob_size
        if call_id in ids:
            raise ValueError("duplicate ID within table")
        ids.add(call_id)
        record["raw"] = data[start:pos]
        records.append(record)
    if pos != len(data):
        raise ValueError("table has unparsed trailing bytes")
    return tuple(records)


def parse_symbol(data: bytes) -> tuple[dict, ...]:
    """Parse bounded v1 or observed-isomorphic v1+v2 symbols without I/O.

    Returns immutable byte slices in dictionaries, including all opaque header
    fields and unrelated tables. Raises ValueError for foreign/truncated data,
    invalid offsets/links/tails, duplicate IDs or an unsupported table shape.
    This validates structure only, never runtime compatibility or ST identity.
    """
    if type(data) is not bytes or not 68 <= len(data) <= MAX_SYMBOL_BYTES:
        raise ValueError("symbol must be bounded bytes")
    result, start = [], 0
    while start < len(data):
        if len(result) == 2 or start + 64 > len(data):
            raise ValueError("unsupported segment count or truncated header")
        header = data[start:start + 64]
        if header[:4] != b"bmys" or struct.unpack_from("<I", header, 4)[0] != 64:
            raise ValueError("unexpected symbol marker/header size")
        version, = struct.unpack_from("<H", header, 8)
        if version != len(result) + 1:
            raise ValueError("expected v1 followed optionally by v2")
        link, = struct.unpack_from("<I", header, 0x34)
        end = start + link if link else len(data)
        offsets = struct.unpack_from("<IIII", header, 0x0a)
        local_size = end - start
        if (end > len(data) or (link and end + 64 > len(data))
                or local_size < 84 or offsets[0] != 64
                or any(b - a < 4 for a, b in zip(offsets, offsets[1:]))
                or offsets[-1] + 8 > local_size):
            raise ValueError("invalid segment link/table offsets")
        raw = data[start:end]
        var, ld, external, stld = offsets
        variables = _records(raw[var:ld], variables=True)
        # The LD->ST table has its own grammar. Preserve bytes, but a nonempty
        # table is not accepted for insertion until its ID namespace is known.
        if len(raw[ld:external]) < 4:
            raise ValueError("truncated LD table")
        externals = _records(raw[external:stld])
        st_calls = _records(raw[stld:-4])
        if raw[-4:] != b"\0" * 4:
            raise ValueError("unsupported symbol tail")
        result.append({"version": version, "header": header, "raw": raw,
                       "variables": variables, "ld_table": raw[ld:external],
                       "externals": externals, "st_calls": st_calls,
                       "offsets": offsets})
        start = end
        if not link:
            break
    if len(result) == 2:
        normalized = []
        for segment in result:
            raw = bytearray(segment["raw"])
            raw[8:10], raw[0x34:0x38] = b"\0\0", b"\0" * 4
            normalized.append(bytes(raw))
        if normalized[0] != normalized[1]:
            raise ValueError("v1/v2 segments are not observed-isomorphic")
    return tuple(result)


def serialize_symbol(segments: tuple[dict, ...]) -> bytes:
    """Return parsed segments unchanged; no normalization or field rewriting."""
    data = b"".join(segment["raw"] for segment in segments)
    parse_symbol(data)
    return data


def validate_d_map(mapping: dict) -> dict:
    """Validate explicit reserved D-word allocations, returning a deep copy.

    Each BOOL occupies bit0 of its own word; DWORD inputs occupy two words.
    Socket/TX/RX reserve20/32/32 words. All allocations must be disjoint and
    inside caller-declared reserved_d_range. No PLC memory is read or reserved
    by this function; actual allocation ownership remains the caller's duty.
    """
    if type(mapping) is not dict or set(mapping) != {"reserved_d_range", "shared", "calls"}:
        raise ValueError("D map requires reserved_d_range, shared and calls")
    bounds = mapping["reserved_d_range"]
    if type(bounds) is not list or len(bounds) != 2:
        raise ValueError("reserved_d_range must be [first_D,last_D]")
    lo, hi = (_uint(v, 32767, "reserved D boundary") for v in bounds)
    if lo > hi:
        raise ValueError("reversed reserved D range")
    shared, calls = mapping["shared"], mapping["calls"]
    if type(shared) is not dict or set(shared) != set(SHARED_WORDS):
        raise ValueError("shared requires socket, tx_buffer and rx_buffer")
    if type(calls) is not dict or set(calls) != set(OPERANDS):
        raise ValueError("calls must specify exactly four TCP functions")
    occupied = set()

    def claim(value, width, label):
        first = _uint(value, 32767, label)
        region = set(range(first, first + width))
        if first < lo or first + width - 1 > hi or region & occupied:
            raise ValueError(f"D allocation outside reserved range or overlaps: {label}")
        occupied.update(region)

    for name, width in SHARED_WORDS.items():
        claim(shared[name], width, name)
    for name, fields in OPERANDS.items():
        values = calls[name]
        expected = set(fields) - set(SHARED_WORDS)
        if type(values) is not dict or set(values) != expected:
            raise ValueError(f"wrong operand names for {name}")
        for field, value in values.items():
            claim(value, 2 if field in ("remote_ip", "remote_port") else 1, name + "." + field)
    return json.loads(json.dumps(mapping))


def encode_d_operand(d_word: int) -> bytes:
    """Encode one direct Dn(.0) operand, little endian, without memory access.

    DW0=0x00400000+16*n; DW1=0 is producer-initialized padding for this narrow
    ordinary-address path. No length/type/constant flags are guessed in DW1.
    """
    # The memory helper uses low19 bits as a bit offset. Larger D numbers would
    # silently spill into another region selector instead of identifying Dn.
    return struct.pack("<II", 0x00400000 + 16 * _uint(d_word, 32767, "D word"), 0)


def bind_raw_tcp(symbol: bytes, mapping: dict) -> tuple[bytes, dict]:
    """Insert four fixed raw-TCP records, preserving unrelated bytes.

    IDs and LS object keys are separate positive DWORD namespaces explicitly
    allocated by the coordinator. Collisions, existing TCP names or nonempty
    LD->ST tables are rejected.
    Both observed-isomorphic segments receive identical records; only the
    later-table offset and next-segment link change. Returns candidate/map;
    raises ValueError before producing partial results. No I/O occurs.
    """
    segments, mapping = parse_symbol(symbol), validate_d_map(mapping)
    first = segments[0]
    if first["ld_table"] != b"\0" * 4:
        raise ValueError("nonempty LD->ST table ID namespace is unsupported")
    existing = first["externals"] + first["st_calls"]
    if any(record["name"] in OPERANDS for record in existing):
        raise ValueError("raw TCP binding name already exists")
    used_ids = {record["call_id"] for record in existing}
    used_keys = {record["object_key"] for record in existing}

    records, bindings = [], {}
    for name, fields in OPERANDS.items():
        call_id, key = CALL_IDS[name], OBJECT_KEYS[name]
        if call_id in used_ids or key in used_keys:
            raise ValueError("allocated call ID or LS object key already exists")
        operands = []
        for index, field in enumerate(fields):
            address = (mapping["shared"][field] if field in SHARED_WORDS
                       else mapping["calls"][name][field])
            operands.append({"index": index, "name": field, "d_word": address,
                             "bit": 0 if field in BOOL_FIELDS else None,
                             "descriptor_hex": encode_d_operand(address).hex()})
        blob = struct.pack("<H", len(operands)) + b"".join(
            bytes.fromhex(operand["descriptor_hex"]) for operand in operands) + b"\0\0"
        encoded_name = name.encode("ascii") + b"\0"
        records.append(struct.pack("<H", len(encoded_name)) + encoded_name
                       + struct.pack("<IIH", call_id, key, len(blob)) + blob)
        bindings[name] = {"call_id": call_id, "object_key": key, "operands": operands,
                          "operand_blob_bytes": len(blob), "array_index_count": 0}
    added = b"".join(records)
    outputs = []
    for segment in segments:
        raw, header = segment["raw"], bytearray(segment["header"])
        _, _, external, stld = segment["offsets"]
        struct.pack_into("<I", header, 0x16, stld + len(added))
        struct.pack_into("<I", header, 0x34,
                         len(raw) + len(added) if segment is not segments[-1] else 0)
        outputs.append(bytes(header) + raw[64:external]
                       + struct.pack("<I", len(segment["externals"]) + 4)
                       + raw[external + 4:stld] + added + raw[stld:])
    candidate = b"".join(outputs)
    parsed = parse_symbol(candidate)
    if serialize_symbol(parsed) != candidate:
        raise ValueError("generated symbol failed independent parser roundtrip")
    return candidate, {"schema": SCHEMA, "profile": PROFILE,
                       "status": "offline-metadata-candidate",
                       "physical_binding_verified": False, "deployed": False,
                       "v2_scope": "observed-isomorphic structure; runtime unverified",
                       "st_metadata_policy": "inherited verbatim; not recomputed",
                       "d_map": mapping, "bindings": bindings,
                       "input_sha256": _sha(symbol), "output_sha256": _sha(candidate),
                       "input_bytes": len(symbol), "output_bytes": len(candidate),
                       "segment_versions": [part["version"] for part in parsed]}


def render_header(report: dict) -> bytes:
    """Return C99 IDs/keys/D-word macros matching one generated map; no I/O."""
    lines = ["#ifndef EASY521_RAW_TCP_BINDINGS_H", "#define EASY521_RAW_TCP_BINDINGS_H",
             "/* Offline metadata candidate; physical ABI remains unverified. */",
             "#include <stdint.h>"]
    for name in SHARED_WORDS:
        value = report["d_map"]["shared"][name]
        lines.append(f"#define E521_TCP_{name.upper()}_D {value}u")
    for name in OPERANDS:
        binding = report["bindings"][name]
        prefix = "E521_" + name
        lines.extend((f"#define {prefix}_CALL_ID UINT32_C({binding['call_id']})",
                      f"#define {prefix}_OBJECT_KEY UINT32_C({binding['object_key']})"))
        for operand in binding["operands"]:
            lines.append(f"#define {prefix}_{operand['name'].upper()}_D {operand['d_word']}u")
    lines.extend(("#endif", ""))
    return "\n".join(lines).encode("ascii")


def generate_bindings(*, symbol_path: str | Path, d_map_path: str | Path,
                      sdk_dir: str | Path, output_dir: str | Path) -> dict:
    """Write three new offline candidate files after all preflight checks.

    Sources are bounded regular stable reads, and all six static references
    must match pinned hashes. Output directory must not exist or contain any
    input; no overwrite is supported. File errors propagate, leaving any
    partially created output visible. Never compiles, executes PE or uses USB.
    """
    source, map_path, sdk = (Path(p).absolute() for p in (symbol_path, d_map_path, sdk_dir))
    output = Path(output_dir).absolute()
    inputs = [source, map_path] + [sdk / name for name in REFERENCE_SHA256]
    resolved = output.resolve()
    if output.exists() or output.is_symlink() or any(
            path.resolve().is_relative_to(resolved) for path in inputs):
        raise ValueError("output must be a new directory separate from sources")
    symbol = _read_stable(source, MAX_SYMBOL_BYTES, {"bytes_read": 0})
    map_bytes = _read_stable(map_path, 65536, {"bytes_read": 0})
    candidate, report = bind_raw_tcp(symbol, json.loads(map_bytes))
    refs = []
    for name, expected in REFERENCE_SHA256.items():
        path = sdk / name
        data = _read_stable(path, 16 * 1024 * 1024, {"bytes_read": 0})
        if _sha(data) != expected:
            raise ValueError("static reference SHA256 differs: " + name)
        refs.append({"path": str(path), "sha256": expected, "bytes": len(data), "executed": False})
    header = render_header(report)
    report.update({"source_symbol": str(source), "d_map_path": str(map_path),
                   "d_map_sha256": _sha(map_bytes), "static_references": refs,
                   "tool_sha256": _sha(Path(__file__).read_bytes()),
                   "generated_files": {"symbol.sym": _sha(candidate),
                                       "easy521_raw_tcp_bindings.h": _sha(header)}})
    report["static_evidence"] = {
        "scope": "preferred PE VAs for pinned public4.10 reference; current firmware ABI unverified",
        "external_record_producer": "H530Converter.dll:0x101219d0",
        "operand_blob_producer": "H530Converter.dll:0x1006f4c0",
        "ordinary_d_descriptor_zero_then_copy": "H530Converter.dll:0x1006cfcd..0x1006cff4",
        "external_loader": "Simulator/CompileSystem.dll:0x6a746fa0",
        "registry": "Simulator/main_task.dll:_cmd_of_execute_hash entries119..122",
        "object_key": "Simulator/userprog_public.dll:0x63b01d70 object-header+0x10",
        "d_bit_read": "CompileSystem.dll:0x6a745383 -> public.dll:0x6238d77c -> 0x62389abc",
        "dispatch_result": {
            "local_success_return": 0, "normalize_to_hal_success": "raw_result == 0",
            "network_done_or_ack": False,
            "normal_tail_va": {"TCP_CONNECT": "0x68711a37", "TCP_CLOSE": "0x68711837",
                               "TCP_SEND": "0x687120b1", "TCP_RECEIVE": "0x68711e23"},
            "early_failures": {"missing_call_id": "0x13d3", "object_allocation": "0x141e",
                               "invalid_socket_pointer": "0x1a31"},
            "limitation": "Output-save helper errors are not all propagated; inspect FB status separately.",
        },
    }
    output.mkdir(parents=True, exist_ok=False)
    for name, data in (("symbol.sym", candidate), ("easy521_raw_tcp_bindings.h", header),
                       ("binding-map.json", (json.dumps(report, indent=2, sort_keys=True) + "\n").encode())):
        with (output / name).open("xb") as stream:
            stream.write(data)
    return report


def main(argv=None) -> int:
    """Explicit offline CLI; --output-dir authorizes only new local files."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--symbol", required=True, type=Path)
    parser.add_argument("--d-map", required=True, type=Path)
    parser.add_argument("--sdk-dir", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = generate_bindings(symbol_path=args.symbol, d_map_path=args.d_map,
                                   sdk_dir=args.sdk_dir, output_dir=args.output_dir)
    except (OSError, ValueError) as exc:
        print(json.dumps({"ok": False, "error": str(exc)}))
        return 2
    print(json.dumps({"ok": True, "status": report["status"],
                      "output_sha256": report["output_sha256"],
                      "physical_binding_verified": False}))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
