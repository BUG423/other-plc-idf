"""Reconstruct a build baseline from vendor objects and a live app readback.

The live configuration wrappers are retained byte for byte. The vendor objects
are from the local historical DEV project. Remove the four defined TCP records
from the live symbol table only if regeneration reproduces its exact bytes.
This prepares offline build inputs. It never accesses or updates the PLC.
"""

import argparse
import json
from pathlib import Path
import struct

from tools import bess_native_client_deploy as deploy
from tools import compile_bess_native_application as native
from tools import easy521_raw_tcp_bindings as metadata


def recover(vendor, active, output):
    baseline = {name: (active / name).read_bytes() for name in deploy.READBACK_ORDER}
    deploy._wrappers(baseline)
    live_symbol = baseline["symbol.sym"]
    segments = metadata.parse_symbol(live_symbol)
    mapping = {"reserved_d_range": [1000, 1171], "shared": {}, "calls": {}}
    for record in segments[0]["externals"]:
        name = record["name"]
        fields = metadata.OPERANDS[name]
        blob = record["blob"]
        if len(blob) != 4 + 8 * len(fields):
            raise ValueError(f"Invalid operand blob for {name}")
        mapping["calls"][name] = {}
        for index, field in enumerate(fields):
            operand, extension = struct.unpack_from("<II", blob, 2 + index * 8)
            word, bit = divmod(operand - 0x00400000, 16)
            if extension or bit:
                raise ValueError("Expected a direct D-word binding")
            if field in metadata.SHARED_WORDS:
                if mapping["shared"].setdefault(field, word) != word:
                    raise ValueError("Live shared operands disagree")
            else:
                mapping["calls"][name][field] = word

    # Retain the live opaque header and all other tables. Revert only the
    # table count, offset, and segment link changed by bind_raw_tcp().
    parts = []
    for segment in segments:
        if {record["name"] for record in segment["externals"]} != set(metadata.OPERANDS):
            raise ValueError("Live external table is not the four known TCP records")
        raw = segment["raw"]
        _, _, externals, st_calls = segment["offsets"]
        part = bytearray(raw[:externals] + b"\0" * 4 + raw[st_calls:])
        struct.pack_into("<I", part, 0x16, externals + 4)
        struct.pack_into("<I", part, 0x34, len(part) if len(parts) + 1 < len(segments) else 0)
        parts.append(bytes(part))
    original = b"".join(parts)
    regenerated, report = metadata.bind_raw_tcp(original, mapping)
    if regenerated != live_symbol:
        raise ValueError("Restoring removed bindings does not reproduce the device table")
    baseline["symbol.sym"] = original
    for name in ("stprog.o", "stuserprog.o"):
        baseline[name] = (vendor / "Temp" / name).read_bytes()
        deploy._arm(baseline[name])
    native.original_bindings(vendor, baseline["stprog.o"])

    output.mkdir()
    (output / "baseline").mkdir()
    (output / "bindings").mkdir()
    for name, data in baseline.items():
        (output / "baseline" / name).write_bytes(data)
    (output / "bindings/symbol.sym").write_bytes(regenerated)
    (output / "bindings/easy521_raw_tcp_bindings.h").write_bytes(metadata.render_header(report))
    (output / "bindings/binding-map.json").write_text(json.dumps(report, indent=2) + "\n")
    return {"baseline_files": len(baseline), "live_symbol_exact_match": True}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ("vendor", "active", "output"):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    print(json.dumps(recover(args.vendor, args.active, args.output)))
