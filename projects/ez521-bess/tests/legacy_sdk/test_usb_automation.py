"""Offline USB host orchestration fixtures: no interop, root or device access."""

from copy import deepcopy
import json
from pathlib import Path
import subprocess

import pytest

from plc_idf import cli
from plc_idf.config import Config, DEFAULTS
from plc_idf import usb_automation as usb


def connected(busid="1-1", *, attached=True, shared=True, product="a531", instance=None):
    return {"BusId": busid, "InstanceId": instance or f"USB\\VID_0471&PID_{product}\\fixture-{busid}",
            "ClientIPAddress": "172.20.0.2" if attached else None,
            "PersistedGuid": "11111111-1111-1111-1111-111111111111" if shared else None}


def helper(**overrides):
    return {"schema": "plc-idf.easy521-usb-host-setup.v1", "action": "Install",
            "hardware_id": "0471:a531", "status": "installed", "installed": True,
            "ok": True, "result_unknown": False, "write_started": True, **overrides}


class Environment:
    def __init__(self, *, attached=True, shared=True, writable=True):
        self.rows = [connected(attached=attached, shared=shared)]
        self.writable = writable
        self.calls = []
        self.discover_calls = 0
        self.host_result = helper()
        self.fail = None
        self.state_transform = None
        self.drivers = "cdc_acm"

    def run(self, argv, *, timeout, cwd=None):
        assert 0 < timeout <= 120
        self.calls.append(list(argv))
        stage = ("state" if argv[-1] == "state" else "attach" if "attach" in argv
                 else "udev" if argv[0] == "wsl.exe" else "helper")
        if self.fail == stage:
            raise subprocess.TimeoutExpired(argv, timeout, output=b"incomplete")
        if stage == "state":
            rows = self.state_transform(deepcopy(self.rows), len(self.calls)) if self.state_transform else self.rows
            stdout = json.dumps({"Devices": rows})
        elif stage == "attach":
            self.rows[0]["ClientIPAddress"] = "172.20.0.2"
            stdout = "attached"
        elif stage == "udev":
            self.writable = True
            stdout = ""
        else:
            stdout = json.dumps(self.host_result)
        return subprocess.CompletedProcess(argv, 0, stdout=stdout, stderr="")

    def discover(self):
        self.discover_calls += 1
        if not self.rows or not self.rows[0].get("ClientIPAddress"):
            return {"status": "not_found", "selected": None, "devices": []}
        node = {"exists": True, "character_device": True, "readable": True,
                "writable": self.writable, "mode": "0660" if self.writable else "0664"}
        item = {"linux_device": "001:003", "complete": True, "devnode": node,
                "interfaces": [{"number": number, "driver": self.drivers} for number in (0, 1)],
                "cpu_identity": "unknown", "application_identity": "unknown"}
        return {"status": "ready" if self.writable else "permission_required",
                "selected": item, "devices": [item]}


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    values = deepcopy(DEFAULTS)
    values["paths"]["project_root"] = str(tmp_path)
    values["device"]["attach_settle_s"] = 0
    monkeypatch.setattr(usb.getpass, "getuser", lambda: "fixture_user")
    return Config(values, None)


def manage(cfg, env, **kwargs):
    return usb.manage_usb(cfg, execute=True, runner=env.run, discover=env.discover, **kwargs)


def forbidden(*args, **kwargs):
    raise AssertionError("Unexpected side effect or discovery in a pure preview")


@pytest.mark.parametrize("action", ["setup", "ensure"])
def test_preview_does_not_access_config_interop_sysfs_root_or_leases(action, monkeypatch):
    monkeypatch.setattr(usb.interop, "run_command", forbidden)
    result = usb.manage_usb(None, action=action, discover=forbidden, runner=forbidden)
    assert result["ok"] and result["status"] == "preview"
    assert result["events"] == [] and result["host_change_possible"] is False
    assert result["device_access"] is False and result["plc_request_outcome"] == "not-started"


def test_status_is_only_state_and_metadata_even_with_missing_permissions(cfg):
    env = Environment(writable=False)
    result = usb.manage_usb(cfg, action="status", runner=env.run, discover=env.discover)
    assert result["ok"] and result["status"] == "observed"
    assert len(env.calls) == env.discover_calls == 1
    assert env.calls[0][-1] == "state" and not result["host_change_possible"]
    assert not result["host_node_ready"]


def test_attached_usable_node_is_idempotent_and_driver_binding_is_distinct(cfg):
    env = Environment()
    result = manage(cfg, env)
    assert result["ok"] and result["linux_device"] == "001:003"
    assert result["host_node_ready"] and result["managed_session_ready"]
    assert result["native_ready"] is False and result["managed_detach_required"] is True
    assert len(env.calls) == 1 and env.calls[0][-1] == "state"
    assert result["target"]["busid"] == "1-1"  # Ignore stale legacy cfg.device.busid=6-4.
    assert result["target"]["cpu_identity"] == "unknown"
    assert result["host_change_possible"] is False


