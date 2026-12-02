"""Real generated ST execution for the BESS SQRT/REAL32 controller.

Requires the pinned Linux toolchain; no Python controller is used as execution
fallback. No USB, Ethernet, vendor compiler or PLC operation is performed.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from plc_idf.backends.open_linux import OpenLinuxBackend


def test_bess_generated_st_math_modes_and_5ms_scan(tmp_path):
    toolchain = os.environ.get("PLCIDF_OPEN_LINUX_TOOLCHAIN")
    if not toolchain:
        pytest.skip("actual BESS ST execution requires PLCIDF_OPEN_LINUX_TOOLCHAIN")
    root = Path(__file__).resolve().parents[3]
    example = root / "examples/open_linux/bess_supervisor"
    manifest = json.loads((example / "plcidf.json").read_text())
    backend = OpenLinuxBackend(toolchain, tmp_path / "state")
    build = backend.build(example / "main.st", tmp_path / "builds", cycle_ms=5, signals=manifest["signals"])
    assert build["ok"], build
    release = backend.deploy(build["manifest_path"], execute=True)
    base = {"ENABLE": True, "INPUT_VALID": True, "RESET": False, "VPU": 1.0,
            "PLINE": 0.5, "QLINE": 0.2, "LOADING": 0.5, "SOC": 0.6, "PESS": 0.0, "QESS": 0.0}
    frames = []
    for updates in ({}, {"VPU": 0.94}, {"PLINE": 1.2, "LOADING": 1.1}, {"PLINE": -1.2, "LOADING": 1.1}):
        frames += [{**base, "RESET": True}, {**base, **updates}]
    replay = backend.replay(release["manifest_path"], frames)
    assert replay["ok"], replay
    samples = replay["samples"]
    actual = [row["values"] for row in samples[1::2]]
    assert [row["MODE"] for row in actual] == [0, 1, 2, 3]
    assert actual[1]["QCMD"] == pytest.approx(0.3, abs=2e-6)
    assert actual[2]["PCMD"] == pytest.approx(0.16855232923821894, abs=2e-6)
    assert actual[3]["PCMD"] == pytest.approx(-0.16855232923821894, abs=2e-6)
    assert [row["elapsed_ns"] for row in samples] == [i * 5_000_000 for i in range(8)]
    assert replay["quality"]["execution"] == "actual-matiec-generated-code"
