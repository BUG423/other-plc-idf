"""Read-only Linux Easy521 discovery and explicit, bounded host access setup.

The target VID/PID is the observed Easy521 ``0471:a531`` USB product, as also
pinned by tools/easy521_linux_usb.py's native descriptor evidence. Linux sysfs
locations and serial strings are host observations, never CPU/application
identity or proof of a usable protocol session. This module does not attach
USB/IP, open USB endpoints, detach drivers, or send any PLC request.

Discovery only reads sysfs/stat/access. Planning only returns text and argv.
The separate execute function runs one caller-approved WSL root script, installs
one narrow udev rule, and triggers matching USB devices. It never elevates the
current process, changes group membership, retries, or claims PLC readiness.
"""

from __future__ import annotations

import math
import os
from pathlib import Path
import re
import shlex
import stat
import subprocess
from typing import Callable


VID, PID = "0471", "a531"
VIDPID = f"{VID}:{PID}"
UDEV_RULE_PATH = "/etc/udev/rules.d/70-plcidf-easy521.rules"
UDEV_RULE = ('SUBSYSTEM=="usb", ENV{DEVTYPE}=="usb_device", '
             'ATTR{idVendor}=="0471", ATTR{idProduct}=="a531", '
             'GROUP="dialout", MODE="0660"\n')


def _attribute(path: Path, name: str) -> tuple[str | None, str | None]:
    try:
        # sysfs attributes are short. Bound reads so injectable fixture paths
        # cannot silently make discovery consume an arbitrary local file.
        with (path / name).open("r", encoding="utf-8") as stream:
            value = stream.read(4097)
        if len(value) > 4096:
            return None, f"{name}: attribute exceeds 4096 characters"
        return value.strip() or None, None
    except (OSError, UnicodeError) as error:
        return None, f"{name}: {error}"


def _number(path: Path, name: str, minimum: int, maximum: int) -> tuple[int | None, str | None]:
    value, error = _attribute(path, name)
    if error:
        return None, error
    if value is None or not re.fullmatch(r"[0-9]{1,3}", value):
        return None, f"{name}: missing or invalid decimal number"
    number = int(value)
    if not minimum <= number <= maximum:
        return None, f"{name}: outside {minimum}..{maximum}"
    return number, None


def _interfaces(device: Path, entries: list[Path]) -> tuple[list[dict], list[str]]:
    candidates = {entry.name: entry for entry in entries if entry.name.startswith(device.name + ":")}
    errors = []
    try:
        for entry in device.iterdir():
            if entry.name.startswith(device.name + ":"):
                candidates.setdefault(entry.name, entry)
    except OSError as error:
        errors.append(f"interfaces: {error}")
    interfaces = []
    for entry in sorted(candidates.values(), key=lambda item: item.name):
        number, error = _attribute(entry, "bInterfaceNumber")
        if error or number is None or not re.fullmatch(r"[0-9a-fA-F]{2}", number):
            errors.append(error or f"{entry.name}: invalid bInterfaceNumber")
            parsed = None
        else:
            parsed = int(number, 16)
        driver = None
        try:
            driver = (entry / "driver").readlink().name
        except FileNotFoundError:
            pass  # Absent driver link is the ordinary unbound interface state.
        except OSError as error:
            errors.append(f"{entry.name}/driver: {error}")
        interfaces.append({"sysfs_name": entry.name, "number": parsed,
                           "driver": driver, "driver_observation": "bound" if driver else "unbound"})
    return interfaces, errors


def _node(path: Path, access: Callable) -> dict:
    result = {"path": str(path), "exists": False, "character_device": False,
              "readable": False, "writable": False, "mode": None,
              "uid": None, "gid": None, "error": None}
    try:
        info = path.stat()
        result.update(exists=True, character_device=stat.S_ISCHR(info.st_mode),
                      mode=f"{stat.S_IMODE(info.st_mode):04o}", uid=info.st_uid, gid=info.st_gid,
                      readable=bool(access(path, os.R_OK)), writable=bool(access(path, os.W_OK)))
    except OSError as error:
        result["error"] = str(error)
    return result


