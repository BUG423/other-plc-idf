"""Develop one PLC application. Start with init, dev, verify and deploy.

The built-in target is a local Linux/macOS MatIEC runtime. Device implementations
belong to external applications through schema3 project adapters. A preview
never imports an adapter; explicit execution is bounded and never retried.
Neither local executables nor graphical exports are device firmware.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys

from . import __version__
from .artifacts import write_record
from .config import find_project_root, load_config, runtime_asset
from .open_project import check_any_project, create_open_project
from .targets import BuildRequestV2, get_profile, list_profiles, local_runtime_locator


def build_parser() -> argparse.ArgumentParser:
    """Build the parser without importing project code or probing a device."""
    parser = argparse.ArgumentParser(prog="plcidf", description=__doc__)
    parser.add_argument("--version", action="version", version=f"plcidf {__version__}")
    parser.add_argument("--config", metavar="FILE", help="Optional SDK TOML options")
    parser.add_argument("-C", "--project-dir", metavar="DIR", help="Application directory")
    commands = parser.add_subparsers(dest="command", required=True)

    def common(p, *, local=False, project=False, adapter=False):
        p.add_argument("--config", default=argparse.SUPPRESS, metavar="FILE")
        p.add_argument("--json", action="store_true", help="One machine-readable result")
        if project:
            p.add_argument("--project", metavar="DIR", help="Application directory")
        if local or adapter:
            p.add_argument("--target", help="Check the selected target against the project")
        if local:
            p.add_argument("--toolchain-dir", metavar="DIR")
            p.add_argument("--state-dir", metavar="DIR")
        if adapter:
            p.add_argument("--execute", action="store_true", help="Execute instead of preview")
            p.add_argument("--options", type=Path, help="Project adapter JSON options file")
            p.add_argument("--timeout", type=float, default=60, help="Adapter deadline in seconds")

    for name in ("new", "init"):
        p = commands.add_parser(name, help="Create a local ST application or an external target scaffold")
        p.add_argument("path", nargs="?", default=".")
        p.add_argument("--name")
        p.add_argument("--template", choices=("counter", "motor", "structured", "bindings"),
                       help="Local project template (default: counter)")
        p.add_argument("--cycle-ms", type=int, default=20)
        p.add_argument("--target", default="open-linux", help="open-linux or a new project adapter ID")
        common(p)
        p.set_defaults(handler=_cmd_new)
    p = commands.add_parser("check", help="Check the offline application contract")
    p.add_argument("path", nargs="?")
    common(p)
    p.set_defaults(handler=_cmd_check)

    for name in ("build", "flash", "run", "stop", "monitor", "doctor"):
        p = commands.add_parser(name, help=f"{name.capitalize()} the selected project target")
        common(p, local=True, project=True, adapter=True)
        if name in ("build", "flash", "run"):
            p.add_argument("--manifest", metavar="FILE", help="Local build/release manifest or pointer")
        if name == "build":
            p.add_argument("--source", metavar="FILE", help="Explicit local ST source")
            p.add_argument("--trace", action="store_true", help="Record statement events in the local runtime")
            p.add_argument("--build-dir", metavar="DIR")
            p.add_argument("--cycle-ms", type=int)
        if name in ("run", "monitor"):
            p.add_argument("--duration", type=float, default=5)
            p.add_argument("--sample-ms", type=int, default=100)
        if name in ("monitor", "stop"):
            p.add_argument("--run-id", help="Local runtime execution ID")
        p.set_defaults(handler=_cmd_operation)

    p = commands.add_parser("deploy", help="Build, flash and start this project in order (preview by default)")
    common(p, local=True, project=True, adapter=True)
    p.add_argument("--no-start", action="store_true", help="Stop the workflow after application deployment")
    p.add_argument("--watch", action="store_true", help="Attach the read-only ladder to the new run")
    p.add_argument("--port", type=int, default=0, help="Loopback port for --watch (default: automatic)")
    p.add_argument("--sample-ms", type=int, default=100, help="Local sample or monitor interval in ms")
    p.add_argument("--duration", type=float, help="Local process lifetime in seconds (default: 600)")
    p.add_argument("--trace", action="store_true", help="Instrument local ST statements")
    p.set_defaults(handler=_cmd_deploy)
    p = commands.add_parser("targets", help="Show profiles and the selected project's declared operations offline")
    common(p, project=True)
    p.set_defaults(handler=_cmd_targets)
    p = commands.add_parser("toolchain", help="Validate or explicitly install the local compiler")
    common(p, local=True)
    p.add_argument("--install", action="store_true")
    p.add_argument("--local-autotools", action="store_true")
    p.set_defaults(handler=_cmd_toolchain)
    p = commands.add_parser("verify", help="Build and replay requirement-based local ST scenarios")
    p.add_argument("path", nargs="?")
    common(p, local=True)
    p.add_argument("--scenarios")
    p.add_argument("--trace", action="store_true", help="Record MAIN statement events during local replay")
    p.add_argument("--build-dir")
    p.add_argument("--report")
    p.add_argument("--timeout", type=float, default=5)
    p.set_defaults(handler=_cmd_verify)
    for name, description in (("dev", "Open the live local editor, or edit an external target offline"),
                              ("watch", "Read-only ST, ladder and timeline"),
                              ("edit", "Edit ST and ladder together in a local browser")):
        p = commands.add_parser(name, help=description)
        if name == "dev":
            p.add_argument("--no-trace", action="store_true", help="Disable local statement tracing")
        else:
            p.add_argument("--trace", action="store_true", help="Record local statement events with --verify or --live")
        common(p, local=True, project=True)
        mode = p.add_mutually_exclusive_group()
        mode.add_argument("--run-id", help="Observe an existing local runtime")
        mode.add_argument("--verify", action="store_true", help="Compile and replay local scenarios for viewing")
        mode.add_argument("--replay", action="store_true", help="Read existing verification evidence")
        mode.add_argument("--execute", action="store_true", help="Poll a trusted project adapter's monitor only")
        p.add_argument("--options", type=Path, help="Project adapter JSON options file")
        p.add_argument("--report", type=Path, help="Verification report for --replay")
        if name == "watch":
            p.add_argument("--output", type=Path, help="Create a new standalone replay HTML instead of serving")
            p.add_argument("--interfaces", action="store_true", help="Adapter I/O only, with no ST binding")
        else:
            if name == "dev":
                mode.add_argument("--offline", action="store_true", help="Edit without starting a runtime")
            else:
                mode.add_argument("--live", action="store_true", help="Build and observe a fresh memory-only local runtime")
            p.add_argument("--duration", type=float, default=600, help="Limit a new local run to 1..3600 seconds")
        p.add_argument("--port", type=int, default=0, help="Loopback HTTP port, 0 selects a free port")
        p.add_argument("--sample-ms", type=int, default=250, help="Live observation interval in ms (100..10000)")
        p.add_argument("--timeout", type=float, default=5, help="Per adapter call or scenario deadline in seconds")
        p.set_defaults(handler=_cmd_watch)
    p = commands.add_parser("clean", help="Preview or remove local open-linux build snapshots")
    common(p, local=True, project=True)
    p.add_argument("--build-dir", metavar="DIR")
    p.add_argument("--execute", action="store_true", help="Delete instead of preview")
    p.set_defaults(handler=_cmd_clean)
    from .model_cli import configure_parser
    p = commands.add_parser("model", help="Inspect an explicit SLX ZIP without MATLAB")
    configure_parser(p)
    p.set_defaults(handler=_cmd_model)
    p = commands.add_parser("ladder", help="Exchange ST with PLCopen XML or PLC-IDF structured LD")
    actions = p.add_subparsers(dest="ladder_action", required=True)
    action = actions.add_parser("import", help="Convert LD XML or structured .ld.json to a new ST file")
    action.add_argument("source", type=Path)
    out = action.add_mutually_exclusive_group(required=True)
    out.add_argument("--output", type=Path)
    out.add_argument("--new-project", type=Path)
    action.add_argument("--program-name")
    action.add_argument("--cycle-ms", type=int)
    action.add_argument("--map-io", action="store_true", help="Explicitly map supported Boolean I/O addresses to local memory")
    action.add_argument("--portable", action="store_true",
                        help="Translate explicit jumps and supported recursive calls to same-scan ST loops for MatIEC")
    action.add_argument("--vendor", type=Path, metavar="CATALOG",
                        help="Resolve external XML blocks with a local JSON signature catalog")
    common(action)
    action.set_defaults(handler=_cmd_import)
    action = actions.add_parser("export")
    action.add_argument("source", type=Path)
    action.add_argument("--output-dir", required=True, type=Path)
    action.add_argument("--program-name")
    action.add_argument("--vendor", type=Path, metavar="CATALOG",
                        help="Use a local JSON signature catalog with --plcopen")
    formats = action.add_mutually_exclusive_group()
    formats.add_argument("--extended", action="store_true",
                         help="Ordered Boolean networks, XOR, self-hold and conditional set/reset")
    formats.add_argument("--plcopen", action="store_true",
                         help="TC6 XML / SVG including typed data, branches, jumps and loops")
    formats.add_argument("--typed", action="store_true",
                         help="Typed IEC operations, stateful blocks and periodic task")
    formats.add_argument("--structured", action="store_true",
                         help="PLC-IDF structured networks and control flow in program.ld.json")
    common(action)
    action.set_defaults(handler=_cmd_ladder)
    return parser


def _project_dir(args):
    return find_project_root(getattr(args, "project", None) or args.project_dir)


def _open_paths(args):
    cache = Path.home() / ".cache" / "plcidf"
    toolchain = Path(args.toolchain_dir or os.environ.get(
        "PLCIDF_OPEN_LINUX_TOOLCHAIN", str(cache / "matiec"))).expanduser().resolve()
    state = Path(args.state_dir or os.environ.get(
        "PLCIDF_OPEN_LINUX_STATE", str(_project_dir(args) / ".plcidf" / "runtime"))).expanduser().resolve()
    return toolchain, state


def _open_backend(args):
    from .backends.open_linux import OpenLinuxBackend
    toolchain, state = _open_paths(args)
    return OpenLinuxBackend(toolchain_dir=toolchain, state_dir=state)


def _exit_code(report):
    """Keep compiler deadline failures distinguishable for automation."""
    if report.get("ok") is True:
        return 0
    return 124 if report.get("error_code") == "E_TIMEOUT" else 1


def _emit(args, result, *, target=None):
    report = dict(result)
    report.setdefault("schema_version", 3)
    report.setdefault("command", args.command)
    if target is not None:
        report.setdefault("target", target)
    print(json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False))
    return _exit_code(report)


def _cmd_new(args, cfg=None):
    path = _project_dir(args) if args.path == "." else Path(args.path).expanduser()
    if args.target != "open-linux":
        if args.template:
            raise ValueError("--template selects local open-linux examples only")
        from .workflow.scaffold import create_adapter_project
        return _emit(args, create_adapter_project(path, target=args.target, name=args.name,
                                                  cycle_ms=args.cycle_ms), target=args.target)
    return _emit(args, create_open_project(path, name=args.name,
                 cycle_ms=args.cycle_ms, template=args.template or "counter").as_dict(), target="open-linux")


def _cmd_check(args, cfg=None):
    return _emit(args, check_any_project(args.path or _project_dir(args)).as_dict())


def _selected_project(args):
    """Infer a target from one application; --target is a consistency check."""
    root = _project_dir(args)
    if (root / "plcidf.json").is_file():
        checked = check_any_project(root)
        if not checked.ok:
            raise ValueError("invalid project: " + "; ".join(item.message for item in checked.diagnostics))
        data = checked.manifest
        selected = data.get("profile_id") if data.get("schema_version") == 2 else data["target"]["id"]
        if args.target is not None and args.target != selected:
            raise ValueError(f"--target {args.target!r} conflicts with project target {selected!r}")
        return root, data, selected
    selected = args.target or "open-linux"
    if selected != "open-linux":
        raise ValueError("a device target requires its application plcidf.json")
    return root, None, selected


def _cmd_operation(args, cfg=None):
    root, manifest, target = _selected_project(args)
    if manifest is not None and manifest.get("schema_version") == 3:
        if getattr(args, "trace", False):
            raise ValueError("--trace requires a local open-linux build")
        from .project_adapter import load_project, perform
        options = {} if args.options is None else json.loads(args.options.read_text(encoding="utf-8"))
        if type(options) is not dict:
            raise ValueError("--options must contain one JSON object")
        for key in ("manifest", "source", "build_dir", "cycle_ms", "run_id", "duration", "sample_ms"):
            value = getattr(args, key, None)
            if value is not None:
                options.setdefault(key, value)
        return _emit(args, perform(load_project(root), args.command, execute=args.execute,
                                  options=options, timeout_s=args.timeout), target=target)
    if args.options is not None:
        raise ValueError("--options is only used by project-owned adapters")
    profile = get_profile("open-linux")
    backend = _open_backend(args)
    if args.command == "doctor":
        return _emit(args, backend.install(), target=target)
    profile.require(args.command)
    if args.command == "build":
        if args.source:
            if args.project is not None:
                raise ValueError("choose --source or --project")
            source = Path(args.source).expanduser().resolve()
            cycle = args.cycle_ms if args.cycle_ms is not None else 20
            signals = None
            root = source.parent
        else:
            if manifest is None:
                raise ValueError("build requires an application or explicit --source")
            source = root / manifest["source"]
            cycle = manifest["task"]["cycle_ms"]
            signals = manifest.get("signals")
            if args.cycle_ms is not None and args.cycle_ms != cycle:
                raise ValueError("--cycle-ms conflicts with the project manifest")
        build = Path(args.build_dir).expanduser().resolve() if args.build_dir else root / "build"
        BuildRequestV2(source=source, build_dir=build, profile_id=target).validate()
        if not args.execute:
            return _emit(args, {"ok": True, "status": "preview", "executed": False,
                         "device_access": False, "source": str(source), "build_dir": str(build),
                         "cycle_ms": cycle, "trace": args.trace, "signals": signals, "profile": profile.as_dict()}, target=target)
        options = {"cycle_ms": cycle}
        if args.trace:
            options["trace"] = True
        if signals is not None:
            options["signals"] = signals
        result = backend.build(source, build, **options)
        if result.get("ok") and args.manifest:
            write_record(args.manifest, {"schema": "plcidf.bundle-pointer.v2",
                         "manifest_path": result["manifest_path"], "build_hash": result["build_hash"]})
            result["manifest_pointer"] = str(Path(args.manifest).expanduser().resolve())
    elif args.command in ("flash", "run"):
        if not args.manifest:
            raise ValueError(f"local {args.command} requires --manifest")
        path = _open_manifest_path(args.manifest)
        if args.command == "flash":
            result = backend.deploy(path, execute=args.execute)
            result["locator"] = local_runtime_locator(_open_paths(args)[1])
        else:
            result = backend.run(path, duration_s=args.duration, sample_interval_ms=args.sample_ms)
    else:
        if not args.run_id:
            raise ValueError(f"local {args.command} requires --run-id")
        result = backend.monitor(args.run_id) if args.command == "monitor" else backend.stop(args.run_id)
    return _emit(args, result, target=target)


def _open_manifest_path(value):
    """Resolve a verified pointer while keeping bundle-relative paths intact."""
    path = Path(value).expanduser()
    if path.is_file():
        record = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(record, dict) and record.get("schema") == "plcidf.bundle-pointer.v2":
            if set(record) != {"schema", "manifest_path", "build_hash"}:
                raise ValueError("malformed local bundle pointer")
            if not isinstance(record["manifest_path"], str) or not isinstance(record["build_hash"], str):
                raise ValueError("bundle pointer fields must be strings")
            target = Path(record["manifest_path"])
            if not target.is_absolute():
                raise ValueError("bundle pointer requires an absolute manifest_path")
            actual = json.loads(target.read_text(encoding="utf-8"))
            if not isinstance(actual, dict) or not record["build_hash"] or actual.get("build_hash") != record["build_hash"]:
                raise ValueError("bundle pointer no longer matches its build")
            return str(target)
    return value


def _cmd_deploy(args, cfg=None):
    from .workflow.deploy import deploy_project
    root, manifest, target = _selected_project(args)
    if manifest is None:
        raise ValueError("deploy requires a project with plcidf.json")
    backend = _open_backend(args) if manifest["schema_version"] == 2 else None
    result = deploy_project(root, manifest, backend, args)
    if isinstance(result, int):
        return result
    if args.json:
        return _emit(args, result, target=target)
    deployment = result.get("deployment", result)
    origin = "本机内存" if backend else "项目适配器"
    title = "执行结果" if deployment["executed"] else "预览 · 未执行"
    print(f"PLC-IDF · {target} · {origin} · {title}")
    for step in deployment["steps"]:
        print(f"  {step['operation']:<9} {step['status']}")
    if deployment.get("run_id"):
        print("  run_id   " + deployment["run_id"])
    if result.get("error"):
        print(f"  {result['status']} · {result['error']}")
    return _exit_code(result)


def _cmd_targets(args, cfg=None):
    report = {"ok": True, "hardware_checked": False, "device_access": False, "profiles": list_profiles()}
    root = _project_dir(args)
    if (root / "plcidf.json").is_file():
        checked = check_any_project(root)
        if not checked.ok:
            raise ValueError("invalid project: " + "; ".join(item.message for item in checked.diagnostics))
        from .targets import project_capabilities
        report["project"] = project_capabilities(checked.manifest)
    elif args.project or args.project_dir:
        raise ValueError("project capabilities require plcidf.json")
    return _emit(args, report)


def _cmd_toolchain(args, cfg):
    if args.target not in (None, "open-linux"):
        raise ValueError("public toolchain supports open-linux; device compilers belong to projects")
    if args.install:
        script = runtime_asset(cfg.paths.project_root, "tools/bootstrap_open_linux.py")
        argv = [sys.executable, str(script), "--directory", str(_open_paths(args)[0])]
        if args.local_autotools:
            argv.append("--local-autotools")
        # A first install may compile pinned GNU build tools as well as MatIEC on
        # a host without them (stock macOS), so the deadline is generous; later
        # runs reuse the verified cache and return immediately.
        completed = subprocess.run(argv, capture_output=True, text=True, timeout=3600)
        if completed.returncode:
            return _emit(args, {"ok": False, "status": "failed", "stdout": completed.stdout,
                               "stderr": completed.stderr}, target="open-linux")
    return _emit(args, _open_backend(args).install(), target="open-linux")


def _cmd_verify(args, cfg=None):
    from .verification import verify_project
    if args.target not in (None, "open-linux"):
        raise ValueError("scenario verification supports the local open-linux target")
    path = Path(args.path).expanduser().resolve() if args.path else _project_dir(args)
    root = path.parent if path.is_file() else path
    return _emit(args, verify_project(path, _open_backend(args), scenarios_path=args.scenarios,
                 build_dir=args.build_dir, report_path=args.report or root / ".plcidf" / "verification.json",
                 timeout_s=args.timeout, trace=args.trace), target="open-linux")


def _cmd_clean(args, cfg=None):
    root, manifest, target = _selected_project(args)
    if manifest is None:
        raise ValueError("clean requires a local open-linux application with plcidf.json")
    if manifest.get("schema_version") != 2:
        raise ValueError("clean is only implemented for local open-linux projects; "
                         "device targets own their build cleanup")
    source = root / manifest["source"]
    build = Path(args.build_dir).expanduser().resolve() if args.build_dir else root / "build"
    BuildRequestV2(source=source, build_dir=build, profile_id="open-linux").validate()
    return _emit(args, _open_backend(args).clean(build, execute=args.execute), target=target)


def _cmd_model(args, cfg=None):
    from .model_cli import run_args
    return run_args(args)


def _cmd_watch(args, cfg=None):
    from .watch import watch_project
    root, manifest, target = _selected_project(args)
    if manifest is None:
        raise ValueError(f"{args.command} requires a project with plcidf.json")
    backend = _open_backend(args) if manifest["schema_version"] == 2 else None
    if args.command == "dev":
        # Only a memory-only project can auto-start. An external target
        # defaults to offline editing. --execute authorizes monitor alone.
        args.live = backend is not None and not any(
            (args.offline, args.verify, args.replay, args.run_id, args.execute))
        args.trace = (args.live or args.verify) and not args.no_trace
        if backend is None and args.verify:
            if args.options or args.state_dir:
                raise ValueError("external dev --verify uses isolated memory only, without adapter options or state")
            backend = _open_backend(args)
        if args.live or args.verify:
            installed = backend.install()
            if not installed["ok"]:
                raise ValueError(f"{installed['error']}. Run plcidf toolchain --install or use dev --offline.")
    result = watch_project(root, manifest, backend, args)
    return result if isinstance(result, int) else _emit(args, result, target=target)


def _cmd_import(args, cfg=None):
    from .editor import import_file
    return _emit(args, import_file(args))


def _cmd_ladder(args, cfg=None):
    from .ladder import export_files
    from .plcopen_vendor import catalog_hash, load_vendor, vendor_scope
    if args.vendor and not args.plcopen:
        raise ValueError("--vendor requires ladder export --plcopen")
    if args.structured:
        from .editor import export_graph_file
        if args.program_name is not None:
            raise ValueError("structured graphs retain the original program name")
        return _emit(args, export_graph_file(args.source, args.output_dir))
    catalog = load_vendor(args.vendor) if args.vendor else None
    with vendor_scope(catalog):
        result = export_files(args.source, args.output_dir, program_name=args.program_name,
                              extended=args.extended, typed=args.typed, plcopen=args.plcopen)
    if catalog:
        result.update(vendor_catalog_sha256=catalog_hash(catalog), vendor_execution_verified=False)
    result.setdefault("ok", True)
    return _emit(args, result)


def main(argv=None):
    """Return 0 success, 1 failure, 2 invalid input, 124 timeout, 130 interrupt."""
    args = build_parser().parse_args(argv)
    try:
        config = load_config(getattr(args, "config", None), project_root=_project_dir(args))
        return args.handler(args, config)
    except KeyboardInterrupt:
        code, error, status = "E_INTERRUPTED", "operation interrupted", 130
    except subprocess.TimeoutExpired as exc:
        code, error, status = "E_TIMEOUT", str(exc), 124
    except (ValueError, TypeError) as exc:
        code, error, status = "E_INPUT", str(exc), 2
    except OSError as exc:
        code, error, status = "E_FILE", str(exc), 1
    _emit(args, {"ok": False, "status": "failed", "diagnostics": [{"code": code, "message": error}]})
    return status


if __name__ == "__main__":
    raise SystemExit(main())
