"""CLI deployment dispatch and optional read-only monitoring of that exact run.

The adapter path has to declare every requested operation up front. Local and
external deployments each return their own evidence. Monitoring never starts,
stops or retries an application. Browser clients only receive sample data.
"""
from __future__ import annotations

from contextlib import ExitStack
import hashlib
import json

from .. import verification as vr
from ..project_adapter import load_project, perform
from ..watch import _adapter_reader, _local_reader, _project
from ..watch_server import _server, present
from .adapter import deploy_adapter
from .local import deploy_local


def _monitor_options(options):
    monitor = options.pop("monitor", {})
    reserved = {"run_id", "deployment_id", "application_sha256", "watch_session", "watch_interfaces",
                "target_id", "source_sha256", "deployment", "candidate"}
    if type(monitor) is not dict or reserved.intersection(monitor):
        raise ValueError("monitor options must be an object without session or deployment overrides")
    if len(json.dumps(monitor, allow_nan=False)) > 960 * 1024:
        raise ValueError("monitor options exceed 960 KiB")
    return monitor


def _attach(project, backend, data, report, options, timeout):
    session = report.get("run_id")
    if not session:
        raise ValueError("deployment confirmed but no run_id for monitoring")
    if backend is not None:
        if data["source_sha256"] != report["source_sha256"]:
            raise ValueError("local source changed before monitoring")
        return _local_reader(data, backend, session)

    # A monitor may use a different transport. Bind its first observation to
    # the acknowledged run, never to whichever session happens to be current.
    data["run_id"] = session
    options.update(run_id=session, deployment_id=report["deployment_id"],
                   application_sha256=report["candidate"]["sha256"])

    def request():
        response = perform(project, "monitor", execute=True, options=options, timeout_s=timeout)
        result = response.get("adapter_result", {})
        # The same ST can build several binaries. Never overlay another
        # target's measurements merely because the source and session match.
        if (result.get("target_id") != project["target_id"]
                or result.get("application_sha256") != options["application_sha256"]):
            raise ValueError("monitor did not identify the deployed target and application")
        return response

    return _adapter_reader(data, request)


def deploy_project(root, manifest, backend, args):
    """Execute CLI deploy arguments against one checked application.

    backend is present only for schema 2. Timeouts and duration use seconds,
    sample_ms is in milliseconds. Return a report, or a server exit code when
    watching. Invalid combinations raise ValueError before target operations.
    A monitor startup failure retains the deployment result and never rolls
    back a running application. Ctrl+C closes only the read-only view.
    """
    if args.watch and args.no_start:
        raise ValueError("--watch requires a new run, remove --no-start")
    if not 0 <= args.port <= 65535 or (args.port and not args.watch):
        raise ValueError("--port requires --watch and a port in 0..65535")
    if not 100 <= args.sample_ms <= 10000:
        raise ValueError("--sample-ms must be in 100..10000")
    project, options, monitor = None, {}, {}
    local = backend is not None
    if local:
        if args.options is not None:
            raise ValueError("--options is for external target adapters only")
    else:
        if args.trace or args.duration is not None or args.state_dir or args.toolchain_dir:
            raise ValueError("trace, duration and local runtime paths are for open-linux only")
        project = load_project(root)
        if project["manifest"] != manifest:
            raise ValueError("target declaration changed before deployment")
        if args.options:
            options = vr._json(vr._read(args.options, 1024 * 1024))
            if type(options) is not dict:
                raise ValueError("--options must contain one JSON object")
        if args.watch:
            if "monitor" not in manifest["target"]["operations"]:
                raise ValueError("target does not declare monitor")
            monitor = _monitor_options(options)

    with ExitStack() as resources:
        if args.watch:
            # Check signal types, source projection and the requested port
            # before an irreversible operation can be sent to a controller.
            data = _project(root, manifest, "live" if local else "adapter")
            data["interval_ms"] = args.sample_ms
            if args.execute:
                server, url = _server(args.port)
                resources.enter_context(server)
        if local:
            report = deploy_local(root, manifest, backend, execute=args.execute, start=not args.no_start,
                                  trace=args.trace, sample_ms=args.sample_ms,
                                  duration_s=600 if args.duration is None else args.duration)
        else:
            report = deploy_adapter(project, execute=args.execute, start=not args.no_start,
                                    options=options, timeout_s=args.timeout)
        if not args.watch or not report.get("ok"):
            return report
        if not args.execute:
            report["steps"].append({"operation": "monitor", "read_only": True,
                                    "status": "preview", "executed": False})
            return report
        try:
            if not local:
                # Adapter deployments hash original bytes. The visualizer
                # uses normalized UTF-8 ST, as required by monitor samples.
                raw = vr._read(root / manifest["source"], 1024 * 1024)
                normalized = raw.decode("utf-8-sig").replace("\r\n", "\n").replace("\r", "\n")
                if (hashlib.sha256(raw).hexdigest() != report["source_sha256"]
                        or normalized != data["source"] or load_project(root) != project
                        or hashlib.sha256(vr._read(root / manifest["target"]["adapter"])).hexdigest()
                           != report["input_hashes"]["adapter"]):
                    raise ValueError("adapter source or project changed before monitoring")
            reader = _attach(project, backend, data, report, monitor, min(args.timeout, 30))
            return present(data, reader, port=args.port, output=None, as_json=args.json,
                           bound=(server, url), deployment=report)
        except (OSError, ValueError, KeyError) as error:
            return {"ok": False, "status": "monitor-unavailable", "error": str(error),
                    "deployment": report, "target": report["target"], "executed": True,
                    "device_access": False if local else "unknown"}