def test_unbound_target_installs_policy_attaches_once_and_fixes_access(cfg, monkeypatch):
    env = Environment(attached=False, shared=False, writable=False)
    policies = []
    original = usb.interop.run_command

    def run(argv, **kwargs):
        policies.append((kwargs["policy"], kwargs["retryable"]))
        return original(argv, **kwargs)

    monkeypatch.setattr(usb.interop, "run_command", run)
    result = manage(cfg, env, distribution="Ubuntu")
    assert result["ok"] and result["host_change_possible"]
    calls = env.calls
    assert sum("attach" in row for row in calls) == 1
    assert not any("bind" in row for row in calls)
    attach = next(row for row in calls if "attach" in row)
    assert attach[1:] == ["attach", "--wsl", "Ubuntu", "--busid", "1-1"]
    setup = next(row for row in calls if "-File" in row)
    assert setup[setup.index("-UsbipdPath") + 1] == r"C:\Program Files\usbipd-win\usbipd.exe"
    assert setup[setup.index("-File") + 1].startswith("\\\\wsl.localhost\\Ubuntu\\")
    root = next(row for row in calls if row[0] == "wsl.exe")
    assert root[:9] == ["wsl.exe", "-d", "Ubuntu", "-u", "root", "--exec", "/bin/bash", "-c", root[8]]
    assert "MODE=\"0660\"" in root[8] and "ATTR{idVendor}==\"0471\"" in root[8]
    assert "chmod 777" not in root[8] and "usermod" not in root[8]
    assert all(policy.retries == 0 and not retryable for policy, retryable in policies)
    assert all(event["attempts"] == 1 for event in result["events"])
    assert result["plc_request_outcome"] == "not-started"


def test_existing_share_does_not_install_policy_or_bind_again(cfg):
    env = Environment(attached=False, shared=True)
    result = manage(cfg, env)
    assert result["ok"]
    assert sum("attach" in row for row in env.calls) == 1
    assert not any("-File" in row or "bind" in row for row in env.calls)


def test_setup_installs_both_narrow_host_rules_without_duplicate_attach(cfg):
    env = Environment()
    result = manage(cfg, env, action="setup")
    assert result["ok"]
    assert sum("-File" in row for row in env.calls) == 1
    assert sum(row[0] == "wsl.exe" for row in env.calls) == 1
    assert not any("attach" in row for row in env.calls)


@pytest.mark.parametrize("changes,status", [
    ({"status": "unknown", "result_unknown": True, "installed": None}, "unknown"),
    ({"installed": False, "status": "install-failed", "ok": False}, "host-setup-failed"),
    ({"hardware_id": "ffff:ffff"}, "unknown"),
    ({"schema": "other"}, "unknown"),
    ({"result_unknown": "false"}, "unknown"),
    ({"installed": False, "ok": True}, "host-setup-failed"),
])
def test_helper_result_must_confirm_exact_installation_and_unknown_stops(cfg, changes, status):
    env = Environment(attached=False, shared=False)
    env.host_result = helper(**changes)
    result = manage(cfg, env)
    assert not result["ok"] and result["status"] == status
    assert not any("attach" in row or row[0] == "wsl.exe" for row in env.calls)
    assert sum("-File" in row for row in env.calls) == 1


@pytest.mark.parametrize("failure", ["helper", "attach", "udev"])
def test_each_host_write_timeout_is_unknown_and_never_replayed(cfg, failure):
    env = Environment(attached=failure == "udev", shared=failure != "helper", writable=False)
    env.fail = failure
    result = manage(cfg, env)
    assert not result["ok"] and result["status"] == result["outcome"] == "unknown"
    assert result["host_change_possible"]
    assert result["events"][-1]["timed_out"]
    assert result["events"][-1]["attempts"] == 1
    assert result["events"][-1]["outcome"] == "unknown"


def test_initial_read_timeout_has_no_host_change(cfg):
    env = Environment()
    env.fail = "state"
    result = manage(cfg, env)
    assert result["status"] == "timeout" and not result["host_change_possible"]
    assert len(env.calls) == 1 and env.discover_calls == 0


@pytest.mark.parametrize("rows,busid,status", [
    ([connected(), connected("1-2")], None, "ambiguous"),
    ([connected()], "2-2", "not-found"),
    ([connected(product="0000")], "1-1", "identity-mismatch"),
    ([], None, "not-found"),
    ([connected(), connected()], None, "invalid-state"),
])
def test_windows_identity_refusals_never_start_host_changes(cfg, rows, busid, status):
    env = Environment()
    env.rows = rows
    result = manage(cfg, env, busid=busid)
    assert result["status"] == status and not result["host_change_possible"]
    assert len(env.calls) == 1


