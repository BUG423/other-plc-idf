"""CLI, standalone HTML and read-only loopback transport. No physical device."""
import hashlib
from http.client import HTTPConnection
import json
import re
import threading
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest

from plc_idf import cli, watch, watch_server
from plc_idf.open_project import create_open_project


def invoke(capsys, root, *args, code=0):
    assert cli.main(["-C", str(root), "watch", *map(str, args), "--json"]) == code
    return json.loads(capsys.readouterr().out)


def test_http_serves_only_session_page_and_cached_sample(monkeypatch):
    def unexpected_lookup(*args):
        pytest.fail("numeric loopback must not require DNS")

    monkeypatch.setattr("socket.getfqdn", unexpected_lookup)
    reader = Mock(return_value={"status": "running", "frame": {"scan": 2, "values": {"A": True}}})
    server, url = watch_server._server(0)
    endpoint = urlsplit(url)
    assert endpoint.hostname == "127.0.0.1"
    with server:
        server.feed = watch_server._Feed({"interval_ms": 500, "mode": "adapter"}, reader)
        server.page = b"test-page"
        thread = threading.Thread(target=server.serve_forever, args=(.01,))
        thread.start()
        try:
            def get(path, expected, method="GET", headers=None):
                client = HTTPConnection(endpoint.hostname, endpoint.port, timeout=2)
                try:
                    client.request(method, path, headers=headers or {})
                    response = client.getresponse()
                    assert response.status == expected
                    if expected == 200:
                        assert response.headers["Cache-Control"] == "no-store"
                        assert not response.headers.get("Access-Control-Allow-Origin")
                    return response.read()
                finally:
                    client.close()

            assert get(endpoint.path, 200) == b"test-page"
            for _ in range(3):
                assert json.loads(get(endpoint.path + "sample", 200))["frame"]["values"] == {"A": True}
            get("/", 404)
            get(endpoint.path + "../main.st", 404)
            get(endpoint.path + "sample", 403, headers={"Host": "external.example"})
            get(endpoint.path + "sample", 501, method="POST")
            reader.assert_called_once_with()
        finally:
            server.shutdown()
            thread.join(timeout=2)


def test_frozen_scans_and_blocked_producer_cannot_stay_live(monkeypatch):
    now = 10.
    monkeypatch.setattr(watch_server.time, "monotonic", lambda: now)
    item = {"status": "running", "frame": {"scan": 1}}
    feed = watch_server._Feed({"mode": "adapter", "interval_ms": 100}, lambda: item)
    now += .6
    feed.poll()
    assert feed.snapshot()["frame"] is None
    item["frame"] = {"scan": 2}
    feed.poll()
    assert feed.snapshot()["status"] == "running"
    now += 2
    assert feed.snapshot() == {"status": "stale-unverified", "frame": None}


def test_adapter_error_ends_read_schedule_without_retry_or_http_diagnostics():
    reader = Mock(side_effect=[{"status": "running", "frame": {"scan": 1}}, ValueError("private")])
    feed = watch_server._Feed({"mode": "adapter", "interval_ms": 100}, reader)
    feed.run()
    snapshot = feed.snapshot()
    assert snapshot["status"] == "unknown" and snapshot["frame"] is None
    assert "private" not in json.dumps(snapshot)
    assert reader.call_count == 2


def test_st_text_is_inert_in_html():
    st = '(* </script><script>alert("danger")</script> & ${value} *)'
    html = watch_server._page({"source": st}).decode()
    assert "<script>alert" not in html
    assert json.loads(re.search(r'type="application/json">(.*?)</script>', html)[1]) == {"source": st}
    assert not any(s in html for s in ("/*DATA*/", "/*CSS*/", "/*JS*/", "<script src="))


@pytest.mark.parametrize("args", [[], ["--execute"], ["--run-id", "invalid"], ["--verify", "--port", "-1"],
                                  ["--replay", "--sample-ms", "0"], ["--verify", "--timeout", "nan"],
                                  ["--verify", "--report", "source.st"], ["--verify", "--output", "main.st"]])
