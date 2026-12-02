#!/usr/bin/env python3
"""Generate a memory-only executable ST project for the candidate mailbox.

Both controller/mailbox bodies are copied unchanged from plc/easy521. This
tests committed-frame, input-hold, range, reset and timeout behavior under a
5 ms virtual task; it does not establish register mapping or server atomicity.
"""
from __future__ import annotations

import argparse
import csv
import json
from pathlib import Path

from build_open_linux import DESTINATION, TARGET, manifest, render_source

DESTINATION = DESTINATION / "mailbox"
INPUTS = {"INPUT_SEQ_BEGIN": "DINT", "INPUT_FLAGS": "INT",
          **{name: "REAL" for name in ("VPU", "PLINE", "QLINE", "LOADING", "SOC", "PESS", "QESS")},
          "INPUT_SEQ_END": "DINT", "TIMEOUT_SCANS": "INT"}
OUTPUTS = {"OUTPUT_PUBLISH_BEGIN": "DINT", "CONSUMED_SEQ": "DINT", "OUTPUT_FLAGS": "INT",
           "PCMD": "REAL", "QCMD": "REAL", "MODE": "INT", "OUTPUT_PUBLISH_END": "DINT", "AGE_SCANS": "INT"}
INPUT_FIELDS = ("diInputSeqBegin", "iInputFlags", "rInputVpu", "rInputPline", "rInputQline", "rInputLoading",
                "rInputSOC", "rInputPess", "rInputQess", "diInputSeqEnd", "iTimeoutScans")
OUTPUT_FIELDS = ("diOutputPublishBegin", "diConsumedInputSeq", "iOutputFlags", "rOutputPcmd", "rOutputQcmd",
                 "iOutputMode", "diOutputPublishEnd", "iAgeScans")


def render_mailbox_source():
    """Return standard IEC declarations around the unchanged mailbox FB body."""
    source = render_source().split("\nPROGRAM MAIN\n", 1)[0]
    rows = list(csv.DictReader((TARGET / "FB_BESS_Mailbox_variables.csv").open(encoding="utf-8")))
    lines = [source, "FUNCTION_BLOCK FB_BESS_Mailbox"]
    for scope, declaration in (("Input", "VAR_INPUT"), ("Output", "VAR_OUTPUT"), ("Local", "VAR")):
        lines.append(declaration)
        for row in rows:
            if row["scope"] == scope:
                initial = " := " + row["initial_value"] if row["initial_value"] else ""
                lines.append(f'    {row["name"]} : {row["data_type"]}{initial};')
        lines.append("END_VAR")
    lines += [(TARGET / "FB_BESS_Mailbox_body.st").read_text(), "END_FUNCTION_BLOCK", "PROGRAM MAIN", "VAR"]
    for name, kind in {**INPUTS, **OUTPUTS}.items():
        initial = "20" if name == "TIMEOUT_SCANS" else "0.0" if kind == "REAL" else "0"
        lines.append(f"    {name} : {kind} := {initial};")
    lines += ["    mailbox : FB_BESS_Mailbox;", "END_VAR", "mailbox("]
    lines.append(",\n".join(f"    {field} := {name}" for field, name in zip(INPUT_FIELDS, INPUTS)))
    lines.append(");")
    lines += [f"{name} := mailbox.{field};" for field, name in zip(OUTPUT_FIELDS, OUTPUTS)]
    lines += ["END_PROGRAM", "CONFIGURATION Config0", "RESOURCE Res0 ON PLC",
              "TASK scan (INTERVAL := T#5ms, PRIORITY := 0);", "PROGRAM instance0 WITH scan : MAIN;",
              "END_RESOURCE", "END_CONFIGURATION", ""]
    return "\n".join(lines)


