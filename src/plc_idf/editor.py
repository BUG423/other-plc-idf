"""Project-local ST editor with a fixed source path and revision checks.

Analysis and XML conversion are pure draft operations. Only an explicit save
replaces the selected source. With --verify, drafts run in a temporary
memory-only project. A local dev or edit --live session may restart its own
program after an explicit request. No HTTP operation accepts a path, command, monitor
options, device operation or deployment destination.
"""
from __future__ import annotations

import codecs
from functools import wraps
import json
import os
from pathlib import Path
import stat
import tempfile
import threading

from . import verification as vr
from .open_project import MAX_SOURCE_BYTES, check_open_project, memory_manifest
from .watch_server import _encode, _Feed, _page, _server

MAX_XML = 4 * 1024 * 1024
MAX_BODY = MAX_XML * 2


def _source(text):
    if not isinstance(text, str) or not text.strip() or "\0" in text or len(text.encode()) > MAX_SOURCE_BYTES:
        raise ValueError("请输入非空 UTF-8 ST，最多 1 MiB")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _convert(xml, **options):
    from .fbd_flow import import_graph
    if not isinstance(xml, str) or len(xml.encode()) > MAX_XML:
        raise ValueError("PLCopen XML 文件不能超过 4 MiB")
    result = import_graph(xml, **options)
    _source(result["source"])
    return result


def _structured_source(contents):
    from .structured_ld import import_graph
    if not isinstance(contents, str) or len(contents.encode()) > MAX_XML:
        raise ValueError("结构化梯形图文件上限为 4 MiB")
    try:
        return _source(import_graph(vr._json(contents.lstrip("\ufeff"))))
    except RecursionError:
        raise ValueError("结构化梯形图嵌套过深") from None


def _structured_text(source):
    from .structured_ld import export_graph
    contents = json.dumps(export_graph(source), ensure_ascii=False, indent=2)+"\n"
    if _structured_source(contents) != source:
        raise ValueError("图形重建的 ST 与原文不同，未导出文件。")
    return contents


def export_graph_file(path, folder):
    """Write a new, re-imported PLC-IDF structured graph for one ST file.

    Input is UTF-8 with optional BOM. Preserve normalized source text, with
    LF line endings. Refuse existing paths. No compilation or device access.
    """
    source = _source(vr._read(path, MAX_SOURCE_BYTES).decode("utf-8-sig"))
    contents = _structured_text(source)
    folder.mkdir()
    target = folder / "program.ld.json"
    with target.open("x", encoding="utf-8") as stream:
        stream.write(contents)
    return {"ok":True, "status":"exported-structured-ld", "outputs":{target.name:str(target)},
            "source_sha256":vr._sha(source.encode()), "reimport_checked":True,
            "compiled":False, "device_access":False}


def _portable_copy(source):
    """Return the local ST candidate and the actual translations performed.

    Transform checked recursive calls first so the program dispatcher can retain
    the converted auxiliary POUs. Neither conversion executes any code.
    """
    from .plcopen_jumps import portable_program
    from .plcopen_tail import portable_recursion_info
    helpers, conversions = portable_recursion_info(source)
    result, counter = portable_program(helpers)
    return result, {"jumps_translated": counter is not None,
                    **conversions,
                    **({"dispatch_variable": counter} if counter else {})}


