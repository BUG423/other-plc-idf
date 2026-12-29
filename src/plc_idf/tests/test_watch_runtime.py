"""End-of-scan observations, with real local MatIEC coverage when installed."""
from __future__ import annotations

import json
from pathlib import Path
import re

import pytest

from plc_idf.backends.open_linux import (
    OpenLinuxBackend, OpenLinuxError, SIGNALS_PROFILE, _check_fields, _digest, _json_loads, _validate_sample,
)
from plc_idf.backends.watch import BLOCK_PINS, plan_watch, validate_watch


def test_only_direct_main_scalars_and_known_public_pins():
    header = """
    __DECLARE_FB_TYPE(CUSTOM, __DECLARE_VAR(BOOL,PRIVATE))
    __DECLARE_PROGRAM_TYPE(MAIN,
      __DECLARE_VAR(INT,VALUE)
      __DECLARE_VAR(BOOL,FEEDBACK)
      __DECLARE_VAR(REAL,LEVEL)
      __DECLARE_VAR(STRING,LABEL)
      __DECLARE_FB(CUSTOM,HIDDEN)
      __DECLARE_FB(TON,DELAY)
    )
    __DECLARE_PROGRAM_TYPE(OTHER, __DECLARE_FB(R_TRIG,OTHER_EDGE))
    """
    io = {"inputs": {"Value": "INT"}, "outputs": {"Feedback": "BOOL"}}
    assert _check_fields(header, SIGNALS_PROFILE, io) == {
        "watch_types": {"LEVEL": "REAL", "DELAY.IN": "BOOL", "DELAY.PT": "TIME",
                        "DELAY.Q": "BOOL", "DELAY.ET": "TIME"},
        "watch_omitted": 0,
    }


def test_excess_observations_are_reported_in_whole_blocks():
    members = [("FB", "TON", f"LONG_TIMER_NAME_{i}") for i in range(300)]
    planned = plan_watch(members, {"inputs": {}, "outputs": {}})
    fields = planned["watch_types"]
    assert 0 < len(fields) < 1200
    assert planned["watch_omitted"] == 1200 - len(fields)
    assert all(name.split(".")[0] + ".ET" in fields for name in fields)
    assert len(fields) == 4 * sum(name.endswith(".ET") for name in fields)


def test_pre_watch_bundle_accepted_but_unbound_observations_refused():
    identity = {key: "a" * 64 for key in ("run_id", "program_hash", "build_hash", "binary_sha256", "source_sha256")}
    record = {**identity, "sample_schema": 2, "profile": SIGNALS_PROFILE, "signals": {}}
    row = {**identity, "schema_version": 2, "scan_count": 1, "elapsed_ns": 0,
           "cycle_ns": 20_000_000, "max_observed_lateness_ns": 0,
           "state": "running", "profile": SIGNALS_PROFILE, "values": {}, "values_valid": True}
    assert _validate_sample(row, record) == row
    with pytest.raises(ValueError, match="unbound"):
        _validate_sample({**row, "watch": {"HIDDEN": 1}}, record)


@pytest.mark.parametrize("value", [True, None, "10ms", float("inf"), float("nan"), 10 ** 400])
def test_malformed_time_rejected(value):
    types = {"TIMER.ET": "TIME"}
    with pytest.raises(ValueError, match="TIME"):
        validate_watch({"watch_types": types, "watch": {"TIMER.ET": value}}, types)


def test_watch_fields_cannot_be_duplicated_or_injected():
    with pytest.raises(ValueError, match="duplicate"):
        _json_loads('{"watch":{"ENABLED":true,"ENABLED":false}}')
    # Dotted nested paths are now valid. Empty components are never valid.
    types = {"TIMER..NESTED.Q": "BOOL"}
    with pytest.raises(ValueError, match="watch name"):
        validate_watch({"watch_types": types, "watch": {"TIMER..NESTED.Q": True}}, types)


def test_pin_allowlist_matches_pinned_compiler_headers(real_toolchain):
    header = (real_toolchain / "lib/C/iec_std_FB.h").read_text()
    for kind, fields in BLOCK_PINS.items():
        start = header.index(f"__DECLARE_FB_TYPE({kind},")
        body = header[start:].split("\n)", 1)[0]
        declared = {name: typ for typ, name in re.findall(r"__DECLARE_VAR\((\w+),(\w+)\)", body)}
        assert set(fields.items()).issubset(declared.items())
        assert not {"EN", "ENO"}.intersection(fields)


@pytest.fixture
def backend(real_toolchain, tmp_path):
    return OpenLinuxBackend(real_toolchain, tmp_path / "state")


