#!/usr/bin/env python3
"""Compile the complete REAL32 BESS algorithm to an offline ARM object.

Actual parsing/code generation uses pinned MatIEC, followed by native Linux
Clang. This object exposes a private C step interface; it has NO Easy521 MAIN
entry, global/register binding, scheduler, verified static-instance loader or
resolved target math runtime. It is deliberately not a downloadable PLC app.
No vendor compiler, Windows process, network or device access is performed.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import subprocess
import sys

from build_open_linux import ROOT, TARGET, render_source

sys.path.insert(0, str(ROOT / "src"))
from plc_idf.backends.open_linux import OpenLinuxBackend  # noqa: E402

ADAPTER = r'''/* Offline C interface only; not an Easy521 MAIN ABI or binding. */
#include "iec_std_lib.h"
#include "accessor.h"
#include "POUS.h"
#include "POUS.c"
static FB_BESS_ADAPTIVESUPERVISOR_EASY521_data__ instance;
static BOOL initialized;
/* Seven pu inputs in Python order. Nine outputs: P,Q,mode,sVP,sVQ,kP,kQ,
   confidence,ready. Caller owns aligned arrays; no vendor address is assumed.
   Persistent instance initialization/allocation is NOT verified on Easy521. */
void PLCIDF_BESS_STEP(BOOL enable, BOOL reset, BOOL valid,
                     const REAL *inputs, REAL *outputs) {
    if (!initialized) {
        FB_BESS_ADAPTIVESUPERVISOR_EASY521_init__(&instance, 0);
        initialized = 1;
    }
    instance.XENABLE.value = enable;
    instance.XRESET.value = reset;
    instance.XINPUTVALID.value = valid;
    instance.RVPU.value = inputs[0];
    instance.RPLINE.value = inputs[1];
    instance.RQLINE.value = inputs[2];
    instance.RLOADING.value = inputs[3];
    instance.RSOC.value = inputs[4];
    instance.RPESS.value = inputs[5];
    instance.RQESS.value = inputs[6];
    FB_BESS_ADAPTIVESUPERVISOR_EASY521_body__(&instance);
    outputs[0] = instance.RPCMD.value;
    outputs[1] = instance.RQCMD.value;
    outputs[2] = (REAL)instance.IMODE.value;
    outputs[3] = instance.RSENSVP.value;
    outputs[4] = instance.RSENSVQ.value;
    outputs[5] = instance.RINFLUENCEP.value;
    outputs[6] = instance.RINFLUENCEQ.value;
    outputs[7] = instance.RCONFIDENCE.value;
    outputs[8] = (REAL)instance.XREADY.value;
}
'''


def compile_object(toolchain, output, clang="/usr/bin/clang-20"):
    """Compile once into new output, returning a JSON-compatible report.

    toolchain must pass the existing fixed compiler/library hash check. Every
    subprocess has a 30 second deadline; failures persist as failed report.json.
    No retries or device effects occur. Inputs remain unchanged. The unresolved
    iec_lib_sqrt(double) dependency is reported instead of guessed/replaced.
    """
    output, toolchain = Path(output).absolute(), Path(toolchain).absolute()
    verified = OpenLinuxBackend(toolchain, output / "unused-state").install()
    if not verified["ok"]:
        raise ValueError("pinned MatIEC toolchain not verified: " + json.dumps(verified))
    output.mkdir()
    generated = output / "generated"
    generated.mkdir()
    source = render_source().split("\nPROGRAM MAIN\n", 1)[0] + "\n"
    (output / "controller.st").write_text(source)
    (output / "adapter.c").write_text(ADAPTER)
    commands = [
        [str(toolchain / "bin/iec2c"), "-I", str(toolchain / "lib"), "-T", str(generated), str(output / "controller.st")],
        [str(Path(clang).absolute()), "--target=armv7a-none-eabi", "-mthumb", "-mcpu=cortex-a8",
         "-mfpu=neon", "-mfloat-abi=softfp", "-ffixed-r9", "-mno-unaligned-access", "-ffreestanding",
         "-fno-builtin", "-fno-pic", "-fno-unwind-tables", "-fno-asynchronous-unwind-tables",
         "-fno-stack-protector", "-O2", "-std=c11", "-Werror=literal-range", "-MD", "-MF", str(output / "controller.d"),
         "-isystem", str(toolchain / "lib/C"), "-I", str(generated), "-c", str(output / "adapter.c"), "-o", str(output / "controller.o")],
        ["readelf", "-h", "-A", "-s", str(output / "controller.o")],
    ]
    report = {"schema": "plcidf.bess.arm-object.v1", "ok": False, "commands": [],
              "created_at_utc": datetime.now(timezone.utc).isoformat(), "toolchain": verified,
              "device_access": False, "windows_access": False, "source_compiled": False,
              "arm_code_executed": False, "downloadable": False, "complete_application": False,
              "input_output_bound": False, "static_instance_loader_verified": False, "task_scheduling_verified": False,
              "limitations": ["PLCIDF_BESS_STEP is an offline C interface, not the vendor MAIN ABI.",
                              "Static .bss allocation and one-time initialization are unverified on Easy521.",
                              "iec_lib_sqrt(double) remains an unresolved target runtime dependency.",
                              "No register/global address, task or interrupt-dispatch binding exists."]}
    try:
        for argv in commands:
            result = subprocess.run(argv, capture_output=True, text=True, timeout=30, check=False)
            report["commands"].append({"argv": argv, "returncode": result.returncode, "stdout": result.stdout, "stderr": result.stderr})
            if result.returncode:
                break
        report["ok"] = len(report["commands"]) == len(commands) and all(record["returncode"] == 0 for record in report["commands"])
        report["source_compiled"] = report["ok"]
    except (OSError, subprocess.TimeoutExpired) as exc:
        report["error"] = str(exc)
    report["files"] = {str(path.relative_to(output)): {"size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
                       for path in output.rglob("*") if path.is_file()}
    report["fb_body_sha256"] = hashlib.sha256((TARGET / "FB_BESS_AdaptiveSupervisor_Easy521_body.st").read_bytes()).hexdigest()
    report["compiler_script_sha256"] = hashlib.sha256(Path(__file__).read_bytes()).hexdigest()
    (output / "report.json").write_text(json.dumps(report, indent=2) + "\n")
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--toolchain-dir", type=Path, default=Path.home() / ".cache/plcidf/matiec")
    parser.add_argument("--output-dir", type=Path, required=True, help="new private directory, never commit generated binaries")
    parser.add_argument("--clang", default="/usr/bin/clang-20")
    args = parser.parse_args(argv)
    report = compile_object(args.toolchain_dir, args.output_dir, args.clang)
    print(json.dumps({"ok": report["ok"], "report": str(args.output_dir / "report.json"),
                      "downloadable": False, "source_compiled": report["source_compiled"], "device_access": False}))
    return 0 if report["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
