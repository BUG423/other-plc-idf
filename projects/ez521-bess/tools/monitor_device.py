#!/usr/bin/env python3
"""Read the private PLC telemetry and append only the single seven-column CSV.

Targets this project's existing Easy521 schema2 USB publication. Inputs are
the explicit current Linux USB location and guarded D1060..1099 values; outputs
are Beijing timestamp, four measured inputs and last-ACK P/Q. This process does
not compute a strategy, change CPU state, reconnect Modbus, or write PLC data.
Optional diagnostic reads display the running scan and Modbus state only.
It writes no raw packet, JSON snapshot, status file or second device record.
"""
from __future__ import annotations

import argparse
import csv
import json
from datetime import datetime
import math
from pathlib import Path
import re
import struct
import sys
import time
from datetime import timezone, timedelta

PROJECT = Path(__file__).resolve().parents[1]
FIELDS = ("timestamp_beijing", "voltage", "loading", "active_power",
          "reactive_power", "p_cmd", "q_cmd")
BEIJING = timezone(timedelta(hours=8))  # Current Beijing time, also on offline Windows.


def decode(words: list[int]) -> dict:
    """Decode the source-defined schema2 guarded telemetry, without I/O.

    Layout comes from the private native MAIN publication: USB WORD bytes are
    little-endian; published DWORD/REAL pairs contain their high WORD first.
    Missing/torn publications are unavailable data, not new measurements.
    """
    if len(words) != 172 or any(type(x) is not int or not 0 <= x <= 65535 for x in words):
        raise ValueError("expected172 uint16 words")
    w = words[60:100]
    u32 = lambda i: (w[i] << 16) | w[i+1]
    if w[2] == 1:
        # Joint native schema1: history24/26 comes from strict prior ACKs;
        # it is separate from computed32/34 and current transport outcomes.
        from tools.bess_joint_context import decode_context
        c = decode_context(words)
        m = c["measurement"]
        return {"generation": c["read_generation_low32"], "cycles": 0,
                "valid": c["flags"]["submitted"] and not c["flags"]["fault_latched"],
                "input": [m[k] for k in ("v", "p_line", "q_line", "loading")],
                "ack": [m["p_previous"], m["q_previous"]], "outcomes": [0, 0],
                "confirmed_history": True}
    if w[2] != 2 or not u32(0) or u32(0) != u32(38):
        raise ValueError("no complete schema2 input/output publication")
    if w[3] & ~7 or w[33] not in range(6) or w[34] not in range(6):
        raise ValueError("invalid publication flags/outcomes")
    def real(i):
        value = struct.unpack(">f", struct.pack(">HH", w[i], w[i+1]))[0]
        if not math.isfinite(value):
            raise ValueError("nonfinite telemetry value")
        return value
    return {"generation": u32(4), "cycles": u32(6),
            "valid": bool(w[3] & 4) and u32(4) > 0,
            "input": [real(i) for i in (10,12,14,16)],
            "ack": [real(28), real(30)], "outcomes": [w[33],w[34]]}



def decode_diagnostics(words: list[int]) -> dict:
    """Read diagnostic-v1 fields from native MAIN publish(), D220..251.

    This independent USB snapshot is not atomic with the input/output image.
    Scan time is nominal, and state names follow bess_native_modbus_client.h.
    Returned status is displayed only; no second device record is written.
    """
    if len(words) != 32 or any(type(x) is not int or not 0 <= x <= 65535 for x in words):
        raise ValueError("expected32 diagnostic uint16 words")
    u32 = lambda i: (words[i] << 16) | words[i+1]
    if words[2] != 1 or not u32(0) or u32(0) != u32(30):
        raise ValueError("no complete diagnostic publication")
    states = ("UNBOUND", "STOPPED", "OPEN_BEGIN", "OPEN_POLL", "TX_READ",
              "RX_READ", "WAIT_CONTROL", "TX_P", "RX_P", "TX_Q", "RX_Q",
              "WAIT_PERIOD", "READ_BACKOFF", "FAULT_LOCKED", "UNKNOWN_LOCKED",
              "PARTIAL_LOCKED")
    state = words[3]
    return {"publication": u32(0), "state": states[state] if state < len(states) else str(state),
            "error": words[4], "raw_error": words[5], "generation": u32(6),
            "cycles": u32(8), "p_outcome": words[14], "q_outcome": words[15],
            "fb_error": words[16], "nominal_ms": u32(20), "connected": bool(words[28])}