def scenarios():
    """Return explicit new-frame/reset/hold/stale boundary requirements."""
    base = {"INPUT_SEQ_BEGIN": 1, "INPUT_SEQ_END": 1, "INPUT_FLAGS": 5, "TIMEOUT_SCANS": 20,
            "VPU": 0.94, "PLINE": 0.5, "QLINE": 0.2, "LOADING": 0.5, "SOC": 0.6, "PESS": 0.0, "QESS": 0.0}
    q = {"approx": 0.3, "abs_tol": 0.000002}

    def step(scans=1, inputs=None, **expect):
        return {"scans": scans, "inputs": inputs or {}, "expect": expect}

    return {"schema": "plcidf.scenarios.v1", "scenarios": [
        {"name": "startup_waits_for_committed_frame", "steps": [
            step(3, OUTPUT_FLAGS=0, CONSUMED_SEQ=0, AGE_SCANS=32767, PCMD=0.0, QCMD=0.0),
            step(inputs=base, CONSUMED_SEQ=1, OUTPUT_FLAGS=0, AGE_SCANS=0),
            step(OUTPUT_FLAGS=3, MODE=1, QCMD=q, AGE_SCANS=1)]},
        {"name": "staging_and_duplicate_sequence_hold_snapshot", "steps": [
            step(2, base, OUTPUT_FLAGS=3, QCMD=q),
            step(2, {"INPUT_SEQ_BEGIN": 2, "VPU": 1.0}, CONSUMED_SEQ=1, QCMD=q),
            step(2, {"INPUT_SEQ_BEGIN": 1, "VPU": 0.8}, CONSUMED_SEQ=1, QCMD=q),
            step(inputs={"INPUT_SEQ_BEGIN": 2, "INPUT_SEQ_END": 2, "VPU": 1.0}, CONSUMED_SEQ=2, AGE_SCANS=0)]},
        {"name": "timeout_exactly_at_100ms_and_recovery", "steps": [
            step(2, base, OUTPUT_FLAGS=3, AGE_SCANS=1),
            step(18, OUTPUT_FLAGS=3, AGE_SCANS=19),
            step(OUTPUT_FLAGS=1, AGE_SCANS=20, QCMD=0.0, PCMD=0.0),
            step(inputs={"INPUT_SEQ_BEGIN": 2, "INPUT_SEQ_END": 2}, OUTPUT_FLAGS=0, CONSUMED_SEQ=2),
            step(OUTPUT_FLAGS=3, QCMD=q)]},
        {"name": "range_rejection_is_consumed_and_reinitializes", "steps": [
            step(2, base, OUTPUT_FLAGS=3),
            step(inputs={"INPUT_SEQ_BEGIN": 2, "INPUT_SEQ_END": 2, "SOC": 1.1}, CONSUMED_SEQ=2, OUTPUT_FLAGS=1, QCMD=0.0),
            step(inputs={"INPUT_SEQ_BEGIN": 3, "INPUT_SEQ_END": 3, "SOC": 0.6}, CONSUMED_SEQ=3, OUTPUT_FLAGS=0),
            step(OUTPUT_FLAGS=3, QCMD=q)]},
        {"name": "reset_is_one_scan_pulse_on_new_commit", "steps": [
            step(2, base, OUTPUT_FLAGS=3),
            step(inputs={"INPUT_SEQ_BEGIN": 2, "INPUT_SEQ_END": 2, "INPUT_FLAGS": 7}, OUTPUT_FLAGS=0, QCMD=0.0),
            step(OUTPUT_FLAGS=3, QCMD=q),
            step(inputs={"INPUT_SEQ_BEGIN": 3, "INPUT_SEQ_END": 3, "INPUT_FLAGS": 4}, OUTPUT_FLAGS=1, QCMD=0.0)]},
        {"name": "reverse_power_remains_negative", "steps": [
            step(2, {**base, "VPU": 1.0, "PLINE": -1.2, "LOADING": 1.1}, OUTPUT_FLAGS=3, MODE=3,
                 PCMD={"approx": -0.16855232923821894, "abs_tol": 0.000002})]},
        {"name": "configurable_timeout_boundary", "steps": [
            step(2, {**base, "TIMEOUT_SCANS": 4}, OUTPUT_FLAGS=3, AGE_SCANS=1),
            step(2, OUTPUT_FLAGS=3, AGE_SCANS=3),
            step(OUTPUT_FLAGS=1, AGE_SCANS=4, QCMD=0.0)]}
    ]}


def generate(check=False):
    """Write only generated mailbox project files, or read-only check them."""
    project = manifest()
    project.update(name="bess_mailbox", observables=OUTPUTS, signals={"inputs": INPUTS, "outputs": OUTPUTS})
    files = {"main.st": render_mailbox_source(), "plcidf.json": json.dumps(project, indent=2) + "\n",
             "scenarios.json": json.dumps(scenarios(), indent=2) + "\n"}
    stale = [name for name, value in files.items() if not (DESTINATION / name).is_file() or (DESTINATION / name).read_text() != value]
    if not check:
        DESTINATION.mkdir(parents=True, exist_ok=True)
        for name, value in files.items():
            (DESTINATION / name).write_text(value)
    return stale


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    stale = generate(args.check)
    print(json.dumps({"ok": not stale if args.check else True, "stale": stale if args.check else [], "device_access": False}))
    return int(args.check and bool(stale))


if __name__ == "__main__":
    raise SystemExit(main())
