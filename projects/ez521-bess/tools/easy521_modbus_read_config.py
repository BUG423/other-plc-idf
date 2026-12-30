#!/usr/bin/env python3
"""Build one experimental H530/Easy521 Modbus-TCP FC03 configuration offline.

This fixed research profile connects to 192.168.5.13:502, reads 28 registers
from remote address 0 every configured 20 ms, and maps words to D300..D327.
M8000 is the connection enable operand. No write function, arbitrary register,
peer, interval or rule option is exposed. D300's encoded mapping remains a
derived candidate requiring runtime validation; these reads do not run BESS ST.

The payload layout comes from static inspection of the pinned AutoShop4.10.1.1
H530 generator, not the unrelated CTcp/H3U serializers. The supplied existing
empty Modbus FOID's 64-byte envelope is preserved verbatim. No CRC, opaque
metadata, module version, network route or NET2 mode is invented. Inputs remain
unchanged; output is a fresh directory containing a candidate and evidence.
No vendor executable, device, socket, CPU command or download is invoked.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import struct

try:
    from tools.inspect_easy521_foid import inspect_foid, _read_stable
except ImportError:
    from inspect_easy521_foid import inspect_foid, _read_stable

SCHEMA = "plcidf.easy521-fixed-modbus-read-config.v1"
PROFILE = "easy521-net2-single-peer-fc03-read-only-candidate-v1"
EMPTY_PAYLOAD = bytes.fromhex("000020000100000000")
AUTOSHOP_SHA256 = "591f4cea68ce73df5e86325016202271108ab472fcec2f5b3f5925fce6bb22a2"
GLOBAL_SHA256 = "c549e1a626203fa891145165447d785357b8f1451e1a24553e30140c01a72967"
PARAMETERS = {
    "peer": "192.168.5.13", "port": 502, "timeout_ms": 500,
    "connection_enable": "M8000", "connection_enable_encoded_operand": 0x06201800,
    "name": "PLCIDF_READ", "unit_id": 1, "trigger_mode": 0,
    "configured_cycle_ms": 20, "function_code": 3, "remote_address": 0,
    "quantity_words": 28, "mapped_start": "D300", "mapped_end": "D327",
    "mapped_encoded_operand": 0x004012C0, "retry_count": 0,
}


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _fields() -> list[tuple[int, bytes, str, str]]:
    # These preferred PE VAs belong only to AUTOSHOP_SHA256. They are not
    # physical PLC addresses. The append helper at0xa6cc60 writes LE(tag,len)
    # then memcpy(payload); the generator calls GetVarAddrByName for operands.
    return [
        (0x200000, b"\x01", "active_peer_count", "0x00a72055"),
        (0x200004, struct.pack("<I", 0xC0A8050D), "peer_ip_host_integer", "0x00a72121"),
        (0x200005, struct.pack("<H", 502), "port", "0x00a7214b"),
        (0x200006, struct.pack("<H", 500), "timeout_ms", "0x00a72178"),
        (0x200007, struct.pack("<I", 0x06201800), "connection_enable_operand", "0x00a721f4"),
        (0x202000, b"PLCIDF_READ", "rule_name_ascii_without_nul", "0x00a7229c"),
        (0x202001, b"\x01", "unit_id", "0x00a722d2"),
        (0x202002, b"\x00", "trigger_mode_cycle", "0x00a722f4"),
        (0x202003, struct.pack("<I", 20), "configured_cycle_ms", "0x00a7237a"),
        (0x202004, b"\x03", "modbus_function_code_read_holding_registers", "0x00a723a8"),
        (0x202005, struct.pack("<H", 0), "remote_register_start", "0x00a723cd"),
        (0x202006, struct.pack("<H", 28), "quantity_words", "0x00a723f2"),
        (0x202007, struct.pack("<I", 0x004012C0), "mapped_D300_operand_candidate", "0x00a72450"),
        (0x202008, b"\x00", "retry_count", "0x00a72475"),
    ]


def build_payload() -> bytes:
    """Return the fixed 152-byte, fourteen-record FC03 candidate; no I/O.

    All integer widths/endianness follow the observed H530 append calls. The
    function exposes no parameters capable of selecting FC16 or another peer.
    Configured cycle/timeout units are milliseconds; observed timing is unknown.
    """
    return b"".join(struct.pack("<II", tag, len(value)) + value for tag, value, _, _ in _fields())


def inspect_read_payload(payload: bytes) -> dict:
    """Validate the complete fixed read profile, rejecting any byte drift.

    Only bounded bytes and exact EOF/tag/order/length/value matches are accepted.
    Returns record offsets/hashes and source call sites; ValueError identifies
    foreign, truncated, duplicate, additional, mutated or write-function data.
    No transport, expression evaluation or file side effects occur.
    """
    if type(payload) is not bytes or len(payload) > 4096:
        raise ValueError("payload must be bytes of at most 4096 bytes")
    position, records = 0, []
    for tag, value, meaning, site in _fields():
        if position + 8 > len(payload):
            raise ValueError("truncated fixed read configuration TLV")
        actual_tag, size = struct.unpack_from("<II", payload, position)
        if actual_tag != tag or size != len(value):
            raise ValueError(f"unexpected fixed read TLV tag/length at {position}")
        if payload[position + 8:position + 8 + size] != value:
            raise ValueError(f"fixed read profile value differs for tag {tag:#x}")
        records.append({"offset": position, "tag": tag, "tag_hex": hex(tag), "length": size,
                        "meaning": meaning, "value_hex": value.hex(), "append_site_va": site})
        position += 8 + size
    if position != len(payload):
        raise ValueError("trailing data or additional rules are forbidden")
    return {"payload_bytes": len(payload), "sha256": _sha(payload), "record_count": len(records),
            "records": records, "only_modbus_function_code": 3, "device_writes_configured": False}


def wrap_read_config(template_foid: bytes) -> tuple[bytes, dict]:
    """Return a candidate and envelope evidence from an existing empty FOID.

    Input must match the existing64-byte envelope and exact9-byte empty Modbus
    payload. Its opaque metadata and caller DWORD are copied unchanged, with no
    compatibility/signature claim. Raises ValueError/TypeError on other inputs;
    has no I/O or side effects. The returned full candidate is216 bytes.
    """
    baseline = inspect_foid(template_foid)
    if template_foid[64:] != EMPTY_PAYLOAD:
        raise ValueError("template must contain the exact existing empty Modbus payload")
    payload = build_payload()
    validation = inspect_read_payload(payload)
    candidate = template_foid[:64] + payload
    envelope = inspect_foid(candidate)
    return candidate, {
        "template": baseline, "candidate_envelope": envelope, "payload": validation,
        "header_preserved_verbatim": candidate[:64] == template_foid[:64],
        "module_id_at_observed_writer_call": 0x60,
        "module_default_version_recomputed": False, "opaque_metadata_recomputed": False,
        "caller_dword_policy": "inherited existing input; compatibility unverified",
    }


def _source_binaries(autoshop_exe: Path, global_dll: Path) -> list[dict]:
    result, accounting = [], {"bytes_read": 0}
    for path, expected in ((autoshop_exe, AUTOSHOP_SHA256), (global_dll, GLOBAL_SHA256)):
        data = _read_stable(path, 32 * 1024 * 1024, accounting)
        if _sha(data) != expected:
            raise ValueError("static-source binary SHA256 differs: " + str(path))
        result.append({"path": str(path), "sha256": expected, "size_bytes": len(data),
                       "identity_hash_checked": True, "executed": False})
    return result


def generate_read_config(*, template_foid: str | Path, autoshop_exe: str | Path,
                         global_dll: str | Path, output_dir: str | Path) -> dict:
    """Create a fresh directory with FOID, payload and static provenance JSON.

    Reads the explicit existing template and pinned source PE files as bounded
    regular files, never executes them, and writes only new output files. An
    existing output directory, source drift or malformed template raises before
    outputs are created. D300 mapping, firmware acceptance, current IP/NET2
    mode, task timing and later private CFG fields remain unverified.
    """
    template_path, exe_path, dll_path = map(lambda path: Path(path).absolute(),
                                           (template_foid, autoshop_exe, global_dll))
    output_path = Path(output_dir).absolute()
    if output_path.exists() or output_path.is_symlink():
        raise ValueError("output directory must be new")
    template = _read_stable(template_path, 4096, {"bytes_read": 0})
    candidate, validation = wrap_read_config(template)
    binaries = _source_binaries(exe_path, dll_path)
    report = {
        "schema": SCHEMA, "profile": PROFILE, "ok": True, "status": "offline-read-only-config-candidate",
        "recorded_at_utc": datetime.now(timezone.utc).isoformat(),
        "parameters": dict(PARAMETERS), "source_binaries": binaries,
        "template_foid": {"path": str(template_path), "sha256": _sha(template)},
        "validation": validation,
        "source_xrefs": {"payload_builder_va": "0x00a71fc0", "tlv_append_helper_va": "0x00a6cc60",
                         "foid_writer_caller_va": "0x00a72540", "module_id_call_site_va": "0x00a72639",
                         "function_enum_to_fc_va_global": "0x100fd530",
                         "function_ui_enum": 0, "modbus_function_code": 3,
                         "scope": "preferred PE VAs for pinned hashes, not PLC runtime addresses"},
        "operand_evidence": {
            "M8000": {"value": 0x06201800, "scope": "existing CSV/USB observation reported by coordinator"},
            "D300": {"value": 0x004012C0, "formula": "0x00400000 + 16 * 300",
                     "scope": "derived D-word candidate from independently observed vendor D bindings",
                     "runtime_mapping_verified": False},
        },
        "tool_source_sha256": _sha(Path(__file__).read_bytes()),
        "outputs": {"foid": {"path": str(output_path / "modbus.foid"), "size_bytes": len(candidate), "sha256": _sha(candidate)},
                    "payload": {"path": str(output_path / "modbus-read-payload.bin"), "size_bytes": len(candidate[64:]), "sha256": _sha(candidate[64:])}},
        "device_access": False, "vendor_binary_execution": False, "device_writes_configured": False,
        "complete_application": False, "cpu_state_verified": False, "firmware_acceptance_verified": False,
        "net2_independent_ip_configured": False, "net2_activity_verified": False,
        "limitations": ["Only the FC03 read stage is configured; this neither runs control ST nor writes commands.",
                        "The firmware may reconnect; retry_count0 is not a no-replay guarantee for write operations.",
                        "D300 mapping, actual PLC source IP/mask/routes and NET2 mode require independent runtime evidence.",
                        "The original64-byte envelope is preserved; opaque metadata/module-version semantics remain unverified.",
                        "No nonempty vendor-generated H530 FOID has independently cross-checked this exact candidate."],
    }
    # Re-read the small template before output creation so a changed source does
    # not silently produce a candidate under a stale identity association.
    if _read_stable(template_path, 4096, {"bytes_read": 0}) != template:
        raise ValueError("template changed before candidate output")
    output_path.mkdir(parents=True, exist_ok=False)
    with (output_path / "modbus.foid").open("xb") as stream:
        stream.write(candidate)
    with (output_path / "modbus-read-payload.bin").open("xb") as stream:
        stream.write(candidate[64:])
    with (output_path / "config-report.json").open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
    return report


def main(argv=None) -> int:
    """Build only offline candidate files; print one review report, return0/1."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--template-foid", required=True, type=Path)
    parser.add_argument("--autoshop-exe", required=True, type=Path)
    parser.add_argument("--global-dll", required=True, type=Path)
    parser.add_argument("--output-dir", required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        report = generate_read_config(**vars(args))
        code = 0
    except (OSError, ValueError, TypeError) as error:
        report = {"schema": SCHEMA, "ok": False, "status": "failed", "device_access": False, "error": str(error)}
        code = 1
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return code


if __name__ == "__main__":
    raise SystemExit(main())
