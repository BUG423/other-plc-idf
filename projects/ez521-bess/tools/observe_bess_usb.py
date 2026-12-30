#!/usr/bin/env python3
"""Observe guarded BESS output-mailbox candidates using bounded USB reads.

The fixed Easy521 D200..D211 candidate profile supplies twelve numeric words;
the shared mailbox decoder validates publication guards, flags and commands.
Host preparation runs once, followed by independent short read-only sessions
under the existing device lease. Stop this foreground monitor before download
or programming: it does not coordinate a background programming manager.

Preview is the default. Execution never writes a PLC variable, runs a control
policy, changes CPU mode, downloads an application or starts a daemon. Mailbox
bytes do not establish CPU state, application identity, scan time or NET2
client activity. Operator provenance notes are annotations, not authentication.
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
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
if (ROOT / "python" / "plc_idf").is_dir():
    sys.path.insert(0, str(ROOT / "python"))

from ez521_bess.mailbox import output_frame
from ez521_adapter.usb_automation import automatic_native_operation

_SPEC = importlib.util.spec_from_file_location(
    "_plcidf_bess_usb_memory_reader", Path(__file__).with_name("read_easy521_usb_memory.py"))
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError("The adjacent fixed USB memory reader is unavailable")
reader = importlib.util.module_from_spec(_SPEC)
_SPEC.loader.exec_module(reader)

SCHEMA = "plcidf.bess-usb-observation.v1"
PROFILE = "bess-output-mailbox"


def _utc() -> str:
    return datetime.now(timezone.utc).isoformat()


def observe_usb(*, execute: bool = False, linux_device: str | None = None,
                samples: int = 10, interval_ms: int = 200, timeout_s: float = 10,
                transfer_timeout_ms: int = 1000, detach_kernel_driver: bool = False,
                provenance_note: str | None = None, read_memory=None,
                prepare_operation=None, monotonic=None, sleep=None) -> dict:
    """Return bounded USB observations; no request is retried after failure.

    ``samples`` is 1..300; ``interval_ms`` is 100..1000 ms between sessions.
    ``timeout_s`` is a total host deadline in 1..60 seconds, including automatic
    host preparation. Each send/shared-receive timeout is at most half the
    remaining budget and ``transfer_timeout_ms`` (1..10000 ms). Existing native
    setup/cleanup can finish after this deadline; such overrun is recorded and
    no further request starts. This is a cooperative deadline, not process kill.

    ``linux_device`` selects BUS:ADDRESS, or None/auto for preparation once.
    ``detach_kernel_driver`` explicitly permits the existing scoped detach and
    restore; automatic preparation also supplies that permission. Provenance
    notes are unverified operator text. Dependency arguments support offline
    tests; production uses the adjacent reader and existing host manager.

    Returns raw reports, strict per-frame decoding and host timing. A malformed
    mailbox remains invalid evidence; sampling may continue. The first transport
    error, lease failure or interruption stops immediately without reconnect or
    replay. Preview performs neither preparation nor USB/lease/file operations.
    Invalid arguments raise ValueError before any external action. Execute uses
    each reader session's existing resource lease and libusb lifecycle.
    """
    if type(execute) is not bool or type(detach_kernel_driver) is not bool:
        raise ValueError("execute and detach_kernel_driver must be explicit booleans")
    if type(samples) is not int or not 1 <= samples <= 300:
        raise ValueError("samples must be an integer in 1..300")
    if type(interval_ms) is not int or not 100 <= interval_ms <= 1000:
        raise ValueError("interval_ms must be an integer in 100..1000")
    if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 60:
        raise ValueError("timeout_s must be finite seconds in 1..60")
    if type(transfer_timeout_ms) is not int or not 1 <= transfer_timeout_ms <= 10000:
        raise ValueError("transfer_timeout_ms must be an integer in 1..10000")
    if linux_device not in (None, "auto"):
        import re
        if not isinstance(linux_device, str) or not re.fullmatch(r"[0-9]+:[0-9]+", linux_device):
            raise ValueError("linux_device must be BUS:ADDRESS, auto or omitted")
    if provenance_note is not None and (not isinstance(provenance_note, str) or len(provenance_note) > 4096):
        raise ValueError("provenance_note must be text of at most 4096 characters")

    clock, pause = monotonic or time.monotonic, sleep or time.sleep
    read = read_memory or reader.read_memory
    prepare = prepare_operation or automatic_native_operation
    started = clock()
    deadline = started + float(timeout_s)
    report = {
        "schema": SCHEMA, "ok": True, "status": "preview", "stage": "preview",
        "timestamp_utc": _utc(), "read_profile": PROFILE, "transport": "linux-native",
        "requested_linux_device": linux_device, "device_access": False,
        "requested_samples": samples, "interval_ms": interval_ms, "timeout_s": float(timeout_s),
        "host_started_monotonic_s": started, "host_deadline_monotonic_s": deadline,
        "configured_transfer_timeout_ms": transfer_timeout_ms, "automatic_retries": 0,
        "frames": [], "valid_frame_count": 0, "invalid_frame_count": 0,
        "cpu_state_verified": False, "application_identity_verified": False,
        "application_execution_verified": False, "net2_client_activity_verified": False,
        "usb_mailbox_alias_verified": False, "provenance_note": provenance_note,
        "provenance_authenticated": False, "request_outcome": "not-started",
        "limitations": ["Mailbox observations do not establish CPU state, application identity or NET2 client execution.",
                        "Host timestamps describe these read sessions, not PLC scan time or freshness.",
                        "Each session uses the existing device lease; stop this monitor before programming/download.",
                        "Setup/cleanup may overrun the cooperative host deadline; no later read will start."],
    }

    def finish(status: str, *, ok: bool, stage: str) -> dict:
        report.update(status=status, ok=ok, stage=stage, observed_samples=len(report["frames"]),
                      elapsed_ms=max(0, (clock() - started) * 1000),
                      deadline_exceeded=clock() >= deadline)
        return report

    if not execute:
        return finish("preview", ok=True, stage="preview")

    def operation(*, execute, linux_device, detach_kernel_driver=False):
        if not execute:
            # automatic_native_operation validates before preparation. Its
            # preview callback must not itself touch the device or prepare again.
            return {**report, "ok": True, "status": "preview", "stage": "preview"}
        report["selected_linux_device"] = linux_device
        for index in range(samples):
            remaining_ms = math.floor((deadline - clock()) * 1000)
            if remaining_ms < 2:
                return finish("deadline-exceeded", ok=False, stage="deadline")
            transfer_ms = min(transfer_timeout_ms, remaining_ms // 2)
            session_start = clock()
            frame = {"index": index + 1, "host_started_utc": _utc(),
                     "host_start_elapsed_ms": (session_start - started) * 1000,
                     "remaining_budget_ms_at_start": remaining_ms,
                     "transfer_timeout_ms": transfer_ms, "decode_status": "not-decoded"}
            report["frames"].append(frame)
            report["device_access_attempted"] = True
            try:
                raw = read(execute=True, transport="linux-native", profile=PROFILE,
                           linux_device=linux_device, timeout_ms=transfer_ms,
                           detach_kernel_driver=detach_kernel_driver)
                frame["raw_report"] = raw
            except KeyboardInterrupt:
                frame.update(decode_status="interrupted", error="Interrupted; no request replay")
                frame["duration_ms"] = max(0, (clock() - session_start) * 1000)
                report["request_outcome"] = "unknown"
                return finish("interrupted", ok=False, stage="interrupted")
            except Exception as error:
                frame.update(decode_status="transport-error", error=str(error))
                frame["duration_ms"] = max(0, (clock() - session_start) * 1000)
                report["request_outcome"] = "unknown"
                report["device_access_possible"] = True
                return finish("transport-failed", ok=False, stage="transport")
            frame["duration_ms"] = max(0, (clock() - session_start) * 1000)
            if not isinstance(raw, dict) or raw.get("ok") is not True:
                frame["decode_status"] = "transport-error"
                report["request_outcome"] = raw.get("request_outcome", "unknown") if isinstance(raw, dict) else "unknown"
                report["device_access"] |= isinstance(raw, dict) and raw.get("device_access") is True
                return finish("transport-failed", ok=False, stage="transport")
            report["device_access"] |= raw.get("device_access") is True
            report["request_outcome"] = raw.get("request_outcome", "correlated-candidate-data")
            try:
                candidate = raw.get("value_candidate")
                if not isinstance(candidate, dict) or not isinstance(candidate.get("words"), list):
                    raise ValueError("USB report has no fixed twelve-word mailbox candidate")
                frame["mailbox"] = output_frame(candidate["words"])
                frame["decode_status"] = "valid-candidate"
                report["valid_frame_count"] += 1
            except (ValueError, TypeError, KeyError) as error:
                frame.update(decode_status="invalid-mailbox", error=str(error))
                report["invalid_frame_count"] += 1
            if clock() >= deadline:
                return finish("deadline-exceeded", ok=False, stage="deadline")
            if index + 1 < samples:
                pause(min(interval_ms / 1000, max(0, deadline - clock())))
        return finish("observed" if report["invalid_frame_count"] == 0 else "invalid-mailbox",
                      ok=report["invalid_frame_count"] == 0, stage="complete")

    def prepared_operation(**options):
        options["detach_kernel_driver"] = options.get("detach_kernel_driver", False) or detach_kernel_driver
        return operation(**options)

    try:
        result = prepare(prepared_operation, execute=True, linux_device=linux_device,
                         timeout_s=float(timeout_s))
        # The host wrapper preserves failed/unknown preparation. Do not promote
        # it using mailbox counters or overwrite its diagnostic raw evidence.
        result["elapsed_ms"] = max(0, (clock() - started) * 1000)
        result.setdefault("deadline_exceeded", clock() >= deadline)
        return result
    except KeyboardInterrupt:
        report["request_outcome"] = "unknown"
        return finish("interrupted", ok=False, stage="interrupted")
    except Exception as error:
        report["error"] = str(error)
        return finish("host-prepare-failed", ok=False, stage="host-prepare")


def main(argv=None) -> int:
    """Print one report; optionally write one exclusively created JSON file.

    Existing output paths are rejected before preparation or USB access. Exit
    codes: 0 completed/preview, 1 failed/invalid, 130 interrupted. No daemon or
    per-frame background process is created.
    """
    class JsonParser(argparse.ArgumentParser):
        def error(self, message):
            raise ValueError(message)

    parser = JsonParser(description=__doc__)
    parser.add_argument("--execute", action="store_true")
    parser.add_argument("--linux-device", help="BUS:ADDRESS, or auto/omitted for host preparation once")
    parser.add_argument("--samples", type=int, default=10)
    parser.add_argument("--interval-ms", type=int, default=200)
    parser.add_argument("--timeout-s", type=float, default=10)
    parser.add_argument("--transfer-timeout-ms", type=int, default=1000)
    parser.add_argument("--detach-kernel-driver", action="store_true")
    parser.add_argument("--provenance-note", help="unverified operator/source/build/target annotation")
    parser.add_argument("--output", type=Path, help="new JSON file; existing files are never overwritten")
    output = None
    try:
        args = parser.parse_args(argv)
        options = vars(args).copy()
        output_path = options.pop("output")
        # Validate all options in a no-I/O preview before creating an output or
        # performing host preparation. Explicit preview does not use the reader.
        observe_usb(**{**options, "execute": False})
        if output_path is not None:
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output = output_path.open("x", encoding="utf-8")
        report = observe_usb(**options)
        code = 130 if report.get("status") == "interrupted" else 0 if report.get("ok") is True else 1
    except (ValueError, OSError) as error:
        report = {"schema": SCHEMA, "ok": False, "status": "failed", "stage": "arguments-or-output",
                  "device_access": False, "error": str(error)}
        code = 1
    text = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
    if output is not None:
        try:
            output.write(text)
        except OSError as error:
            report["output_error"] = str(error)
            code = 1
            text = json.dumps(report, ensure_ascii=False, allow_nan=False, indent=2) + "\n"
        finally:
            output.close()
    print(text, end="")
    return code


if __name__ == "__main__":
    raise SystemExit(main())