def discover_easy521(*, sysfs_root: str | Path = "/sys/bus/usb/devices",
                     dev_root: str | Path = "/dev/bus/usb", access: Callable = os.access) -> dict:
    """Observe all Easy521 USB products without opening endpoints or writing.

    Args: sysfs_root/dev_root are Linux directories; access(path, mode) defaults
        to os.access for the calling user's current credentials. Tests may
        inject fixture directories and a permission checker. BUS is 1..255;
        ADDRESS is 1..127, both decimal and rendered as three digits.
    Returns: JSON-compatible status plus every matching device. ``selected``
        exists only for exactly one complete observation. ``ready`` means host
        node access only; ``permission_required`` requires explicit host setup.
        Missing metadata yields ``incomplete``; multiple matches yield
        ``ambiguous`` and are never automatically chosen. A USB serial may be
        absent and does not establish PLC CPU/application identity.
    Errors: Filesystem/race errors are returned as diagnostics/status rather
        than raised. Invalid injected arguments retain normal Python errors.
    Side effects: Read sysfs, file metadata and current-user access bits only.
        No subprocesses, endpoint reads, locks, group changes or driver changes.
    """
    root, dev = Path(sysfs_root), Path(dev_root)
    report = {"schema": "plcidf.usb-linux-discovery.v1", "vidpid": VIDPID,
              "status": "not_found", "selected": None, "devices": [],
              "diagnostics": [], "device_access": False,
              "identity_scope": "host USB descriptors and location; CPU/application unknown"}
    try:
        entries = sorted(root.iterdir(), key=lambda entry: entry.name)
    except OSError as error:
        report.update(status="unavailable", diagnostics=[str(error)])
        return report
    uncertain = []
    for entry in entries:
        if ":" in entry.name:
            continue  # Interface records are attached to their parent below.
        vendor, vendor_error = _attribute(entry, "idVendor")
        product, product_error = _attribute(entry, "idProduct")
        if vendor is not None and vendor.lower() != VID:
            continue
        if product is not None and product.lower() != PID:
            continue
        if vendor is None or product is None:
            # If one half identifies the target, a hotplug race or inaccessible
            # attribute must not turn two possible products into one selection.
            if vendor is not None or product is not None:
                uncertain.append({"sysfs_name": entry.name,
                                  "errors": [message for message in (vendor_error, product_error)
                                             if message] or ["VID/PID attribute missing"]})
            continue
        bus, bus_error = _number(entry, "busnum", 1, 255)
        address, address_error = _number(entry, "devnum", 1, 127)
        serial, serial_error = _attribute(entry, "serial")
        interfaces, errors = _interfaces(entry, entries)
        errors.extend(message for message in (bus_error, address_error) if message)
        location = f"{bus:03d}:{address:03d}" if bus is not None and address is not None else None
        node = _node(dev / f"{bus:03d}" / f"{address:03d}", access) if location else None
        if node is not None and (not node["exists"] or not node["character_device"]):
            errors.append("USB device node is missing or is not a character device")
        item = {"sysfs_name": entry.name, "sysfs_path": str(entry), "vidpid": VIDPID,
                "bus": bus, "address": address, "linux_device": location,
                "devnode": node, "serial": serial, "serial_observation": "read" if serial else "unknown",
                "serial_error": serial_error, "cpu_identity": "unknown", "application_identity": "unknown",
                "interfaces": interfaces, "errors": errors, "complete": not errors}
        report["devices"].append(item)
    report["incomplete_candidates"] = uncertain
    if uncertain:
        report["diagnostics"].append("Possible target has incomplete VID/PID attributes; automatic selection refused")
    count = len(report["devices"])
    if count > 1:
        report["status"] = "ambiguous"
    elif uncertain or (count == 1 and not report["devices"][0]["complete"]):
        report["status"] = "incomplete"
    elif count == 1:
        selected = report["devices"][0]
        report["selected"] = selected
        report["status"] = ("ready" if selected["devnode"]["readable"] and selected["devnode"]["writable"]
                            else "permission_required")
    return report


def udev_install_script(user: str) -> str:
    """Build the fixed Linux-root script granting only 0471:a531 group access.

    ``user`` names the existing Linux caller and must already belong to dialout;
    invalid names raise ValueError. The returned text is inert until explicitly
    executed. The script checks root, udev and current group membership, writes
    one idempotent 0660 rule, reloads rules and triggers only the target VID/PID.
    It does not change memberships, detach drivers, or operate the PLC protocol.
    """
    if not isinstance(user, str) or not re.fullmatch(r"[a-z_][a-z0-9_-]{0,31}\$?", user):
        raise ValueError("user must be an existing simple Linux login name")
    return "\n".join([
        "set -eu",
        '[ "$(id -u)" -eq 0 ] || { echo "Linux root is required" >&2; exit 2; }',
        "command -v udevadm >/dev/null || { echo 'udevadm is unavailable' >&2; exit 2; }",
        "command -v getent >/dev/null || { echo 'getent is unavailable' >&2; exit 2; }",
        f"target_user={shlex.quote(user)}",
        "group_record=$(getent group dialout) || { echo 'Existing dialout group required' >&2; exit 2; }",
        "group_gid=$(printf '%s' \"$group_record\" | cut -d: -f3)",
        'case " $(id -G "$target_user") " in',
        '  *" $group_gid "*) ;;',
        "  *) echo 'Caller must already belong to dialout; group membership is unchanged' >&2; exit 2 ;;",
        "esac",
        # Check the daemon before writing; a non-running WSL udev is a host
        # prerequisite failure, rather than a reason to issue broad chmod.
        "udevadm control --ping --timeout=5",
        "install -d -m 0755 /etc/udev/rules.d",
        f"rule_path={shlex.quote(UDEV_RULE_PATH)}",
        'rule_tmp=$(mktemp "${rule_path}.XXXXXX")',
        "trap 'rm -f -- \"$rule_tmp\"' EXIT",
        'cat > "$rule_tmp" <<\'PLCIDF_EASY521_RULE\'',
        UDEV_RULE.rstrip("\n"),
        "PLCIDF_EASY521_RULE",
        'chmod 0644 "$rule_tmp"',
        'if ! cmp -s "$rule_tmp" "$rule_path"; then mv -f -- "$rule_tmp" "$rule_path"; fi',
        "udevadm control --reload-rules --timeout=5",
        "udevadm trigger --action=change --subsystem-match=usb --property-match=DEVTYPE=usb_device --attr-match=idVendor=0471 --attr-match=idProduct=a531",
        "udevadm settle --timeout=5",
        "",
    ])


