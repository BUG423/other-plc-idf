"""Indexed MatIEC traces use actual scalar accesses, without any device I/O."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import re
import subprocess

import pytest

from plc_idf.backends import dynamic_trace, open_linux
from plc_idf.backends.open_linux import OpenLinuxBackend, OpenLinuxError, _digest
from plc_idf.backends.scan_trace import sites_for, validate_trace
from plc_idf.tests.test_scan_trace import CONFIG, _release


_SOURCE = """(* Host-only 20 ms scan. Non-retained inputs select one of two rows.
Unitless SUM_OUT records both temporary writes before the selected cell
is erased. SKIP disables the one conditional read. Initial values are zero. *)
PROGRAM MAIN
VAR
    ROW_ID: INT := -1;
    SKIP, FLAG: BOOL := FALSE;
    GRID: ARRAY[-1..0,5..6] OF INT;
    BITS: ARRAY[-1..0] OF BOOL;
    COL, SUM_OUT: INT := 0;
END_VAR
SUM_OUT := 0;
FOR COL := 5 TO 6 DO
    GRID[ROW_ID, COL] := COL + 10;
    SUM_OUT := SUM_OUT + GRID[ROW_ID, COL];
    GRID[ROW_ID, COL] := 0;
END_FOR;
BITS[ROW_ID] := TRUE;
FLAG := NOT SKIP AND BITS[ROW_ID];
COL := 5;
""" + CONFIG
_SIGNALS = {"inputs": {"ROW_ID": "INT", "SKIP": "BOOL"}, "outputs": {"SUM_OUT": "INT", "FLAG": "BOOL"}}


def test_static_and_computed_sites_keep_statement_spans_and_instance_binding():
    types = {f"WRAP.A[{i},{j}].X": "INT" for i in range(-1, 1) for j in range(2)}
    types["WRAP.Y"] = "INT"
    source = """FUNCTION_BLOCK Child VAR I, Y: INT; END_VAR
 A[-1, I].X := 2; Y := MAX(3, A[0, I].X);
 Y := A[0,I].X + A[0,I].X;
 Y := A[0,Custom(I)].X;
END_FUNCTION_BLOCK"""
    args = source, types, {"CHILD": [("WRAP", "instance.WRAP")]}
    # Without the version marker the old bundle retains its original plan.
    assert [s["target"] for s in sites_for(*args)[0]] == ["WRAP.Y"] * 3
    sites, offsets = sites_for(*args, dynamic=True)
    assert [s["kind"] for s in sites] == ["assign", "assign", "read", "assign", "assign"]
    assert sites[0]["target"] == "WRAP.A[-1, I].X"
    assert sites[0]["types"] == {"WRAP.A[-1,0].X": "INT", "WRAP.A[-1,1].X": "INT"}
    read = sites[2]
    assert read["target"] == "WRAP.A[0, I].X" and read["statement"] == sites[1]["site"]
    assert source.splitlines()[read["line"] - 1][read["column"] - 1:].startswith("A[0, I].X")
    assert offsets[1][1] == [(2, "instance.WRAP"), (3, "instance.WRAP")]


def test_real_grid_writes_reads_short_circuit_and_repeated_overwrites(real_toolchain, tmp_path):
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    frames = [{"ROW_ID": -1, "SKIP": False}, {"ROW_ID": 0, "SKIP": True}]
    plain, baseline = _release(backend, tmp_path, _SOURCE, _SIGNALS, trace=False)
    built, release = _release(backend, tmp_path, _SOURCE, _SIGNALS)
    assert built["source_sha256"] == plain["source_sha256"]
    assert built["program_hash"] != plain["program_hash"]
    original, observed = backend.replay(baseline, frames), backend.replay(release, frames)
    assert original["ok"] and observed["ok"]
    for before, after, frame in zip(original["samples"], observed["samples"], frames, strict=True):
        assert before["values"] == after["values"] and before["watch"] == after["watch"]
        assert after["values"]["SUM_OUT"] == 31 and after["watch"]["COL"] == 5
        assert after["trace_dropped"] == 0
        row = frame["ROW_ID"]
        expected = []
        for col in (5, 6):
            key = f"GRID[{row},{col}]"
            assert after["watch"][key] == 0
            expected += [("assign", {key: 10 + col}), ("read", {key: 10 + col}), ("assign", {key: 0})]
        expected.append(("assign", {f"BITS[{row}]": True}))
        if not frame["SKIP"]:
            expected.append(("read", {f"BITS[{row}]": True}))
        assert [(e["kind"], e["values"]) for e in after["trace"] if "[" in e["target"]] == expected

    sites = built["trace_sites"]
    for field, replacement in (("target", "GRID[1,6]"), ("kind", "assign"),
                               ("values", {"GRID[0,5]": 15}), ("values", {"GRID[-1,5]": True})):
        tampered = deepcopy(observed["samples"][0])
        next(e for e in tampered["trace"] if e["kind"] == "read")[field] = replacement
        with pytest.raises(ValueError):
            validate_trace(tampered, sites)
    manifest = Path(built["manifest_path"])
    metadata = json.loads(manifest.read_text())
    assert metadata["runtime"].pop("trace_layout") == 2
    metadata.pop("build_hash")
    metadata["build_hash"] = _digest(metadata)
    manifest.write_text(json.dumps(metadata))
    with pytest.raises(OpenLinuxError, match="trace layout"):
        backend.deploy(manifest)


def test_real_time_and_large_array_leaves_omitted_from_scan_end(real_toolchain, tmp_path):
    source = """(* 20 ms. Non-retained zeroed array holds durations in milliseconds.
       Two independent instances write at the first and last legal index. *)
