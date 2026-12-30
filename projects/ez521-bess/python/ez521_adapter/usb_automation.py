"""Bounded Easy521 USB host preparation for WSL, separate from PLC requests.

Only the observed 0471:a531 product is supported. Windows ``usbipd state`` JSON
and Linux sysfs identify the current connection, never a permanent CPU identity.
Status is read only; setup/ensure are inert plans until execute=True. Execution
may install the narrow Windows AutoBind policy (one normal UAC prompt), attach
once, and install the fixed dialout/0660 Linux rule. No CPU/application command,
firmware operation, group change, broad chmod, reconnect or replay occurs here.

All Windows subprocesses use interop.run_command with retries disabled and one
shared deadline. An uncertain host write stops the sequence and stays unknown.
The native-operation adapter performs local validation before host changes and
preserves the original operation's outcome, including an uncertain PLC write.
"""

from __future__ import annotations

import getpass
import json
import math
import ntpath
import os
from pathlib import Path
import re
import time
from typing import Callable

from . import interop
from .config import load_config, runtime_asset
from .usb_linux import VIDPID, discover_easy521, plan_udev_access


_BUSID = re.compile(r"[0-9]+(?:-[0-9]+)+")
_INSTANCE = re.compile(r"USB\\VID_([0-9A-F]{4})&PID_([0-9A-F]{4})(?:[\\&]|$)", re.I)
_HELPER_SCHEMA = "plc-idf.easy521-usb-host-setup.v1"


class _Stop(Exception):
    def __init__(self, status: str, message: str):
        self.status, self.message = status, message


def _seconds(value) -> float:
    if (isinstance(value, bool) or not isinstance(value, (int, float))
            or not math.isfinite(value) or not 1 <= value <= 120):
        raise ValueError("timeout_s must be finite seconds in 1..120")
    return float(value)


def _distribution(value: str | None) -> str:
    selected = value if value is not None else os.environ.get("WSL_DISTRO_NAME", "Ubuntu")
    if (not isinstance(selected, str) or not selected or len(selected) > 128
            or any(ord(character) < 32 for character in selected)):
        raise ValueError("distribution must be a nonempty WSL distro name without control characters")
    return selected


def _windows_executable(value: str) -> str:
    # A Linux-visible MSI path is translated without running wslpath or a shell.
    match = re.fullmatch(r"/mnt/([a-zA-Z])/(.+)", value)
    windows = (match[1].upper() + ":\\" + match[2].replace("/", "\\")) if match else value
    if (not re.match(r"^[A-Za-z]:\\", windows)
            or ntpath.basename(windows).lower() != "usbipd.exe"
            or any(ord(character) < 32 or character == '"' for character in windows)):
        raise ValueError("usbipd_exe must identify a local Windows usbipd.exe")
    return windows


def _parse_state(stdout: str) -> list[dict]:
    """Parse usbipd-win 5.x's machine interface; never parse localized list text."""
    try:
        document = json.loads(stdout.lstrip("\ufeff"))
    except (ValueError, AttributeError) as error:
        raise _Stop("invalid-state", "usbipd state did not return a JSON document") from error
    if not isinstance(document, dict) or not isinstance(document.get("Devices"), list):
        raise _Stop("invalid-state", "usbipd state JSON has no Devices array")
    devices, seen = [], set()
    for row in document["Devices"]:
        if not isinstance(row, dict) or "BusId" not in row:
            raise _Stop("invalid-state", "usbipd state contains an invalid device record")
        busid = row["BusId"]
        if busid is None:
            continue  # Persisted, disconnected entries are not candidate devices.
        instance = row.get("InstanceId")
        if (not isinstance(busid, str) or not _BUSID.fullmatch(busid)
                or busid in seen or not isinstance(instance, str)
                or "ClientIPAddress" not in row or "PersistedGuid" not in row):
            raise _Stop("invalid-state", "Connected USB identity/state is missing, invalid or duplicated")
        client, persisted = row["ClientIPAddress"], row["PersistedGuid"]
        if any(value is not None and (not isinstance(value, str) or not value)
               for value in (client, persisted)):
            raise _Stop("invalid-state", "Invalid USB attachment or sharing observation")
        seen.add(busid)
        product = _INSTANCE.match(instance)
        vidpid = f"{product[1]}:{product[2]}".lower() if product else None
        devices.append({"busid": busid, "instance_id": instance, "vidpid": vidpid,
                        "attached": client is not None, "shared": persisted is not None,
                        "client_ip_address": client, "persisted_guid": persisted,
                        "cpu_identity": "unknown", "application_identity": "unknown"})
    return devices