def test_invalid_request_never_builds_or_runs(tmp_path, capsys, args):
    root = tmp_path / "motor"
    create_open_project(root, template="motor")
    assert not invoke(capsys, root, *args, code=2)["ok"]
    assert not (root / ".plcidf").exists()


def test_schema3_preview_never_imports_and_execute_only_observes(tmp_path, capsys, monkeypatch):
    source = "PROGRAM MAIN VAR A:BOOL; END_VAR A := FALSE; END_PROGRAM"
    (tmp_path / "main.st").write_text(source)
    (tmp_path / "plcidf.json").write_text(json.dumps({
        "schema_version": 3, "name": "fixture", "source": "main.st", "signals": {"outputs": {"A": "BOOL"}},
        "target": {"id": "mock", "operations": ["monitor"], "adapter": "adapter.py"}}))
    (tmp_path / "adapter.py").write_text(
        "from pathlib import Path\n"
        "Path(__file__).with_suffix('.imported').touch()\n"
        "def execute(operation, request):\n"
        "    assert operation == 'monitor' and request['read_only']\n"
        "    assert request['options']['pin'] == 2\n"
        "    return {'ok': True, 'read_only': True, 'device_access': False, 'sample': {\n"
        f"        'source_sha256': '{hashlib.sha256(source.encode()).hexdigest()}',\n"
        "        'run_id':'session', 'scan_count':1, 'elapsed_ms':20, 'age_ms':1, 'values':{'A':False}}}\n")
    opts = tmp_path / "options.json"
    opts.write_text('{"pin":2}')
    preview = invoke(capsys, tmp_path, "--options", opts)
    assert preview["request"]["read_only"] is True and preview["status"] == "preview"
    assert not (tmp_path / "adapter.imported").exists()

    def check(data, reader, **kwargs):
        assert data["mode"] == "adapter"
        assert reader()["frame"]["values"] == {"A": False}
        assert str(tmp_path) not in json.dumps(data)
        return {"ok": True}

    monkeypatch.setattr(watch, "present", check)
    assert invoke(capsys, tmp_path, "--options", opts, "--execute")["ok"]
    assert (tmp_path / "adapter.imported").exists()


def test_verify_export_and_read_only_replay(tmp_path, real_toolchain, capsys):
    root = tmp_path / "motor"
    create_open_project(root, template="motor")
    page = tmp_path / "motor.html"
    receipt = invoke(capsys, root, "--verify", "--toolchain-dir", real_toolchain, "--output", page)
    assert receipt["mode"] == "replay" and receipt["scenarios"] == 6
    assert receipt["assertions_passed"] and not receipt["device_access"]
    assert (root / ".plcidf/verification.json").is_file()
    original = page.read_bytes()
    assert b"STARTUP_DELAY.ET" in original and str(tmp_path).encode() not in original
    assert not invoke(capsys, root, "--replay", "--output", page, code=2)["ok"]
    assert page.read_bytes() == original
    second = tmp_path / "second.html"
    assert invoke(capsys, root, "--replay", "--output", second)["build_hash"] == receipt["build_hash"]
    assert second.read_bytes() == original
    source = root / "main.st"
    source.write_text(source.read_text() + "\n(* edited *)\n")
    changed = tmp_path / "changed.html"
    assert not invoke(capsys, root, "--replay", "--output", changed, code=2)["ok"]
    assert not changed.exists()


def test_failed_assertions_can_be_inspected_but_never_report_success(tmp_path, real_toolchain, capsys):
    root = tmp_path / "motor"
    create_open_project(root, template="motor")
    # Exercise a deliberate implementation regression, keeping the original
    # acceptance scenarios and all repository examples intact.
    source = root / "main.st"
    source.write_text(source.read_text().replace("T#60ms", "T#100ms"))
    page = tmp_path / "diagnostic.html"
    result = invoke(capsys, root, "--verify", "--toolchain-dir", real_toolchain, "--output", page, code=1)
    assert not result["ok"] and not result["assertions_passed"]
    assert b'"passed":false' in page.read_bytes()
