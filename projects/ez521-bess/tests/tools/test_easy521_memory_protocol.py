"""Synthetic selector3 frames; no vendor binary, process or device access."""
import importlib.util
from pathlib import Path
import struct

import pytest

spec = importlib.util.spec_from_file_location("easy521_memory_protocol", Path(__file__).parents[2] / "tools"/"easy521_memory_protocol.py")
codec = importlib.util.module_from_spec(spec)
spec.loader.exec_module(codec)

REQUEST = bytes.fromhex("16000103341200000100010000004001100220000000")
# Own fixture: op2,count1,SensVP,bits32,LE REAL32=52102.0. Not device traffic.
RESPONSE = bytes.fromhex("1a000103341200000200010000004001100220000000") + struct.pack("<f",52102.0)


def changed(frame, offset, replacement):
    return frame[:offset]+replacement+frame[offset+len(replacement):]


def test_known_vendor_request_vector_and_candidate_value():
    assert codec.build_read_request(profile="revision",sequence=0x1234) == REQUEST
    result=codec.parse_read_response(RESPONSE,request=REQUEST,profile="revision")
    assert result["ok"] and result["value_candidate"]==52102.0
    assert result["hardware_verified"] is False and result["candidate_protocol"] is True
    assert result["scalar_interpretation_calibrated"] is False


@pytest.mark.parametrize("profile",list(codec.PROFILES))
def test_every_profile_is_fixed_and_round_trips_request(profile):
    request=codec.build_read_request(profile=profile,sequence=65535)
    result=codec.parse_read_request(request,profile=profile)
    assert len(request)==22 and result["sequence"]==65535
    assert result["address_semantics"]=="opaque_vendor_symbol"


def test_native_mailbox_array_has_independent_word_order_and_candidate_scope():
    profile = 'bess-output-mailbox'
    request = codec.build_read_request(profile=profile, sequence=0x1234)
    assert request.hex() == '1600010334120000010001000000800c4000c0000000'
    words = [0, 123, 15, 16961, 3, 0xBE4C, 0xCCCD, 0x3DCC, 0xCCCD, 3, 0, 123]
    raw = struct.pack('<12H', *words)
    response = (struct.pack('<HBBHHBBIII', 46, 1, 3, 0x1234, 0, 2, 0,
                            1, 0x00400C80, 192) + raw)
    decoded = codec.parse_read_response(response, request=request, profile=profile)
    assert decoded['value_candidate']['words'] == words
    assert decoded['data_hex'] == raw.hex() and decoded['hardware_verified'] is False
    assert decoded['value_candidate']['usb_alias_verified'] is False
    assert decoded['allocation_gvt_sha256'] is None and decoded['allocation_csv_sha256'] is None
    assert profile not in codec.PROFILES and profile in codec.NATIVE_PROFILES
    for mutation in (response[:-1], response + b'\0', changed(response, 14, struct.pack('<I', 0x00400C90))):
        with pytest.raises(codec.ProtocolError):
            codec.parse_read_response(mutation, request=request, profile=profile)


def test_ethernet_root_is_a_fixed_read_preserving_uninterpreted_port_bytes():
    profile = 'ethernet-status'
    request = codec.build_read_request(profile=profile, sequence=0x1234)
    assert request.hex() == '16000103341200000100010000000000380630010000'
    raw = bytes(range(38))
    response = struct.pack('<HBBHHBBIII', 60, 1, 3, 0x1234, 0, 2, 0,
                           1, 0x06380000, 304) + raw
    decoded = codec.parse_read_response(response, request=request, profile=profile)
    assert decoded['data_hex'] == raw.hex()
    assert decoded['value_candidate']['bytes'] == list(raw)
    assert decoded['value_candidate']['port_mode'] == 'unknown'
    assert decoded['value_candidate']['member_offsets_verified'] is False
    assert 'binding_source_native_object_sha256' not in decoded
    assert profile not in codec.PROFILES


def test_simulator_read_image_retains_all_four_words_per_double_without_swap():
    profile = 'simulator-read-image'
    request = codec.build_read_request(profile=profile, sequence=0x1234)
    assert request.hex() == '1600010334120000010001000000c0124000c0010000'
    raw_words = struct.unpack('>28H', struct.pack('>7d', .96, .9, .5, .88, 0, 0, 0))
    raw = struct.pack('<28H', *raw_words)
    response = struct.pack('<HBBHHBBIII', 78, 1, 3, 0x1234, 0, 2, 0,
                           1, 0x004012C0, 448) + raw
    decoded = codec.parse_read_response(response, request=request, profile=profile)
    assert decoded['value_candidate']['words'] == list(raw_words)
    assert decoded['value_candidate']['mapping_verified'] is False
    assert profile not in codec.PROFILES