def import_file(args):
    """Import LD XML to ST or a memory project, or structured JSON to ST.

    The CLI supplies source, output/new_project, program_name and cycle_ms.
    For XML, portable optionally lowers jumps and supported recursion to loops. vendor is
    an explicit prototype catalog for offline exchange, without library code.
    No existing paths are overwritten. Errors raise ValueError/OSError.
    An inferred task is reported, not treated as a physical device mapping.
    """
    from .plcopen_jumps import has_jumps
    from .plcopen_vendor import catalog_hash, load_vendor, vendor_scope
    project = args.new_project
    portable = getattr(args, "portable", False)
    vendor = getattr(args, "vendor", None)
    if args.source.suffix.lower() == ".json":
        if (project or portable or vendor or args.program_name or args.cycle_ms is not None or args.map_io or
                not args.output or args.output.suffix.lower() != ".st"):
            raise ValueError("structured LD preserves the original program, use --output NEW.st only")
        source = _structured_source(vr._read(args.source, MAX_XML).decode("utf-8-sig"))
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(source)
        return {"ok":True, "status":"imported-structured-ld", "output":str(args.output.resolve()),
                "source_sha256":vr._sha(source.encode()), "compiled":False, "device_access":False}
    if project and args.program_name and args.program_name.upper() != "MAIN":
        raise ValueError("--new-project requires MAIN")
    if project and vendor:
        raise ValueError("--vendor provides declarations only. Use --output instead of --new-project")
    catalog = load_vendor(vendor) if vendor else None
    with vendor_scope(catalog):
        parsed = _convert(vr._read(args.source, MAX_XML).decode("utf-8-sig"),
                          program_name="MAIN" if project else args.program_name, cycle_ms=args.cycle_ms,
                          map_io=args.map_io)
        source = parsed.pop("source")
        if portable:
            source, changes = _portable_copy(source)
            parsed.update(portable=True, **changes)
            if changes["tail_calls_translated"] or changes["recurrences_translated"]:
                parsed["translated_functions"] = parsed.pop("recursive_functions", [])
            counter = changes.get("dispatch_variable")
            if counter is not None:
                parsed["locals"][counter] = "INT"
                parsed.update(dispatch_variable=counter, explicit_jumps=False)
        elif project and has_jumps(source):
            raise ValueError("explicit jumps require --portable with --new-project")
    if catalog:
        parsed.update(vendor_catalog_sha256=catalog_hash(catalog), vendor_execution_verified=False)
    if project:
        if project.is_symlink() or project.exists():
            raise FileExistsError("choose a new project directory")
        signals = {key: parsed[key] for key in ("inputs", "outputs")}
        manifest = memory_manifest(parsed["name"], parsed["cycle_ms"], signals)
        with tempfile.TemporaryDirectory(dir=project.parent, prefix=".ld-") as folder:
            staged = Path(folder) / "imported"
            staged.mkdir()
            (staged / "main.st").write_text(source, encoding="utf-8")
            (staged / "plcidf.json").write_text(json.dumps(manifest, indent=2)+"\n", encoding="utf-8")
            result = check_open_project(staged)
            if not result.ok:
                raise ValueError("; ".join(item.message for item in result.diagnostics))
            staged.rename(project)
        output = project / "main.st"
    else:
        output = args.output
        if output.suffix.lower() != ".st":
            raise ValueError("--output must name a new .st file")
        with output.open("x", encoding="utf-8") as stream:
            stream.write(source)
    return {"ok": True, "status": "imported", "output": str(output.resolve()), **parsed,
            "source_sha256": vr._sha(source.encode()), "compiled": False, "device_access": False}


class Conflict(ValueError):
    """Another writer changed this project after the editor opened it."""


def _with_catalog(method):
    """Rebind declarations on every request thread, including direct API use."""
    @wraps(method)
    def scoped(self, *args, **kwargs):
        from .plcopen_vendor import vendor_scope
        self._check_catalog()
        with vendor_scope(self.catalog):
            return method(self, *args, **kwargs)
    return scoped


