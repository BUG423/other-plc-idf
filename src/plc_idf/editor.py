"""Project-local ST editor with a fixed source path and revision checks.

Analysis and XML conversion are pure draft operations. Only an explicit save
replaces the selected source. Only edit --verify enables local scenario runs
in a temporary project. No HTTP operation accepts a path, command, monitor
options, device operation or deployment destination.
"""
from __future__ import annotations

import codecs
import json
import os
from pathlib import Path
import stat
import tempfile
import threading

from . import verification as vr
from .open_project import MAX_SOURCE_BYTES, MATIEC_COMMIT, check_open_project
from .open_contract import validate_signals
from .watch_server import _encode, _Feed, _page, _server

MAX_XML = 4 * 1024 * 1024
MAX_BODY = MAX_XML * 2


def _source(text):
    if not isinstance(text, str) or not text.strip() or "\0" in text or len(text.encode()) > MAX_SOURCE_BYTES:
        raise ValueError("请输入非空 UTF-8 ST，最多 1 MiB")
    return text.replace("\r\n", "\n").replace("\r", "\n")


def _convert(xml, **options):
    from .ladder_import import parse_ld
    if not isinstance(xml, str) or len(xml.encode()) > MAX_XML:
        raise ValueError("PLCopen XML 文件不能超过 4 MiB")
    result = parse_ld(xml, **options)
    _source(result["source"])
    return result


def import_file(args):
    """Import UTF-8 LD XML into a new .st file or new memory-only project.

    The CLI supplies source, output/new_project, program_name and cycle_ms.
    No existing paths are overwritten. Errors raise ValueError/OSError.
    An inferred task is reported, not treated as a physical device mapping.
    """
    from .targets import get_profile
    project = args.new_project
    if project and args.program_name and args.program_name.upper() != "MAIN":
        raise ValueError("--new-project requires MAIN")
    parsed = _convert(vr._read(args.source, MAX_XML).decode("utf-8-sig"),
                      program_name="MAIN" if project else args.program_name, cycle_ms=args.cycle_ms)
    source = parsed.pop("source")
    if project:
        if project.is_symlink() or project.exists():
            raise FileExistsError("choose a new project directory")
        signals = validate_signals({key: parsed[key] for key in ("inputs", "outputs")})
        manifest = {"schema_version": 2, "profile_id": "open-linux", "source": "main.st",
                    "name": parsed["name"], "compile_target": get_profile("open-linux").as_dict()["compile_target"],
                    "toolchain": {"matiec_commit": MATIEC_COMMIT}, "signals": signals,
                    "task": {"program": "MAIN", "configuration": "Config0", "resource": "Res0",
                             "name": "scan", "instance": "instance0", "cycle_ms": parsed["cycle_ms"]},
                    "io": {"provider": "memory-only", "bindings": {}}, "observables": signals["outputs"]}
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


class Document:
    """Bind a checked manifest's existing ST file, with no path overrides."""

    def __init__(self, root, manifest, backend=None, *, trace=False, timeout=5):
        self.root, self.manifest = root.resolve(), manifest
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

    def read(self):
        """Read this document with a digest of exact bytes, including BOM."""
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
        """Compile an isolated local copy against the project's actual scenarios."""
        from .backends.open_linux import OpenLinuxBackend
        from .watch import _project, _replay
        if self.backend is None:
            raise ValueError("仅 edit --verify 可运行本地草稿场景")
        if not self.running.acquire(blocking=False):
            raise Conflict("当前项目正在验证，请稍后再试")
        try:
            with tempfile.TemporaryDirectory(prefix="plcidf-draft-") as folder:
                root = Path(folder)
                manifest = _stage(root, self.manifest, text)
                cases = self.root / "scenarios.json"
                if cases.resolve() != cases:
                    raise ValueError("场景文件不能经过符号链接")
                (root / "scenarios.json").write_bytes(vr._read(cases, vr.MAX_SCENARIO_BYTES))
                backend = OpenLinuxBackend(self.backend.toolchain_dir, root / "runtime")
                report = vr.verify_project(root, backend, trace=self.trace, timeout_s=self.timeout)
                if report["stage"] not in ("complete", "assertions"):
                    detail = (report.get("build") or {}).get("diagnostics") or str(report["diagnostics"])
                    raise ValueError(detail.replace(str(root), ".")[:1200])
                data = _project(root, manifest, "replay")
                _replay(data, report, backend, manifest)
                return {"view": data, "summary": report["summary"]}
        finally:
            self.running.release()

    def dispatch(self, body):
        """Run one allowlisted editor action on a supplied draft, returning JSON data."""
        from .edit_model import analyze, apply_edit
        if not isinstance(body, dict):
            raise ValueError("无效的编辑请求")
        action = body.get("action")
        if action == "read":
            return self.read()
        if action == "import":
            options = {"program_name": "MAIN"} if self.manifest["schema_version"] == 2 else {}
            return _convert(body.get("xml"), **options)
        source = _source(body.get("source"))
        if action == "save":
            return self.save(source, body.get("revision"))
        if action == "verify":
            return self.verify(source)
        if action == "change":
            if not isinstance(body.get("edit"), dict):
                raise ValueError("缺少梯形图操作")
            source = _source(apply_edit(source, body["edit"]))
        elif action != "analyze":
            raise ValueError("不支持的编辑操作")
        return {"source": source, "model": analyze(source)}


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


def serve_editor(root, manifest, backend, data, reader, args):
    """Serve the local project editor until Ctrl+C. Source writes require Save."""
    document = Document(root, manifest, backend if args.verify else None, trace=args.trace, timeout=args.timeout)
    if document.initial["source"] != data["source"]:
        raise Conflict("源文件在启动期间变化，请重新打开")
    data["editor"] = {"name": document.path.name, "verify": args.verify, "trace": args.trace}
    server, url = _server(args.port, editor=lambda request, route: _post(request, route, document))
    with server:
        feed = server.feed = _Feed(data, reader)
        server.page = _page(data)
        worker = threading.Thread(target=feed.run, daemon=True) if reader else None
        if worker:
            worker.start()
        receipt = {"ok": True, "command": "edit", "url": url, "status": "serving", "mode": data["mode"],
                   "target": data["target"], "device_access": "unknown" if data["mode"] == "adapter" else False}
        print(_encode(receipt) if args.json else f"PLC-IDF · 双向编辑   {url}   (Ctrl+C 关闭)", flush=True)
        try:
            server.serve_forever(poll_interval=.2)
        except KeyboardInterrupt:
            pass
        finally:
            feed.stop.set()
            if worker:
                worker.join()
    return 0
