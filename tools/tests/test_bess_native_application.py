"""Offline stateful BESS adapter behavior and fixed ELF binding checks.

The host test executes actual MatIEC-generated C and the exact native adapter,
using stubbed D storage and observed runtime-call shapes. It is not ARM/device
execution. All private state is deliberately placed at a misaligned address.
"""
from __future__ import annotations

import ctypes
import importlib.util
import math
import os
from pathlib import Path
import random
import struct
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
spec = importlib.util.spec_from_file_location("bess_native_application", ROOT / "tools/compile_bess_native_application.py")
native = importlib.util.module_from_spec(spec)
spec.loader.exec_module(native)


def test_compact_values_fit_existing_fb_without_matIEC_flags():
    assert native.STATE_BYTES == 113
    assert len(native.STATE_FIELDS) == 33
    assert native.STATE_BYTES < 202
    text = native.render_adapter()
    assert "static FB_BESS" not in text
    assert "const uint8_t first=first_scan()" in text
    assert "record.operand=UINT32_C(0x06201802)" in text
    assert "__builtin_sqrt" in text
    for value in (0, -1, 32768, True, math.nan):
        with pytest.raises(ValueError):
            native.render_adapter(value)


def test_existing_fb_allocation_is_three_source_checked():
    project = ROOT / "plc/easy521/autoshop/BESS_E521_DEV"
    if not (project / "功能块实例.fbi").is_file():
        pytest.skip("private vendor project fixture absent")
    record = native.inspect_allocation(project)
    assert record["st_value"] == 0x021001E0
    assert record["allocated_bytes"] == 202 and record["used_bytes"] == 113
    assert record["new_bss_required"] is False
    assert record["csv_child_count"] >= 50


@pytest.fixture(scope="module")
def host_adapter(tmp_path_factory):
    toolchain = os.environ.get("PLCIDF_TEST_MATIEC_ROOT") or os.environ.get("PLCIDF_OPEN_LINUX_TOOLCHAIN")
    if not toolchain:
        pytest.skip("actual MatIEC C generation requires fixed toolchain env")
    directory = tmp_path_factory.mktemp("bess-native-host")
    source = ROOT / "examples/open_linux/bess_supervisor/mailbox/main.st"
    generated = directory / "generated"
    generated.mkdir()
    subprocess.run([str(Path(toolchain) / "bin/iec2c"), "-I", str(Path(toolchain) / "lib"),
                    "-T", str(generated), str(source)], check=True, capture_output=True, timeout=30)
    (directory / "adapter.c").write_text(native.render_adapter())
    (directory / "mailbox_io.c").write_bytes((ROOT / "tools/bess_native_mailbox.c").read_bytes())
    stubs = """#include <stdint.h>
unsigned char state_storage[204];
__asm__(".globl PLCIDF_BESS_STATE\\n.set PLCIDF_BESS_STATE,state_storage+1");
uint32_t first_flag, read_count, hook_count, bad_descriptor;
uint32_t _HC_LD_DEV_MEM_READ_BITS(void *pointer) {
 uint32_t *d=pointer; read_count++;
 if(d[0]!=UINT32_MAX || d[1]!=UINT32_C(0x06201802) || d[2]!=1) bad_descriptor++;
 uint32_t result=first_flag; first_flag=0; return result;
}
uint32_t _HC_INTERRUPTFCBYST(void) { hook_count++; return 1; }
"""
    stubs += "\n".join(f"uint16_t D{number};" for number in [*range(100,119), *range(200,212)])
    (directory / "stubs.c").write_text(stubs)
    subprocess.run(["gcc", "-std=c11", "-O2", "-shared", "-fPIC", "-fno-math-errno",
                    "-I", str(Path(toolchain) / "lib/C"), "-I", str(generated), "-I", str(directory),
                    str(directory / "adapter.c"), str(directory / "stubs.c"), "-lm", "-o", str(directory / "native.so")],
                   check=True, capture_output=True, timeout=30)
    library = ctypes.CDLL(str(directory / "native.so"))
    library.MAIN.argtypes, library.MAIN.restype = [], None
    return library


def _pack(sequence, values, flags=5, end=None):
    raw = struct.pack(">IH7fI", sequence, flags, *values, sequence if end is None else end)
    return struct.unpack(">19H", raw)


def _scan(library, words=None, *, first=False):
    if words is not None:
        for number, value in zip(range(100,119), words):
            ctypes.c_uint16.in_dll(library, f"D{number}").value = value
    if first:
        ctypes.c_uint32.in_dll(library, "first_flag").value = 1
    library.MAIN()
    output = [ctypes.c_uint16.in_dll(library, f"D{number}").value for number in range(200,212)]
    raw = struct.pack(">12H", *output)
    begin, consumed, flags, pcmd, qcmd, mode, end = struct.unpack(">IIHffhI", raw)
    assert begin == end and begin > 0
    return {"publish": begin, "consumed": consumed, "flags": flags, "pcmd": pcmd, "qcmd": qcmd, "mode": mode}


