"""Temporary sysfs and fake process fixtures; never touch USB or host rules."""

import os
from pathlib import Path
import subprocess

import pytest

from plc_idf import usb_linux as usb


def device(tmp_path, *, name="1-2", bus="1", address="3", serial="fixture"):
    root = tmp_path / "sysfs"
    target = root / name
    target.mkdir(parents=True)
    for key, value in {"idVendor": "0471", "idProduct": "a531", "busnum": bus,
                       "devnum": address, "serial": serial}.items():
        if value is not None:
            (target / key).write_text(value + "\n")
    for number in (0, 1):
        interface = root / f"{name}:2.{number}"
        interface.mkdir()
        (interface / "bInterfaceNumber").write_text(f"{number:02x}\n")
        (interface / "driver").symlink_to("/sys/bus/usb/drivers/cdc_acm")
    devroot = tmp_path / "dev"
    if bus and address:
        node = devroot / f"{int(bus):03d}" / f"{int(address):03d}"
        node.parent.mkdir(parents=True, exist_ok=True)
        # Reuse an existing character node without creating/opening one. All
        # permission conclusions in these fixtures use the injected checker.
        node.symlink_to("/dev/null")
    return root, devroot, target


def inspect(tmp_path, access=lambda path, mode: True):
    return usb.discover_easy521(sysfs_root=tmp_path / "sysfs", dev_root=tmp_path / "dev", access=access)


def test_read_only_unique_target_reports_current_location_driver_and_unknown_identity(tmp_path):
    device(tmp_path, bus="7", address="23", serial="usb-serial")
    result = inspect(tmp_path)
    assert result["status"] == "ready" and result["device_access"] is False
    selected = result["selected"]
    assert selected["linux_device"] == "007:023" and selected["serial"] == "usb-serial"
    assert selected["cpu_identity"] == selected["application_identity"] == "unknown"
    assert [(row["number"], row["driver"]) for row in selected["interfaces"]] == [(0, "cdc_acm"), (1, "cdc_acm")]
    assert selected["devnode"]["character_device"] is True
    assert selected["devnode"]["readable"] and selected["devnode"]["writable"]


def test_permissions_use_current_access_check_rather_than_file_mode_or_group_membership(tmp_path):
    device(tmp_path)
    called = []
    def access(path, mode):
        called.append((path, mode))
        return mode == os.R_OK
    result = inspect(tmp_path, access)
    assert result["status"] == "permission_required"
    assert result["selected"]["linux_device"] == "001:003"
    assert result["selected"]["devnode"]["writable"] is False
    assert [mode for path, mode in called] == [os.R_OK, os.W_OK]


def test_multiple_targets_never_choose_a_location_even_if_one_has_permissions(tmp_path):
    device(tmp_path)
    device(tmp_path, name="1-3", address="4")
    result = inspect(tmp_path)
    assert result["status"] == "ambiguous" and result["selected"] is None
    assert len(result["devices"]) == 2


@pytest.mark.parametrize("attribute,value", [("busnum", None), ("devnum", "0"),
                                             ("devnum", "128"), ("busnum", "garbage")])
def test_incomplete_or_invalid_location_is_never_selected(tmp_path, attribute, value):
    root, devroot, target = device(tmp_path)
    if value is None:
        (target / attribute).unlink()
    else:
        (target / attribute).write_text(value)
    result = inspect(tmp_path)
    assert result["status"] == "incomplete" and result["selected"] is None
    assert result["devices"][0]["errors"]


def test_possible_second_target_with_missing_product_blocks_unique_selection(tmp_path):
    root, _, _ = device(tmp_path)
    possible = root / "1-3"
    possible.mkdir()
    (possible / "idVendor").write_text("0471")
    result = inspect(tmp_path)
    assert result["status"] == "incomplete" and result["selected"] is None
    assert result["incomplete_candidates"][0]["sysfs_name"] == "1-3"


def test_missing_serial_remains_unknown_without_hiding_complete_location(tmp_path):
    device(tmp_path, serial=None)
    result = inspect(tmp_path)
    assert result["status"] == "ready"
    assert result["selected"]["serial"] is None
    assert result["selected"]["serial_observation"] == "unknown"


