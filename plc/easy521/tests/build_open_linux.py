#!/usr/bin/env python3
"""Generate a Linux ST replay project from the actual Easy521 FB body/table.

The source body is inserted unchanged. This adapter gives MatIEC standard IEC
declarations and a 5 ms memory-only task; it does not implement an Easy521 ABI,
Modbus instruction, physical I/O, retention, or application download package.
All fields start at their CSV defaults and are non-retained. No device access.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
from pathlib import Path

TARGET = Path(__file__).resolve().parents[1]
ROOT = TARGET.parents[1]
DESTINATION = ROOT / "examples/open_linux/bess_supervisor"
INPUTS = {"ENABLE": "BOOL", "RESET": "BOOL", "INPUT_VALID": "BOOL",
          **{name: "REAL" for name in ("VPU", "PLINE", "QLINE", "LOADING", "SOC", "PESS", "QESS")}}
OUTPUTS = {**{name: "REAL" for name in ("PCMD", "QCMD", "SENS_VP", "SENS_VQ", "COUPLING_P", "COUPLING_Q", "CONFIDENCE")},
           "MODE": "INT", "READY": "BOOL"}
INPUT_BINDINGS = {"xEnable": "ENABLE", "xReset": "RESET", "xInputValid": "INPUT_VALID",
                  "rVpu": "VPU", "rPline": "PLINE", "rQline": "QLINE", "rLoading": "LOADING",
                  "rSOC": "SOC", "rPess": "PESS", "rQess": "QESS"}
OUTPUT_BINDINGS = {"rPcmd": "PCMD", "rQcmd": "QCMD", "iMode": "MODE", "rSensVP": "SENS_VP",
                   "rSensVQ": "SENS_VQ", "rInfluenceP": "COUPLING_P", "rInfluenceQ": "COUPLING_Q",
                   "rConfidence": "CONFIDENCE", "xReady": "READY"}
STATE_FIELDS = ("xLow", "iRecoverCount", "iDirection", "iUvCount", "xQLatched", "rAnchorV",
                "rAnchorPline", "rAnchorQline", "rAnchorPess", "rAnchorQess", "iEstimatorCount",
                "rSVP", "rSVQ", "rKP", "rKQ", "rCVP", "rCVQ", "rCKP", "rCKQ", "xInitialized")


def render_source(*, expose_state=False):
    """Return complete ST from CSV declarations and the unchanged FB body.

    expose_state adds read-only diagnostic fields to MAIN for host differential
    replay. It changes no FB statements. Errors in CSV/types raise ValueError.
    No file is written by this function; no network or PLC side effects exist.
    """
    rows = list(csv.DictReader((TARGET / "FB_BESS_AdaptiveSupervisor_Easy521_variables.csv").open(encoding="utf-8")))
    groups = {"Input": "VAR_INPUT", "Output": "VAR_OUTPUT", "Local": "VAR"}
    sections = ["FUNCTION_BLOCK FB_BESS_AdaptiveSupervisor_Easy521"]
    for scope, declaration in groups.items():
        sections.append(declaration)
        for row in rows:
            if row["scope"] == scope:
                if row["data_type"] not in {"BOOL", "INT", "DINT", "REAL"} or row["power_failure_retain"] != "No":
                    raise ValueError("unsupported or retained FB field: " + row["name"])
                sections.append(f'    {row["name"]} : {row["data_type"]} := {row["initial_value"]};')
        sections.append("END_VAR")
    sections += [(TARGET / "FB_BESS_AdaptiveSupervisor_Easy521_body.st").read_text(), "END_FUNCTION_BLOCK", "", "PROGRAM MAIN", "VAR"]
    for name, kind in {**INPUTS, **OUTPUTS}.items():
        initial = "FALSE" if kind == "BOOL" else "0" if kind == "INT" else "0.0"
        sections.append(f"    {name} : {kind} := {initial};")
    if expose_state:
        sections += [f"    STATE_{index:02d} : REAL := 0.0;" for index in range(20)]
    sections += ["    fbBESS : FB_BESS_AdaptiveSupervisor_Easy521;", "END_VAR", "fbBESS("]
    sections.append(",\n".join(f"    {field} := {name}" for field, name in INPUT_BINDINGS.items()))
    sections.append(");")
    sections += [f"{name} := fbBESS.{field};" for field, name in OUTPUT_BINDINGS.items()]
    if expose_state:
        types = {row["name"]: row["data_type"] for row in rows}
        for index, field in enumerate(STATE_FIELDS):
            expression = f"fbBESS.{field}"
            if types[field] != "REAL":
                expression = f"{types[field]}_TO_REAL({expression})"
            sections.append(f"STATE_{index:02d} := {expression};")
    sections += ["END_PROGRAM", "", "CONFIGURATION Config0", "RESOURCE Res0 ON PLC",
                 "    TASK scan (INTERVAL := T#5ms, PRIORITY := 0);",
                 "    PROGRAM instance0 WITH scan : MAIN;", "END_RESOURCE", "END_CONFIGURATION", ""]
    return "\n".join(sections)


def manifest():
    """Return the existing PLC-IDF open-linux project contract, with pu signals."""
    return {"schema_version": 2, "name": "bess_supervisor", "profile_id": "open-linux",
            "compile_target": {"dialect": "MatIEC IEC ST subset", "compiler_backend": "matiec-gcc"},
            "source": "main.st", "toolchain": {"matiec_commit": "3a41303bcb4e50403417bc39c63f88981d7d961e"},
            "task": {"program": "MAIN", "configuration": "Config0", "resource": "Res0", "name": "scan", "instance": "instance0", "cycle_ms": 5},
            "io": {"provider": "memory-only", "bindings": {}}, "observables": OUTPUTS,
            "signals": {"inputs": INPUTS, "outputs": OUTPUTS}}


def _approx(value):
    return {"approx": value, "abs_tol": 0.000002}


def scenarios():
    """Return independent directed requirements; every scenario has fresh state."""
    base = {"ENABLE": True, "RESET": False, "INPUT_VALID": True, "VPU": 1.0,
            "PLINE": 0.5, "QLINE": 0.2, "LOADING": 0.5, "SOC": 0.6, "PESS": 0.0, "QESS": 0.0}
    cases = []
    for name, updates, expect in (
        ("normal", {}, {"MODE": 0, "PCMD": _approx(0.0), "QCMD": _approx(0.0), "READY": True}),
        ("low_voltage", {"VPU": 0.94}, {"MODE": 1, "PCMD": _approx(0.0), "QCMD": _approx(0.3)}),
        ("forward_overload", {"PLINE": 1.2, "LOADING": 1.1}, {"MODE": 2, "PCMD": _approx(0.16855232923821894)}),
        ("reverse_overload", {"PLINE": -1.2, "LOADING": 1.1}, {"MODE": 3, "PCMD": _approx(-0.16855232923821894)}),
        ("low_soc_blocks_discharge", {"PLINE": 1.2, "LOADING": 1.1, "SOC": 0.11}, {"MODE": 0, "PCMD": _approx(0.0)}),
        ("high_soc_blocks_charge", {"PLINE": -1.2, "LOADING": 1.1, "SOC": 0.89}, {"MODE": 0, "PCMD": _approx(0.0)}),
    ):
        cases.append({"name": name, "steps": [{"scans": 1, "inputs": {**base, **updates}, "expect": expect}]})
    cases.append({"name": "reactive_latch_10_scans", "steps": [
        {"scans": 9, "inputs": {**base, "VPU": 0.94, "QESS": 0.4}, "expect": {"MODE": 1, "PCMD": _approx(0.0)}},
        {"scans": 1, "inputs": {}, "expect": {"MODE": 1, "PCMD": _approx(0.21666666666666687)}}]})
    cases.append({"name": "healthy_recovery_10_scans", "steps": [
        {"scans": 1, "inputs": {**base, "VPU": 0.94}, "expect": {"MODE": 1}},
        {"scans": 9, "inputs": {"VPU": 0.98}, "expect": {"MODE": 1}},
        {"scans": 1, "inputs": {}, "expect": {"MODE": 0}}]})
    cases.append({"name": "invalid_disable_and_reset_priority", "steps": [
        {"scans": 1, "inputs": {**base, "VPU": 0.94}, "expect": {"MODE": 1}},
        {"scans": 2, "inputs": {"INPUT_VALID": False}, "expect": {"MODE": 0, "PCMD": _approx(0.0), "QCMD": _approx(0.0), "READY": True}},
        {"scans": 1, "inputs": {"INPUT_VALID": True, "ENABLE": False}, "expect": {"MODE": 0, "QCMD": _approx(0.0)}},
        {"scans": 1, "inputs": {"RESET": True}, "expect": {"MODE": 0, "QCMD": _approx(0.0), "READY": False}},
        {"scans": 1, "inputs": {"RESET": False, "ENABLE": True}, "expect": {"MODE": 1, "READY": True}}]})
    return {"schema": "plcidf.scenarios.v1", "scenarios": cases}


def generate(*, check=False):
    """Write generated project files, or return stale paths without writing.

    check=True is read-only. Only the three named generated files in the
    example directory are affected; existing runtime evidence stays untouched.
    """
    files = {"main.st": render_source(), "plcidf.json": json.dumps(manifest(), ensure_ascii=False, indent=2) + "\n",
             "scenarios.json": json.dumps(scenarios(), ensure_ascii=False, indent=2) + "\n"}
    stale = [name for name, content in files.items() if not (DESTINATION / name).is_file() or (DESTINATION / name).read_text() != content]
    if not check:
        DESTINATION.mkdir(parents=True, exist_ok=True)
        for name, content in files.items():
            (DESTINATION / name).write_text(content)
    return stale


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="read-only generated-source freshness check")
    args = parser.parse_args(argv)
    stale = generate(check=args.check)
    print(json.dumps({"ok": not stale if args.check else True, "stale": stale if args.check else [],
                      "source_sha256": hashlib.sha256(render_source().encode()).hexdigest(), "device_access": False}))
    return int(args.check and bool(stale))


if __name__ == "__main__":
    raise SystemExit(main())
