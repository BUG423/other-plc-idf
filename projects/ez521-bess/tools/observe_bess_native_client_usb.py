#!/usr/bin/env python3
"""Observe Easy521 native-client diagnostic-v1 using bounded read-only USB.

The fixed D220..D251 profile is decoded according to publish() in
bess_native_client_main.c. USB words are little endian; multiword fields use
the high WORD first. The guarded snapshot reports software state only. Modbus
ACKs do not establish actuator response, circuit stability, source freshness,
physical NET2 routing, CPU state or application identity. Nominal milliseconds
are scan-derived; this tool never certifies a physical clock.

Default preview touches no USB, lease, process or host preparation. Explicit
execution prepares the host once and uses sequential short reader sessions,
each under the existing helper's device lease. The first read/decode failure
stops with unknown; there is no retry, reconnect, PLC write, control execution,
CPU command or download. Stop foreground monitoring before programming.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
from datetime import datetime, timezone
import importlib.util
import json
import math
from pathlib import Path
import re
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if (ROOT / "python" / "plc_idf").is_dir():
    sys.path.insert(0, str(ROOT / "python"))
from ez521_adapter.usb_automation import automatic_native_operation

_SPEC = importlib.util.spec_from_file_location(
    "_plcidf_native_client_memory_reader", Path(__file__).with_name("read_easy521_usb_memory.py"))
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("The adjacent fixed USB reader is unavailable")
reader = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reader)

SCHEMA = "plcidf.bess-native-client-usb-observation.v1"
PROFILE = "bess-client-diagnostics"
STATES = ("UNBOUND", "STOPPED", "OPEN_BEGIN", "OPEN_POLL", "TX_READ", "RX_READ",
          "WAIT_CONTROL", "TX_P", "RX_P", "TX_Q", "RX_Q", "WAIT_PERIOD",
          "READ_BACKOFF", "FAULT_LOCKED", "UNKNOWN_LOCKED", "PARTIAL_LOCKED")
ENGINE_ERRORS = ("NONE", "CONFIG", "UNBOUND", "HAL", "TIMEOUT", "MBAP", "FUNCTION",
                 "EXCEPTION", "LENGTH", "VALUE", "ACK", "STALE", "CLOCK", "SUBMISSION", "STOPPED")
OUTCOMES = ("NOT_SENT", "IN_FLIGHT", "ACKNOWLEDGED", "REJECTED", "UNKNOWN")
RAW_ERRORS = ("OK", "BAD_ARGUMENT", "BINDING_ERROR", "FB_ERROR", "BAD_STATUS", "BAD_LENGTH",
              "BUFFER_CHANGED", "TIMEOUT", "CLOCK_ERROR", "EOF", "CLOSE_FAILED")
OPERATIONS = ("CONNECT", "SEND", "RECEIVE", "CLOSE")
PHASES = ("IDLE", "RESET", "START", "POLL", "COMPLETE")
CONTROL_ERRORS = ("OK", "CONFIG", "SCAN_ORDER", "CLOCK", "GENERATION", "SEQUENCE_EXHAUSTED", "SUBMISSION")


def decode_diagnostics(words: list[int]) -> dict:
    """Decode exactly32 numeric WORDs; reject torn/foreign/invalid snapshots.

    Guards must match and be positive DINTs, version must equal1, enum/boolean
    fields must fit the current C source, and the reserved clock flag must0.
    Counters are uint32 low parts as published, not extended to uint64. Last
    dispatch is only its low16 bits and may refer to cleanup CLOSE. Raises
    ValueError without side effects; returned labels are software reports.
    """
    if (type(words) is not list or len(words) != 32
            or any(type(w) is not int or not 0 <= w <= 65535 for w in words)):
        raise ValueError("diagnostics require exactly32 uint16 WORDs")

    def u32(index):
        return (words[index] << 16) | words[index + 1]

    def enum(index, labels):
        code = words[index]
        if code >= len(labels):
            raise ValueError(f"unknown diagnostic enum at D{220 + index}: {code}")
        return {"code": code, "name": labels[code]}

    sequence = u32(0)
    if not 0 < sequence <= 0x7fffffff or sequence != u32(30):
        raise ValueError("diagnostic publication guards are torn or uninitialized")
    if words[2] != 1:
        raise ValueError("unsupported diagnostic schema version")
    if words[23] not in (0, 1) or words[28] not in (0, 1) or words[29] != 0:
        raise ValueError("diagnostic boolean/reserved clock field differs from v1")
    return {
        "schema_version": 1, "publish_sequence": sequence,
        "engine": {"state": enum(3, STATES), "error": enum(4, ENGINE_ERRORS),
                   "read_generation": u32(6), "completed_cycles": u32(8),
                   "tx_bytes": u32(10), "rx_bytes": u32(12),
                   "p_outcome": enum(14, OUTCOMES), "q_outcome": enum(15, OUTCOMES)},
        "raw_tcp": {"error": enum(5, RAW_ERRORS), "fb_error_id": words[16],
                    "operation": enum(17, OPERATIONS), "phase": enum(18, PHASES),
                    "last_dispatch_result_low16": words[19], "invoke_count": u32(26),
                    "connected_reported": bool(words[28])},
        "control": {"error": enum(22, CONTROL_ERRORS), "business_enable": bool(words[23]),
                    "submissions": u32(24)},
        "clock": {"nominal_ms": u32(20), "scope": "scan-derived nominal milliseconds",
                  "physical_clock_verified": False, "source_age_ms": None},
        "counter_scope": "published low32 bits only; no inferred wrap extension",
        "ack_scope": "reported Modbus acceptance; actuator response and circuit stability unverified",
    }


def _utc():
    return datetime.now(timezone.utc).isoformat()


def observe_usb(*, execute=False, linux_device=None, samples=10, interval_ms=200,
                timeout_s=10, transfer_timeout_ms=1000, detach_kernel_driver=False,
                provenance_note=None, read_memory=None, prepare_operation=None,
                monotonic=None, sleep=None) -> dict:
    """Return finite serial diagnostic observations through the existing helper.

    samples1..300; interval100..1000ms; total host timeout1..60s, including
    preparation; per-transfer timeout1..10000ms additionally capped to half
    remaining time. Setup/cleanup may overrun this cooperative deadline; no
    further read starts after it. linux_device is BUS:ADDRESS, auto or None.
    Execute prepares once and each fixed read keeps the helper's own lease.
    Any read exception, failed report or bad guard/schema stops with unknown,
    retaining previous frames and raw evidence. No failed request is replayed.
    Optional dependencies support host-only tests. Preview calls none of them.
    Invalid arguments raise ValueError before external actions. Operator notes
    are unauthenticated; USB location/VIDPID do not certify application identity.
    """
    if type(execute) is not bool or type(detach_kernel_driver) is not bool:
        raise ValueError("execute and detach_kernel_driver must be booleans")
    if type(samples) is not int or not 1 <= samples <= 300:
        raise ValueError("samples must be in1..300")
    if type(interval_ms) is not int or not 100 <= interval_ms <= 1000:
        raise ValueError("interval_ms must be in100..1000")
    if (type(timeout_s) not in (int, float) or not math.isfinite(timeout_s)
            or not 1 <= timeout_s <= 60):
        raise ValueError("timeout_s must be finite in1..60 seconds")
    if type(transfer_timeout_ms) is not int or not 1 <= transfer_timeout_ms <= 10000:
        raise ValueError("transfer_timeout_ms must be in1..10000")
    if linux_device not in (None, "auto") and (not isinstance(linux_device, str)
            or re.fullmatch(r"[0-9]+:[0-9]+", linux_device) is None):
        raise ValueError("linux_device must be BUS:ADDRESS, auto or omitted")
    if provenance_note is not None and (not isinstance(provenance_note, str) or len(provenance_note) > 4096):
        raise ValueError("provenance_note must be text of at most4096 characters")
    clock, pause = monotonic or time.monotonic, sleep or time.sleep
    started = clock()
    deadline = started + float(timeout_s)
    report = {"schema": SCHEMA, "ok": True, "status": "preview", "stage": "preview",
              "timestamp_utc": _utc(), "read_profile": PROFILE, "transport": "linux-native",
              "requested_linux_device": linux_device, "device_access": False,
              "requested_samples": samples, "interval_ms": interval_ms, "timeout_s": float(timeout_s),
              "configured_transfer_timeout_ms": transfer_timeout_ms, "automatic_retries": 0,
              "frames": [], "valid_frame_count": 0, "unknown_frame_count": 0,
              "request_outcome": "not-started", "observation_outcome": "not-started",
              "cpu_state_verified": False, "application_identity_verified": False,
              "physical_clock_verified": False, "source_freshness_verified": False,
              "circuit_stability_verified": False, "actuator_response_verified": False,
              "provenance_note": provenance_note, "provenance_authenticated": False,
              "limitations": ["Reported ACKs do not establish actuator response or circuit stability.",
                              "Nominal scan time and USB host time do not establish physical deadlines or source age.",
                              "USB location and guarded bytes do not authenticate the deployed application.",
                              "Stop this foreground monitor before programming; sessions reuse the existing device lease.",
                              "Setup/cleanup may overrun the cooperative host deadline."]}

    def finish(status, ok, stage):
        report.update(status=status, ok=ok, stage=stage, observed_samples=len(report["frames"]),
                      elapsed_ms=max(0, (clock() - started) * 1000), deadline_exceeded=clock() >= deadline)
        return report

    if not execute:
        return finish("preview", True, "preview")
    read, prepare = read_memory or reader.read_memory, prepare_operation or automatic_native_operation

    def operation(*, execute, linux_device, detach_kernel_driver=False):
        if not execute:
            return {**report, "ok": True, "status": "preview", "stage": "preview"}
        report["selected_linux_device"] = linux_device
        for index in range(samples):
            remaining = math.floor((deadline - clock()) * 1000)
            if remaining < 2:
                report["observation_outcome"] = "unknown"
                return finish("deadline-exceeded", False, "deadline")
            timeout = min(transfer_timeout_ms, remaining // 2)
            session_start = clock()
            frame = {"index": index + 1, "host_started_utc": _utc(),
                     "host_start_elapsed_ms": max(0, (session_start - started) * 1000),
                     "remaining_budget_ms_at_start": remaining, "transfer_timeout_ms": timeout,
                     "decode_status": "unknown", "target": {"requested_linux_device": linux_device}}
            report["frames"].append(frame)
            report["device_access_attempted"] = True
            try:
                raw = read(execute=True, transport="linux-native", profile=PROFILE,
                           linux_device=linux_device, timeout_ms=timeout,
                           detach_kernel_driver=detach_kernel_driver)
                frame["raw_report"] = raw
                if isinstance(raw, dict):
                    report["device_access"] |= raw.get("device_access") is True
                    frame["target"] = raw.get("target", frame["target"])
                if not isinstance(raw, dict) or raw.get("ok") is not True:
                    raise OSError("fixed USB read did not complete successfully")
                if raw.get("schema") != reader.SCHEMA or raw.get("read_profile") != PROFILE:
                    raise ValueError("USB report schema/profile differs from the fixed diagnostic read")
                candidate = raw.get("value_candidate")
                if not isinstance(candidate, dict):
                    raise ValueError("USB report has no diagnostic WORD candidate")
                frame["diagnostics"] = decode_diagnostics(candidate.get("words"))
            except KeyboardInterrupt:
                frame["error"] = "Interrupted; request was not replayed"
                report.update(request_outcome="unknown", observation_outcome="unknown")
                return finish("interrupted", False, "interrupted")
            except Exception as error:
                frame["error"] = str(error)
                frame["duration_ms"] = max(0, (clock() - session_start) * 1000)
                report["unknown_frame_count"] += 1
                report.update(request_outcome="unknown", observation_outcome="unknown")
                return finish("unknown", False, "read-or-decode")
            frame["duration_ms"] = max(0, (clock() - session_start) * 1000)
            frame["decode_status"] = "guarded-candidate"
            report["valid_frame_count"] += 1
            report.update(request_outcome="correlated-candidate-data", observation_outcome="guarded-candidate")
            if clock() >= deadline:
                report["observation_outcome"] = "unknown"
                return finish("deadline-exceeded", False, "deadline")
            if index + 1 < samples:
                pause(min(interval_ms / 1000, max(0, deadline - clock())))
        return finish("observed", True, "complete")

    def prepared(**options):
        options["detach_kernel_driver"] = options.get("detach_kernel_driver", False) or detach_kernel_driver
        return operation(**options)

    try:
        result = prepare(prepared, execute=True, linux_device=linux_device, timeout_s=float(timeout_s))
        if not isinstance(result, dict):
            raise ValueError("host preparation returned no structured report")
        # Preserve host-ensure failure/unknown and all its diagnostics. It must
        # never be promoted to success by a previous candidate counter.
        result["elapsed_ms"] = max(0, (clock() - started) * 1000)
        result["deadline_exceeded"] = clock() >= deadline
        if result.get("ok") is not True:
            result["observation_outcome"] = "unknown"
        return result
    except KeyboardInterrupt:
        report.update(request_outcome="unknown", observation_outcome="unknown")
        return finish("interrupted", False, "interrupted")
    except Exception as error:
        report.update(error=str(error), observation_outcome="unknown")
        return finish("host-prepare-failed", False, "host-prepare")


def main(argv=None) -> int:
    """Print JSON, optionally to a new exclusive file; exit0/1/130.

    Argument validation and output collision checks precede host/device access.
    Explicit --output permits that local file even during preview. No existing
    evidence is overwritten. No daemon, PLC write or CPU command is available.
    """
    class Parser(argparse.ArgumentParser):
        def error(self, message):
            raise ValueError(message)
    parser = Parser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--linux-device")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--interval-ms", type=int, default=200)
    parser.add_argument("--timeout-s", type=float, default=10)
    parser.add_argument("--transfer-timeout-ms", type=int, default=1000)
    parser.add_argument("--detach-kernel-driver", action="store_true")
    parser.add_argument("--provenance-note", help="unverified source/build/deployment/target annotation")
    parser.add_argument("--output", type=Path)
    stream = None
    try:
        options = vars(parser.parse_args(argv))
        output = options.pop("output")
        observe_usb(**{**options, "execute": False})
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            stream = output.open("x", encoding="utf-8")
        report = observe_usb(**options)
        code = 130 if report.get("status") == "interrupted" else 0 if report.get("ok") is True else 1
    except (ValueError, OSError) as error:
        report = {"schema": SCHEMA, "ok": False, "status": "failed", "stage": "arguments-or-output",
                  "device_access": False, "error": str(error)}
        code = 1
    encoded = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if stream is not None:
        try:
            stream.write(encoded)
        except OSError as error:
            report["output_error"] = str(error)
            encoded = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
            code = 1
        finally:
            stream.close()
    print(encoded, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
