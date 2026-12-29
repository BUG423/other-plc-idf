"""Loopback-only watch transport and standalone replay packaging.

Only a random session path and its latest snapshot are served. There is no
filesystem router, browser-controlled project selection or command endpoint.
One producer owns the read schedule regardless of how many tabs are open.
"""
from __future__ import annotations

from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import secrets
from socketserver import TCPServer
import sys
import threading
import time


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _page(data):
    assets = Path(__file__).with_name("viewer")
    template = (assets / "index.html").read_text(encoding="utf-8")
    if data.get("editor"):
        template = template.replace("<!--EDITOR-->", (assets / "edit.html").read_text(encoding="utf-8"))
        template = template.replace("</style>", (assets / "edit.css").read_text(encoding="utf-8") + "</style>")
        template = template.replace("/*JS*/", "/*JS*/\n" + (assets / "edit.js").read_text(encoding="utf-8"))
    # Substitute data last. Even a comment containing </script> must remain
    # inert ST text in both HTTP and standalone file views.
    return (template.replace("/*CSS*/", (assets / "watch.css").read_text(encoding="utf-8"))
            .replace("/*JS*/", (assets / "watch.js").read_text(encoding="utf-8"))
            .replace("/*DATA*/", _encode(data).replace("<", r"\u003c"))).encode()


class _Feed:
    def __init__(self, data, reader):
        self.read = reader
        self.period = data["interval_ms"] / 1000
        self.external = data["mode"] == "adapter"
        self.stop = threading.Event()
        self.latest = None
        self.last_scan = None
        self.changed_at = time.monotonic()
        if reader:
            self.poll()

    def poll(self):
        item = self.read()
        now = time.monotonic()
        if item["frame"] is not None:
            scan = item["frame"]["scan"]
            if self.last_scan is not None and scan < self.last_scan:
                raise ValueError("monitor scan count went backwards")
            if scan != self.last_scan:
                self.changed_at, self.last_scan = now, scan
            elif (self.external and item["status"] == "running"
                  and now - self.changed_at > max(.5, 3 * self.period)):
                item = {"frame": None, "status": "stale-unverified"}
        self.latest = now, item

    def snapshot(self):
        received, item = self.latest
        lag = time.monotonic() - received
        age = item.get("age_ms", 0) + round(lag * 1000)
        if item["status"] == "running":
            if lag > max(.75, 3 * self.period) or (self.external and age > max(500, 3000 * self.period)):
                return {"status": "stale-unverified", "frame": None}
        return {**item, "age_ms": age}

    def run(self):
        while self.latest[1]["status"] in ("running", "starting", "stale-unverified"):
            if self.stop.wait(self.period):
                return
            try:
                self.poll()
            except Exception as exc:
                # No automatic retries after adapter failure. Keep paths and
                # diagnostics in the operator terminal, never in HTTP replies.
                self.latest = time.monotonic(), {"status": "unknown", "frame": None}
                print(f"watch stopped sampling: {exc}", file=sys.stderr)
                return


class _LoopbackServer(ThreadingHTTPServer):
    """Bind only the numeric local address, without reverse DNS on startup."""

    def server_bind(self):
        # HTTPServer's default getfqdn lookup can outlast a sample's TTL on a
        # host with slow DNS. We use the literal Host header and no host names.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address


def _server(port, *, editor=None):
    route = "/" + secrets.token_urlsafe(24) + "/"

    class View(BaseHTTPRequestHandler):
        timeout = 4

        def handle(self):
            # A page can close while waiting for an XML preview or sample.
            # Do not retry the request, which may have included a save.
            try:
                super().handle()
            except (BrokenPipeError, ConnectionResetError):
                pass

        def log_message(self, *args):
            pass  # Do not write session URLs to the HTTP log.

        if editor is not None:
            def do_POST(self):
                editor(self, route)

        def do_GET(self):
            if self.headers.get("Host") != f"127.0.0.1:{self.server.server_port}":
                self.send_error(403)
                return
            if self.path == route:
                body, mime = self.server.page, "text/html"
            elif self.path == route + "sample" and self.server.feed.read:
                body, mime = _encode(self.server.feed.snapshot()).encode(), "application/json"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)

    server = _LoopbackServer(("127.0.0.1", port), View)
    return server, f"http://127.0.0.1:{server.server_port}{route}"


def present(data, reader, *, port, output, as_json, bound=None, deployment=None):
    """Serve a read-only view until Ctrl-C, or create one new replay HTML.

    data contains source, network structure and project signal types. reader
    reads a live sample or is None for a replay. port=0 uses an ephemeral TCP
    port. A file export returns a receipt, serving prints one startup notice.
    An optional (server, URL) pair reserves the port before deployment. The
    deployment receipt is for the terminal alone, never the HTTP payload.
    """
    receipt = {"ok": True, "command": "watch", "mode": data["mode"], "read_only": True,
               "target": data["target"], "source_sha256": data["source_sha256"],
               "device_access": "unknown" if data["mode"] == "adapter" else False}
    if not reader:
        passed = all(case["passed"] for case in data["traces"])
        receipt.update(ok=passed, scenarios=len(data["traces"]), build_hash=data["build_hash"],
                       assertions_passed=passed)
    if output is not None:
        page = _page(data)
        with output.open("xb") as stream:
            stream.write(page)
        return {**receipt, "status": "exported", "output": str(output.resolve())}

    server, url = bound or _server(port)
    if deployment is not None:
        receipt.update(command="deploy", deployment=deployment, run_id=deployment["run_id"],
                       read_only=False, monitor_read_only=True)
    with server:
        # Resolve port conflicts before the very first trusted monitor call.
        feed = server.feed = _Feed(data, reader)
        server.page = _page(data)
        worker = threading.Thread(target=feed.run, daemon=True) if reader else None
        if worker:
            worker.start()
        if not receipt["ok"] and not as_json:
            print("场景断言失败，可在页面中回看。", file=sys.stderr)
        identity = f" · {data['target']} · {deployment['run_id']}" if deployment else ""
        print(_encode({**receipt, "status": "serving", "url": url}) if as_json else
              f"PLC-IDF · 只读监视{identity}   {url}   (Ctrl+C 仅关闭监视)", flush=True)
        try:
            server.serve_forever(poll_interval=.2)
        except KeyboardInterrupt:
            pass
        finally:
            feed.stop.set()
            if worker:
                worker.join()
    return 0 if receipt["ok"] else 1