class Document:
    """Bind one checked ST file. The optional backend is for local replay only."""

    def __init__(self, root, manifest, backend=None, *, trace=False, timeout=5):
        from .plcopen_vendor import project_catalog, catalog_hash
        self.root, self.manifest = root.resolve(), manifest
        self.catalog = project_catalog(self.root)
        self.catalog_id = catalog_hash(self.catalog) if self.catalog else None
        self.path = self.root / manifest["source"]
        self.config = self.root / "plcidf.json"
        self.backend, self.trace, self.timeout = backend, trace, timeout
        self.lock = threading.Lock()
        self.running = threading.Lock()
        if (self.path.suffix.lower() != ".st" or not self.path.is_relative_to(self.root)
                or self.path.resolve() != self.path or self.config.is_symlink()):
            raise ValueError("编辑器仅支持项目内未经过符号链接的 .st 文件")
        self.manifest_bytes = vr._read(self.config, MAX_SOURCE_BYTES)
        if vr._json(self.manifest_bytes.decode("utf-8-sig")) != manifest:
            raise Conflict("项目清单已改变，请重新打开")
        self.initial = self.read()
        self.restart = None

    def _check_catalog(self):
        from .plcopen_vendor import project_catalog, catalog_hash
        current = project_catalog(self.root)
        if (catalog_hash(current) if current else None) != self.catalog_id:
            raise Conflict("工程指令声明已改变，请重新打开编辑器")

    def read(self):
        """Read this document with a digest of exact bytes, including BOM."""
        self._check_catalog()
        if (self.path.resolve() != self.path or self.config.is_symlink()
                or vr._read(self.config, MAX_SOURCE_BYTES) != self.manifest_bytes):
            raise Conflict("工程清单或路径已变化，请重启编辑器")
        raw = vr._read(self.path, MAX_SOURCE_BYTES)
        return {"source": _source(raw.decode("utf-8-sig")), "revision": vr._sha(raw)}

    def save(self, text, revision):
        """Replace a single unchanged ST file atomically, preserving mode and BOM."""
        with self.lock:
            if self.read()["revision"] != revision:
                raise Conflict("磁盘文件已更新，未覆盖。请下载草稿后重新载入。")
            old = vr._read(self.path, MAX_SOURCE_BYTES)
            if vr._sha(old) != revision:
                raise Conflict("保存期间文件发生变化")
            clean = _source(text)
            if self.manifest["schema_version"] == 2:
                from .backends.open_linux import _profile
                _profile(clean, self.manifest["task"]["cycle_ms"], self.manifest.get("signals"))
                with tempfile.TemporaryDirectory(prefix="plcidf-check-") as folder:
                    _stage(Path(folder), self.manifest, clean)
            eol = "\r\n" if b"\r\n" in old else "\r" if b"\r" in old else "\n"
            raw = clean.replace("\n", eol).encode("utf-8-sig" if old.startswith(codecs.BOM_UTF8) else "utf-8")
            if len(raw) > MAX_SOURCE_BYTES:
                raise ValueError("保存后的 ST 超过 1 MiB")
            if raw != old:
                with tempfile.NamedTemporaryFile(dir=self.path.parent, delete=False) as tmp:
                    dest = Path(tmp.name)
                    try:
                        tmp.write(raw)
                        os.fchmod(tmp.fileno(), stat.S_IMODE(self.path.stat().st_mode) & 0o777)
                        tmp.flush()
                        os.fsync(tmp.fileno())
                        if self.read()["revision"] != revision:
                            raise Conflict("保存期间文件发生变化")
                        os.replace(dest, self.path)
                    finally:
                        dest.unlink(missing_ok=True)
            return {"revision": vr._sha(raw), "status": "saved", "deployed": False}

    def verify(self, text):
        """Replay normalized ST against the project's scenarios in temporary storage.

        Return verified local frames and assertion counts. Fail on incompatible
        signals, source, toolchain or changed inputs. For external applications
        only the ST text, scalar contract, cycle and scenarios participate.
        This never executes the project adapter or changes device bindings.
        """
        from .backends.open_linux import OpenLinuxBackend
        from .watch import _project, _replay
        if self.backend is None:
            raise ValueError("请使用 dev --verify 打开本机草稿回放。")
        if not self.running.acquire(blocking=False):
            raise Conflict("当前项目正在验证，请稍后再试")
        try:
            with tempfile.TemporaryDirectory(prefix="plcidf-draft-") as folder:
                root = Path(folder)
                local = self.manifest
                external = local["schema_version"] == 3
                if external:
                    task = local.get("task")
                    if not isinstance(task, dict) or not local.get("signals"):
                        raise ValueError("设备工程本机回放需要 task.cycle_ms、signals 和 scenarios.json。")
                    local = memory_manifest("MemoryPreview", task.get("cycle_ms"), local["signals"])
                manifest = _stage(root, local, text)
                cases = self.root / "scenarios.json"
                if not cases.is_file():
                    raise ValueError("本机回放需要工程根目录中的 scenarios.json。可用 dev --offline 离线编辑。")
                if cases.resolve() != cases:
                    raise ValueError("场景文件不能经过符号链接")
                self.read()
                scenario_data = vr._read(cases, vr.MAX_SCENARIO_BYTES)
                (root / "scenarios.json").write_bytes(scenario_data)
                backend = OpenLinuxBackend(self.backend.toolchain_dir, root / "runtime")
                report = vr.verify_project(root, backend, trace=self.trace, timeout_s=self.timeout)
                if report["stage"] not in ("complete", "assertions"):
                    detail = (report.get("build") or {}).get("diagnostics") or str(report["diagnostics"])
                    raise ValueError(detail.replace(str(root), ".")[:1200])
                data = _project(root, manifest, "replay")
                _replay(data, report, backend, manifest)
                if external:
                    data.update(project=self.manifest["name"], application_target=self.manifest["target"]["id"])
                self.read()
                if cases.resolve() != cases or scenario_data != vr._read(cases, vr.MAX_SCENARIO_BYTES):
                    raise Conflict("验收场景已变化，请重新验证")
                return {"view": data, "summary": report["summary"]}
        finally:
            self.running.release()

    @_with_catalog
    def compare(self, text, revision, *, roundtrip=False, structured=False, fbd=False):
        """Compare every declared I/O on two fresh, isolated scenario runs.

        Compare the saved revision to a draft, or the draft to ST imported
        from its typed XML or structured graph. Returns scan counts, identities, acceptance
        status and the first observed difference. No disk source is replaced.
        Refuse changed inputs or unbound results rather than infer equivalence.
        """
        original = self.read()
        if original["revision"] != revision:
            raise Conflict("已保存版本发生变化，请重新载入后对比。")
        baseline = text if roundtrip else original["source"]
        if roundtrip and structured:
            text = _structured_source(_structured_text(text))
        elif roundtrip and fbd:
            exchange = self._exchange(text)
            if "fbd" not in exchange:
                raise ValueError(exchange["fbd_error"])
            text = _convert(exchange["fbd"], program_name="MAIN",
                            cycle_ms=self.manifest["task"]["cycle_ms"])["source"]
        elif roundtrip:
            from .ladder_import import import_ld
            text = import_ld(self.export_xml(text), program_name="MAIN",
                             cycle_ms=self.manifest["task"]["cycle_ms"])
        # For explicit JMP and supported recursion the compiler consumes IEC loops.
        # Keep their build identities in the report and out of the live view.
        portable = [_portable_copy(s) if len(s.encode()) <= 128 * 1024 else (s, {})
                    for s in (baseline, text)]
        first = self.verify(portable[0][0])
        second = self.verify(portable[1][0])
        if self.read() != original:
            raise Conflict("对比期间 ST 文件发生变化，请重新载入。")
        result = _compare_views(first, second, roundtrip)
        for key in ("jumps_translated", "tail_calls_translated", "recurrences_translated"):
            if any(changes.get(key) for _, changes in portable):
                result[key] = True
        result["format"] = ("structured" if structured else "fbd" if fbd else "plcopen") if roundtrip else "draft"
        return result

    @_with_catalog
    def export_xml(self, text):
        """Return a standalone LD document for a supported in-memory draft.

        Local projects can declare inputs and outputs outside ST in the SDK
        manifest. Preserve these explicit directions on exchange.
        """
        return self._exchange(text)["xml"]

    def _exchange(self, text):
        from .plcopen_ld import export_plcopen
        signals = None
        if self.manifest["schema_version"] == 2:
            signals = self.manifest.get("signals", vr.LEGACY_SIGNALS)
        result = export_plcopen(text, signals=signals)
        from .fbd_flow import from_ld
        try:
            extra = {"fbd": from_ld(result["xml"])}
        except ValueError as exc:
            extra = {"fbd_error": str(exc)}
        return {"xml": result["xml"], **extra, **{key: result["model"][key]
                for key in ("recursive_functions", "explicit_jumps", "vendor_catalog_sha256",
                            "vendor_execution_verified") if result["model"].get(key) is not None}}

    @_with_catalog
    def dispatch(self, body):
        """Run one allowlisted editor action on a supplied draft, returning JSON data."""
        from .edit_units import analyze_unit, apply_unit_edit
        if not isinstance(body, dict):
            raise ValueError("无效的编辑请求")
        action = body.get("action")
        if action == "read":
            return self.read()
        if action == "restart_local":
            if self.restart is None:
                raise ValueError("仅 --live 启动的本地实例可以重新编译运行")
            with self.lock:
                return self.restart(body)
        if action == "import":
            if body.get("format") == "structured":
                text = _structured_source(body.get("graph"))
                return {"source": text, "format":"structured",
                        "networks":len(analyze_unit(text)["networks"])}
            options = {}
            if self.manifest["schema_version"] == 2:
                options = {"program_name": "MAIN", "cycle_ms": self.manifest["task"]["cycle_ms"],
                           "map_io": body.get("map_io") is True}
            return _convert(body.get("xml"), **options)
        source = _source(body.get("source"))
        if action == "save":
            return self.save(source, body.get("revision"))
        if action == "verify":
            return self.verify(source)
        if action == "export_ld":
            if body.get("format") == "structured":
                return {"graph": _structured_text(source)}
            return self._exchange(source)
        if action == "compare":
            if self.backend is None:
                raise ValueError("请使用 dev --verify 打开本机回放后再对比场景。")
            return self.compare(source, body.get("revision"), roundtrip=body.get("roundtrip") is True,
                                structured=body.get("format") == "structured", fbd=body.get("format") == "fbd")
        unit = body.get("unit", "")
        if not isinstance(unit, str):
            raise ValueError("无效的程序单元")
        if action in ("call_palette", "insert_call"):
            from .edit_calls import call_palette, insert_call
            if unit:
                raise ValueError("请在主程序中新增指令。")
            protected = self.manifest.get("signals", {}).get("inputs", {})
            if action == "call_palette":
                return call_palette(source, body.get("edit"), protected=protected)
            candidate = insert_call(source, body.get("edit"), protected=protected)
            # A newly wired call must also survive the checked LD round trip.
            exchange = self._exchange(candidate)
            return {"source":candidate, "model":analyze_unit(candidate), **exchange}
        if action == "portable":
            source, changes = _portable_copy(source)
            return {"source": _source(source), "model": analyze_unit(source), **changes}
        elif action == "change":
            if not isinstance(body.get("edit"), dict):
                raise ValueError("缺少梯形图操作")
            source = _source(apply_unit_edit(source, body["edit"], unit))
        elif action != "analyze":
            raise ValueError("不支持的编辑操作")
        return {"source": source, "model": analyze_unit(source, unit)}