def run(*, linux_device: str, data_file: Path, duration_s: float = 300,
        interval_s: float = 1, memory_reader=None, monotonic=None,
        sleep=None, now=None, show_status: bool = False) -> dict:
    """Append finite read-only USB snapshots to the one device record.

    duration_s is .1..3600 host seconds and interval_s is .1..5 seconds.
    Per-transfer timeout is1000ms. Existing USB OS setup can exceed that bound;
    this function never retries device writes because it performs none. Reader
    failures stop the monitor and leave PLC execution independent. CPU/Modbus
    restart belongs to the PLC application, not this observer.
    """
    if not re.fullmatch(r"\d{1,3}:\d{1,3}", linux_device):
        raise ValueError("explicit Linux BUS:ADDRESS required")
    if not .1 <= duration_s <= 3600 or not .1 <= interval_s <= 5:
        raise ValueError("duration .1..3600s; interval .1..5s")
    if not data_file.parent.is_dir() or data_file.is_symlink():
        raise ValueError("ordinary data file and existing parent required")
    if data_file.exists():
        with data_file.open(newline="", encoding="utf-8") as stream:
            if next(csv.reader(stream), None) != list(FIELDS):
                raise ValueError("existing CSV header differs; never overwrite it")
    else:
        with data_file.open("x", newline="", encoding="utf-8") as stream:
            csv.writer(stream).writerow(FIELDS)
    if memory_reader is None:
        # Private target code is loaded only when actual monitoring is called.
        sys.path.insert(0, str(PROJECT))
        sys.path.insert(0, str(PROJECT/"python"))
        from tools.read_easy521_usb_memory import read_memory
        memory_reader = read_memory
    clock, pause = monotonic or time.monotonic, sleep or time.sleep
    current_time = now or (lambda: datetime.now(BEIJING))
    started = clock()
    previous_generation = None
    previous_publication = None
    known_ack = [None, None]
    rows = 0
    with data_file.open("a", newline="", encoding="utf-8") as stream:
        writer = csv.writer(stream)
        while clock()-started < duration_s:
            began = clock()
            raw = memory_reader(execute=True, transport="linux-native",
                profile="bess-client-io", linux_device=linux_device,
                timeout_ms=1000, detach_kernel_driver=True)
            if raw.get("ok") is not True:
                return {"ok":False,"status":"USB-read-failed","rows":rows,
                        "error":raw.get("diagnostics",raw.get("error"))}
            try:
                context = decode(raw.get("value_candidate",{}).get("words",[]))
            except ValueError as error:
                # A new session has no computed joint context yet. Keep the
                # observer alive and leave measurements/ACKs unavailable.
                if show_status: print("STATUS context unavailable: " + str(error), flush=True)
                context = dict(generation=0, cycles=0, valid=False,
                               input=[0]*4, ack=[0,0], outcomes=[0,0])
            generation = context["generation"]
            if previous_generation is not None and generation < previous_generation:
                known_ack = [None,None]  # A new PLC session is not an old ACK.
            fresh = context["valid"] and generation != previous_generation
            for channel in (0,1):
                if context.get("confirmed_history") or context["outcomes"][channel] == 2 or context["cycles"] > 0:
                    known_ack[channel] = context["ack"][channel]
            measured = context["input"] if fresh else [None]*4
            row = [current_time().astimezone(BEIJING).isoformat(timespec="microseconds"),
                   measured[0],measured[3],measured[1],measured[2],*known_ack]
            writer.writerow(row);stream.flush();rows += 1
            previous_generation = generation
            if show_status:
                observed = memory_reader(execute=True, transport="linux-native",
                    profile="bess-client-diagnostics", linux_device=linux_device,
                    timeout_ms=1000, detach_kernel_driver=True)
                try:
                    if observed.get("ok") is not True:
                        raise ValueError("diagnostic USB read failed")
                    status = decode_diagnostics(observed.get("value_candidate", {}).get("words", []))
                    publication = status["publication"]
                    status["scan_advancing"] = None if previous_publication is None else publication != previous_publication
                    previous_publication = publication
                    status["timestamp_beijing"] = current_time().astimezone(BEIJING).isoformat(timespec="milliseconds")
                    print("STATUS " + json.dumps(status, ensure_ascii=False), flush=True)
                except ValueError as error:
                    print("STATUS unavailable: " + str(error), flush=True)
            print(",".join("" if v is None else str(v) for v in row), flush=True)
            pause(max(0,min(interval_s-(clock()-began), duration_s-(clock()-started))))
    return {"ok":True,"status":"completed","rows":rows,"data_file":str(data_file)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--execute",action="store_true")
    parser.add_argument("--linux-device")
    parser.add_argument("--data-file",type=Path,default=PROJECT/"data/plc_70ca4d96c9f4.csv")
    parser.add_argument("--duration-s",type=float,default=300)
    parser.add_argument("--interval-s",type=float,default=1)
    parser.add_argument("--show-status",action="store_true",help="display read-only scan/Modbus diagnostics; never save a second log")
    args=parser.parse_args()
    if not args.execute:
        print("preview: USB read-only; one device CSV; no CPU or Modbus writes")
        return 0
    result=run(linux_device=args.linux_device or "",data_file=args.data_file,
               duration_s=args.duration_s,interval_s=args.interval_s,show_status=args.show_status)
    if not result["ok"]:
        print(result,file=sys.stderr)
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
