"""Typed leaves and real statement ordering on the local MatIEC host only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend, OpenLinuxError, _digest
from plc_idf.backends.scan_trace import sites_for, validate_trace
from plc_idf.backends.watch import validate_watch
from plc_idf.backends.watch_layout import layout


CONFIG = """
END_PROGRAM
CONFIGURATION Config0
RESOURCE Res0 ON PLC
    TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
    PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
"""
COMPOSITES = """(* Local 20 ms fixture. GO is false initially. MOTOR pulses for
one scan on the rising edge. All arithmetic is unitless, non-retained. *)
TYPE
  VEC : ARRAY[-1..1] OF INT;
  ITEM : STRUCT
    ACTIVE: BOOL;
    N: DINT;
    V: VEC;
  END_STRUCT;
  ROW : ARRAY[1..2] OF ITEM;
END_TYPE

FUNCTION_BLOCK CHILD
VAR_INPUT Trigger: BOOL; END_VAR
VAR_OUTPUT ANS: BOOL; END_VAR
VAR EDGE: R_TRIG; END_VAR
EDGE(CLK := Trigger);
ANS := EDGE.Q;
END_FUNCTION_BLOCK
FUNCTION_BLOCK WRAPPER
VAR_INPUT OK: BOOL; END_VAR
VAR_OUTPUT OUT_OK: BOOL; END_VAR
VAR EMBED: CHILD; END_VAR
EMBED(Trigger:=OK);
OUT_OK:=EMBED.ANS;
END_FUNCTION_BLOCK

PROGRAM MAIN
VAR
    SENSOR: ITEM;
    TABLE1: ROW;
    DATA: VEC;
    DYN: ARRAY[1..3] OF INT;
    GRID: ARRAY[-1..0,5..6] OF REAL;
    WRAP, SECOND: WRAPPER;
    GO: BOOL := FALSE;
    MOTOR: BOOL := FALSE;
    SMALL: SINT := -1;
    FLAGS: WORD := 16#FFFF;
    SCALE: LREAL := 3.25;
END_VAR
DATA[-1] := 10;
SENSOR.V[0] := DATA[-1];
SENSOR.ACTIVE := GO;
TABLE1[1].N := 8;
GRID[0,5] := 1.0;
DYN[3] := 12;
WRAP(OK:=GO); SECOND(OK:=NOT GO);
MOTOR := WRAP.OUT_OK;
""" + CONFIG


@pytest.fixture
def backend(real_toolchain, tmp_path):
    return OpenLinuxBackend(real_toolchain, tmp_path / "state")


def _release(backend, tmp_path, source, signals, *, trace=True):
    path = tmp_path / "main.st"
    path.write_text(source)
    built = backend.build(path, tmp_path / "builds", signals=signals, trace=trace)
    assert built["ok"], built.get("diagnostics", "")[-1500:]
    assert path.read_text() == source
    assert (Path(built["build_dir"]) / "source.st").read_text() == source
    deployed = backend.deploy(built["manifest_path"], execute=True)
    return built, deployed["manifest_path"]


def test_array_layout_rejects_unproven_bounds_and_limits_work():
    header = """__DECLARE_ARRAY_TYPE(__ARRAY_OF_INT_5000,INT,__DIM(5000))
__DECLARE_PROGRAM_TYPE(MAIN,
  __DECLARE_ARRAY_VAR(__ARRAY_OF_INT_5000,V)
)
"""
    text = "PROGRAM MAIN VAR V : ARRAY[1..5000] OF INT; END_VAR END_PROGRAM"
    watch, addresses, _ = layout(header, text, {})
    assert watch["watch_limited"] is True and watch["watch_omitted"] > 0
    assert addresses["V[1]"] == "RES0__INSTANCE0.V.value.table[0].value"
    assert "V[5000]" not in watch["watch_types"]
    for broken in (text.replace("1..5000", "1..10"), "(* " + text + " *)"):
        watch, addresses, _ = layout(header, broken, {})
        assert not addresses and watch["watch_limited"]


def test_static_sites_ignore_comments_strings_and_dynamic_indices():
    source = """PROGRAM MAIN VAR X : INT; END_VAR