def test_offline_persisted_entries_do_not_create_ambiguity(cfg):
    env = Environment()
    env.rows.append({"BusId": None, "InstanceId": None})
    result = manage(cfg, env)
    assert result["ok"] and result["target"]["busid"] == "1-1"


def test_target_disappearing_after_install_never_falls_back(cfg):
    env = Environment(attached=False, shared=False)
    env.state_transform = lambda rows, count: rows if count == 1 else [connected("2-2", attached=False)]
    result = manage(cfg, env)
    assert not result["ok"] and result["status"] == "not-found"
    assert not any("attach" in row for row in env.calls)


def test_same_busid_replaced_before_attach_is_refused(cfg):
    env = Environment(attached=False, shared=True)
    env.state_transform = lambda rows, count: rows if count == 1 else [connected(instance="USB\\VID_0471&PID_A531\\replacement")]
    result = manage(cfg, env)
    assert result["status"] == "identity-changed"
    assert not any("attach" in row for row in env.calls)


def test_linux_ambiguity_never_selects_or_opens_an_endpoint(cfg):
    env = Environment()
    result = usb.manage_usb(cfg, execute=True, runner=env.run,
                            discover=lambda: {"status": "ambiguous", "selected": None, "devices": [{}, {}]})
    assert result["status"] == "not-ready" and result["linux_device"] is None
    assert not result["host_change_possible"]


@pytest.mark.parametrize("value", [-1, 31, float("nan"), float("inf"), "bad", True, None])
def test_invalid_local_settle_config_is_rejected_before_any_external_io(cfg, value):
    cfg.device._data["attach_settle_s"] = value
    result = usb.manage_usb(cfg, action="setup", execute=True, runner=forbidden, discover=forbidden)
    assert result["status"] == "invalid-config" and result["events"] == []
    assert not result["host_change_possible"]


@pytest.mark.parametrize("control,data,ready", [(None, None, True), ("cdc_acm", None, True),
                                                ("cdc_acm", "cdc_acm", True), (None, "cdc_acm", False)])
def test_only_proven_control_data_driver_combinations_are_session_ready(cfg, control, data, ready):
    env = Environment()
    def discover():
        result = env.discover()
        result["selected"]["interfaces"] = [{"number": 0, "driver": control}, {"number": 1, "driver": data}]
        return result
    result = usb.manage_usb(cfg, execute=True, runner=env.run, discover=discover)
    assert result["ok"] is ready and result["managed_session_ready"] is ready
    assert result["native_ready"] is (ready and control is None and data is None)


def test_node_appearing_late_with_permissions_missing_runs_udev_exactly_once(cfg):
    cfg.device._data["attach_settle_s"] = 0.3
    env = Environment(attached=False, shared=True, writable=False)
    calls = 0
    def discover():
        nonlocal calls
        calls += 1
        if calls <= 2:
            return {"status": "not_found", "selected": None, "devices": []}
        return env.discover()
    result = usb.manage_usb(cfg, execute=True, runner=env.run, discover=discover)
    assert result["ok"] and result["host_node_ready"]
    assert sum(row[0] == "wsl.exe" for row in env.calls) == 1
    assert sum("attach" in row for row in env.calls) == 1
    assert calls >= 4


@pytest.mark.parametrize("stdout,returncode", [("not JSON", 0), ("{}", 0), ("", 1)])
def test_helper_missing_or_untrusted_result_is_unknown_even_when_exit_zero(cfg, stdout, returncode):
    env = Environment(attached=False, shared=False)
    def run(argv, **kwargs):
        if "-File" in argv:
            env.calls.append(argv)
            return subprocess.CompletedProcess(argv, returncode, stdout, "lost output")
        return env.run(argv, **kwargs)
    result = usb.manage_usb(cfg, execute=True, runner=run, discover=env.discover)
    assert result["status"] == result["outcome"] == "unknown"
    assert not any("attach" in row or row[0] == "wsl.exe" for row in env.calls)


def test_attach_succeeded_but_readback_lost_remains_unknown(cfg):
    env = Environment(attached=False, shared=True)
    def run(argv, **kwargs):
        if argv[-1] == "state" and any("attach" in row for row in env.calls):
            env.calls.append(argv)
            return subprocess.CompletedProcess(argv, 0, "bad JSON", "")
        return env.run(argv, **kwargs)
    result = usb.manage_usb(cfg, execute=True, runner=run, discover=env.discover)
    assert result["status"] == "unknown"
    assert sum("attach" in row for row in env.calls) == 1
    assert not any(row[0] == "wsl.exe" for row in env.calls)


