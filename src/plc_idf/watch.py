"""Source-bound, read-only observation of one PLC-IDF application.

Local projects use the existing monitor or verified scan evidence. An external
project must explicitly implement the monitor contract and be trusted by the
operator. Only --execute polls it. Browser requests never trigger operations.
No scan, device command or adapter code runs when reading an existing replay.
"""
from __future__ import annotations

import hashlib
import re
import secrets
from pathlib import Path

from . import verification as vr
from .open_contract import validate_signals, validate_value
from .watch_logic import logic_model
from .watch_server import present

MAX_REPLAY_BYTES = 64 * 1024 * 1024


def _projection(source):
    """Show the same ordered control regions in both viewer and editor.

    Only explicit site marks describe execution. In particular, showing the
    body of a loop cannot assert that it ran or that a contact was sampled.
    The older read-only parser also covers non-editable source fragments.
    """
    from .edit_units import analyze_unit
    from .backends.watch import BLOCK_PINS, WATCH_TYPES
    graph = analyze_unit(source)
    if not graph["networks"]:
        return {"declared":{}, **logic_model(source, dynamic=True)}
    declared = {}
    for name, kind in graph["types"].items():
        if kind in WATCH_TYPES:
            declared[name] = kind
        elif kind in BLOCK_PINS:
            declared.update({name+"."+pin: typ for pin, typ in BLOCK_PINS[kind].items()})
    for n in graph["networks"]:
        if n["kind"] == "block" and not n.get("procedure"):
            for k in (*n["inputs"], *n["results"]):
                if k not in n.get("inouts", {}):
                    declared.setdefault(n["target"]+"."+k, n["pin_types"][k])
    return {**{k:graph[k] for k in ("networks", "references", "warnings", "indexed")},
            "declared": declared}


def _project(root, manifest, mode):
    from .plcopen_vendor import project_catalog, vendor_scope, catalog_hash
    source = vr._read(root / manifest["source"], 1024 * 1024).decode("utf-8-sig")
    source = source.replace("\r\n", "\n").replace("\r", "\n")
    external = manifest["schema_version"] == 3
    default_signals = ({} if mode == "offline" else None) if external else vr.LEGACY_SIGNALS
    signals = validate_signals(manifest.get("signals", default_signals))
    task = manifest.get("task", {})
    if not isinstance(task, dict):
        raise ValueError("task must be an object")
    cycle = task.get("cycle_ms")
    if cycle is not None and (type(cycle) is not int or cycle <= 0):
        raise ValueError("task.cycle_ms must be a positive integer")
    catalog = project_catalog(root)
    with vendor_scope(catalog):
        graph = _projection(source)
    if catalog:
        graph.update(vendor_catalog_sha256=catalog_hash(catalog), vendor_execution_verified=False)
    return {"project": manifest["name"], "mode": mode, "source": source,
            "source_sha256": hashlib.sha256(source.encode()).hexdigest(),
            "target": manifest["target"]["id"] if external else "open-linux",
            "signals": signals, "cycle_ms": cycle, **graph}


def _frame(sample):
    # Only validated data goes to the view. No local paths, options, stdout,
    # adapter diagnostics or deployment records are shared with the browser.
    values = {name.upper(): value for name, value in sample["values"].items()}
    for name, value in sample.get("watch", {}).items():
        if name.upper() in values:
            raise ValueError("watch observations must not shadow a signal")
        values[name.upper()] = value
    return {"scan": sample["scan_count"], "elapsed_ms": sample["elapsed_ns"] / 1e6,
            "values": values, **({"trace": sample["trace"], "trace_dropped": sample["trace_dropped"]}
                                 if "trace" in sample else {})}