def _select(devices: list[dict], busid: str | None, pinned: dict | None = None) -> dict:
    if busid is not None:
        candidates = [row for row in devices if row["busid"] == busid]
        if not candidates:
            raise _Stop("not-found", f"Explicit BUSID {busid} is absent; no fallback selection")
        if candidates[0]["vidpid"] != VIDPID:
            raise _Stop("identity-mismatch", f"BUSID {busid} is not the supported {VIDPID} product")
    else:
        candidates = [row for row in devices if row["vidpid"] == VIDPID]
        if len(candidates) != 1:
            raise _Stop("ambiguous" if candidates else "not-found",
                        "Automatic selection requires exactly one connected 0471:a531 product")
    selected = candidates[0]
    if pinned is not None and (selected["busid"] != pinned["busid"]
                              or selected["instance_id"].casefold() != pinned["instance_id"].casefold()):
        raise _Stop("identity-changed", "The selected Windows USB connection changed; no fallback or replay")
    return dict(selected)


def _linux_observation(raw: dict, devices: list[dict], selected: dict) -> dict:
    """Separate file access from driver availability; descriptor scope stays explicit."""
    result = dict(raw)
    result.update(host_node_ready=False, native_ready=False, managed_session_ready=False,
                  managed_detach_required=False, linux_device=None)
    item = raw.get("selected")
    attached = [row for row in devices if row["vidpid"] == VIDPID and row["attached"]]
    if not selected["attached"] or len(attached) != 1 or not isinstance(item, dict):
        return result
    node = item.get("devnode") or {}
    ready = (raw.get("status") == "ready" and item.get("complete") is True
             and node.get("exists") is True and node.get("character_device") is True
             and node.get("readable") is True and node.get("writable") is True)
    interfaces = item.get("interfaces") or []
    drivers = [row for row in interfaces if row.get("driver")]
    # The managed session only knows the observed CDC control/data pair. Other
    # drivers or incomplete interface metadata cannot be authorized by analogy.
    known = {row.get("number") for row in interfaces} >= {0, 1}
    supported = all(row.get("driver") == "cdc_acm" and row.get("number") in (0, 1)
                    for row in drivers)
    control = [row.get("driver") for row in interfaces if row.get("number") == 0]
    data = [row.get("driver") for row in interfaces if row.get("number") == 1]
    known = known and len(control) == len(data) == 1
    # Detaching control0 is the only proven CDC restore scope. A data-only
    # binding is refused by the native session and must not appear ready here.
    supported = supported and not (data and data[0] and (not control or not control[0]))
    result.update(linux_device=item.get("linux_device"), host_node_ready=bool(ready),
                  native_ready=bool(ready and known and not drivers),
                  managed_session_ready=bool(ready and known and supported),
                  managed_detach_required=bool(drivers),
                  driver_availability="bound" if drivers else "unbound")
    return result