def test_native_context_persists_reverse_latch_timeout_and_reset(host_adapter):
    library = host_adapter
    storage = (ctypes.c_uint8 * 204).in_dll(library, "state_storage")
    for i in range(204):
        storage[i] = 0xCC
    low = (0.94, 0.5, 0.2, 0.5, 0.6, 0.0, 0.4)
    output = _scan(library, _pack(1, low), first=True)
    assert output["flags"] == 0 and output["consumed"] == 1
    for index in range(1,11):
        output = _scan(library)
        assert output["mode"] == 1
        assert (output["pcmd"] == 0.0) == (index < 10)
    assert output["pcmd"] == pytest.approx(0.21666667, abs=2e-6)
    # Staging writes and duplicate frame IDs do not change held measurements.
    before = output["qcmd"]
    assert _scan(library, _pack(2, (1.0, -1.2, 0.2, 1.1, 0.6, 0, 0), end=1))["qcmd"] == before
    assert _scan(library, _pack(1, (0.8, 0, 0, 0, 0.6, 0, 0)))["qcmd"] == before
    while output["publish"] < 21:
        output = _scan(library)
    assert output["flags"] == 1 and output["pcmd"] == output["qcmd"] == 0.0
    # Reconnection clears the previous low-voltage/estimator state first.
    reverse = (1.0, -1.2, 0.2, 1.1, 0.6, 0, 0)
    assert _scan(library, _pack(2, reverse))["flags"] == 0
    output = _scan(library)
    assert output["flags"] == 3 and output["mode"] == 3
    assert output["pcmd"] == pytest.approx(-0.16855232923821894, abs=2e-6)
    assert _scan(library, _pack(3, reverse, flags=7))["flags"] == 0
    assert _scan(library)["mode"] == 3
    # Value serialization touches exactly113 bytes within the original202B area.
    assert storage[0] == storage[203] == 0xCC
    assert all(storage[i] == 0xCC for i in range(1 + native.STATE_BYTES, 203))
    assert ctypes.c_uint32.in_dll(library, "read_count").value == ctypes.c_uint32.in_dll(library, "hook_count").value
    assert ctypes.c_uint32.in_dll(library, "bad_descriptor").value == 0


def test_native_host_matches_actual_matIEC_mailbox_over_seeded_frames(host_adapter, tmp_path):
    from plc_idf.backends.open_linux import OpenLinuxBackend
    import json
    toolchain = os.environ.get("PLCIDF_TEST_MATIEC_ROOT") or os.environ["PLCIDF_OPEN_LINUX_TOOLCHAIN"]
    example = ROOT / "examples/open_linux/bess_supervisor/mailbox"
    contract = json.loads((example / "plcidf.json").read_text())
    backend = OpenLinuxBackend(toolchain, tmp_path / "state")
    built = backend.build(example / "main.st", tmp_path / "build", cycle_ms=5, signals=contract["signals"])
    assert built["ok"], built
    release = backend.deploy(built["manifest_path"], execute=True)
    rng = random.Random(0xB35520261201)
    frames, words, sequence = [], [], 0
    current = None
    for index in range(600):
        if index % 4 == 0:
            sequence += 1
            values = (rng.uniform(0.82,1.10), rng.uniform(-1.8,1.8), rng.uniform(-0.8,0.8),
                      rng.uniform(0,1.6), rng.uniform(0,1), rng.uniform(-0.8,0.8), rng.uniform(-0.4,0.4))
            flags = 7 if index % 100 == 0 else 4 if index % 44 == 0 else 5
            current = _pack(sequence, values, flags)
        words.append(current)
        decoded = struct.unpack(">IH7fI", struct.pack(">19H", *current))
        frames.append({"INPUT_SEQ_BEGIN": decoded[0], "INPUT_FLAGS": decoded[1], "INPUT_SEQ_END": decoded[-1],
                       "TIMEOUT_SCANS": 20, **dict(zip(("VPU","PLINE","QLINE","LOADING","SOC","PESS","QESS"), decoded[2:9]))})
    replay = backend.replay(release["manifest_path"], frames)
    assert replay["ok"], replay
    for index, (input_words, sample) in enumerate(zip(words, replay["samples"])):
        got = _scan(host_adapter, input_words, first=index == 0)
        expected = sample["values"]
        assert got["consumed"] == expected["CONSUMED_SEQ"]
        assert got["flags"] == expected["OUTPUT_FLAGS"]
        assert got["mode"] == expected["MODE"]
        assert got["pcmd"] == expected["PCMD"]
        assert got["qcmd"] == expected["QCMD"]
