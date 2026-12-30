"""Offline USB-observer contracts; fake short sessions never access a PLC."""
import importlib.util
import json
from pathlib import Path
import struct

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("observe_bess_usb_tool", ROOT / "tools/observe_bess_usb.py")
tool = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(tool)


class Clock:
    def __init__(self):
        self.value = 0.0
        self.sleeps = []

    def now(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds


def words(*, publication=17, consumed=9, flags=3, pcmd=-0.2, qcmd=0.1, mode=1):
    return list(struct.unpack(">12H", struct.pack(">iiHffH i", publication, consumed, flags, pcmd, qcmd, mode, publication)))


def raw(values=None):
    return {"schema": "plcidf.usb-memory-observation.v1", "ok": True,
            "status": "candidate-observed", "device_access": True,
            "read_profile": tool.PROFILE, "data_hex": "raw-preserved",
            "request_outcome": "correlated_candidate_data",
            "value_candidate": {"words": words() if values is None else values,
                                "usb_alias_verified": False},
            "transport_record": {"request_hex": "0011", "response_hex": "2233"}}


def direct(operation, *, execute, linux_device, timeout_s):
    return operation(execute=execute, linux_device=linux_device)


def run(clock, read, **options):
    return tool.observe_usb(execute=True, linux_device="2:4", samples=3, interval_ms=100,
                            read_memory=read, prepare_operation=direct,
                            monotonic=clock.now, sleep=clock.sleep, **options)


def test_preview_never_calls_reader_preparation_or_sleep():
    def forbidden(*args, **kwargs):
        pytest.fail("preview performed an external action")
    report = tool.observe_usb(read_memory=forbidden, prepare_operation=forbidden, sleep=forbidden)
    assert report["ok"] and report["status"] == "preview"
    assert report["frames"] == [] and report["device_access"] is False


def test_three_sessions_use_fixed_profile_strict_decoder_and_preserve_raw_evidence():
    clock, calls, reports = Clock(), [], []
    def read(**options):
        calls.append(options)
        result = raw()
        reports.append(result)
        clock.value += 0.01
        return result
    result = run(clock, read)
    assert result["ok"] and result["observed_samples"] == 3
    assert result["valid_frame_count"] == 3 and result["invalid_frame_count"] == 0
    assert len(clock.sleeps) == 2
    for frame, original, call in zip(result["frames"], reports, calls):
        assert frame["raw_report"] is original
        assert frame["mailbox"]["publish_sequence"] == 17
        assert frame["mailbox"]["consumed_input_sequence"] == 9
        assert frame["mailbox"]["Pcmd"] == pytest.approx(-0.2)
        assert call["transport"] == "linux-native" and call["profile"] == "bess-output-mailbox"
        assert call["execute"] is True and call["linux_device"] == "2:4"
        assert call["timeout_ms"] <= frame["remaining_budget_ms_at_start"] // 2
    assert result["cpu_state_verified"] is False
    assert result["application_identity_verified"] is False
    assert result["net2_client_activity_verified"] is False
    assert result["usb_mailbox_alias_verified"] is False


def test_automatic_host_preparation_occurs_once_and_passes_detach_to_each_session():
    clock, preparations, reads = Clock(), [], []
    def prepare(operation, **options):
        preparations.append(options)
        assert operation(execute=False, linux_device=None)["status"] == "preview"
        clock.value += 0.2
        result = operation(execute=True, linux_device="2:4", detach_kernel_driver=True)
        return {**result, "host_prepare": {"ok": True, "linux_device": "2:4"}}
    def read(**options):
        reads.append(options)
        return raw()
    result = tool.observe_usb(execute=True, samples=3, interval_ms=100, timeout_s=2,
                              prepare_operation=prepare, read_memory=read,
                              monotonic=clock.now, sleep=clock.sleep)
    assert result["ok"] and result["host_prepare"]["ok"]
    assert len(preparations) == 1 and len(reads) == 3
    assert all(call["detach_kernel_driver"] is True for call in reads)
    assert result["frames"][0]["remaining_budget_ms_at_start"] == 1800


def test_host_preparation_uses_overall_deadline_and_no_read_starts_after_it():
    clock = Clock()
    def prepare(operation, **options):
        clock.value += 1.1
        return operation(execute=True, linux_device="2:4", detach_kernel_driver=True)
    def forbidden(**options):
        pytest.fail("read started after host preparation exhausted deadline")
    result = tool.observe_usb(execute=True, timeout_s=1, prepare_operation=prepare,
                              read_memory=forbidden, monotonic=clock.now, sleep=clock.sleep)
    assert result["status"] == "deadline-exceeded" and result["frames"] == []


def test_remaining_budget_caps_each_transfer_and_overrun_stops_later_reads():
    clock, calls = Clock(), []
    def read(**options):
        calls.append(options)
        clock.value += 0.6
        return raw()
    result = run(clock, read, timeout_s=1)
    assert len(calls) == 2 and result["status"] == "deadline-exceeded"
    assert calls[0]["timeout_ms"] == 500
    assert calls[1]["timeout_ms"] <= 150
    assert result["deadline_exceeded"] is True and len(result["frames"]) == 2


def test_first_transport_or_lease_failure_stops_without_retry_and_keeps_unknown():
    clock, calls = Clock(), []
    failed = {"ok": False, "stage": "lease", "request_outcome": "unknown", "device_access": False,
              "transport_record": {"response_hex": "partial"}}
    def read(**options):
        calls.append(options)
        return failed
    result = run(clock, read)
    assert len(calls) == 1 and not clock.sleeps
    assert result["status"] == "transport-failed" and result["request_outcome"] == "unknown"
    assert result["frames"][0]["raw_report"] is failed


def test_transport_exception_stops_once():
    clock, calls = Clock(), []
    def read(**options):
        calls.append(options)
        raise OSError("USB timeout")
    result = run(clock, read)
    assert len(calls) == 1 and result["request_outcome"] == "unknown"
    assert result["frames"][0]["error"] == "USB timeout"


def test_invalid_mailbox_is_retained_and_never_upgraded_to_valid():
    clock, calls = Clock(), []
    torn = words()
    torn[-1] += 1
    def read(**options):
        calls.append(options)
        return raw(torn)
    result = run(clock, read)
    assert len(calls) == 3 and result["valid_frame_count"] == 0
    assert result["invalid_frame_count"] == 3 and result["status"] == "invalid-mailbox"
    assert all("mailbox" not in frame for frame in result["frames"])
    assert all(frame["raw_report"]["value_candidate"]["words"] == torn for frame in result["frames"])


@pytest.mark.parametrize("values", [[0] * 12, [0] * 11, [True] * 12, words(pcmd=2), words(flags=8)])
def test_strict_decoder_rejects_bad_guards_counts_types_flags_and_commands(values):
    result = run(Clock(), lambda **options: raw(values))
    assert result["invalid_frame_count"] == 3 and result["ok"] is False


def test_interruption_retains_earlier_frames_and_stops_without_replay():
    clock, calls = Clock(), []
    def read(**options):
        calls.append(options)
        if len(calls) == 2:
            raise KeyboardInterrupt()
        return raw()
    result = run(clock, read)
    assert len(calls) == 2 and len(result["frames"]) == 2
    assert result["frames"][0]["decode_status"] == "valid-candidate"
    assert result["status"] == "interrupted" and result["request_outcome"] == "unknown"


@pytest.mark.parametrize("options", [
    {"samples": 0}, {"samples": 301}, {"samples": True}, {"interval_ms": 99}, {"interval_ms": 1001},
    {"timeout_s": 61}, {"timeout_s": float("nan")}, {"timeout_s": True}, {"transfer_timeout_ms": 0},
    {"linux_device": "bad"}, {"detach_kernel_driver": 1}, {"provenance_note": 42},
])
def test_bad_arguments_rejected_before_preparation(options):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid options started preparation")
    with pytest.raises(ValueError):
        tool.observe_usb(execute=True, prepare_operation=forbidden, **options)


def test_operator_provenance_note_remains_unverified():
    report = tool.observe_usb(provenance_note="source SHA declared by operator")
    assert report["provenance_note"] == "source SHA declared by operator"
    assert report["provenance_authenticated"] is False


def test_cli_preview_writes_new_json_and_never_overwrites(tmp_path, capsys):
    target = tmp_path / "new" / "observation.json"
    assert tool.main(["--output", str(target)]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["status"] == "preview" and json.loads(target.read_text()) == report
    original = target.read_bytes()
    assert tool.main(["--execute", "--output", str(target)]) == 1
    assert json.loads(capsys.readouterr().out)["device_access"] is False
    assert target.read_bytes() == original


def test_cli_bad_arguments_print_one_json(capsys):
    assert tool.main(["--samples", "0"]) == 1
    assert json.loads(capsys.readouterr().out)["stage"] == "arguments-or-output"
