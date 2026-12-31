"""Offline checks of the joint v3 watch contract. Never touch USB."""
from pathlib import Path
import struct
import time

import pytest
from demo import points


class Reply:
    def __init__(self, data):
        self.data = iter(data)

    def _read_reply(self, req, *, maximum, deadline):
        assert req[8] == 1 and req[3] == 3
        return struct.pack("<H", maximum)+req[2:8]+b"\x02"+req[9:]+next(self.data)


def test_export_and_images(tmp_path):
    (tmp_path/"points.json").write_text('{"X0":["X0","BOOL"],"S2.AI0":["CH","INT"]}')
    (tmp_path/"VarNameAndAddr.csv").write_text("X0\t0x1\t-\t1\nCH\t0x2\t-\t16", encoding="utf16")
    mapping = points.bindings(tmp_path)
    result = points.read_points(Reply([b"\1", b"\xfe\xff"]), mapping, time.monotonic()+1)
    assert result["X0"] is True and result["Y0"] is None and result["S2.AI0"] == -2
    with pytest.raises(ValueError):
        points.read_points(Reply([b""]), mapping, time.monotonic()+1)


def test_trace():
    assert (points.ROOT/"tools/joint_trace.h").read_text() == points.snapshot_header()
    data = bytearray(1664)
    struct.pack_into("<II", data, 0, 42, points.layout_tag())
    struct.pack_into("<I", data, 1660, 42)
    index = list(points.ST).index("FB_BESS_JOINT_PQ.cq[120]")
    struct.pack_into("<f", data, 8+4*index, 1.25)

    def read():
        return points.read_trace(Reply(data[i:i+256] for i in range(0,len(data),256)), time.monotonic()+1)

    trace = read()
    assert len(trace["values"]) == 413 and trace["values"]["FB_BESS_JOINT_PQ.cq[120]"] == 1.25
    data[-1] ^= 1
    assert not read()
    sample = {"values": {"CONTEXT_MATCHED": False}, "trace": trace, "types": {}}
    assert not any(v is not None for v in points.enrich(sample, {})["st"].values())


def test_terminal_discovery_calibration_and_error_isolation(tmp_path):
    """Only auto-read exact base BOOL names. Raw analog readings stay unscaled."""
    (tmp_path/"VarNameAndAddr.csv").write_text(
        "X1\t0x2\t-\t1\nY2\t0x4\t-\t1\nCH\t0x5\t-\t16", encoding="utf16")
    mapping, metadata = points.load_map(tmp_path)
    assert set(mapping) == {"X1", "Y2"} and metadata["Y2"]["symbol"] == "Y2"
    spec = tmp_path/"points.json"
    spec.write_text('{"X1":["X1","BOOL"],"S1.AI0":{"symbol":"CH","type":"UINT",'
                    '"gain":0.01,"offset":-1,"unit":"V"}}')
    mapping, metadata = points.load_map(tmp_path)
    assert metadata["S1.AI0"]["unit"] == "V"

    class Partial(Reply):
        def _read_reply(self, req, *, maximum, deadline):
            if req[10:] == points.request(mapping["X1"], 0)[10:]:
                return b"\x0e\0"+req[2:8]+b"\x0f\0\x07\0\0\0"
            return super()._read_reply(req, maximum=maximum, deadline=deadline)
    errors = {}
    values = points.read_points(Partial([b"\xff\xff"]), mapping, time.monotonic()+1, errors=errors)
    assert values["X1"] is None and "00000007" in errors["X1"]
    assert values["S1.AI0"] == 65535
    for invalid in ('{"X1":["X1","BOOL"],"X1":["Y2","BOOL"]}',
                    '{"X1":["CH","BOOL"]}', '{"AI1":{"symbol":"CH","type":"UINT","gain":0}}'):
        spec.write_text(invalid)
        with pytest.raises(ValueError):
            points.load_map(tmp_path)


def test_source_catalog_is_limited_to_declared_blocks():
    blocks = points.source_lines()
    assert set(blocks) == {"FB_BESS_JOINT_PQ", "FB_BESS_JOINT_SAFETY"}
    assert all(lines[-1]=="END_FUNCTION_BLOCK" for lines in blocks.values())
    assert all(field.split(".")[0] in blocks for field in points.ST)


def _symbols(directory, *records):
    """Synthetic operands for the observer only, unrelated to physical I/O."""
    directory.mkdir(exist_ok=True, parents=True)
    (directory/"VarNameAndAddr.csv").write_text(
        "\n".join(f"{name}\t{address:#x}\t-\t{bits}" for name, address, bits in records), encoding="utf16")


def test_module_fields_and_raw_channels_preserve_operands(tmp_path):
    from demo.discovery import discover
    _symbols(tmp_path, ("S2.DI5", 1, 1), ("AO1", 40, 16), ("s3.ai2", 3, 32), ("Y7", 8, 1),
             ("_GL20_ExtSlt", 5, 16384), ("_GL20_ExtSlt[1].MountedModule", 62, 32),
             ("_ExtCard[0].ConfigModule", 77, 16), ("_ExtCard[0].Error", 80, 1),
             ("_GL20_ExtSlt[1].bDisableSlot", 41, 1), ("_ExtSlt[1].LogicVersion", 91, 32),
             ("_GL20_ExtSlt[1].SWVersion", 19, 16), ("_ExtCardInfo", 54, 512), ("X2", 55, 16),
             ("AO4", 17, 1), ("X8", 20, 1), ("DO0_extra", 13, 1))
    mapping, info = discover(tmp_path)
    assert len(mapping) == 9 and len(info["notes"]) == 3
    assert mapping["S3.AI2"] == (3, 32, "DWORD")
    assert mapping["AO1"] == (40, 16, "WORD")
    assert mapping["_GL20_ExtSlt[1].MountedModule"] == (62, 32, "DINT")
    assert info["metadata"]["_ExtCard[0].Error"]["slot"] == "扩展卡 [0]"
    assert set(info["mapped"]) == set(mapping)
    values = points.read_points(Reply([b"\0", b"\xff\xff", bytes(4), b"\1", struct.pack("<i", -1),
                                     struct.pack("<h", 11), b"\0", b"\1", bytes(4)]),
                                mapping, time.monotonic()+1)
    assert values["Y7"] and values["AO1"] == 65535 and values["X2"] is None
    assert values["_GL20_ExtSlt[1].MountedModule"] == -1
    assert values["_ExtCard[0].Error"] is False