def _compare_views(left, right, roundtrip):
    """Compare validated replays, including scans between scenario assertions."""
    a, b = left["view"], right["view"]
    if (a["scenarios_sha256"] != b["scenarios_sha256"] or a["signals"] != b["signals"]
            or a["cycle_ms"] != b["cycle_ms"] or len(a["traces"]) != len(b["traces"])):
        raise Conflict("两次回放的场景、接口或任务周期不同，无法对比。")
    if not a["signals"]["outputs"]:
        raise ValueError("工程未声明输出接口，无法对比输出。")
    names = [name.upper() for group in ("inputs", "outputs") for name in a["signals"][group]]
    report = {"roundtrip": roundtrip, "scenarios_sha256": a["scenarios_sha256"], "cycle_ms": a["cycle_ms"],
              "interfaces": len(names), "scans": 0, "differences": 0, "first": None,
              "runs": [{**vr._hashes(item["view"]), "summary": item["summary"],
                        "run_ids": [t["run_id"] for t in item["view"]["traces"]]} for item in (left, right)]}
    for before, after in zip(a["traces"], b["traces"], strict=True):
        if before["name"] != after["name"] or len(before["frames"]) != len(after["frames"]):
            raise Conflict("两次回放的场景或帧数不同。")
        for x, y in zip(before["frames"], after["frames"], strict=True):
            if x["scan"] != y["scan"] or x["elapsed_ms"] != y["elapsed_ms"]:
                raise Conflict("两次回放的扫描时刻不同。")
            report["scans"] += 1
            for name in names:
                old, new = x["values"].get(name), y["values"].get(name)
                if old is None or new is None:
                    raise ValueError(f"接口 {name} 存在未知值，无法确认一致性。")
                if type(old) is not type(new) or old != new:
                    report["differences"] += 1
                    if report["first"] is None:
                        report["first"] = {"scenario": before["name"], "scan": x["scan"],
                                           "elapsed_ms": x["elapsed_ms"], "signal": name,
                                           "before": old, "after": new}
    if not report["scans"]:
        raise ValueError("没有可对比的扫描。")
    return report