@pytest.mark.parametrize("replacement", [False, True])
def test_missing_or_regular_devnode_refuses_ready(tmp_path, replacement):
    device(tmp_path)
    node = tmp_path / "dev" / "001" / "003"
    node.unlink()
    if replacement:
        node.write_text("regular file")
    result = inspect(tmp_path)
    assert result["status"] == "incomplete" and result["selected"] is None


def test_absent_sysfs_is_unavailable_and_empty_is_not_found(tmp_path):
    assert inspect(tmp_path)["status"] == "unavailable"
    (tmp_path / "sysfs").mkdir()
    assert inspect(tmp_path)["status"] == "not_found"


def test_rule_and_trigger_scope_is_exact_and_plan_is_inert():
    plan = usb.plan_udev_access("zss")
    # Direct exec prevents WSL's default shell from expanding the root script
    # variables before Bash receives them (confirmed by the live host probe).
    assert plan["argv"][:8] == ["wsl.exe", "-d", "Ubuntu", "-u", "root", "--exec", "/bin/bash", "-c"]
    assert plan["argv"][8] == plan["script"]
    assert 'SUBSYSTEM=="usb"' in plan["rule"] and 'ENV{DEVTYPE}=="usb_device"' in plan["rule"]
    assert 'ATTR{idVendor}=="0471"' in plan["rule"] and 'ATTR{idProduct}=="a531"' in plan["rule"]
    assert 'GROUP="dialout", MODE="0660"' in plan["rule"]
    assert "--attr-match=idVendor=0471 --attr-match=idProduct=a531" in plan["script"]
    assert "--property-match=DEVTYPE=usb_device" in plan["script"]
    assert "cmp -s" in plan["script"]
    assert "usermod" not in plan["script"] and "modprobe" not in plan["script"]
    assert "777" not in plan["script"] and "chmod 0666" not in plan["script"]


@pytest.mark.parametrize("user", ["a;id", "$(id)", "zss\nroot", "", None])
def test_login_injection_refused(user):
    with pytest.raises(ValueError):
        usb.plan_udev_access(user)


def test_script_has_valid_shell_syntax_without_running_it():
    result = subprocess.run(["/bin/bash", "-n"], input=usb.udev_install_script("zss"),
                            text=True, capture_output=True, timeout=5)
    assert result.returncode == 0, result.stderr


def test_explicit_executor_runs_exact_argv_once_and_reports_only_host_result():
    calls = []
    plan = usb.plan_udev_access("zss")
    def runner(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, "done", "")
    result = usb.execute_udev_plan(plan, timeout_s=11, runner=runner)
    assert result["status"] == result["outcome"] == "completed"
    assert result["device_protocol_access"] is False
    assert calls == [(plan["argv"], {"check": False, "capture_output": True, "text": True, "timeout": 11})]


def test_timeout_after_write_remains_unknown_and_is_never_replayed():
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        raise subprocess.TimeoutExpired(argv, kwargs["timeout"], output=b"rule written", stderr=b"late")
    result = usb.execute_udev_plan(usb.plan_udev_access("zss"), runner=runner)
    assert result["status"] == "timeout" and result["outcome"] == "unknown"
    assert result["stdout"] == "rule written" and len(calls) == result["attempts"] == 1


def test_failed_script_may_have_changed_permissions_and_is_not_replayed():
    calls = []
    def runner(argv, **kwargs):
        calls.append(argv)
        return subprocess.CompletedProcess(argv, 1, "rule installed", "trigger failed")
    result = usb.execute_udev_plan(usb.plan_udev_access("zss"), runner=runner)
    assert result["status"] == "failed" and result["outcome"] == "unknown" and len(calls) == 1


def test_tampered_plan_and_unbounded_timeout_never_start_process():
    def forbidden(*args, **kwargs):
        pytest.fail("Invalid plan started a process")
    plan = usb.plan_udev_access("zss")
    plan["argv"].append("injected")
    with pytest.raises(ValueError):
        usb.execute_udev_plan(plan, runner=forbidden)
    for timeout in (True, 0, 121, float("inf"), float("nan")):
        with pytest.raises(ValueError):
            usb.execute_udev_plan(usb.plan_udev_access("zss"), timeout_s=timeout, runner=forbidden)