def test_real_motor_scan_boundary_monitor_and_tamper_detection(backend, repo_root, tmp_path):
    motor = repo_root / "examples/open_linux/motor"
    io = json.loads((motor / "plcidf.json").read_text())["signals"]
    build = backend.build(motor / "main.st", tmp_path / "builds", signals=io)
    assert build["ok"], build
    release = backend.deploy(build["manifest_path"], execute=True)["manifest_path"]
    frames = [{"START": True, "PERMISSIVE": True}, {}, {}, {}, {"STOP": True}]
    replay = backend.replay(release, frames)
    assert replay["ok"], replay
    rows = replay["samples"]
    assert all(row["watch_types"] == build["watch_types"] for row in rows)
    assert all(set(row["values"]) == set(io["inputs"]) | set(io["outputs"]) for row in rows)
    assert [row["watch"]["REQUESTED"] for row in rows] == [True, True, True, True, False]
    assert [row["watch"]["START_EDGE.Q"] for row in rows] == [True, False, False, False, False]
    assert [row["watch"]["STARTUP_DELAY.ET"] for row in rows] == [0, 20, 40, 60, 0]
    assert all(row["watch"]["STARTUP_DELAY.PT"] == 60 for row in rows)
    assert [row["watch"]["STARTUP_DELAY.Q"] for row in rows] == [False, False, False, True, False]
    with pytest.raises(ValueError, match="non-input"):
        backend.replay(release, [{"REQUESTED": True}])

    run = backend.run(release, duration_s=3, sample_interval_ms=20)
    try:
        live = backend.monitor(run["run_id"])
        assert live["ok"] and live["signals"] == io and not live["watch_omitted"]
        assert live["sample"]["watch_types"] == live["watch_types"] == build["watch_types"]
    finally:
        stopped = backend.stop(run["run_id"])
    assert stopped["ok"], stopped
    actual = stopped["sample"]
    for changes in ({"watch_types": {}}, {"watch": {}},
                    {"watch": {**actual["watch"], "REQUESTED": 1}},
                    {"watch": {**actual["watch"], "START_EDGE.M": True}}):
        with Path(stopped["samples_path"]).open("a") as stream:
            stream.write(json.dumps({**actual, **changes}) + "\n")
        invalid = backend.monitor(run["run_id"])
        assert not invalid["ok"] and invalid["status"] == "sample-unverified"

    path = Path(build["manifest_path"])
    manifest = json.loads(path.read_text())
    manifest["runtime"]["watch_types"]["REQUESTED"] = "REAL"
    del manifest["build_hash"]
    manifest["build_hash"] = _digest(manifest)
    path.write_text(json.dumps(manifest))
    with pytest.raises(OpenLinuxError, match="watch metadata"):
        backend.deploy(path)


def test_real_counters_latches_timers_and_nonfinite_local(backend, tmp_path):
    source = tmp_path / "main.st"
    source.write_text("""(* 20 ms local-only test, all flags non-retained.
    request drives the counters and timers, pulse reports a falling edge.
    Both latch inputs are intentionally active to check set/reset priority. *)
PROGRAM MAIN
VAR
    request : BOOL := FALSE;
    pulse : BOOL := FALSE;
    drop_edge : F_TRIG;
    instant : TP;
    delayed : TOF;
    up : CTU;
    down : CTD;
    both : CTUD;
    set_first : SR;
    reset_first : RS;
    huge : REAL := 3.0E38;
    indeterminate : REAL := 0.0;
    elapsed : TIME;
END_VAR
drop_edge(CLK := request);
instant(IN := request, PT := T#40ms);
delayed(IN := request, PT := T#40ms);
up(CU := request, R := FALSE, PV := 2);
down(CD := request, LD := NOT request, PV := 2);
both(CU := request, CD := FALSE, LD := FALSE, R := FALSE, PV := 2);
set_first(S1 := request, R := request);
reset_first(S := request, R1 := request);
elapsed := instant.ET;
indeterminate := huge * huge;
pulse := drop_edge.Q;
END_PROGRAM
CONFIGURATION Config0
RESOURCE Res0 ON PLC
TASK scan (INTERVAL := T#20ms, PRIORITY := 0);
PROGRAM instance0 WITH scan : MAIN;
END_RESOURCE
END_CONFIGURATION
""")
    signals = {"inputs": {"Request": "BOOL"}, "outputs": {"pulse": "BOOL"}}
    build = backend.build(source, tmp_path / "builds", signals=signals)
    assert build["ok"], build
    release = backend.deploy(build["manifest_path"], execute=True)["manifest_path"]
    result = backend.replay(release, [{}, {"Request": True}, {"Request": False}, {}, {"Request": True}])
    assert result["ok"], result
    rows = [sample["watch"] for sample in result["samples"]]
    assert all(row["INDETERMINATE"] is None and "REQUEST" not in row for row in rows)
    assert [row["UP.CV"] for row in rows] == [0, 1, 1, 1, 2]
    assert [row["DOWN.CV"] for row in rows] == [2, 1, 2, 2, 1]
    assert rows[-1]["BOTH.QU"] is True and rows[-1]["BOTH.CV"] == 2
    assert rows[1]["SET_FIRST.Q1"] is True and rows[1]["RESET_FIRST.Q1"] is False
    assert rows[2]["DROP_EDGE.Q"] is True and rows[2]["INSTANT.ET"] == rows[2]["ELAPSED"] == 20
    assert rows[3]["INSTANT.Q"] is False and rows[3]["DELAYED.Q"] is True