def manage_usb(cfg, *, action: str = "ensure", execute: bool = False,
               busid: str | None = None, distribution: str | None = None,
               timeout_s: float = 60, runner=None,
               discover: Callable = discover_easy521) -> dict:
    """Inspect, plan or prepare one current Easy521 connection in WSL.

    Args: cfg supplies usbipd/PowerShell paths and project root. action is status,
        setup or ensure; setup/ensure require execute=True for any subprocess or
        sysfs access. busid=None selects a unique current product, deliberately
        ignoring the legacy fixed cfg.device.busid; explicit busid never falls
        back. distribution is an exact WSL distro name. timeout_s is the whole
        operation bound in seconds, 1..120. runner follows interop's injectable
        subprocess signature; discover reads Linux metadata without endpoints.
    Returns: JSON-compatible report with stage/events, current host target,
        actual current-user node access, driver observations, and unknown CPU/
        application identity. ok means a valid plan/status observation or a
        usable managed native session, never proof of a PLC protocol response.
    Errors: Invalid public arguments raise ValueError; host/identity failures
        return ok=False. Uncertain writes return status/outcome=unknown and
        stop. A completed command's zero exit alone cannot prove installation.
    Side effects: Status reads only state/sysfs. Explicit execution can request
        UAC, install one product policy/rule and attach once; it never detaches,
        opens endpoints, sends PLC requests, retries or changes group membership.
    """
    timeout_s = _seconds(timeout_s)
    if action not in ("status", "setup", "ensure") or type(execute) is not bool:
        raise ValueError("action must be status/setup/ensure and execute must be boolean")
    if busid is not None and (not isinstance(busid, str) or not _BUSID.fullmatch(busid)):
        raise ValueError("busid must be an exact current USB BUSID")
    distro = _distribution(distribution)
    report = {"schema": "plcidf.usb-automation.v1", "action": action, "execute": execute,
              "ok": False, "status": "pending", "stage": "plan", "outcome": "not-started",
              "timeout_s": timeout_s, "distribution": distro, "requested_busid": busid,
              "vidpid": VIDPID, "target": None, "windows": None, "linux": None,
              "linux_device": None, "host_node_ready": False, "native_ready": False,
              "managed_session_ready": False, "managed_detach_required": False,
              "host_change_possible": False, "plc_request_outcome": "not-started",
              "device_access": False, "events": [], "error": None,
              "identity_scope": "current host USB connection; CPU/application identity unknown"}
    if action != "status" and not execute:
        report.update(ok=True, status="preview", stage="preview", plan={
            "selection": f"exact BUSID {busid}, product {VIDPID}" if busid else "unique current 0471:a531 product",
            "host_policy": "Allow AutoBind for hardware-id 0471:a531 only; normal UAC if missing",
            "attach": "at most once; never repeat an existing attachment",
            "linux_access": "fixed 0660 dialout udev rule via WSL root; no group changes",
            "driver_session": "observed CDC interfaces may be released temporarily by the native operation",
            "plc_requests": "none"})
        return report

    try:
        settle_value = cfg.device.get("attach_settle_s", 3.0)
        if (isinstance(settle_value, bool) or not isinstance(settle_value, (int, float))
                or not math.isfinite(settle_value) or not 0 <= settle_value <= 30):
            raise ValueError("attach_settle_s must be finite seconds in 0..30")
        settle = float(settle_value)
    except (AttributeError, TypeError, ValueError) as error:
        report.update(status="invalid-config", outcome="failed", error=str(error))
        return report

    deadline = time.monotonic() + timeout_s

    def remaining() -> float:
        value = deadline - time.monotonic()
        if value <= 0:
            raise _Stop("timeout", "Total USB preparation deadline elapsed; no further action started")
        return value

    def command(stage: str, argv: list[str], *, mutating=False):
        seconds = remaining()
        report["stage"] = stage
        if mutating:
            report["host_change_possible"] = True
        event = {"stage": stage, "argv": list(argv), "mutating": mutating, "attempts": 0}
        report["events"].append(event)
        try:
            result = interop.run_command(argv, policy=interop.RetryPolicy(timeout_s=seconds, retries=0),
                                         runner=runner, retryable=False)
        except (interop.InteropError, OSError) as error:
            event.update(error=str(error), outcome="unknown" if mutating else "failed")
            raise _Stop("unknown" if mutating else "unavailable", str(error)) from error
        except KeyboardInterrupt as error:
            event.update(error="Interrupted while waiting for host command", outcome="unknown" if mutating else "interrupted")
            raise _Stop("unknown" if mutating else "interrupted", event["error"]) from error
        event.update(returncode=result.returncode, timed_out=result.timed_out,
                     stdout=result.stdout, stderr=result.stderr, attempts=result.attempts)
        if not result.ok:
            event["outcome"] = "unknown" if mutating else "failed"
            raise _Stop("unknown" if mutating else ("timeout" if result.timed_out else "failed"),
                        f"{stage} failed; no retry: {result.stderr.strip() or result.summary()}")
        event["outcome"] = "completed"
        return result

    def state(pinned=None):
        result = command("windows-state", [cfg.device["usbipd_exe"], "state"])
        devices = _parse_state(result.stdout)
        report["windows"] = {"devices": devices}
        target = _select(devices, pinned["busid"] if pinned else busid, pinned)
        report["target"] = target
        return devices, target

    def observe(devices, selected):
        remaining()
        result = _linux_observation(discover(), devices, selected)
        report["linux"] = result
        for key in ("linux_device", "host_node_ready", "native_ready", "managed_session_ready",
                    "managed_detach_required"):
            report[key] = result[key]
        return result

    def install_policy():
        # Reserve time for the helper's final JSON. No shell code is composed;
        # all paths/parameters are separate argv elements, including UNC paths.
        seconds = remaining()
        if seconds < 1:
            raise _Stop("timeout", "Insufficient deadline to start bounded Windows host setup")
        helper = runtime_asset(Path(cfg.paths["project_root"]), "target/host_tools/setup_easy521_usb_host.ps1")
        argv = [cfg.bridge["powershell_exe"], "-NoLogo", "-NoProfile", "-NonInteractive",
                "-ExecutionPolicy", "Bypass", "-File", interop.to_windows_unc(helper, distro=distro),
                "-Action", "Install", "-UsbipdPath", _windows_executable(cfg.device["usbipd_exe"]),
                "-TimeoutSeconds", str(max(1, math.floor(seconds - 0.25)))]
        result = command("windows-host-setup", argv, mutating=True)
        try:
            value = json.loads(result.stdout.lstrip("\ufeff"))
        except (ValueError, AttributeError) as error:
            raise _Stop("unknown", "Windows host setup returned no trustworthy JSON result; do not repeat") from error
        report["host_setup"] = value
        if (not isinstance(value, dict) or value.get("schema") != _HELPER_SCHEMA
                or value.get("action") != "Install" or value.get("hardware_id") != VIDPID
                or type(value.get("ok")) is not bool or type(value.get("result_unknown")) is not bool
                or type(value.get("write_started")) is not bool):
            raise _Stop("unknown", "Unexpected host setup result identity/schema; do not repeat")
        if value["result_unknown"] or value.get("status") == "unknown":
            raise _Stop("unknown", value.get("error") or "Windows host setup outcome is unknown; no retry")
        if not value["ok"] or value.get("installed") is not True:
            raise _Stop("host-setup-failed", value.get("error") or "The exact AutoBind policy was not confirmed installed")
        if value.get("status") not in ("installed", "already-installed"):
            raise _Stop("unknown", "Host setup claimed success without a recognized installed status")

    try:
        devices, selected = state()
        pinned = dict(selected)
        linux = observe(devices, selected)
        if action == "status":
            report.update(ok=True, status="observed", stage="status", outcome="read-only")
            return report
        if action == "ensure" and linux["managed_session_ready"]:
            report.update(ok=True, status="ready", stage="ready", outcome="completed")
            return report
        if action == "setup" or (not selected["attached"] and not selected["shared"]):
            install_policy()
        # Re-pin the exact connection immediately before the one possible attach.
        # An explicit selection never falls back if it disappeared/re-enumerated.
        devices, selected = state(pinned)
        if not selected["attached"]:
            command("windows-attach", [cfg.device["usbipd_exe"], "attach", "--wsl", distro,
                                        "--busid", selected["busid"]], mutating=True)
            try:
                devices, selected = state(pinned)
            except _Stop as error:
                raise _Stop("unknown", f"Attachment was initiated but exact state readback failed: {error.message}") from error
            if not selected["attached"]:
                raise _Stop("unknown", "Attach completed without confirmed attachment; no automatic replay")
        linux = observe(devices, selected)
        udev_started = False
        settle_deadline = min(deadline, time.monotonic() + settle)
        while True:
            # A newly attached node may appear only during metadata polling.
            # Install at the first permission observation, at most once, then
            # continue read-only polling. Never replay after an uncertain write.
            if not udev_started and (action == "setup" or linux.get("status") == "permission_required"):
                plan = plan_udev_access(getpass.getuser(), distribution=distro)
                report["linux_access_plan"] = plan
                udev_started = True
                command("linux-udev-setup", plan["argv"], mutating=True)
                linux = observe(devices, selected)
                settle_deadline = min(deadline, time.monotonic() + settle)
            if linux["managed_session_ready"] or time.monotonic() >= settle_deadline:
                break
            time.sleep(min(0.1, max(0, settle_deadline - time.monotonic())))
            linux = observe(devices, selected)
        if not linux["managed_session_ready"]:
            raise _Stop("not-ready", "Selected Linux node/access or observed driver interfaces are not ready")
        # Final state readback keeps stale sysfs metadata from silently granting
        # a disappeared or replaced Windows connection to the native adapter.
        _, latest = state(pinned)
        if not latest["attached"]:
            raise _Stop("not-ready", "Selected Windows connection is no longer attached; no reconnect")
        report.update(ok=True, status="ready", stage="ready", outcome="completed")
    except _Stop as error:
        report.update(ok=False, status=error.status,
                      outcome="unknown" if error.status == "unknown" else "failed", error=error.message)
    except (OSError, ValueError) as error:
        report.update(ok=False, status="failed", outcome="failed", error=str(error))
    return report


