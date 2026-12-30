"""Independent byte vectors and offline-only raw TCP symbol candidate checks."""
import hashlib
import importlib.util
import json
from pathlib import Path
import socket
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("raw_tcp_bindings", ROOT / "tools/easy521_raw_tcp_bindings.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


def d_map():
    # Explicit coordinator allocation. Independently written addresses catch
    # operand order errors, DWORD width overlaps and shared-buffer confusion.
    return {"reserved_d_range": [1000, 1171],
            "shared": {"socket": 1000, "tx_buffer": 1100, "rx_buffer": 1140},
            "calls": {
                "TCP_CONNECT": {"en": 1020, "remote_ip": 1021, "remote_port": 1023,
                                "done": 1025, "busy": 1026, "error": 1027, "error_id": 1028},
                "TCP_SEND": {"en": 1030, "length": 1031, "done": 1032, "busy": 1033,
                             "transferred": 1034, "error": 1035, "error_id": 1036},
                "TCP_RECEIVE": {"en": 1040, "length": 1041, "done": 1042, "busy": 1043,
                                "transferred": 1044, "error": 1045, "error_id": 1046},
                "TCP_CLOSE": {"en": 1050, "done": 1051, "busy": 1052, "error": 1053, "error_id": 1054}}}


def baseline(*, dual=True, extra_external=b"", external_count=0):
    variables = bytes.fromhex("020000000100000005004d41494e000200000008005342525f30303100")
    external = struct.pack("<I", external_count) + extra_external
    header = bytearray(64)
    header[:4] = b"bmys"
    struct.pack_into("<IHIIII", header, 4, 64, 1, 64, 93, 97, 97 + len(external))
    header[0x1a:0x2e] = bytes(range(20))
    struct.pack_into("<IH", header, 0x2e, 100, 5)
    body = variables + b"\0" * 4 + external + b"\0" * 8
    if not dual:
        return bytes(header) + body
    second = bytearray(header)
    struct.pack_into("<H", second, 8, 2)
    struct.pack_into("<I", header, 0x34, 64 + len(body))
    return bytes(header) + body + bytes(second) + body


def independent_external_records(segment):
    """Decode wire records directly, without calling the production parser."""
    pos, = struct.unpack_from("<I", segment, 0x12)
    end, = struct.unpack_from("<I", segment, 0x16)
    count, = struct.unpack_from("<I", segment, pos)
    pos += 4
    result = []
    for _ in range(count):
        size, = struct.unpack_from("<H", segment, pos)
        pos += 2
        name = segment[pos:pos + size]
        assert name[-1] == 0
        pos += size
        call_id, key, size = struct.unpack_from("<IIH", segment, pos)
        pos += 10
        blob = segment[pos:pos + size]
        pos += size
        result.append((name[:-1].decode(), call_id, key, blob))
    assert pos == end
    return result


@pytest.mark.parametrize("dual", [False, True])
def test_unmodified_roundtrip_keeps_every_byte(dual):
    original = baseline(dual=dual)
    assert tool.serialize_symbol(tool.parse_symbol(original)) == original


def test_independent_exact_operand_order_width_tail_and_dual_links():
    original = baseline()
    candidate, report = tool.bind_raw_tcp(original, d_map())
    link, = struct.unpack_from("<I", candidate, 0x34)
    assert link == len(candidate) // 2
    assert struct.unpack_from("<I", candidate, link + 0x34)[0] == 0
    assert candidate[8:10] == b"\1\0" and candidate[link + 8:link + 10] == b"\2\0"
    expected = [
        ("TCP_CONNECT", [1020, 1000, 1021, 1023, 1025, 1026, 1027, 1028]),
        ("TCP_SEND", [1030, 1000, 1100, 1031, 1032, 1033, 1034, 1035, 1036]),
        ("TCP_RECEIVE", [1040, 1000, 1140, 1041, 1042, 1043, 1044, 1045, 1046]),
        ("TCP_CLOSE", [1050, 1000, 1051, 1052, 1053, 1054]),
    ]
    for start, segment in ((0, candidate[:link]), (link, candidate[link:])):
        records = independent_external_records(segment)
        for index, ((name, addresses), record) in enumerate(zip(expected, records)):
            raw_name, call_id, key, blob = record
            assert raw_name == name and call_id == 0x62010001 + index and key == index + 1
            assert len(blob) == 4 + 8 * len(addresses)
            assert struct.unpack_from("<H", blob)[0] == len(addresses)
            assert blob[-2:] == b"\0\0"  # required even when there are no arrays
            actual = [struct.unpack_from("<II", blob, 2 + 8 * i) for i in range(len(addresses))]
            assert actual == [(0x00400000 + d * 16, 0) for d in addresses]
        # Other tables, inherited ST metadata and tail stay exact.
        assert segment[0x1a:0x34] == original[0x1a:0x34]
        assert segment[64:97] == original[64:97]
        stld, = struct.unpack_from("<I", segment, 0x16)
        assert segment[stld:] == b"\0" * 8
    assert report["physical_binding_verified"] is False
    assert report["input_sha256"] == hashlib.sha256(original).hexdigest()


@pytest.mark.parametrize("mutator", [
    lambda b: b.__setitem__(0, 0),
    lambda b: struct.pack_into("<I", b, 4, 63),
    lambda b: struct.pack_into("<I", b, 0x34, len(b) + 1),
    lambda b: struct.pack_into("<I", b, 0x12, 92),
    lambda b: b.__setitem__(-1, 1),
    lambda b: b.__setitem__(109 + 0x1a, 99),
    lambda b: struct.pack_into("<H", b, 109 + 8, 3),
])
def test_malformed_offsets_links_tail_and_nonisomorphic_dual_rejected(mutator):
    raw = bytearray(baseline())
    mutator(raw)
    with pytest.raises(ValueError):
        tool.parse_symbol(bytes(raw))


@pytest.mark.parametrize("kind", ["overlap", "dword_overlap", "out_of_range", "bool_address", "missing", "extra"])
def test_d_allocation_rejects_overlap_range_and_unrecognized_operands(kind):
    mapping = d_map()
    if kind == "overlap":
        mapping["shared"]["rx_buffer"] = 1110
    elif kind == "dword_overlap":
        mapping["calls"]["TCP_CONNECT"]["remote_port"] = 1022
    elif kind == "out_of_range":
        mapping["shared"]["rx_buffer"] = 1170
    elif kind == "bool_address":
        mapping["calls"]["TCP_SEND"]["en"] = True
    elif kind == "missing":
        del mapping["calls"]["TCP_CLOSE"]["done"]
    else:
        mapping["calls"]["TCP_CLOSE"]["imaginary_timeout"] = 1060
    with pytest.raises(ValueError):
        tool.bind_raw_tcp(baseline(), mapping)


def test_non_tcp_existing_external_is_preserved_and_ids_keys_do_not_collide():
    name = b"OTHER\0"
    raw = struct.pack("<H", len(name)) + name + struct.pack("<IIH", 7, 9, 4) + b"\0" * 4
    candidate, _ = tool.bind_raw_tcp(baseline(extra_external=raw, external_count=1), d_map())
    link, = struct.unpack_from("<I", candidate, 0x34)
    records = independent_external_records(candidate[:link])
    assert records[0] == ("OTHER", 7, 9, b"\0" * 4)
    assert len(records) == 5


@pytest.mark.parametrize("call_id,key", [(0x62010001, 99), (99, 1)])
def test_fixed_contract_collision_rejected(call_id, key):
    raw = b"\x06\0OTHER\0" + struct.pack("<IIH", call_id, key, 0)
    with pytest.raises(ValueError, match="already exists"):
        tool.bind_raw_tcp(baseline(extra_external=raw, external_count=1), d_map())


def test_binding_twice_rejected_instead_of_duplicate_or_reallocated_ids():
    first, _ = tool.bind_raw_tcp(baseline(), d_map())
    with pytest.raises(ValueError, match="name already exists"):
        tool.bind_raw_tcp(first, d_map())


def test_d_region_spill_cannot_be_misencoded():
    assert tool.encode_d_operand(1000) == bytes.fromhex("803e400000000000")
    with pytest.raises(ValueError):
        tool.encode_d_operand(32768)


def sources(tmp_path, monkeypatch):
    symbol = tmp_path / "input.sym"
    symbol.write_bytes(baseline())
    mapping = tmp_path / "d-map.json"
    mapping.write_text(json.dumps(d_map()))
    sdk = tmp_path / "sdk"
    sdk.mkdir()
    # Synthetic pinned reference tests exercise all preflight paths without
    # requiring redistribution of a vendor DLL or executing any executable.
    pins = {}
    for name in tool.REFERENCE_SHA256:
        path = sdk / name
        path.parent.mkdir(exist_ok=True)
        data = ("reference:" + name).encode()
        path.write_bytes(data)
        pins[name] = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(tool, "REFERENCE_SHA256", pins)
    return dict(symbol_path=symbol, d_map_path=mapping, sdk_dir=sdk)


def test_generation_does_not_run_process_socket_or_change_input(tmp_path, monkeypatch):
    inputs = sources(tmp_path, monkeypatch)
    before = inputs["symbol_path"].read_bytes()

    def forbidden(*args, **kwargs):
        raise AssertionError("offline metadata generation accessed external resources")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    output = tmp_path / "new"
    report = tool.generate_bindings(**inputs, output_dir=output)
    assert inputs["symbol_path"].read_bytes() == before
    assert report["output_sha256"] == hashlib.sha256((output / "symbol.sym").read_bytes()).hexdigest()
    assert b"E521_TCP_CONNECT_CALL_ID UINT32_C(1644232705)" in (output / "easy521_raw_tcp_bindings.h").read_bytes()
    assert json.loads((output / "binding-map.json").read_text())["deployed"] is False
    with pytest.raises(ValueError, match="new directory"):
        tool.generate_bindings(**inputs, output_dir=output)


def test_reference_hash_drift_fails_before_creating_outputs(tmp_path, monkeypatch):
    inputs = sources(tmp_path, monkeypatch)
    (inputs["sdk_dir"] / "H530Converter.dll").write_bytes(b"changed")
    output = tmp_path / "new"
    with pytest.raises(ValueError, match="SHA256 differs"):
        tool.generate_bindings(**inputs, output_dir=output)
    assert not output.exists()


def test_nonempty_ld_namespace_and_duplicate_external_ids_fail_closed():
    raw = bytearray(baseline(dual=False))
    raw[93] = 1
    with pytest.raises(ValueError, match="nonempty LD"):
        tool.bind_raw_tcp(bytes(raw), d_map())
    record = b"\x06\0OTHER\0" + struct.pack("<IIH", 7, 9, 0)
    with pytest.raises(ValueError, match="duplicate ID"):
        tool.parse_symbol(baseline(dual=False, extra_external=record + record, external_count=2))


def test_nonterminal_link_cannot_point_at_eof():
    raw = bytearray(baseline(dual=False))
    struct.pack_into("<I", raw, 0x34, len(raw))
    with pytest.raises(ValueError, match="link"):
        tool.parse_symbol(bytes(raw))


def test_c_header_compiles_with_ids_and_dword_positions(tmp_path):
    _, report = tool.bind_raw_tcp(baseline(), d_map())
    header = tmp_path / "binding.h"
    header.write_bytes(tool.render_header(report))
    code = tmp_path / "check.c"
    code.write_text('#include "binding.h"\n'
                    '_Static_assert(E521_TCP_CONNECT_CALL_ID == 0x62010001u,"id");\n'
                    '_Static_assert(E521_TCP_RECEIVE_RX_BUFFER_D == 1140u,"rx");\n'
                    '_Static_assert(E521_TCP_CONNECT_REMOTE_PORT_D == 1023u,"port");\n')
    subprocess.run(["cc", "-std=c11", "-Werror", "-fsyntax-only", str(code)],
                   capture_output=True, check=True, timeout=10)


def test_header_is_byte_exact_after_sorted_json_roundtrip():
    _, report = tool.bind_raw_tcp(baseline(), d_map())
    expected = tool.render_header(report)
    reloaded = json.loads(json.dumps(report, sort_keys=True))
    assert tool.render_header(reloaded) == expected