FUNCTION_BLOCK CHILD
VAR_INPUT IDX: INT; END_VAR
VAR_OUTPUT MATCHED: BOOL; END_VAR
VAR DELAYS: ARRAY[1..2] OF TIME; END_VAR
DELAYS[IDX] := T#125ms;
MATCHED := DELAYS[IDX] = T#125ms;
END_FUNCTION_BLOCK
PROGRAM MAIN
VAR
    OK : BOOL;
    FIRST, SECOND: CHILD;
    HISTORY: ARRAY[1..200] OF TIME;
    LAST: INT := 200;
    STORED: TIME;
END_VAR
FIRST(IDX := 1); SECOND(IDX := 2);
HISTORY[LAST] := T#300ms;
STORED := HISTORY[LAST];
OK := FIRST.MATCHED AND SECOND.MATCHED AND (STORED = T#300ms);
""" + CONFIG
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    built, release = _release(backend, tmp_path, source, {"outputs": {"OK": "BOOL"}})
    replay = backend.replay(release, [{}])
    assert replay["ok"] and built["watch_omitted"] > 0
    sample, = replay["samples"]
    assert sample["values"]["OK"] is True and "HISTORY[200]" not in sample["watch"]
    assert [(e["kind"], e["values"]) for e in sample["trace"] if "[" in e["target"]] == [
        ("assign", {"FIRST.DELAYS[1]": 125}), ("read", {"FIRST.DELAYS[1]": 125}),
        ("assign", {"SECOND.DELAYS[2]": 125}), ("read", {"SECOND.DELAYS[2]": 125}),
        ("assign", {"HISTORY[200]": 300}), ("read", {"HISTORY[200]": 300})]


def test_compiled_accessor_force_and_index_evaluation_count(real_toolchain, tmp_path):
    # A tiny native probe allows a deliberately side-effecting index without
    # invoking undefined ST indexing or enabling a device-side force mode.
    # The pinned setter evaluates name once for flags, then again for the
    # lvalue only if unforced. Verify that exact count against its own macro.
    declaration = r"""
#include <stddef.h>
#include "iec_types_all.h"
#include "accessor.h"
__DECLARE_ARRAY_TYPE(CELLS,INT,__DIM(2))
typedef struct { __IEC_CELLS_t A; __IEC_INT_t Y; } POU;
static POU instance;
static unsigned evaluations, events;
static double last;
static const void *actual;
static int next(void) { return evaluations++; }
void plcidf_trace(unsigned site) { (void)site; }
void plcidf_trace_indexed(unsigned site, const void *address, double value) {
    ++events; actual = address; last = value;
}
"""
    original = "  __SET_VAR(data__->,A.value.table[next()],,23);\n"
    read = "  __SET_VAR(data__->,Y,,__GET_VAR(data__->A.value.table[next()],));\n"
    marked = ("static void tapped(POU *data__) {\n" + original + "  marker1\n" +
              read + "  marker2\n}\n")
    sites = [{"site": 1, "kind": "assign", "dynamic": True, "types": {"A[1]": "INT"}},
             {"site": 2, "kind": "assign", "types": {"Y": "INT"}},
             {"site": 3, "kind": "read", "dynamic": True, "types": {"A[0]": "INT"}}]
    taps = dynamic_trace.add_taps(
        marked, re.compile(r"^( *)marker(\d)\n", re.M),
        [(0, [(1, "instance")]), (0, [(2, "instance"), (3, "instance")])],
        sites, real_toolchain / "lib")
    baseline = "static void normal(POU *data__) {\n" + original + "}\n"
    checks = r"""
int main(void) {
    instance.Y.flags = __IEC_FORCE_FLAG;
    normal(&instance);
    unsigned count = evaluations;
    if (count != 2 || instance.A.value.table[1].value != 23) return 1;
    evaluations = 0;
    instance.A.value.table[1].value = 0;
    tapped(&instance);
    if (evaluations != count || events != 1 || last != 23 ||
        actual != &instance.A.value.table[1].value) return 2;
    instance.A.value.table[0].flags = __IEC_FORCE_FLAG;
    evaluations = 0;
    normal(&instance);
    count = evaluations;
    evaluations = events = 0;
    tapped(&instance);
    if (count != 1 || evaluations != count || events != 0) return 3;
    instance.Y.flags = 0;
    evaluations = 0;
    tapped(&instance);
    if (evaluations != 2 || events != 1 || last != 23 ||
        actual != &instance.A.value.table[1].value || instance.Y.value != 23) return 4;
    return 0;
}
"""
    source, executable = tmp_path / "probe.c", tmp_path / "probe"
    source.write_text(declaration + baseline + taps + checks)
    subprocess.run([open_linux._cc(), "-std=c11", "-O2", "-I", str(real_toolchain / "lib/C"),
                    str(source), "-o", str(executable)], check=True, timeout=30)
    subprocess.run([str(executable)], check=True, timeout=5)


def test_unknown_accessor_or_modified_statement_fails_before_native_build(tmp_path):
    library = tmp_path / "C"
    library.mkdir()
    accessor = library / "accessor.h"
    accessor.write_text("/* missing force guard */")
    args = ("  modified();\n  marker1\n", re.compile(r"^( *)marker(\d)\n", re.M),
            [(0, [(1, "instance")])], [{"kind": "assign", "dynamic": True}], tmp_path)
    with pytest.raises(ValueError, match="accessor"):
        dynamic_trace.add_taps(*args)
    accessor.write_text(dynamic_trace._SET + dynamic_trace._GET)
    with pytest.raises(ValueError, match="assignment"):
        dynamic_trace.add_taps(*args)


def test_real_read_modify_write_and_legacy_plan_verification(real_toolchain, tmp_path, monkeypatch):
    source = """(* 20 ms, local unitless counter per lane. Initial value 0.
         Each scan increments the selected lane and returns its new value. *)
PROGRAM MAIN
VAR
    LANE: INT := 1;
    COUNTS: ARRAY[1..2] OF INT;
    OUT_N: INT := 0;
END_VAR
COUNTS[LANE] := COUNTS[LANE] + 1;
OUT_N := COUNTS[LANE];
""" + CONFIG
    signals = {"inputs": {"LANE": "INT"}, "outputs": {"OUT_N": "INT"}}
    frames = [{"LANE": lane} for lane in (1, 2, 1)]
    backend = OpenLinuxBackend(real_toolchain, tmp_path / "state")
    # Build with the old marker, planner and callback ABI. Restore the current
    # verifier before reading the old release. No package hashes are bypassed.
    observe, instrument = open_linux._observation, open_linux.instrument
    with monkeypatch.context() as patch:
        patch.setattr(open_linux, "_observation", lambda *a, **kw: observe(*a, dynamic=False))
        patch.setattr(open_linux, "instrument", lambda *a, **kw: instrument(*a))
        legacy, old_path = _release(backend, tmp_path, source, signals)
    assert "trace_layout" not in legacy
    old = backend.replay(old_path, frames)
    assert old["ok"] and [e["target"] for e in old["samples"][0]["trace"]] == ["OUT_N"]
    built, new_path = _release(backend, tmp_path, source, signals)
    observed = backend.replay(new_path, frames)
    assert observed["ok"] and built["trace_layout"] == 2
    for before, after, frame, count in zip(old["samples"], observed["samples"], frames, (1, 1, 2), strict=True):
        assert before["values"] == after["values"] and before["watch"] == after["watch"]
        element = f"COUNTS[{frame['LANE']}]"
        assert [(e["kind"], e["values"]) for e in after["trace"]] == [
            ("read", {element: count - 1}), ("assign", {element: count}),
            ("read", {element: count}), ("assign", {"OUT_N": count})]