def _stage(root, manifest, text):
    # Never copy adapters, paths from the browser, or the original build tree.
    manifest = {**manifest, "source": "main.st"}
    (root / "plcidf.json").write_text(json.dumps(manifest), encoding="utf-8")
    (root / "main.st").write_text(text, encoding="utf-8")
    checked = check_open_project(root)
    if not checked.ok:
        raise ValueError("; ".join(item.message for item in checked.diagnostics))
    return manifest


def _post(handler, route, document):
    # Unrelated sites cannot use a browser to mutate the file. The opaque
    # path and same-origin JSON header are required even on numeric loopback.
    host = f"127.0.0.1:{handler.server.server_port}"
    if (handler.path != route + "draft" or handler.headers.get("Host") != host
            or handler.headers.get("Origin") != "http://" + host
            or handler.headers.get("X-PLC-IDF") != "draft"
            or handler.headers.get_content_type() != "application/json"
            or handler.headers.get("Transfer-Encoding")):
        handler.send_error(403)
        return
    try:
        length = int(handler.headers.get("Content-Length", "0"))
        if not 0 < length <= MAX_BODY:
            handler.send_error(413)
            return
        request = vr._json(handler.rfile.read(length).decode("utf-8"))
        payload = _encode(document.dispatch(request)).encode()
        status = 200
    except (OSError, ValueError, TypeError, RecursionError, UnicodeError) as exc:
        status = 409 if isinstance(exc, Conflict) else 400
        payload = _encode({"error": str(exc)[:1200]}).encode()
    handler.send_response(status)
    handler.send_header("Content-Type", "application/json; charset=utf-8")
    handler.send_header("Content-Length", str(len(payload)))
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Content-Type-Options", "nosniff")
    handler.end_headers()
    handler.wfile.write(payload)


