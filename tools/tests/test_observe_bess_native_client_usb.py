"""Host-only diagnostic observer vectors; no USB, process or device required."""
import ctypes
import importlib.util
import json
from pathlib import Path
import socket
import subprocess

import pytest

ROOT = Path(__file__).resolve().parents[2]
SPEC = importlib.util.spec_from_file_location("native_client_observer", ROOT / "tools/observe_bess_native_client_usb.py")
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


def successful_words():
    # Wire vector written independently of the production decoder. One P/Q
    # ACK pair followed by the image's explicit max_cycles=1 local stop.
    return [0, 400, 1, 1, 14, 0, 0, 1, 0, 1, 0, 54, 0, 89, 2, 2,
            0, 3, 0, 0, 0, 2000, 0, 1, 0, 1, 0, 20, 0, 0, 0, 400]


def raw(words=None):
    return {"schema": "plcidf.usb-memory-observation.v1", "ok": True,
            "read_profile": "bess-client-diagnostics", "device_access": True,
            "request_outcome": "correlated_candidate_data",
            "target": {"linux_device": "002:004", "vidpid": "0471:a531", "serial": None},
            "value_candidate": {"words": successful_words() if words is None else words},
            "transport_record": {"request_hex": "0011", "response_hex": "2233"}}


def direct(operation, *, execute, linux_device, timeout_s):
    return operation(execute=execute, linux_device=linux_device)


def observe(clock, read, **options):
    return tool.observe_usb(execute=True, linux_device="2:4", samples=3, interval_ms=100,
                            prepare_operation=direct, read_memory=read,
                            monotonic=clock.now, sleep=clock.sleep, **options)


def test_exact_p_q_ack_vector_preserves_clock_and_assurance_boundaries():
    value = tool.decode_diagnostics(successful_words())
    assert value["publish_sequence"] == 400
    assert value["engine"]["state"] == {"code": 1, "name": "STOPPED"}
    assert value["engine"]["error"]["name"] == "STOPPED"
    assert value["engine"]["p_outcome"]["name"] == "ACKNOWLEDGED"
    assert value["engine"]["q_outcome"]["name"] == "ACKNOWLEDGED"
    assert value["engine"]["completed_cycles"] == 1
    assert value["engine"]["tx_bytes"] == 54 and value["engine"]["rx_bytes"] == 89
    assert value["raw_tcp"]["operation"]["name"] == "CLOSE"
    assert value["control"]["submissions"] == 1
    assert value["clock"]["physical_clock_verified"] is False
    assert value["clock"]["source_age_ms"] is None
    assert "unverified" in value["ack_scope"]


def test_actual_first_failed_run_vector_decodes_without_calling_it_success():
    words = [0, 1337, 1, 13, 3, 2, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0,
             0, 3, 0, 1, 0, 6685, 0, 1, 0, 0, 0, 2, 0, 0, 0, 1337]
    value = tool.decode_diagnostics(words)
    assert value["engine"]["state"]["name"] == "FAULT_LOCKED"
    assert value["engine"]["error"]["name"] == "HAL"
    assert value["raw_tcp"]["error"]["name"] == "BINDING_ERROR"
    assert value["raw_tcp"]["last_dispatch_result_low16"] == 1
    assert value["raw_tcp"]["invoke_count"] == 2
    assert value["engine"]["read_generation"] == 0
    assert value["control"]["submissions"] == 0


def test_high_word_first_u32_and_truncated_dispatch_are_not_sign_extended():
    words = successful_words()
    words[6:8] = [0x1234, 0x5678]
    words[20:22] = [0xffff, 0xffff]
    words[19] = 65535
    value = tool.decode_diagnostics(words)
    assert value["engine"]["read_generation"] == 0x12345678
    assert value["clock"]["nominal_ms"] == 0xffffffff
    assert value["raw_tcp"]["last_dispatch_result_low16"] == 65535


@pytest.mark.parametrize("index,value", [(0, 0x8000), (31, 401), (2, 2), (3, 16), (4, 15),
    (5, 11), (14, 5), (15, 5), (17, 4), (18, 5), (22, 7), (23, 2), (28, 2), (29, 1), (6, True)])
def test_decoder_rejects_bad_guard_schema_enum_and_boolean(index, value):
    words = successful_words()
    words[index] = value
    with pytest.raises(ValueError):
        tool.decode_diagnostics(words)


@pytest.mark.parametrize("words", [[0] * 32, [0] * 31, [0] * 33, None, (0,) * 32])
def test_decoder_rejects_uninitialized_or_wrong_shape(words):
    with pytest.raises(ValueError):
        tool.decode_diagnostics(words)