@pytest.mark.parametrize('profile,payload', [
    ('modbus-master-first', bytes(range(16))),
    ('cur-error-first', struct.pack('<hhhii', 1, 6000, 1281, 0, 1)),
    ('bess-client-diagnostics', bytes(range(64))),
    ('bess-client-io', struct.pack('<172H', *range(172))),
])
def test_native_diagnostic_prefixes_keep_exact_raw_bytes_and_reject_truncation(profile, payload):
    info = codec.profile_info(profile)
    request = codec.build_read_request(profile=profile, sequence=0x1234)
    response = struct.pack('<HBBHHBBIII', 22 + len(payload), 1, 3, 0x1234, 0, 2, 0,
                           1, info['address_u32'], info['width_bits']) + payload
    parsed = codec.parse_read_response(response, request=request, profile=profile)
    assert parsed['ok'] and parsed['data_hex'] == payload.hex()
    assert parsed['hardware_verified'] is False
    for altered in (response[:-1], response + b'\0'):
        with pytest.raises(codec.ProtocolError):
            codec.parse_read_response(altered, request=request, profile=profile)


def test_heartbeat_address_is_actual_bit_allocation_not_table_end_guess():
    info=codec.profile_info("heartbeat")
    assert info["address_u32"]==0x02100003 and info["width_bits"]==1
    assert codec.profile_info("m8013")["address_u32"]==0x06201822


def test_pcmd_fixed_read_uses_independently_allocated_gvt_and_csv_symbol():
    info = codec.profile_info("pcmd")
    assert (info["symbol"], info["iec_type"], info["width_bits"], info["address_u32"]) == (
        "g_rBESS_Pcmd", "REAL", 32, 0x021000F0)
    assert info["allocation_gvt_sha256"] == codec.GVT_SHA256
    request = codec.build_read_request(profile="pcmd", sequence=0x1234)
    assert request.hex() == "1600010334120000010001000000f000100220000000"
    assert candidate_reply("pcmd", struct.pack("<f", 0.125))["value_candidate"] == 0.125


@pytest.mark.parametrize("sequence",[True,-1,65536,1.0,None])
def test_invalid_sequence(sequence):
    with pytest.raises(codec.ProtocolError):codec.build_read_request(profile="revision",sequence=sequence)


@pytest.mark.parametrize("profile",["Y0","0x02100140","write",None,True,[]])
def test_unknown_profiles_and_arbitrary_addresses_are_rejected(profile):
    with pytest.raises(codec.ProtocolError):codec.build_read_request(profile=profile,sequence=0)


@pytest.mark.parametrize("size",range(22))
def test_every_truncated_request(size):
    with pytest.raises(codec.ProtocolError):codec.parse_read_request(REQUEST[:size],profile="revision")


@pytest.mark.parametrize("size",range(26))
def test_every_truncated_response(size):
    with pytest.raises(codec.ProtocolError):codec.parse_read_response(RESPONSE[:size],request=REQUEST,profile="revision")


@pytest.mark.parametrize("offset,replacement",[(0,b"\xff\xff"),(2,b"\x02"),(3,b"\x01"),(6,b"\x01\x00"),(8,b"\x02"),(9,b"\x10"),(10,b"\x02\x00\x00\x00"),(14,b"\x30\x01\x10\x02"),(18,b"\x04\x00\x00\x00")])
def test_request_header_write_address_count_width_mutations(offset,replacement):
    with pytest.raises(codec.ProtocolError):codec.parse_read_request(changed(REQUEST,offset,replacement),profile="revision")


@pytest.mark.parametrize("offset,replacement",[(0,b"\xff\xff"),(2,b"\x02"),(3,b"\x01"),(4,b"\x35\x12"),(8,b"\x05"),(8,b"\x06"),(10,b"\x02\x00\x00\x00"),(14,b"\x30\x01\x10\x02"),(18,b"\x10\x00\x00\x00")])
def test_wrong_response_identity_operation_echo_or_width_is_rejected(offset,replacement):
    with pytest.raises(codec.ProtocolError):codec.parse_read_response(changed(RESPONSE,offset,replacement),request=REQUEST,profile="revision")


def test_trailing_bytes_and_mutable_input_rejected():
    for frame in (RESPONSE+b"\0",bytearray(RESPONSE)):
        with pytest.raises(codec.ProtocolError):codec.parse_read_response(frame,request=REQUEST,profile="revision")


