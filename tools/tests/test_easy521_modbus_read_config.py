"""Offline fixed-FC03 serialization, input-drift and no-overwrite checks."""
import importlib.util
import json
from pathlib import Path
import socket
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("easy521_modbus_read_config_tool", ROOT / "tools/easy521_modbus_read_config.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def template():
    # Synthetic opaque metadata deliberately contains every byte0..31. Tests
    # require exact preservation, not replacement with a guessed checksum.
    return (struct.pack("<II", 0x100, 4) + b"foid"
            + struct.pack("<II", 0x200, 32) + bytes(range(32))
            + struct.pack("<III", 0x201, 4, 7) + tool.EMPTY_PAYLOAD)


def records(payload):
    result, pos = {}, 0
    while pos < len(payload):
        tag, size = struct.unpack_from("<II", payload, pos)
        assert tag not in result
        result[tag] = payload[pos + 8:pos + 8 + size]
        pos += 8 + size
    assert pos == len(payload)
    return result


def test_exact_one_peer_one_read_rule_and_152_byte_layout():
    payload = tool.build_payload()
    parsed = records(payload)
    assert len(payload) == 152 and len(parsed) == 14
    assert parsed[0x200000] == b"\x01"
    assert parsed[0x200004] == bytes.fromhex("0d05a8c0")
    assert struct.unpack("<H", parsed[0x200005])[0] == 502
    assert struct.unpack("<H", parsed[0x200006])[0] == 500
    assert parsed[0x200007] == bytes.fromhex("00182006")
    assert parsed[0x202000] == b"PLCIDF_READ" and len(parsed[0x202000]) == 11
    assert parsed[0x202001] == b"\x01" and parsed[0x202002] == b"\x00"
    assert struct.unpack("<I", parsed[0x202003])[0] == 20
    assert parsed[0x202004] == b"\x03"
    assert parsed[0x202005] == b"\0\0"
    assert struct.unpack("<H", parsed[0x202006])[0] == 28
    assert parsed[0x202007] == bytes.fromhex("c0124000")
    assert parsed[0x202008] == b"\0"
    assert tool.inspect_read_payload(payload)["device_writes_configured"] is False


def test_original_envelope_preserved_with_no_crc_or_module_version_invention():
    original = template()
    candidate, result = tool.wrap_read_config(original)
    assert len(original) == 73 and len(candidate) == 216
    assert candidate[:64] == original[:64]
    assert result["header_preserved_verbatim"] is True
    assert result["candidate_envelope"]["header"]["records"][-1]["caller_dword"] == 7
    assert result["opaque_metadata_recomputed"] is False
    assert result["module_default_version_recomputed"] is False


@pytest.mark.parametrize("tag,value", [
    (0x202004, b"\x10"),  # A write function can never enter the fixed profile.
    (0x202007, struct.pack("<I", 0x00400640)),  # D100 is forbidden here.
    (0x202006, struct.pack("<H", 29)),
    (0x202003, struct.pack("<I", 0)),
    (0x200004, struct.pack("<I", 0xC0A80158)),
    (0x202008, b"\x01"),
])
def test_mutated_or_write_configuration_values_are_rejected(tag, value):
    payload = bytearray(tool.build_payload())
    info = next(record for record in tool.inspect_read_payload(bytes(payload))["records"] if record["tag"] == tag)
    start = info["offset"] + 8
    payload[start:start + info["length"]] = value
    with pytest.raises(ValueError, match="profile value differs"):
        tool.inspect_read_payload(bytes(payload))


@pytest.mark.parametrize("mutation", ["short", "trailing", "duplicate", "tag", "length", "oversized"])
def test_payload_structure_and_extra_rules_rejected(mutation):
    payload = tool.build_payload()
    if mutation == "short":
        payload = payload[:-1]
    elif mutation == "trailing":
        payload += b"\0"
    elif mutation == "duplicate":
        payload += struct.pack("<II", 0x202004, 1) + b"\x10"
    elif mutation == "tag":
        payload = struct.pack("<I", 0x999) + payload[4:]
    elif mutation == "length":
        payload = payload[:4] + struct.pack("<I", 2) + payload[8:]
    else:
        payload = bytes(4097)
    with pytest.raises(ValueError):
        tool.inspect_read_payload(payload)


@pytest.mark.parametrize("data", [b"", bytes(64), template()[:-1], template() + b"\0", template()[:64] + tool.build_payload()])
def test_foreign_truncated_and_nonempty_baselines_rejected(data):
    with pytest.raises((ValueError, TypeError)):
        tool.wrap_read_config(data)


def test_wrong_static_binary_hash_rejected_before_output(tmp_path):
    baseline, exe, dll, output = [tmp_path / name for name in ["modbus.foid", "AutoShop.exe", "global.dll", "new"]]
    baseline.write_bytes(template())
    exe.write_bytes(b"not the pinned vendor executable")
    dll.write_bytes(b"not the pinned DLL")
    with pytest.raises(ValueError, match="binary SHA256 differs"):
        tool.generate_read_config(template_foid=baseline, autoshop_exe=exe, global_dll=dll, output_dir=output)
    assert not output.exists()


def test_generation_keeps_inputs_and_outputs_new_files_without_external_execution(tmp_path, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("offline config generation executed a process or network operation")
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(subprocess, "run", forbidden)
    monkeypatch.setattr(tool, "_source_binaries", lambda *args: [{"identity_hash_checked": False, "executed": False, "scope": "synthetic-test-only"}])
    baseline = tmp_path / "input.foid"
    baseline.write_bytes(template())
    before = baseline.read_bytes(), baseline.stat().st_mtime_ns
    output = tmp_path / "candidate"
    report = tool.generate_read_config(template_foid=baseline, autoshop_exe=tmp_path / "unused.exe",
                                       global_dll=tmp_path / "unused.dll", output_dir=output)
    assert report["ok"] and report["device_access"] is False
    assert report["firmware_acceptance_verified"] is False
    assert report["operand_evidence"]["D300"]["runtime_mapping_verified"] is False
    assert len((output / "modbus.foid").read_bytes()) == 216
    assert json.loads((output / "config-report.json").read_text())["parameters"]["function_code"] == 3
    assert (baseline.read_bytes(), baseline.stat().st_mtime_ns) == before
    original_output = (output / "modbus.foid").read_bytes()
    with pytest.raises(ValueError, match="must be new"):
        tool.generate_read_config(template_foid=baseline, autoshop_exe="unused", global_dll="unused", output_dir=output)
    assert (output / "modbus.foid").read_bytes() == original_output


def test_symlink_baseline_rejected_before_output(tmp_path):
    original, link = tmp_path / "original.foid", tmp_path / "link.foid"
    original.write_bytes(template())
    link.symlink_to(original)
    with pytest.raises(OSError, match="regular file"):
        tool.generate_read_config(template_foid=link, autoshop_exe="unused", global_dll="unused", output_dir=tmp_path / "new")