def test_profile_reload_and_mac_isolation(tmp_path, monkeypatch):
    from demo import watch
    from demo.discovery import discover
    monkeypatch.setattr(watch, "WATCH", tmp_path)
    mac = "02:01:02:AB:CD:EF"
    _symbols(tmp_path, ("X0", 91, 1))
    assert watch._profile(mac)[0]["X0"][0] == 91
    device = tmp_path/"devices/020102abcdef"
    _symbols(device, ("X1", 3, 1), ("_GL20_ExtSlt", 6, 16384))
    for other in (None, "02:01:02:00:00:00", "00:00:00:00:00:00", "../../escape"):
        assert not discover(tmp_path, other)[0]
    first, info = watch._profile(mac)
    assert list(first) == ["X1"] and len(info["notes"]) == 1
    _symbols(device, ("Y0", 42, 1))
    second, updated = watch._profile(mac)
    assert list(second) == ["Y0"] and updated["revision"] != info["revision"]
    (device/"points.json").write_text('{"X1":["Missing","BOOL"]}')
    assert watch._profile(mac)[0] == {} and watch._profile(mac)[1]["revision"] == "invalid"
    (device/"points.json").write_text('{}')
    assert not watch._profile(mac)[0]


def test_gvt_type_check_and_allowlist(tmp_path, monkeypatch):
    import hashlib
    from tools import inspect_vendor_variables
    from tests.tools.test_vendor_variables import PREAMBLE, fixture
    from demo.discovery import discover
    monkeypatch.setattr(inspect_vendor_variables, "PREAMBLE_SHA256", hashlib.sha256(PREAMBLE).hexdigest())
    gvt = tmp_path/"variables.gvt"
    gvt.write_bytes(fixture([("AI0", 32, 0x02100010), ("g_Mode", 4, 0x02100040)]))
    _symbols(tmp_path, ("AI0", 0x02100010, 32), ("g_Mode", 0x02100040, 16))
    mapping, info = discover(tmp_path)
    assert mapping["AI0"][2] == "REAL" and mapping["GV.g_Mode"][2] == "INT"
    assert info["metadata"]["GV.g_Mode"]["category"] == "全局变量"
    config = tmp_path/"points.json"
    config.write_text('{"GV.g_Mode":["g_Mode","INT"]}')
    assert list(discover(tmp_path)[0]) == ["GV.g_Mode"]
    config.write_text('{"AI0":["AI0","DWORD"]}')
    with pytest.raises(ValueError, match="GVT"):
        discover(tmp_path)
    _symbols(tmp_path, ("AI0", 0x02100030, 32), ("g_Mode", 0x02100040, 16))
    with pytest.raises(ValueError, match="地址表"):
        discover(tmp_path)


def test_usb_only_uses_current_profile(tmp_path, monkeypatch):
    """Inspect the actual request bytes through a fake Windows serial port."""
    from demo import watch
    from io import BytesIO
    monkeypatch.setattr(watch, "WATCH", tmp_path)
    _symbols(tmp_path/"devices/020102030405", ("X1", 3, 1))
    _symbols(tmp_path/"devices/020102030406", ("Y1", 99, 1))
    mac = 5

    def fixed(channel, key, *args, **kw):
        if key == "ethernet-status":
            return {"bytes": bytes([2, 1, 2, 3, 4, mac])+bytes(12)}
        return {"words": [0]*12} if key == "bess-output-mailbox" else 0

    monkeypatch.setattr(watch.adapter, "_read", fixed)
    monkeypatch.setattr(watch.cpu, "parse_read_response", lambda *a, **k: {"ok":True, "raw_value":1})
    class Port:
        reads = []

        def write(self, frame):
            if len(frame) == 22:
                assert frame[3] == 3 and frame[8] == 1
                self.reads.append(int.from_bytes(frame[14:18], "little"))
                self.stream = BytesIO(b"\x17\0"+frame[2:8]+b"\x02"+frame[9:]+b"\x01")
            else:
                watch.cpu.parse_read_request(frame, profile=watch.cpu.VENDOR_GCM_STATE)
                self.stream = BytesIO(b"\x0e\0"+bytes(12))
            return len(frame)

        def read(self, size):
            return self.stream.read(size)

    device = watch.CDC()
    device.port = Port()
    for mac, label in ((5, "X1"), (6, "Y1"), (7, None)):
        current = watch.inspect_io(device, time.monotonic()+1, [0]*32, [0]*172)
        assert list(current["profile"]["mapped"]) == ([label] if label else [])
        if label:
            assert current["terminals"][label] is True
    assert device.port.reads == [3, 99]
    with pytest.raises(ValueError):
        device._read_reply(points.request((99, 1, "BOOL"), 9), maximum=23, deadline=time.monotonic()+1)
