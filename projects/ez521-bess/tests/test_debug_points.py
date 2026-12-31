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
