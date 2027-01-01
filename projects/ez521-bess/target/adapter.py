"""Easy521 joint native v2-v4 shared interface snapshots for PLC-IDF schema 3.

Only monitor with explicit interface-only options can open the macOS CDC
endpoint. One observation uses fixed memory READ profiles and existing project
decoders. No CPU command, file transfer, PLC write, CSV or recovery loop.
The layout check cannot establish a unique device, deployed image, command
execution, model freshness or an ST-to-hardware mapping. See WATCH.md.
"""
from __future__ import annotations

from pathlib import Path
import re
import secrets
import subprocess
import time


ROOT = Path(__file__).resolve().parents[1]
OPERATIONS = frozenset({"monitor"})
# Evidence: tools/bess_native_joint_client_main.c client_state and startup.
# D2000 is a private state header only. Matching it is not source attestation.
_JOINT_HEADER = (0x424A4C50, 2)
_PROFILES = frozenset({"bess-client-store-header", "bess-client-diagnostics", "bess-client-io"})
_INPUTS = {
    "LAST_VOLTAGE_PU": "REAL", "LAST_LINE_P_PU": "REAL",
    "LAST_LINE_Q_PU": "REAL", "LAST_LOADING_PU": "REAL",
    "PREVIOUS_ACK_P_PU": "REAL", "PREVIOUS_ACK_Q_PU": "REAL",
    "FEEDBACK_ESTIMATED": "BOOL", "SOC_RATIO": "REAL",
    "FEEDBACK_P_PU": "REAL", "FEEDBACK_Q_PU": "REAL", "DECISION_DT_S": "REAL",
}
_OUTPUTS = {
    "CALCULATED_P_PU": "REAL", "CALCULATED_Q_PU": "REAL",
    "OPTIMIZER_P_PU": "REAL", "OPTIMIZER_Q_PU": "REAL",
    "SOLVER_STATUS": "UINT", "SAFETY_STATUS": "UINT", "SUBMITTED": "BOOL",
    "P_OUTCOME": "UINT", "Q_OUTCOME": "UINT", "P_ACK": "BOOL", "Q_ACK": "BOOL",
    "TCP_CONNECTED": "BOOL", "MB_STATE": "UINT", "ENGINE_ERROR": "UINT",
    "RAW_ERROR": "UINT", "FB_ERROR": "UINT", "GENERATION": "UDINT",
    "COMPLETED_CYCLES": "UDINT", "CONTEXT_MATCHED": "BOOL",
}


def _read(channel, profile, sequence, deadline, *, allowed=_PROFILES):
    from tools import easy521_memory_protocol as memory

    if profile not in allowed or time.monotonic() >= deadline:
        raise ValueError("invalid or expired read")
    request = memory.build_read_request(profile=profile, sequence=sequence)
    # Only selector 3/op 1 for one predeclared profile. Validate the exact
    # frame before the transport, then correlate the reply against it.
    memory.parse_read_request(request, profile=profile)
    reply = channel._read_reply(request, maximum=memory.response_frame_bytes(profile),
                                deadline=deadline)
    result = memory.parse_read_response(reply, request=request, profile=profile)
    if result["ok"] is not True:
        raise OSError("monitor read rejected")
    return result["value_candidate"]


def _diagnostic(channel, sequence, deadline):
    from tools.monitor_device import decode_diagnostics

    words = _read(channel, "bess-client-diagnostics", sequence, deadline)["words"]
    snapshot = decode_diagnostics(words)
    # D220..251 v1, publish() and bess_native_modbus_client.h. Reject foreign
    # enums and non-Boolean TCP state instead of coercing them into valid data.
    if (snapshot["publication"] > 0x7fffffff or words[3] >= 16 or words[28] not in (0, 1)
            or snapshot["p_outcome"] > 4 or snapshot["q_outcome"] > 4):
        raise ValueError("unsupported diagnostic layout")
    snapshot["state_code"] = words[3]
    snapshot["raw_words"] = words
    return snapshot


def _ack(outcome):
    # The project's BESS_MB_ACKNOWLEDGED=2 and REJECTED=3 are explicit.
    # NOT_SENT, IN_FLIGHT and UNKNOWN have no confirmed result.
    return {2: True, 3: False}.get(outcome)


