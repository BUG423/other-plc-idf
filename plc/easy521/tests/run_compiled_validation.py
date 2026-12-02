#!/usr/bin/env python3
"""Execute the unchanged Easy521 REAL32 FB through pinned MatIEC and GCC.

Inputs are directed/reverse/seeded random measurement snapshots in pu at a
5 ms virtual scan period. Outputs and all 20 states are compared to the existing
independent binary32 mirror. This is host execution of actual generated C, not
Easy521 ARM execution, a timing benchmark, network I/O, or a download test.
Artifacts are written to a new private work directory; no device is accessed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import random
import sys

ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT / "src"))
from build_open_linux import INPUTS, OUTPUTS, render_source  # noqa: E402
from real32_mirror import Real32Mirror  # noqa: E402
from plc_idf.backends.open_linux import OpenLinuxBackend  # noqa: E402


def frames():
    """Return bounded full frames covering state transitions and held samples."""
    base = {"ENABLE": True, "RESET": False, "INPUT_VALID": True, "VPU": 1.0,
            "PLINE": 0.5, "QLINE": 0.2, "LOADING": 0.5, "SOC": 0.6, "PESS": 0.0, "QESS": 0.0}
    rows = []

    def append(count=1, **updates):
        rows.extend([{**base, **updates}] * count)

    append(RESET=True)
    append(9, VPU=0.94, QESS=0.4)
    append(VPU=0.94, QESS=0.4)
    append(9, VPU=0.98)
    append(VPU=0.98)
    append(4, PLINE=-1.2, LOADING=1.1)  # One 20 ms held frame, four 5 ms scans.
    append(PLINE=-1.2, LOADING=1.1, SOC=0.89)
    append(PLINE=1.2, LOADING=1.1, SOC=0.11)
    append(INPUT_VALID=False, VPU=0.5)
    append(ENABLE=False)
    append(ENABLE=False, INPUT_VALID=False, RESET=True)
    append()
    # Active- then reactive-dominant estimator windows, each exactly 10 scans.
    append(RESET=True)
    append(10)
    append(VPU=1.02, PLINE=0.4, PESS=0.1)
    append(9, VPU=1.02, PLINE=0.4, PESS=0.1)
    append(VPU=1.03, PLINE=0.4, QLINE=0.1, PESS=0.1, QESS=0.1)
    rng = random.Random(0x20261201521)
    for index in range(3000):
        if index % 40 == 0:
            append(RESET=True)
        append(VPU=rng.uniform(0.82, 1.10), PLINE=rng.uniform(-1.8, 1.8),
               QLINE=rng.uniform(-0.8, 0.8), LOADING=rng.uniform(0.0, 1.6),
               SOC=rng.uniform(0.0, 1.0), PESS=rng.uniform(-0.8, 0.8), QESS=rng.uniform(-0.4, 0.4),
               INPUT_VALID=index % 53 != 0, ENABLE=index % 71 != 0)
    return rows


def validate(toolchain, work):
    """Compile, replay and assert full state; return source-bound JSON evidence.

    toolchain is the pinned installation directory; work must not exist.
    Failures raise and remain failures. No fallback interpreter substitutes for
    compilation. Writes generated code/replay evidence only beneath work.
    """
    work = Path(work).absolute()
    work.mkdir()
    source = work / "main.st"
    source.write_text(render_source(expose_state=True))
    signals = {"inputs": INPUTS, "outputs": {**OUTPUTS, **{f"STATE_{i:02d}": "REAL" for i in range(20)}}}
    backend = OpenLinuxBackend(toolchain, work / "state")
    build = backend.build(source, work / "builds", cycle_ms=5, signals=signals)
    if not build["ok"]:
        raise RuntimeError(json.dumps(build))
    release = backend.deploy(build["manifest_path"], execute=True)
    samples_in = frames()
    replay = backend.replay(release["manifest_path"], samples_in, timeout_s=15)
    if not replay["ok"]:
        raise RuntimeError(json.dumps({k: v for k, v in replay.items() if k != "samples"}))
    mirror = Real32Mirror()
    maximum_error = 0.0
    seen_modes = set()
    comparisons = 0
    for scan, (frame, sample) in enumerate(zip(samples_in, replay["samples"]), 1):
        values = sample["values"]
        output = mirror.step(*(frame[name] for name in ("VPU", "PLINE", "QLINE", "LOADING", "SOC", "PESS", "QESS")),
                             enable=frame["ENABLE"], reset=frame["RESET"], input_valid=frame["INPUT_VALID"])
        seen_modes.add(values["MODE"])
        expected = {"PCMD": output.pcmd, "QCMD": output.qcmd, "MODE": output.mode,
                    "SENS_VP": output.svp, "SENS_VQ": output.svq, "COUPLING_P": output.kp,
                    "COUPLING_Q": output.kq, "CONFIDENCE": output.confidence, "READY": output.ready,
                    **{f"STATE_{index:02d}": value for index, value in enumerate(mirror.state_vector())}}
        for name, want in expected.items():
            actual = values[name]
            if name in {"MODE", "READY"}:
                if actual != want:
                    raise AssertionError(f"scan {scan} {name}: {actual!r} != {want!r}")
            else:
                error = abs(actual - want)
                maximum_error = max(maximum_error, error)
                if not math.isclose(actual, want, rel_tol=3e-6, abs_tol=3e-6):
                    raise AssertionError(f"scan {scan} {name}: {actual!r} != {want!r}")
            comparisons += 1
    if seen_modes != {0, 1, 2, 3}:
        raise AssertionError("incomplete operating-mode coverage")
    rejected = []
    for invalid in (math.nan, math.inf, -math.inf):
        try:
            backend.replay(release["manifest_path"], [{"VPU": invalid}], timeout_s=1)
        except ValueError:
            rejected.append(str(invalid))
        else:
            raise AssertionError("non-finite input was accepted by the host replay contract")
    report = {"schema": "plcidf.bess.compiled-validation.v1", "ok": True,
              "created_at_utc": datetime.now(timezone.utc).isoformat(), "scan_count": len(samples_in),
              "comparison_count": comparisons, "state_dimensions": 20, "max_absolute_error": maximum_error,
              "modes": sorted(seen_modes), "cycle_ms": 5, "held_frame_ms": 20,
              "nonfinite_inputs_rejected_by": "host replay scalar contract", "nonfinite_cases": rejected,
              "source_sha256": replay["source_sha256"], "build_hash": replay["build_hash"],
              "binary_sha256": replay["binary_sha256"], "program_hash": replay["program_hash"],
              "fb_body_sha256": hashlib.sha256((Path(__file__).resolve().parents[1] / "FB_BESS_AdaptiveSupervisor_Easy521_body.st").read_bytes()).hexdigest(),
              "samples_path": replay["samples_path"], "execution": "actual-matiec-generated-code-on-linux",
              "arm_code_executed": False, "device_access": False, "hardware_verified": False,
              "task_deadline_verified": False, "complete_easy521_application": False}
    (work / "summary.json").write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain-dir", type=Path, default=Path.home() / ".cache/plcidf/matiec")
    parser.add_argument("--work-dir", type=Path, required=True, help="new private directory for all compiler/replay artifacts")
    args = parser.parse_args(argv)
    print(json.dumps(validate(args.toolchain_dir, args.work_dir), ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