(* X := 0; *) MSG := '; X := 2;';
A[i] := 2; X := 3; X := X + 1; // X := 5;
END_PROGRAM"""
    sites, _ = sites_for(source, {"X": "INT", "A[0]": "INT"}, {"MAIN": [("", "RES0__INSTANCE0")]})
    assert [(s["line"], s["column"]) for s in sites] == [(3, 12), (3, 20)]
    with pytest.raises(ValueError, match="no traceable"):
        sites_for(source, {}, {"MAIN": [("", "RES0__INSTANCE0")]})


@pytest.mark.parametrize("kind,value", [
    ("SINT", -129), ("USINT", 256), ("BYTE", True), ("WORD", -1),
    ("DWORD", 2 ** 32), ("LREAL", float("inf")),
])
def test_extended_types_reject_corrupted_values(kind, value):
    fields = {"A[1].B": kind}
    with pytest.raises(ValueError):
        validate_watch({"watch_types": fields, "watch": {"A[1].B": value}}, fields)


def test_real_struct_array_and_instance_bound_nested_events(backend, tmp_path):
    signals = {"inputs": {"GO": "BOOL"}, "outputs": {"MOTOR": "BOOL"}}
    frames = [{"GO": True}, {}, {"GO": False}]
    plain, release = _release(backend, tmp_path, COMPOSITES, signals, trace=False)
    baseline = backend.replay(release, frames)
    assert baseline["ok"] and "trace" not in baseline["samples"][0]
    built, traced = _release(backend, tmp_path, COMPOSITES, signals)
    assert built["source_sha256"] == plain["source_sha256"]
    assert built["program_hash"] != plain["program_hash"]
    replay = backend.replay(traced, frames)
    assert replay["ok"], replay
    for original, observed in zip(baseline["samples"], replay["samples"], strict=True):
        assert original["values"] == observed["values"]
        assert original["watch"] == observed["watch"]
    row = replay["samples"][0]
    values = row["watch"]
    assert values["SENSOR.V[0]"] == values["DATA[-1]"] == 10
    assert values["SENSOR.ACTIVE"] is True and values["TABLE1[1].N"] == 8
    assert values["GRID[-1,5]"] == 0 and values["GRID[0,5]"] == 1
    assert "GRID[0,0]" not in values and values["DYN[3]"] == 12
    assert values["SMALL"] == -1 and values["FLAGS"] == 65535 and values["SCALE"] == 3.25
    assert values["WRAP.EMBED.EDGE.Q"] is True and values["SECOND.EMBED.EDGE.Q"] is False
    assert row["watch_types"]["TABLE1[1].N"] == "DINT"
    events = row["trace"]
    assert not row["trace_dropped"]
    assert [e["target"] for e in events[-11:]] == [
        "WRAP.EMBED.EDGE", "WRAP.EMBED.ANS", "WRAP.EMBED", "WRAP.OUT_OK", "WRAP",
        "SECOND.EMBED.EDGE", "SECOND.EMBED.ANS", "SECOND.EMBED", "SECOND.OUT_OK", "SECOND", "MOTOR"]
    assert events[-10]["values"] == {"WRAP.EMBED.ANS": True}
    assert events[-5]["values"] == {"SECOND.EMBED.ANS": False}
    with pytest.raises(ValueError, match="non-input"):
        backend.replay(traced, [{"SENSOR.V[0]": 1}])


def test_real_overwrites_branch_order_and_scan_reset(backend, tmp_path):
    source = """(* 20 ms. A zero-initialized local counter is overwritten each scan.
GO selects the only conditional increment. OUT_N is its final value. *)
PROGRAM MAIN
VAR
    GO : BOOL := FALSE;
    N, OUT_N : INT := 0;
END_VAR
N := 1; N := 2;
IF GO THEN
    N := N + 3;
END_IF;
OUT_N := N;
""" + CONFIG
    signals = {"inputs": {"Go": "BOOL"}, "outputs": {"out_n": "INT"}}
    built, release = _release(backend, tmp_path, source, signals)
    replay = backend.replay(release, [{"GO": True}, {"GO": False}])
    assert replay["ok"], replay
    first, second = replay["samples"]
    assert [e["values"] for e in first["trace"]] == [{"N": 1}, {"N": 2}, {"N": 5}, {"OUT_N": 5}]
    assert [e["values"] for e in second["trace"]] == [{"N": 1}, {"N": 2}, {"OUT_N": 2}]
    assert [(e["line"], e["column"]) for e in first["trace"][:2]] == [(8, 1), (8, 9)]
    assert second["values"]["out_n"] == 2
    run = backend.run(release, duration_s=3, sample_interval_ms=20)
    try:
        live = backend.monitor(run["run_id"])
        assert live["ok"] and live["trace_sites"] == built["trace_sites"]
        assert live["sample"]["trace"] == second["trace"]
    finally:
        backend.stop(run["run_id"])
    # An altered statement plan cannot be accepted merely by rehashing it.
    path = Path(built["manifest_path"])
    manifest = json.loads(path.read_text())
    manifest["runtime"]["trace_sites"][0]["line"] += 1
    del manifest["build_hash"]
    manifest["build_hash"] = _digest(manifest)
    path.write_text(json.dumps(manifest))
    with pytest.raises(OpenLinuxError, match="watch metadata"):
        backend.deploy(path)


def test_real_loop_truncates_events_without_truncating_execution(backend, tmp_path):
    source = """(* 20 ms. Each scan increments unitless N from 0 to 80. *)
PROGRAM MAIN
VAR N : INT := 0; END_VAR
N := 0;
WHILE N < 80 DO
    N := N + 1;
END_WHILE;
""" + CONFIG
    built, release = _release(backend, tmp_path, source, {"outputs": {"N": "INT"}})
    replay = backend.replay(release, [{}, {}])
    assert replay["ok"], replay
    for sample in replay["samples"]:
        assert sample["values"]["N"] == 80
        assert 0 < len(sample["trace"]) <= 32
        assert len(sample["trace"]) + sample["trace_dropped"] == 81
        assert [e["values"]["N"] for e in sample["trace"]] == list(range(len(sample["trace"])))
    sample["trace"][0]["line"] += 1
    with pytest.raises(ValueError, match="identity"):
        validate_trace(sample, built["trace_sites"])
    with pytest.raises(ValueError, match="unbound"):
        validate_trace(sample, None)
