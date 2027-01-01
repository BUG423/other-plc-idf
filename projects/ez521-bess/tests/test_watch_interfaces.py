"""Offline private monitor verification. No endpoint discovery or device access.

A memory-only stub accepts only the four intended fixed READs. It builds
synthetic correlated replies and exercises the project's actual decoders.
No application build, CPU command, data file or device is involved.
"""
from __future__ import annotations

import io
import json
import struct
import sys
import time

import pytest

from plc_idf.open_contract import validate_signals, validate_value
from plc_idf.project_adapter import load_project, perform
from target import adapter
from tools import easy521_macos_usb as usb
from tools import easy521_memory_protocol as memory


def request(**options):
    return {"schema": "plcidf.adapter-request.v1", "operation": "monitor",
            "execute": True, "read_only": True, "project_dir": str(adapter.ROOT),
            "target_id": "easy521", "options": {
                "watch_interfaces": True, "watch_session": "observer-1", **options}}


def _diagnostics(publication, generation=14):
    # Synthetic telemetry in the publish() D220..251 v1 layout. P reports
    # ACKNOWLEDGED and Q reports UNKNOWN, which must remain distinguishable.
    words = [0] * 32
    words[1] = words[31] = publication
    words[2:4] = [1, 11]
    words[7], words[9] = generation, 12
    words[14], words[15] = 2, 4
    words[21], words[28] = publication * 5, 1
    return words


def _context(publication=101):
    # D1060..1099, joint v1. Separate previous, solver and safety results.
    w = [0] * 40
    w[1] = w[39] = publication
    w[2], w[5], w[7] = 1, 23, 14
    w[36], w[37] = 30, 5
    for i, value in enumerate((.2, .96, .3, -.1, .8, .6, .1, .2, .15, .25, .4, .35, .09, .32)):
        offset = 8 + 2 * i
        w[offset:offset+2] = struct.unpack(">HH", struct.pack(">f", value))
    return [0] * 60 + w + [0] * 72


class _Channel:
    def __init__(self):
        self.profiles = ("bess-client-store-header", "bess-client-diagnostics",
                         "bess-client-io", "bess-client-diagnostics")
        self.packets = [(0x424A4C50, 2), _diagnostics(100), _context(), _diagnostics(102)]
        self.calls = []
        self.deadlines = []
        self.closed = False
        self.error = None

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.closed = True

    def _read_reply(self, packet, *, maximum, deadline):
        i = len(self.calls)
        profile = self.profiles[i]
        checked = memory.parse_read_request(packet, profile=profile)
        assert checked["operation"] == 1 and checked["selector"] == 3
        assert maximum == memory.response_frame_bytes(profile)
        assert time.monotonic() < deadline <= time.monotonic() + 4.0
        self.calls.append(checked["sequence"])
        self.deadlines.append(deadline)
        if self.error == "timeout":
            raise TimeoutError("private raw payload must never be mirrored")
        wire = bytearray(packet)
        data = self.packets[i]
        wire.extend(struct.pack("<II" if i == 0 else f"<{len(data)}H", *data))
        wire[0:2] = len(wire).to_bytes(2, "little")
        wire[8] = 2
        if self.error == "sequence":
            wire[4] ^= 1
        return bytes(wire)