def _replay(data, report, backend, manifest):
    """Bind historical frames to project, report, and the original scan evidence."""
    from .backends.open_linux import _validate_sample, PROFILE, SIGNALS_PROFILE

    if (not isinstance(report, dict) or report.get("schema") != vr.REPORT_SCHEMA
            or report.get("status") not in ("verified", "failed")
            or report.get("stage") not in ("complete", "assertions")
            or report.get("source_sha256") != data["source_sha256"]
            or report.get("signals") != data["signals"]):
        raise ValueError("replay needs a completed verification with matching source and signals")
    identities = vr._hashes(report)
    build = report.get("build")
    scenarios = report.get("scenarios")
    if (not isinstance(build, dict) or not isinstance(scenarios, list)
            or not 1 <= len(scenarios) <= vr.MAX_SCENARIOS):
        raise ValueError("missing build or scenarios in verification report")
    vr._hashes(build, identities)
    bindings = report.get("input_hashes")
    if not isinstance(bindings, dict) or not isinstance(bindings.get("scenarios"), dict):
        raise ValueError("scenario binding missing in verification report")
    if (type(build.get("watch_omitted", 0)) is not int or not isinstance(build.get("watch_types", {}), dict)
            or not isinstance(report.get("created_at"), str)
            or not isinstance(bindings["scenarios"].get("sha256"), str)):
        raise ValueError("invalid verification metadata")
    data.update(identities, traces=[], created_at=report.get("created_at"),
                scenarios_sha256=bindings["scenarios"].get("sha256"),
                trace_sites=build.get("trace_sites"), watch_types=build.get("watch_types", {}),
                watch_limited=build.get("watch_limited", False), omitted=build.get("watch_omitted", 0))
    remaining = MAX_REPLAY_BYTES
    for case in scenarios:
        if (not isinstance(case, dict) or not isinstance(case.get("name"), str)
                or case.get("status") not in ("verified", "failed")
                or not isinstance(case.get("evidence"), dict)
                or not isinstance(case.get("run_id"), str)
                or not re.fullmatch("[a-f0-9]{32}", case["run_id"])):
            raise ValueError("invalid replay scenario")
        run_id, evidence = case["run_id"], case["evidence"]
        # Never follow an arbitrary path from a report. A state directory can
        # be relocated, but the run ID and digest must remain identical.
        path = backend.state_dir / "replays" / run_id / "samples.jsonl"
        if path.resolve() != path:
            raise ValueError("replay evidence must not traverse a symlink")
        raw = vr._read(path, remaining)
        remaining -= len(raw)
        if (not raw.endswith(b"\n") or vr._sha(raw) != evidence.get("sha256")
                or len(raw) != evidence.get("bytes")):
            raise ValueError("replay evidence incomplete or changed")
        record = {**identities, "schema": "plcidf.open-linux.replay.v1", "run_id": run_id,
                  "profile": SIGNALS_PROFILE if "signals" in manifest else PROFILE,
                  "sample_schema": 2, "signals": data["signals"], "cycle_ms": data["cycle_ms"],
                  "trace_sites": build.get("trace_sites"), "watch_types": build.get("watch_types")}
        lines = raw.splitlines()
        if len(lines) != evidence.get("samples") or not 1 <= len(lines) <= vr.MAX_FRAMES_PER_SCENARIO:
            raise ValueError("invalid replay length")
        frames = []
        for index, line in enumerate(lines, 1):
            sample = _validate_sample(vr._json(line), record, scan_count=index)
            if (sample["elapsed_ns"] != (index - 1) * data["cycle_ms"] * 1_000_000
                    or sample["state"] != ("completed" if index == len(lines) else "replaying")):
                raise ValueError("invalid replay time or state")
            frames.append(_frame(sample))
        data["traces"].append({"name": case["name"], "run_id": run_id,
                               "passed": case["status"] == "verified", "frames": frames})