def test_preview_opens_no_process_socket_library_reader_or_host_preparation(monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail("preview touched an external resource")
    monkeypatch.setattr(subprocess, "Popen", forbidden)
    monkeypatch.setattr(socket, "socket", forbidden)
    monkeypatch.setattr(ctypes, "CDLL", forbidden)
    result = tool.observe_usb(read_memory=forbidden, prepare_operation=forbidden, sleep=forbidden)
    assert result["status"] == "preview" and result["device_access"] is False
    assert result["frames"] == []


def test_finite_reads_use_only_fixed_profile_and_preserve_target_and_raw_report():
    clock, calls, records = Clock(), [], []
    def read(**options):
        calls.append(options)
        result = raw()
        records.append(result)
        clock.value += .01
        return result
    result = observe(clock, read)
    assert result["status"] == "observed" and result["valid_frame_count"] == 3
    assert result["unknown_frame_count"] == 0 and len(clock.sleeps) == 2
    for frame, original, call in zip(result["frames"], records, calls):
        assert frame["raw_report"] is original
        assert frame["target"] is original["target"]
        assert call["profile"] == "bess-client-diagnostics"
        assert call["transport"] == "linux-native" and call["execute"] is True
        assert call["timeout_ms"] <= frame["remaining_budget_ms_at_start"] // 2
    assert result["circuit_stability_verified"] is False
    assert result["actuator_response_verified"] is False
    assert result["application_identity_verified"] is False
    assert result["physical_clock_verified"] is False


def test_host_preparation_occurs_once_and_preserves_detach_and_budget():
    clock, preparations, calls = Clock(), [], []
    def prepare(operation, **options):
        preparations.append(options)
        assert operation(execute=False, linux_device=None)["status"] == "preview"
        clock.value += .2
        result = operation(execute=True, linux_device="2:4", detach_kernel_driver=True)
        return {**result, "host_prepare": {"ok": True}}
    def read(**options):
        calls.append(options)
        return raw()
    result = tool.observe_usb(execute=True, samples=2, timeout_s=2, read_memory=read,
                              prepare_operation=prepare, monotonic=clock.now, sleep=clock.sleep)
    assert len(preparations) == 1 and len(calls) == 2
    assert all(call["detach_kernel_driver"] for call in calls)
    assert result["frames"][0]["remaining_budget_ms_at_start"] == 1800


@pytest.mark.parametrize("failure", ["torn", "failed", "exception", "profile", "schema"])
def test_first_read_or_decode_failure_stops_with_unknown_and_no_retry(failure):
    clock, calls = Clock(), []
    def read(**options):
        calls.append(options)
        if failure == "exception":
            raise OSError("lease or USB failure")
        result = raw()
        if failure == "torn":
            result["value_candidate"]["words"][-1] += 1
        elif failure == "failed":
            result.update(ok=False, request_outcome="unknown")
        elif failure == "profile":
            result["read_profile"] = "bess-output-mailbox"
        else:
            result["schema"] = "foreign"
        return result
    result = observe(clock, read)
    assert len(calls) == 1 and not clock.sleeps
    assert result["request_outcome"] == result["observation_outcome"] == "unknown"
    assert result["unknown_frame_count"] == 1 and result["ok"] is False
    assert result["frames"][0]["decode_status"] == "unknown"
    assert "diagnostics" not in result["frames"][0]


def test_previous_valid_frame_survives_interruption_without_replay():
    clock, calls = Clock(), []
    def read(**options):
        calls.append(options)
        if len(calls) == 2:
            raise KeyboardInterrupt()
        return raw()
    result = observe(clock, read)
    assert len(calls) == 2 and result["status"] == "interrupted"
    assert result["valid_frame_count"] == 1 and result["request_outcome"] == "unknown"


def test_no_read_starts_after_preparation_consumes_deadline():
    clock = Clock()
    def prepare(operation, **options):
        clock.value = 1.1
        return operation(execute=True, linux_device="2:4")
    def forbidden(**options):
        pytest.fail("read started after total deadline")
    result = tool.observe_usb(execute=True, timeout_s=1, prepare_operation=prepare,
                              read_memory=forbidden, monotonic=clock.now, sleep=clock.sleep)
    assert result["status"] == "deadline-exceeded" and result["frames"] == []


def test_transfer_timeout_is_capped_and_late_cleanup_cannot_start_another_read():
    clock, calls = Clock(), []
    def read(**options):
        calls.append(options)
        clock.value += 1.2
        return raw()
    result = observe(clock, read, timeout_s=1)
    assert calls[0]["timeout_ms"] == 500 and len(calls) == 1
    assert result["deadline_exceeded"] and result["ok"] is False


def test_failed_unknown_host_ensure_never_reads_or_promotes_result():
    def prepare(operation, **options):
        preview = operation(execute=False, linux_device=None)
        return {**preview, "ok": False, "status": "unknown", "stage": "host-prepare",
                "host_prepare": {"status": "unknown", "error": "ownership unresolved"}}
    def forbidden(**options):
        pytest.fail("read started after failed preparation")
    result = tool.observe_usb(execute=True, prepare_operation=prepare, read_memory=forbidden)
    assert result["status"] == "unknown" and result["device_access"] is False
    assert result["host_prepare"]["error"] == "ownership unresolved"


@pytest.mark.parametrize("options", [{"samples": 0}, {"samples": True}, {"samples": 301},
    {"interval_ms": 99}, {"interval_ms": 1001}, {"timeout_s": True}, {"timeout_s": float("nan")},
    {"timeout_s": 61}, {"transfer_timeout_ms": 0}, {"linux_device": "bad"},
    {"detach_kernel_driver": 1}, {"provenance_note": 42}])
def test_argument_errors_precede_all_external_actions(options):
    def forbidden(*args, **kwargs):
        pytest.fail("invalid arguments triggered host preparation")
    with pytest.raises(ValueError):
        tool.observe_usb(execute=True, prepare_operation=forbidden, **options)


def test_cli_preview_json_output_collision_blocks_execute_before_access(tmp_path, capsys, monkeypatch):
    output = tmp_path / "new" / "observe.json"
    assert tool.main(["--output", str(output)]) == 0
    result = json.loads(capsys.readouterr().out)
    assert json.loads(output.read_text()) == result and result["status"] == "preview"
    before = output.read_bytes()
    def forbidden(*args, **kwargs):
        pytest.fail("output collision touched USB")
    monkeypatch.setattr(tool, "automatic_native_operation", forbidden)
    assert tool.main(["--execute", "--output", str(output)]) == 1
    assert json.loads(capsys.readouterr().out)["device_access"] is False
    assert output.read_bytes() == before


def test_cli_invalid_arguments_return_single_structured_json(capsys):
    assert tool.main(["--samples", "no"]) == 1
    assert json.loads(capsys.readouterr().out)["stage"] == "arguments-or-output"