def plan_udev_access(user: str, *, distribution: str = "Ubuntu") -> dict:
    """Return a reviewable, non-executing WSL-root udev installation plan.

    Args: user is an existing dialout member; distribution is the exact WSL
        distro name. Both are validated; invalid values raise ValueError.
    Returns: JSON-compatible fixed rule/script and direct wsl.exe argv using
        ``-d DISTRO -u root --exec /bin/bash -c SCRIPT``. --exec is essential:
        WSL's default-shell path otherwise expands the embedded Bash variables
        before the intended root Bash executes them. The plan makes no claim
        about device access until checked.
    Side effects: None; does not invoke WSL, root, udev or USB operations.
    """
    if (not isinstance(distribution, str) or not distribution or len(distribution) > 128
            or any(ord(character) < 32 for character in distribution)):
        raise ValueError("distribution must be a nonempty WSL distro name without control characters")
    script = udev_install_script(user)
    return {"schema": "plcidf.usb-linux-access-plan.v1", "vidpid": VIDPID,
            "user": user, "distribution": distribution, "group": "dialout", "mode": "0660",
            "rule_path": UDEV_RULE_PATH, "rule": UDEV_RULE, "script": script,
            "argv": ["wsl.exe", "-d", distribution, "-u", "root", "--exec", "/bin/bash", "-c", script],
            "requires_existing_group_membership": True, "device_protocol_access": False}


def execute_udev_plan(plan: dict, *, timeout_s: float = 20,
                      runner: Callable = subprocess.run) -> dict:
    """Run one explicit host-access plan with a bounded seconds timeout.

    Args: plan must exactly match plan_udev_access(user, distribution); timeout_s
        is finite 1..120 seconds; runner follows subprocess.run's interface and
        is injectable for offline tests. Invalid arguments raise ValueError.
    Returns: JSON-compatible status, process output and outcome. A completed
        zero exit reports ``completed`` only for host setup. Timeout, nonzero
        exit, or process I/O failure after launch remain ``unknown`` because a
        rule or permissions might already have changed. No invocation is
        repeated, and callers must inspect host state before a later action.
    Side effects: Starts the exact WSL root script once. Does not autonomously
        elevate, attach USB/IP, send PLC requests or retry after any failure.
    """
    if (isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float))
            or not math.isfinite(timeout_s) or not 1 <= timeout_s <= 120):
        raise ValueError("timeout_s must be finite seconds in 1..120")
    expected = plan_udev_access(plan.get("user"), distribution=plan.get("distribution"))
    if plan != expected:
        raise ValueError("udev plan differs from the fixed generated script")
    result = {"schema": "plcidf.usb-linux-access-result.v1", "vidpid": VIDPID,
              "status": "failed", "outcome": "unknown", "attempts": 1,
              "timeout_s": timeout_s, "returncode": None, "stdout": "", "stderr": "",
              "device_protocol_access": False}
    try:
        completed = runner(expected["argv"], check=False, capture_output=True, text=True, timeout=timeout_s)
        result.update(returncode=completed.returncode, stdout=completed.stdout or "", stderr=completed.stderr or "")
        if completed.returncode == 0:
            result.update(status="completed", outcome="completed")
    except subprocess.TimeoutExpired as error:
        # subprocess timeout output can be bytes even with text=True.
        def decoded(value):
            return value.decode("utf-8", errors="replace") if isinstance(value, bytes) else value or ""
        result.update(status="timeout", stdout=decoded(error.stdout), stderr=decoded(error.stderr))
    except OSError as error:
        result["stderr"] = str(error)
    return result