@pytest.mark.parametrize("error",[0,1,0xdeadbeef])
def test_error_is_failed_even_when_numeric_code_looks_successful(error):
    frame=bytes.fromhex("0e000103341200000f00")+struct.pack("<I",error)
    result=codec.parse_read_response(frame,request=REQUEST,profile="revision")
    assert not result["ok"] and result["error_code_u32"]==error


def candidate_reply(profile,data):
    request=codec.build_read_request(profile=profile,sequence=0x1234)
    response=struct.pack("<H",22+len(data))+request[2:8]+b"\x02\x00"+request[10:]+data
    return codec.parse_read_response(response,request=request,profile=profile)


def test_signed_int16_and_bool_candidates():
    assert candidate_reply("scan-counter",struct.pack("<h",-321))["value_candidate"]==-321
    assert candidate_reply("heartbeat",b"\x01")["value_candidate"] is True
    assert candidate_reply("m8001",b"\x00")["value_candidate"] is False


@pytest.mark.parametrize("data",[struct.pack("<f",float("nan")),struct.pack("<f",float("inf"))])
def test_nonfinite_real_cannot_be_reported_as_json_value(data):
    with pytest.raises(codec.ProtocolError):candidate_reply("revision",data)


def test_noncanonical_bool_padding_is_not_silently_discarded():
    with pytest.raises(codec.ProtocolError):candidate_reply("heartbeat",b"\x80")


@pytest.mark.parametrize("profile,address,bits,frame_bytes", [
    ("cur-error-count", 0x06200700, 16, 24), ("cur-error-list", 0x06200700, 4048, 528),
    ("cur-error-instances", 0x06201900, 1344, 190)])
def test_fixed_diagnostic_addresses_width_and_exact_frame_bounds(profile, address, bits, frame_bytes):
    info = codec.profile_info(profile)
    assert info["address_u32"] == address and info["width_bits"] == bits
    assert info["allocation_gvt_sha256"] is None
    assert codec.response_frame_bytes(profile) == frame_bytes
    request = codec.build_read_request(profile=profile, sequence=7)
    assert request[14:] == struct.pack("<II", address, bits)


def diagnostic_list(quantity=2):
    return struct.pack("<h", quantity) + struct.pack("<hhii", 5056, 0, 123, 456) + struct.pack("<hhii", 1502, 3, -1, 99) + b"\0" * (40 * 12)


def test_full_error_list_parses_only_returned_bytes_and_preserves_raw_metadata():
    raw = diagnostic_list()
    result = candidate_reply("cur-error-list", raw)
    value = result["value_candidate"]
    assert len(raw) == 506 and result["data_hex"] == raw.hex() and result["raw_bits_u32"] is None
    assert value["quantity"] == 2 and len(value["entries"]) == 2 and len(value["all_records"]) == 42
    assert value["entries"][0]["error_code_u16"] == 5056 and value["entries"][0]["component_id_u16"] == 0
    assert value["entries"][1]["location_i32"] == -1 and value["entries"][1]["timestamp_i32"] == 99
    assert value["device_error_semantics_verified"] is False


@pytest.mark.parametrize("quantity", [0, 42])
def test_diagnostic_quantity_capacity_boundaries(quantity):
    assert candidate_reply("cur-error-count", struct.pack("<h", quantity))["value_candidate"] == quantity
    assert candidate_reply("cur-error-list", diagnostic_list(quantity))["value_candidate"]["quantity"] == quantity


@pytest.mark.parametrize("quantity", [-1, 43])
def test_bad_diagnostic_quantity_never_silently_clamps_or_invents_a_fault(quantity):
    for profile, raw in [("cur-error-count", struct.pack("<h", quantity)), ("cur-error-list", diagnostic_list(quantity))]:
        with pytest.raises(codec.ProtocolError) as error: candidate_reply(profile, raw)
        assert error.value.code == "E_DIAGNOSTIC_COUNT"


def test_fixed_instance_array_is_opaque_signed_dint_without_following_pointers():
    raw = struct.pack("<42i", *range(-21, 21))
    result = candidate_reply("cur-error-instances", raw)
    assert result["value_candidate"]["instances_i32"] == list(range(-21, 21))
    assert result["value_candidate"]["address_values_are_opaque"] and result["raw_bits_u32"] is None


@pytest.mark.parametrize("profile,raw", [("cur-error-list", diagnostic_list()), ("cur-error-instances", b"\0" * 168)])
@pytest.mark.parametrize("delta", [-1, 1])
def test_diagnostic_frames_cannot_shrink_or_exceed_exact_fixed_width(profile, raw, delta):
    with pytest.raises(codec.ProtocolError):candidate_reply(profile, raw[:-1] if delta < 0 else raw+b"\0")