def automatic_native_operation(operation: Callable, *, execute: bool,
                               linux_device: str | None = None, cfg=None,
                               busid: str | None = None, distribution: str | None = None,
                               timeout_s: float = 60, runner=None,
                               discover: Callable = discover_easy521) -> dict:
    """Validate locally, ensure the USB host, then invoke a native operation once.

    operation accepts execute/linux_device and, for automatic execution only,
    detach_kernel_driver keywords and returns its usual report dict. A preview
    or explicit BUS:ADDR directly calls that operation without config/discovery,
    interop, root or leases from this module. For automatic execution, successful
    execute=False validation precedes any host preparation; a failed/unknown
    preparation never starts the real operation. timeout_s bounds preparation
    only; the native callback retains its own explicit session timeout.
    The original real-operation result is preserved, with host_prepare added;
    uncertain PLC writes are never overridden by a successful host preparation.
    """
    if type(execute) is not bool:
        raise ValueError("execute must be boolean")
    automatic = linux_device is None or linux_device == "auto"
    if not execute or not automatic:
        return operation(execute=execute, linux_device=None if automatic else linux_device)
    _seconds(timeout_s)
    preflight = operation(execute=False, linux_device=None)
    if preflight.get("ok") is not True:
        return preflight
    prepared = manage_usb(cfg if cfg is not None else load_config(), action="ensure", execute=True,
                          busid=busid, distribution=distribution, timeout_s=timeout_s,
                          runner=runner, discover=discover)
    if prepared.get("ok") is not True:
        return {**preflight, "ok": False, "stage": "host-prepare",
                "status": "unknown" if prepared.get("status") == "unknown" else "host-prepare-failed",
                "error": prepared.get("error"), "host_prepare": prepared,
                "plc_request_outcome": "not-started", "device_access": False}
    result = operation(execute=True, linux_device=prepared["linux_device"], detach_kernel_driver=True)
    return {**result, "host_prepare": prepared}