def _local_reader(data, backend, run_id):
    def read():
        report = backend.monitor(run_id)
        if (report["source_sha256"] != data["source_sha256"]
                or report["signals"] != data["signals"]
                or report["run_id"] != run_id):
            raise ValueError("run source, session or signals differ from the selected project")
        if report["bundle_integrity"] == "verified" and "build_hash" not in data:
            # A read-only --run-id viewer can poll at a different rate than
            # the original runtime. Expire samples at the producer's limit.
            data["runtime_sample_ms"] = report.get("sample_interval_ms", data["interval_ms"])
            data.update(vr._hashes(report), trace_sites=report.get("trace_sites"), watch_types=report["watch_types"],
                        watch_limited=report.get("watch_limited", False), omitted=report.get("watch_omitted", 0))
        if not report["ok"] or report["bundle_integrity"] != "verified":
            return {"status": report["status"], "frame": None}
        sample = report["sample"]
        if (sample.get("schema_version") != 2
                or sample["cycle_ns"] != data["cycle_ms"] * 1_000_000):
            raise ValueError("watch requires a matching typed runtime, rebuild the project")
        vr._hashes(report, data)
        status = sample["state"]
        return {"status": status, "frame": _frame(sample),
                "age_ms": round(report["sample_age_s"] * 1000)}
    data["run_id"] = run_id
    return read


def _adapter_reader(data, request):
    """Poll trusted read-only monitor results, never retry a failed operation."""
    interface_only = data.get("interfaces_only", False)
    last = None

    def read():
        nonlocal last
        response = request()
        item = response.get("adapter_result") or {}
        sample = item.get("sample") if isinstance(item, dict) else None
        if (response.get("ok") is not True or not isinstance(item, dict)
                or item.get("ok") is not True or item.get("read_only") is not True
                or not isinstance(sample, dict)):
            raise ValueError("adapter must supply a successful read_only monitor sample")
        if interface_only:
            # No assumption of an ST mapping, build identity or atomic scan.
            # The local observer nonce must never stand in for a PLC boot ID.
            if item.get("interfaces_only") is not True or "source_sha256" not in sample:
                raise ValueError("adapter must explicitly report interface-only mode")
            declared = validate_signals(item.get("signals"))
            if not any(declared.values()) or data.get("signals", declared) != declared:
                raise ValueError("monitor interface contract missing or changed")
        else:
            declared = data["signals"]
            if item.get("interfaces_only"):
                raise ValueError("interface-only samples cannot be overlaid on ST")
        contract = {**declared["inputs"], **declared["outputs"]}
        session, scan = sample.get("run_id"), sample.get("scan_count")
        if (not isinstance(session, str) or not 1 <= len(session) <= 128
                or type(scan) is not int or not 0 <= scan < 2**53
                or sample.get("source_sha256") != data["source_sha256"]
                or session != data.get("run_id", session)):
            raise ValueError("monitor sample session, scan or normalized ST hash mismatch")
        values = sample.get("values")
        age, elapsed = sample.get("age_ms"), sample.get("elapsed_ms")
        if (not isinstance(values, dict) or values.keys() - contract.keys()
                or type(age) is not int or not 0 <= age < 2**53
                or type(elapsed) is not int or not 0 <= elapsed < 2**53):
            raise ValueError("adapter requires declared values and nonnegative age_ms/elapsed_ms")
        frame = {"scan": scan, "elapsed_ms": elapsed,
                 "values": {name.upper(): None if values.get(name) is None
                            else validate_value(values[name], kind)
                            for name, kind in contract.items()}}
        if last and (scan < last["scan"] or elapsed < last["elapsed_ms"]
                     or (scan == last["scan"] and frame != last)):
            raise ValueError("inconsistent adapter scan sequence")
        data["signals"] = declared
        data["run_id"] = session
        last = frame
        stale = age > max(500, 3 * data["interval_ms"])
        return {"status": "stale-unverified" if stale else "running",
                "frame": None if stale else frame, "age_ms": age}

    return read