def test_every_command_uses_remaining_total_deadline(cfg, monkeypatch):
    env = Environment(attached=False, shared=False, writable=False)
    now, timeouts = [100.0], []
    monkeypatch.setattr(usb.time, "monotonic", lambda: now[0])
    def run(argv, **kwargs):
        timeouts.append(kwargs["timeout"])
        now[0] += 0.5
        return env.run(argv, **kwargs)
    result = usb.manage_usb(cfg, execute=True, timeout_s=20, runner=run, discover=env.discover)
    assert result["ok"]
    assert timeouts == sorted(timeouts, reverse=True)
    assert timeouts[0] == 20 and timeouts[-1] < 20


def test_driver_free_node_is_distinct_from_unsupported_bound_driver(cfg):
    env = Environment()
    env.drivers = None
    ready = manage(cfg, env)
    assert ready["native_ready"] and not ready["managed_detach_required"]
    env.drivers = "other_driver"
    result = manage(cfg, env)
    assert not result["ok"] and not result["managed_session_ready"]
    assert not result["host_change_possible"]


@pytest.mark.parametrize("timeout", [0, -1, 121, float("inf"), float("nan"), True, "60"])
def test_invalid_deadline_cannot_launch_anything(timeout):
    with pytest.raises(ValueError):
        usb.manage_usb(None, timeout_s=timeout, runner=forbidden, discover=forbidden)


@pytest.mark.parametrize("execute,location", [(False, None), (False, "auto"), (False, "001:003"), (True, "001:003")])
def test_adapter_preview_and_explicit_location_never_load_config_or_ensure(execute, location, monkeypatch):
    monkeypatch.setattr(usb, "load_config", forbidden)
    monkeypatch.setattr(usb, "manage_usb", forbidden)
    calls = []
    original = {"ok": True, "status": "unchanged"}
    def operation(**kwargs):
        calls.append(kwargs)
        return original
    result = usb.automatic_native_operation(operation, execute=execute, linux_device=location)
    assert result is original
    assert calls == [{"execute": execute, "linux_device": None if location == "auto" else location}]


def test_adapter_local_preflight_rejection_precedes_every_host_action(monkeypatch):
    monkeypatch.setattr(usb, "manage_usb", forbidden)
    monkeypatch.setattr(usb, "load_config", forbidden)
    result = usb.automatic_native_operation(lambda **kw: {"ok": False, "status": "invalid-manifest"}, execute=True)
    assert result["status"] == "invalid-manifest"


def test_adapter_does_not_start_business_operation_after_unknown_host_write(cfg):
    env = Environment(attached=False, shared=True)
    env.fail = "attach"
    calls = []
    def operation(**kwargs):
        calls.append(kwargs)
        return {"ok": True, "status": "preview", "outcome": "not-started"}
    result = usb.automatic_native_operation(operation, execute=True, cfg=cfg,
                                            runner=env.run, discover=env.discover)
    assert calls == [{"execute": False, "linux_device": None}]
    assert result["status"] == "unknown" and result["plc_request_outcome"] == "not-started"
    assert result["host_prepare"]["status"] == "unknown"


def test_adapter_calls_real_operation_once_and_preserves_unknown_plc_result(cfg):
    env = Environment()
    calls = []
    def operation(**kwargs):
        calls.append(kwargs)
        return {"ok": not kwargs["execute"], "status": "unknown" if kwargs["execute"] else "preview",
                "write_outcome": "unknown" if kwargs["execute"] else "not-started", "evidence": ["original"]}
    result = usb.automatic_native_operation(operation, execute=True, cfg=cfg,
                                            runner=env.run, discover=env.discover)
    assert calls == [{"execute": False, "linux_device": None},
                     {"execute": True, "linux_device": "001:003", "detach_kernel_driver": True}]
    assert result["ok"] is False and result["status"] == result["write_outcome"] == "unknown"
    assert result["evidence"] == ["original"] and result["host_prepare"]["ok"]


def test_cli_preview_and_status_parser_are_available(cfg, capsys, monkeypatch):
    monkeypatch.setattr(cli, "load_config", lambda _: cfg)
    monkeypatch.setattr(cli, "make_evidence_logger", lambda _: None)
    assert cli.main(["usb", "ensure", "--json"]) == 0
    assert json.loads(capsys.readouterr().out)["status"] == "preview"
    args = cli.build_parser().parse_args(["usb", "status", "--busid", "1-1", "--timeout", "5", "--json"])
    assert args.usb_action == "status" and args.busid == "1-1" and args.timeout == 5