def _values(first, context, last):
    """Keep context separate from the most recent diagnostic snapshot.

    Publication, generation and cycle counters are local to a PLC session.
    The context stores a past decision. Even bracketed reads do not prove its
    source age or that a transport outcome belongs to that same decision.
    """
    if (last["publication"] < first["publication"] or last["nominal_ms"] < first["nominal_ms"]
            or last["generation"] < first["generation"] or last["cycles"] < first["cycles"]):
        raise ValueError("publication reset during observation")
    values = dict.fromkeys({**_INPUTS, **_OUTPUTS})
    values.update(
        TCP_CONNECTED=last["connected"], MB_STATE=last["state_code"],
        ENGINE_ERROR=last["error"], RAW_ERROR=last["raw_error"], FB_ERROR=last["fb_error"],
        GENERATION=last["generation"], COMPLETED_CYCLES=last["cycles"],
        P_OUTCOME=last["p_outcome"], Q_OUTCOME=last["q_outcome"],
        P_ACK=_ack(last["p_outcome"]), Q_ACK=_ack(last["q_outcome"]), CONTEXT_MATCHED=False,
    )
    # A new session obtains actual zero-command acknowledgements before its
    # first optimizer invocation. Do not carry previous session values across
    # this boundary or republish held data during backoff or a locked state.
    if (not context or not first["cycles"] or not first["connected"] or not last["connected"]
            or first["error"] or last["error"] or first["raw_error"] or last["raw_error"]
            or first["state_code"] not in range(4, 12) or last["state_code"] not in range(4, 12)
            or context["flags"]["fault_latched"]
            or not first["publication"] <= context["publish_sequence"] <= last["publication"]
            or not first["generation"] == context["read_generation_low32"] == last["generation"]):
        return values
    m, qp, safety = context["measurement"], context["optimizer"], context["safety"]
    values.update(
        CONTEXT_MATCHED=True, LAST_VOLTAGE_PU=m["v"], LAST_LINE_P_PU=m["p_line"],
        LAST_LINE_Q_PU=m["q_line"], LAST_LOADING_PU=m["loading"],
        PREVIOUS_ACK_P_PU=m["p_previous"], PREVIOUS_ACK_Q_PU=m["q_previous"],
        FEEDBACK_ESTIMATED=context["flags"]["feedback_estimated"],
        SOC_RATIO=m["soc"], FEEDBACK_P_PU=m["p_feedback"], FEEDBACK_Q_PU=m["q_feedback"],
        DECISION_DT_S=m["dt_s"], CALCULATED_P_PU=safety["p_cmd"], CALCULATED_Q_PU=safety["q_cmd"],
        OPTIMIZER_P_PU=qp["p_cmd"], OPTIMIZER_Q_PU=qp["q_cmd"],
        SOLVER_STATUS=qp["code"], SAFETY_STATUS=safety["code"], SUBMITTED=context["flags"]["submitted"],
    )
    return values


def _observe(session, channel_type=None, *, inspect_io=None, inspect_unknown=None):
    from tools.bess_joint_context import decode_context, validate_source_layout
    if channel_type is None:
        from tools.easy521_macos_usb import SerialReads as channel_type

    validate_source_layout()  # Static local layout only, never a PLC image hash.
    with channel_type() as channel:
        started = time.monotonic()
        deadline = started + 4.0  # Shared by all four fixed reads after USB discovery.
        sequence = secrets.randbits(16)
        header = _read(channel, "bess-client-store-header", sequence, deadline)
        # v3/v4 retain the four fixed mailbox reads. Additional symbol
        # pages are requested only by the opt-in desktop inspection hook.
        if (header["magic_u32"] != _JOINT_HEADER[0]
                or header["version_u32"] not in (_JOINT_HEADER[1], 3, 4)):
            if inspect_unknown:
                # Only the local viewer opts in. No joint interpretation or
                # custom point reads when another application occupies STORE.
                return {**inspect_unknown(channel, deadline), "run_id": session,
                        "age_ms": round((time.monotonic()-started)*1000), "source_sha256": None}
            raise ValueError("unknown application layout")
        first = _diagnostic(channel, (sequence + 1) & 0xffff, deadline)
        words = _read(channel, "bess-client-io", (sequence + 2) & 0xffff, deadline)["words"]
        last = _diagnostic(channel, (sequence + 3) & 0xffff, deadline)
        extra = inspect_io(channel, deadline, last["raw_words"], words, header["version_u32"]) if inspect_io else {}
    try:
        context = decode_context(words)
    except ValueError:
        # Before a first calculation or during a torn publication the guarded
        # diagnostics may still be available. No prior values are cached.
        context = None
    values = _values(first, context, last)
    return {
        **extra, "run_id": session, "scan_count": last["publication"], "elapsed_ms": last["nominal_ms"],
        "age_ms": round((time.monotonic() - started) * 1000), "source_sha256": None, "values": values,
    }


def execute(operation: str, request: dict) -> dict:
    """Provide one schema3 interface-only monitor response, with no persistence.

    request must explicitly select a read-only observation of this project.
    watch_session identifies the observer only. Elapsed time is scan-derived
    nominal milliseconds. age_ms measures host read latency, never Modbus
    source age. Invalid requests and other operations fail without access.
    An unverified read returns unknown with no retry and no packet mirrors.
    """
    result = {"ok": False, "status": "unsupported", "device_access": False, "read_only": True,
              "interfaces_only": True, "automatic_retries": 0, "plc_writes": 0}
    if operation != "monitor" or type(request) is not dict:
        return {**result, "error": "only monitor is implemented in this local adapter"}
    if request.get("execute") is False:
        return {**result, "ok": True, "status": "preview"}
    options = request.get("options")
    if (request.get("schema") != "plcidf.adapter-request.v1" or request.get("execute") is not True
            or request.get("read_only") is not True or request.get("operation") != "monitor"
            or request.get("project_dir") != str(ROOT) or request.get("target_id") != "easy521"
            or type(options) is not dict or options.get("watch_interfaces") is not True
            or options.keys() - {"watch_interfaces", "watch_session", "sample_ms", "duration"}):
        return {**result, "error": "requires explicit watch_interfaces monitor of this project"}
    session = options.get("watch_session")
    if not isinstance(session, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", session):
        return {**result, "error": "watch_session must identify the observer"}
    try:
        sample = _observe(session)
    except (OSError, ValueError, ImportError, subprocess.SubprocessError) as exc:
        return {**result, "status": "unknown", "device_access": "unknown",
                "error": f"interface observation unavailable ({type(exc).__name__})"}
    return {**result, "ok": True, "status": "observed", "device_access": True,
            "signals": {"inputs": dict(_INPUTS), "outputs": dict(_OUTPUTS)}, "sample": sample,
            "quality": {"device_identity": "unknown", "deployed_source": "unknown", "atomic": False,
                        "session": "host-observer", "clock": "nominal-5ms",
                        "age": "host-read-duration", "measurement_age": "unknown",
                        "physical_response": "unknown"}}