def _launch_local(root, manifest, backend, args, expected):
    """Compile the confirmed disk revision and return its own local reader."""
    from .watch import _project, _local_reader
    from .workflow.local import deploy_local
    data = _project(root, manifest, "live")
    if data["source"] != expected:
        raise Conflict("ST 在编译前发生变化，请重新载入")
    data["interval_ms"] = args.sample_ms
    run = deploy_local(root, manifest, backend, execute=True, build_dir=root / ".plcidf" / "build",
                       duration_s=args.duration, sample_ms=args.sample_ms, trace=args.trace,
                       expected_source=expected)
    if not run.get("ok"):
        raise ValueError(f"本地 {run['stage']} 未完成 · {run['error']}")
    read = _local_reader(data, backend, run["run_id"])

    def sample():
        return {**read(), "run_id": data["run_id"], "source_sha256": data["source_sha256"]}

    return data, sample


def serve_editor(root, manifest, backend, data, reader, args):
    """Serve the editor until Ctrl+C, stopping only self-launched local runs.

    --live starts a fresh bounded process per explicit restart. External
    adapters and --run-id sessions never expose a restart callback. Previous
    pages check a run identifier with every sample before binding values.
    """
    document = Document(root, manifest, backend if args.verify else None, trace=args.trace, timeout=args.timeout)
    if document.initial["source"] != data["source"]:
        raise Conflict("源文件在启动期间变化，请重新打开")
    local = args.live and backend is not None and manifest["schema_version"] == 2
    config = {"name": document.path.name, "verify": args.verify, "trace": args.trace, "live": local}
    if data.get("vendor_catalog_sha256") != document.catalog_id:
        raise Conflict("指令声明在启动期间变化，请重新打开")
    if args.verify and manifest["schema_version"] == 3:
        preview = document.verify(document.initial["source"])
        if document.initial != document.read():
            raise Conflict("ST changed during memory replay, reload the project")
        data = preview["view"]
        data["interval_ms"] = args.sample_ms
    if document.catalog:
        config.update(vendor_catalog_sha256=document.catalog_id, vendor_execution_verified=False,
                      vendor_count=len(document.catalog))
    server, url = _server(args.port, editor=lambda request, route: _post(request, route, document))
    worker = None
    owned = set()
    closing = threading.Event()

    def stop_local(run_id):
        if run_id in owned:
            if not backend.stop(run_id).get("ok"):
                raise ValueError(f"本地实例 {run_id} 的退出状态未确认，运行时仍受时限约束")
            owned.remove(run_id)

    def install(view, read):
        nonlocal worker, data
        view["editor"] = config
        feed = _Feed(view, read)
        page = _page(view)
        if worker:
            server.feed.stop.set()
            worker.join()
        data = view
        server.feed, server.page = feed, page
        worker = threading.Thread(target=feed.run, daemon=True) if read else None
        if worker:
            worker.start()

    def restart(body):
        # Hold the document lock through the handover. A stale tab cannot
        # relaunch a source revision or process it has never observed.
        if (closing.is_set() or body.get("run_id") != data.get("run_id")
                or body.get("revision") != document.read()["revision"]):
            raise Conflict("磁盘或本地会话已更新，请重新打开页面")
        previous = data.get("run_id")
        view, read = _launch_local(root, manifest, backend, args, _source(body.get("source")))
        owned.add(view["run_id"])
        try:
            if closing.is_set() or body["revision"] != document.read()["revision"]:
                raise Conflict("启动期间工程已发生变化")
            install(view, read)
        except BaseException:
            stop_local(view["run_id"])
            raise
        stop_local(previous)
        return {"status": "started", "run_id": view["run_id"]}

    with server:
        try:
            if local:
                document.restart = restart
                restart(document.initial)
            else:
                install(data, reader)
            receipt = {"ok": True, "command": args.command, "url": url, "status": "serving", "mode": data["mode"],
                       "target": data["target"], "device_access": "unknown" if data["mode"] == "adapter" else False}
            if local:
                receipt.update(run_id=data["run_id"], source_sha256=data["source_sha256"],
                               build_hash=data.get("build_hash"), cycle_ms=data["cycle_ms"])
            if data.get("application_target"):
                receipt.update(application_target=data["application_target"], memory_only=True,
                               adapter_executed=False, summary=preview["summary"],
                               source_sha256=data["source_sha256"], build_hash=data["build_hash"])
            mode = {"live": "本机运行", "replay": "场景回放", "offline": "离线编辑", "adapter": "适配器监视"}
            print(_encode(receipt) if args.json else
                  f"PLC-IDF · {data['target']} · {mode[data['mode']]}   {url}   (Ctrl+C 关闭)", flush=True)
            server.serve_forever(poll_interval=.2)
        except KeyboardInterrupt:
            pass
        finally:
            closing.set()
            with document.lock:
                if worker:
                    server.feed.stop.set()
                    worker.join()
                for current in list(owned):
                    stop_local(current)
    return 0
