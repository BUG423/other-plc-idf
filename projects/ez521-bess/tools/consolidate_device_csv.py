#!/usr/bin/env python3
"""Consolidate existing private observations into the sole device CSV.

This offline file converter never contacts a PLC, changes CPU mode or computes
control commands. Inputs are the earlier canonical snapshot CSV or this tool's
seven-column CSV; output is one timestamped input/output file. Stale/unavailable
inputs are left blank. Outputs are the latest independently reported per-channel
ACK values; initial zero without an ACK is left blank. It cannot reconstruct
unobserved transactions or the physical storage-device response.
"""
from __future__ import annotations

import argparse
import csv
from datetime import datetime
import math
from pathlib import Path
import tempfile
from zoneinfo import ZoneInfo

FIELDS = ("timestamp_beijing", "voltage", "loading", "active_power",
          "reactive_power", "p_cmd", "q_cmd")
BEIJING = ZoneInfo("Asia/Shanghai")


def number(value: str | None) -> str:
    """Return a finite numeric source spelling, otherwise an unavailable cell."""
    if value is None or value.strip() == "":
        return ""
    candidate = value.strip()
    try:
        return candidate if math.isfinite(float(candidate)) else ""
    except ValueError:
        return ""


def timestamp(value: str) -> tuple[datetime, str]:
    """Parse an explicitly zoned ISO timestamp and express it in Beijing time."""
    parsed = datetime.fromisoformat(value.strip().replace("Z", "+00:00"))
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError("source timestamp must contain an explicit timezone")
    local = parsed.astimezone(BEIJING)
    return local, local.isoformat(timespec="microseconds")


def convert(sources: list[Path], destination: Path, *, replace: bool = False) -> dict:
    """Convert bounded existing rows, deduplicate exact observations, and sort.

    ``sources`` are explicit ordinary CSV files, ``destination`` is the single
    device record. A preexisting destination requires ``replace=True``; source
    files are never deleted or changed. Output installation is atomic, and an
    invalid timestamp/header raises before replacing any existing output.
    """
    if not sources or not destination.parent.is_dir():
        raise ValueError("explicit sources and an existing output parent are required")
    if destination.exists() and not replace:
        raise ValueError("destination already exists; use explicit --replace")
    unique: dict[tuple[str, ...], tuple[datetime, dict]] = {}
    source_rows = 0
    for source in sources:
        acknowledgements: dict[str, dict[str, str]] = {}
        with source.open(newline="", encoding="utf-8-sig") as stream:
            reader = csv.DictReader(stream)
            simple = tuple(reader.fieldnames or ()) == FIELDS
            if not simple and not {"timestamp_shanghai", "monitor_run_id", "Vpu",
                                   "Pline", "Qline", "loading", "last_ack_Pcmd",
                                   "last_ack_Qcmd"}.issubset(reader.fieldnames or ()):
                raise ValueError(f"unsupported CSV header: {source}")
            for row in reader:
                source_rows += 1
                parsed, label = timestamp(row["timestamp_beijing"] if simple else row["timestamp_shanghai"])
                if simple:
                    result = {name: number(row.get(name)) for name in FIELDS[1:]}
                else:
                    fresh = row.get("input_fresh", "").lower() == "true"
                    available = row.get("input_status") == "available" and fresh
                    result = {name: number(row.get(source_name)) if available else ""
                              for name, source_name in (("voltage", "Vpu"),
                                  ("loading", "loading"), ("active_power", "Pline"),
                                  ("reactive_power", "Qline"))}
                    session = acknowledgements.setdefault(row["monitor_run_id"], {})
                    try:
                        completed = int(row.get("completed_cycles") or 0)
                    except ValueError:
                        completed = 0
                    for channel in ("P", "Q"):
                        reported = number(row.get(f"last_ack_{channel}cmd"))
                        acknowledged = row.get(f"{channel.lower()}_outcome") == "ACKNOWLEDGED"
                        if reported and (acknowledged or completed > 0):
                            session[channel] = reported
                        result[f"{channel.lower()}_cmd"] = session.get(channel, "")
                result = {"timestamp_beijing": label, **result}
                key = tuple(result[name] for name in FIELDS)
                unique[key] = (parsed, result)
    ordered = sorted(unique.values(), key=lambda item: (item[0], tuple(item[1][n] for n in FIELDS)))
    with tempfile.NamedTemporaryFile(mode="w", newline="", encoding="utf-8",
                                     dir=destination.parent, prefix=".device-csv-",
                                     delete=False) as stream:
        temporary = Path(stream.name)
        writer = csv.DictWriter(stream, fieldnames=FIELDS)
        writer.writeheader()
        writer.writerows(row for _, row in ordered)
    temporary.replace(destination)
    return {"source_rows": source_rows, "output_rows": len(ordered),
            "duplicate_rows_removed": source_rows-len(ordered), "output": str(destination)}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, action="append", required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--replace", action="store_true")
    args = parser.parse_args()
    result = convert(args.source, args.output, replace=args.replace)
    print(f"{result['output_rows']} rows -> {result['output']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