def watch_project(root, manifest, backend, args):
    """Run a CLI watch session, or return its preview / new HTML file receipt.

    root is a checked project directory. Only --verify creates a new local
    execution in a read-only view. Editors may also explicitly launch a
    local session, which is the default for dev on a memory-only project.
    Polling intervals are in ms, call deadlines in seconds.
    Invalid inputs raise ValueError, file/socket failures raise OSError.
    """
    editing = args.command in ("edit", "dev")
    interfaces = getattr(args, "interfaces", False)
    live = getattr(args, "live", False)
    if interfaces and (backend is not None or editing):
        raise ValueError("--interfaces requires a schema3 watch project")
    if live and (backend is None or not 1 <= args.duration <= 3600 or args.options):
        raise ValueError("--live requires a local project and duration of 1..3600 seconds")
    if editing:
        args.output = None
    if args.trace and not (args.verify or live):
        raise ValueError("--trace is a build option, use it with --verify or build")
    if not 100 <= args.sample_ms <= 10000 or not 0 <= args.port <= 65535 or not 0 < args.timeout <= 30:
        raise ValueError("watch needs 100..10000 ms, port 0..65535 and timeout in (0,30] seconds")
    if args.report and not args.replay:
        raise ValueError("--report is only for --replay")
    if args.output and (not (args.replay or args.verify) or args.port):
        raise ValueError("--output requires --verify or --replay and no --port")
    if args.output and (args.output.suffix.lower() != ".html" or args.output.is_symlink()
                        or args.output.exists() or not args.output.parent.is_dir()):
        raise ValueError("--output must be a new .html file under an existing directory")
    reader = None
    if args.command == "dev" and args.verify and manifest["schema_version"] == 3:
        # Validate the original document before the isolated editor replay.
        # Never dispatch a device adapter or write a local report into it.
        data = _project(root, manifest, "offline")
    elif live:
        data = _project(root, manifest, "live")
    elif editing and not (args.run_id or args.verify or args.replay or args.execute):
        if args.options:
            raise ValueError("adapter options require edit --execute")
        data = _project(root, manifest, "offline")
    elif backend is None:
        from .project_adapter import load_project, perform
        if args.run_id or args.replay or args.verify:
            raise ValueError("external targets support watch via monitor only")
        project = load_project(root)
        options = {} if not args.options else vr._json(vr._read(args.options, 1024 * 1024))
        if type(options) is not dict:
            raise ValueError("--options must contain one JSON object")

        if interfaces:
            if {"watch_interfaces", "watch_session"} & options.keys():
                raise ValueError("interface mode owns the watch session")
            options.update(watch_interfaces=True, watch_session=secrets.token_hex(16))

        def request():
            return perform(project, "monitor", execute=args.execute, options=options, timeout_s=args.timeout)

        if not args.execute:
            return request()
        if interfaces:
            data = {"mode": "adapter", "project": manifest["name"], "target": project["target_id"],
                    "source": "", "source_sha256": None, "run_id": options["watch_session"],
                    "interfaces_only": True, "networks": [], "references": [],
                    "warnings": ["仅接口快照 · 未验证设备身份和运行源码 · 读数可能来自不同扫描，时间由适配器报告。"]}
        else:
            data = _project(root, manifest, "adapter")
        reader = _adapter_reader(data, request)
    elif args.execute or args.options:
        raise ValueError("--execute and --options are only for project adapters")
    elif args.run_id:
        data = _project(root, manifest, "live")
        reader = _local_reader(data, backend, args.run_id)
    elif args.verify or args.replay:
        data = _project(root, manifest, "replay")
        if args.verify:
            report = vr.verify_project(root, backend, timeout_s=args.timeout, trace=args.trace,
                                       report_path=root / ".plcidf" / "verification.json")
            if report.get("stage") not in ("complete", "assertions") or not report.get("report_written"):
                return report
        else:
            path = args.report or Path(".plcidf/verification.json")
            report = vr._json(vr._read(root / path, MAX_REPLAY_BYTES))
        _replay(data, report, backend, manifest)
    else:
        raise ValueError("choose --run-id, --verify or --replay for a local project")
    data["interval_ms"] = args.sample_ms
    if editing:
        from .editor import serve_editor
        return serve_editor(root, manifest, backend, data, reader, args)
    return present(data, reader, port=args.port, output=args.output, as_json=args.json)