@pytest.fixture(autouse=True)
def channel(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("Unexpected USB discovery, deployment or CSV recording")

    from tools import monitor_device
    monkeypatch.setattr(usb, "discover_port", forbidden)
    monkeypatch.setattr(usb, "SerialDeployment", forbidden)
    monkeypatch.setattr(monitor_device, "run", forbidden)
    monkeypatch.setattr(adapter.secrets, "randbits", lambda _: 65534)
    fake = _Channel()
    monkeypatch.setattr(usb, "SerialReads", lambda: fake)
    return fake


def test_preview_and_unsupported_operations_cannot_connect(channel):
    project = load_project(adapter.ROOT)
    preview = perform(project, "monitor", execute=False, options=request()["options"])
    assert preview["request"]["read_only"] and preview["device_access"] is False
    assert adapter.execute("monitor", {"execute": False})["status"] == "preview"
    for operation in ("build", "run", "stop", "flash", "doctor", "unknown"):
        report = adapter.execute(operation, request())
        assert report["ok"] is False and report["device_access"] is False
    assert not channel.calls


@pytest.mark.parametrize("changes", [
    {"read_only": False}, {"operation": "run"}, {"execute": 1}, {"target_id": "other"},
    {"options": {"watch_interfaces": True}}, {"options": request(watch_interfaces=1)["options"]},
    {"options": request(file="elsewhere")["options"]}, {"options": request(watch_session=5)["options"]},
])
def test_unsafe_options_rejected_before_usb(channel, changes):
    result = adapter.execute("monitor", request() | changes)
    assert not result["ok"] and result["device_access"] is False
    assert channel.calls == []


def test_guarded_snapshot_no_implicit_ack_or_source_identity(channel):
    result = adapter.execute("monitor", request())
    assert result["ok"] and result["read_only"] and result["interfaces_only"]
    assert channel.closed and channel.calls == [65534, 65535, 0, 1]
    assert len(set(channel.deadlines)) == 1
    sample = result["sample"]
    assert sample["run_id"] == "observer-1" and sample["source_sha256"] is None
    assert sample["scan_count"] == 102 and sample["elapsed_ms"] == 510
    assert result["quality"]["measurement_age"] == "unknown"
    signals = validate_signals(result["signals"])
    contract = {**signals["inputs"], **signals["outputs"]}
    values = sample["values"]
    assert set(contract) == set(values)
    for name, value in values.items():
        if value is not None:
            validate_value(value, contract[name])
    assert values["P_ACK"] is True and values["Q_ACK"] is None and values["Q_OUTCOME"] == 4
    assert values["LAST_VOLTAGE_PU"] == pytest.approx(.96)
    assert values["LAST_LINE_Q_PU"] == pytest.approx(-.1)
    assert values["LAST_LOADING_PU"] == pytest.approx(.8)
    assert values["PREVIOUS_ACK_P_PU"] == pytest.approx(.15)
    assert values["OPTIMIZER_P_PU"] == pytest.approx(.4)
    assert values["CALCULATED_P_PU"] == pytest.approx(.09)
    assert values["FEEDBACK_ESTIMATED"] is True and values["CONTEXT_MATCHED"] is True
    encoded = json.dumps(result, allow_nan=False)
    assert all(key not in encoded for key in ("words", "path", "raw_hex", "cpu_state"))


def test_runner_uses_the_projects_monitor_contract(channel, monkeypatch, capsys):
    from plc_idf import adapter_runner
    from plc_idf.watch import _adapter_reader
    project = load_project(adapter.ROOT)
    preview = perform(project, "monitor", execute=False, options=request()["options"])
    payload = {**preview["request"], "execute": True}
    # Run the real import/JSON boundary in-process only, under the stub above.
    monkeypatch.setattr(sys, "argv", ["adapter_runner", project["adapter"]])
    monkeypatch.setattr(sys, "stdin", io.StringIO(json.dumps(payload)))
    monkeypatch.setattr(sys, "path", sys.path.copy())
    assert adapter_runner.main() == 0
    result = json.loads(capsys.readouterr().out)
    assert channel.closed and len(channel.calls) == 4
    assert result["interfaces_only"] and result["sample"]["source_sha256"] is None
    assert result["sample"]["run_id"] == "observer-1"
    assert result["sample"]["values"]["LAST_VOLTAGE_PU"] == pytest.approx(.96)
    data = {"interfaces_only": True, "source_sha256": None, "interval_ms": 500,
            "run_id": "observer-1"}
    read = _adapter_reader(data, lambda: {"ok": True, "adapter_result": result})
    frame = read()["frame"]
    assert frame["values"]["LAST_VOLTAGE_PU"] == pytest.approx(.96)
    assert frame["values"]["Q_ACK"] is None
    assert data["signals"] == result["signals"] and data["source_sha256"] is None


@pytest.mark.parametrize("outcome,ack", [(0, None), (1, None), (2, True), (3, False), (4, None)])
def test_transport_outcome_and_missing_optimizer_are_not_invented(channel, outcome, ack):
    channel.packets[3][14] = outcome
    # Infeasible optimizer, separate SOC safety result with P=0, no submission.
    io_words = channel.packets[2]
    io_words[63:66] = [3, 3, 2]
    io_words[92:94] = [0, 0]
    values = adapter.execute("monitor", request())["sample"]["values"]
    assert values["P_ACK"] is ack and values["P_OUTCOME"] == outcome
    assert values["SOLVER_STATUS"] == 3 and values["OPTIMIZER_P_PU"] is None
    assert values["SAFETY_STATUS"] == 3 and values["CALCULATED_P_PU"] == 0.0
    assert values["SUBMITTED"] is False and values["FEEDBACK_ESTIMATED"] is False


@pytest.mark.parametrize("change", ["torn", "generation", "old", "disconnected", "fault", "starting"])
def test_unavailable_context_never_fills_values_from_another_session(channel, change):
    if change == "torn":
        channel.packets[2][60 + 39] += 1
    elif change == "generation":
        channel.packets[3][7] += 1
    elif change == "old":
        channel.packets[2] = _context(99)
    elif change == "disconnected":
        channel.packets[3][28] = 0
    elif change == "fault":
        channel.packets[2][60 + 5] |= 8
    elif change == "starting":
        channel.packets[1][9] = 0
    report = adapter.execute("monitor", request())
    assert report["ok"]
    values = report["sample"]["values"]
    assert values["CONTEXT_MATCHED"] is False
    assert all(values[key] is None for key in report["signals"]["inputs"])
    assert values["CALCULATED_P_PU"] is None and values["CALCULATED_Q_PU"] is None
    assert values["Q_OUTCOME"] == 4


@pytest.mark.parametrize("version",[3,4])
def test_debug_images_keep_the_same_interface_only_contract(channel, version):
    channel.packets[0] = (0x424A4C50, version)
    report = adapter.execute("monitor", request())
    assert report["ok"] and report["sample"]["values"]["CONTEXT_MATCHED"]
    assert len(channel.calls)==4 and "st" not in report["sample"]


@pytest.mark.parametrize("failure,count", [
    ("version", 1), ("bad_diag", 2), ("restarted", 4), ("timeout", 1), ("sequence", 1)])
def test_failed_reads_remain_unknown_and_do_not_retry(channel, failure, count):
    if failure == "version":
        channel.packets[0] = (0x42434C50, 5)
    elif failure == "bad_diag":
        channel.packets[1][31] += 1
    elif failure == "restarted":
        channel.packets[3] = _diagnostics(1)
    else:
        channel.error = failure
    report = adapter.execute("monitor", request())
    assert report["ok"] is False and report["status"] == "unknown"
    assert "sample" not in report and "private raw payload" not in str(report)
    assert channel.closed and len(channel.calls) == count
    assert report["plc_writes"] == report["automatic_retries"] == 0
