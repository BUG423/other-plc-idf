"""Build an sdist/wheel and exercise a fresh installation outside the checkout.

Usage: python tools/check_distribution.py [--report /path/evidence.json]
Requires the development-only ``build`` package. Never accesses PLC hardware.
"""

from __future__ import annotations

import argparse
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile


ROOT = Path(__file__).resolve().parents[1]
ASSETS = (
    "wsl-tools/e521_monitor.py",
    "wsl-tools/virtual_easy521.py",
    "wsl-tools/e521_regs.py",
    "plc/tools/autoshop_ui.ps1",
    "plc/tools/read_autoshop_online.ps1",
    "plc/tools/read_easy521_usb_memory.ps1",
    "plc/tools/read_easy521_usb_runtime.ps1",
    "plc/tools/setup_easy521_usb_host.ps1",
    "plc/tools/compile_vendor_st.ps1",
    "tools/prepare_vendor_st.py",
    "tools/compile_vendor_st.py",
    "tools/easy521_memory_protocol.py",
    "tools/read_easy521_usb_memory.py",
    "tools/easy521_protocol.py",
    "tools/read_easy521_usb_runtime.py",
    "tools/easy521_linux_usb.py",
    "tools/compile_easy521_native_probe.py",
    "tools/bind_native_application.py",
    "tools/prepare_easy521_application.py",
    "tools/easy521_application_protocol.py",
    "tools/easy521_application_usb.py",
    "tools/inspect_vendor_application.py",
    "tools/inspect_vendor_variables.py",
    "tools/inspect_easy521_foid.py",
    "tools/link_vendor_application.py",
    "tools/bind_vendor_globals.py",
    "tools/inspect_easy521_live_application.py",
    "tools/compile_easy521_matiec_probe.py",
    "tools/compile_easy521_io_probe.py",
    "examples/easy521_native_probe/MAIN_plus1_body.st",
    "examples/easy521_native_probe/MAIN_plus2_body.st",
    "examples/easy521_native_probe/README.md",
    "examples/easy521_native_probe/source-review.json",
    "plc/easy521/MAIN_5ms_variables.csv",
    "plc/easy521/autoshop_global_import.csv",
    "plc/easy521/autoshop/BESS_E521_DEV/VarNameAndAddr.csv",
    "examples/open_linux/counter/main.st",
    "examples/open_linux/motor/main.st",
    "examples/open_linux/motor/plcidf.json",
    "examples/open_linux/motor/scenarios.json",
    "examples/open_linux/motor/README.md",
    "examples/open_linux/motor/AGENTS.md",
    "examples/open_linux/analog_hysteresis/main.st",
    "examples/open_linux/analog_hysteresis/plcidf.json",
    "examples/open_linux/analog_hysteresis/scenarios.json",
    "examples/open_linux/analog_hysteresis/README.md",
    "examples/open_linux/analog_hysteresis/AGENTS.md",
    "examples/open_linux/bess_supervisor/main.st",
    "examples/open_linux/bess_supervisor/plcidf.json",
    "examples/open_linux/bess_supervisor/scenarios.json",
    "examples/open_linux/bess_supervisor/README.md",
    "examples/open_linux/bess_supervisor/mailbox/main.st",
    "examples/open_linux/bess_supervisor/mailbox/plcidf.json",
    "examples/open_linux/bess_supervisor/mailbox/scenarios.json",
    "projects/bess_supervisor/config/commissioning.example.toml",
    "projects/bess_supervisor/config/bench.loopback.example.toml",
    "projects/bess_supervisor/COMMISSIONING.md",
    "projects/bess_supervisor/MAILBOX_PROTOCOL.md",
    "tools/bootstrap_open_linux.py",
)
BESS_COMMISSIONING_ASSETS = tuple(
    asset for asset in ASSETS if asset.startswith("projects/bess_supervisor/"))
OPEN_LINUX_TEMPLATE = "examples/open_linux/counter/main.st"
OPEN_LINUX_SOURCES = (
    OPEN_LINUX_TEMPLATE,
    "examples/open_linux/motor/main.st",
    "examples/open_linux/analog_hysteresis/main.st",
    "examples/open_linux/bess_supervisor/main.st",
    "examples/open_linux/bess_supervisor/mailbox/main.st",
)
EASY521_SOURCES = (
    "examples/easy521_native_probe/MAIN_plus1_body.st",
    "examples/easy521_native_probe/MAIN_plus2_body.st",
)
NATIVE_APPLICATION_TOOLS = (
    "compile_easy521_native_probe.py", "bind_native_application.py",
    "prepare_easy521_application.py", "easy521_application_protocol.py",
    "easy521_application_usb.py", "inspect_vendor_application.py",
    "inspect_vendor_variables.py", "inspect_easy521_foid.py",
    "link_vendor_application.py", "bind_vendor_globals.py",
    "inspect_easy521_live_application.py", "compile_easy521_matiec_probe.py",
    "compile_easy521_io_probe.py",
)


def run(argv: list[str], *, cwd: Path, env: dict[str, str], timeout: float = 120,
        expected_returncode: int = 0):
    result = subprocess.run(argv, cwd=cwd, env=env, text=True,
                            capture_output=True, timeout=timeout)
    if result.returncode != expected_returncode:
        sys.stderr.write(result.stdout + result.stderr)
        raise RuntimeError(f"Unexpected exit {result.returncode}, expected "
                           f"{expected_returncode}: {argv!r}")
    return result


def preview_usb_memory_reader(python: Path, reader: Path, *, cwd: Path,
                              env: dict[str, str], transport: str | None = None) -> dict:
    """Run a default preview under guards against processes, sockets and leases.

    The local child interpreter imports the installed package and adjacent codec.
    No execution arguments or helper calls are permitted. Return its JSON preview;
    a guard violation or a false preview boundary raises RuntimeError. This checks
    distribution/import behavior, never Windows transport or Easy521 compatibility.
    """
    code = "\n".join([
        "import ctypes, ctypes.util, runpy, secrets, socket, subprocess, sys",
        "import plc_idf.interop as interop",
        "import plc_idf.lease as leases",
        "def forbidden(*args, **kwargs):",
        "    raise AssertionError('USB memory preview external access is forbidden')",
        "subprocess.run = subprocess.Popen = forbidden",
        "socket.socket = socket.create_connection = forbidden",
        "interop.run_command = leases.ResourceLease = forbidden",
        "secrets.randbits = forbidden",
        "ctypes.CDLL = ctypes.util.find_library = forbidden",
        "sys.argv = [sys.argv[1], *sys.argv[2:]]",
        "runpy.run_path(sys.argv[0], run_name='__main__')",
    ])
    arguments = [str(python), "-c", code, str(reader)]
    if transport is not None:
        arguments.extend(["--transport", transport])
    process = run(arguments, cwd=cwd, env=env)
    preview = json.loads(process.stdout)
    if (preview.get("schema") != "plcidf.usb-memory-observation.v1"
            or preview.get("ok") is not True or preview.get("status") != "preview"
            or preview.get("read_profile") != "revision"
            or preview.get("device_access") is not False
            or preview.get("gui_access") is not False
            or preview.get("hardware_verified") is not False
            or preview.get("application_execution_verified") is not False):
        raise RuntimeError("Installed USB memory reader did not preserve default preview boundaries")
    return preview


def preview_usb_runtime_reader(python: Path, reader: Path, *, cwd: Path,
                               env: dict[str, str], transport: str) -> dict:
    """Check an installed CPU-state preview without permitting USB or Windows.

    Args: python/reader identify the new installation; cwd/env isolate it from
        the checkout; transport explicitly chooses a supported preview backend.
    Returns: The single JSON observation, with hardware execution still false.
    Raises: RuntimeError if import, output contract or a no-I/O guard fails.
    Side effects: One local child Python process only; no libusb load or lease.
    """
    code = "\n".join([
        "import ctypes, ctypes.util, runpy, secrets, socket, subprocess, sys",
        "import plc_idf.interop as interop",
        "import plc_idf.lease as leases",
        "def forbidden(*args, **kwargs):",
        "    raise AssertionError('USB runtime preview external access is forbidden')",
        "subprocess.run = subprocess.Popen = forbidden",
        "socket.socket = socket.create_connection = forbidden",
        "interop.run_command = leases.ResourceLease = forbidden",
        "secrets.randbits = forbidden",
        "ctypes.CDLL = ctypes.util.find_library = forbidden",
        "sys.argv = [sys.argv[1], *sys.argv[2:]]",
        "runpy.run_path(sys.argv[0], run_name='__main__')",
    ])
    process = run([str(python), "-c", code, str(reader), "--profile", "gcm-state",
                   "--transport", transport], cwd=cwd, env=env)
    preview = json.loads(process.stdout)
    if (preview.get("schema") != "plcidf.usb-runtime-observation.v1"
            or preview.get("ok") is not True or preview.get("status") != "preview"
            or preview.get("read_profile") != "gcm-state"
            or preview.get("device_access") is not False
            or preview.get("gui_access") is not False
            or preview.get("cpu_state_verified") is not False
            or preview.get("application_execution_verified") is not False):
        raise RuntimeError("Installed USB runtime reader did not preserve preview boundaries")
    return preview


def preview_usb_application_reader(python: Path, reader: Path, *, cwd: Path,
                                   env: dict[str, str]) -> dict:
    """Exercise the installed application reader's actual CLI preview.

    The child process may import its installed Python resources, but cannot
    spawn processes, open sockets, load libusb, create a lease, generate a
    sequence, inspect an output path, or mutate the filesystem. Returned JSON
    must contain only a fixed op1 read-open preview and no actual requests.
    Credential zero bytes here are explicit preview input, not verified device
    credentials. Nothing claims upload, download, compilation or execution.
    """
    code = "\n".join([
        "import ctypes, ctypes.util, os, pathlib, runpy, secrets, socket, subprocess, sys",
        "import plc_idf.interop as interop",
        "import plc_idf.lease as leases",
        "def forbidden(*args, **kwargs):",
        "    raise AssertionError('application preview external access is forbidden')",
        "subprocess.run = subprocess.Popen = forbidden",
        "socket.socket = socket.create_connection = forbidden",
        "interop.run_command = leases.ResourceLease = forbidden",
        "secrets.randbits = forbidden",
        "ctypes.CDLL = ctypes.util.find_library = forbidden",
        "pathlib.Path.exists = forbidden",
        "def audit(event, arguments):",
        "    if event in ('os.mkdir', 'os.remove', 'os.rename', 'os.chmod', 'os.chown', 'os.rmdir', 'os.symlink', 'os.link'):",
        "        forbidden()",
        "    if event == 'open':",
        "        mode, flags = arguments[1], arguments[2]",
        "        if (isinstance(mode, str) and any(c in mode for c in 'wax+')) or (isinstance(flags, int) and flags & (os.O_WRONLY | os.O_RDWR | os.O_CREAT | os.O_TRUNC | os.O_APPEND)):",
        "            forbidden()",
        "sys.dont_write_bytecode = True",
        "sys.addaudithook(audit)",
        "sys.argv = [sys.argv[1], '--remote-name', 'userprog.foid', '--credential-hex', '0000000000000000']",
        "runpy.run_path(sys.argv[0], run_name='__main__')",
    ])
    process = run([str(python), "-c", code, str(reader)], cwd=cwd, env=env)
    preview = json.loads(process.stdout)
    frame = bytes.fromhex(preview.get("open_preview_hex", ""))
    if (preview.get("schema") != "plcidf.native-application-transaction.v1"
            or preview.get("ok") is not True or preview.get("status") != "preview"
            or preview.get("action") != "upload-read" or preview.get("device_access") is not False
            or preview.get("plc_change_possible") is not False
            or preview.get("application_execution_verified") is not False
            or preview.get("complete_application_verified") is not False
            or preview.get("requests") != [] or preview.get("automatic_retries") != 0
            or len(frame) != 40 or frame[2:4] != b"\x01\x04" or frame[8:10] != b"\x01\x00"
            or frame[18:26] != (494).to_bytes(4, "little") + bytes(4)
            or frame[26:] != b"userprog.foid\0"):
        raise RuntimeError("Installed application reader did not preserve guarded op1-only preview")
    return preview


def check_native_application_imports(python: Path, directory: Path, *, cwd: Path,
                                     env: dict[str, str]) -> dict:
    """Import all installed native build/packaging helpers without compiler I/O.

    The standalone resource directory is explicit, so checkout ``tools`` cannot
    supply a missing dependency. Two in-memory source profiles are parsed and
    lowered to IR. LLVM, vendor programs and devices are never invoked. Return
    identities and evidence of parsing only, with compilation/execution false.
    """
    code = "\n".join([
        "import ctypes, ctypes.util, importlib.util, json, pathlib, socket, subprocess, sys",
        "import plc_idf.interop as interop",
        "import plc_idf.lease as leases",
        "def forbidden(*args, **kwargs):",
        "    raise AssertionError('native application import external access is forbidden')",
        "subprocess.run = subprocess.Popen = forbidden",
        "socket.socket = socket.create_connection = forbidden",
        "ctypes.CDLL = ctypes.util.find_library = forbidden",
        "interop.run_command = leases.ResourceLease = forbidden",
        "directory = pathlib.Path(sys.argv[1])",
        "sys.path.insert(0, str(directory))",
        "modules = {}",
        "for filename in json.loads(sys.argv[2]):",
        "    path = directory / filename",
        "    spec = importlib.util.spec_from_file_location('_installed_' + filename[:-3], path)",
        "    module = importlib.util.module_from_spec(spec)",
        "    spec.loader.exec_module(module)",
        "    modules[filename] = module",
        "compiler = modules['compile_easy521_native_probe.py']",
        "cases = [(compiler.PROFILE, b'COUNTER := COUNTER + 1;', {'COUNTER':'DINT'}),",
        "         (compiler.REAL_PROFILE, b'g_rBESS_Pcmd := g_rBESS_Pcmd + 2.0;', {'g_rBESS_Pcmd':'REAL'})]",
        "parsed = []",
        "for profile, source, globals_map in cases:",
        "    declarations = json.dumps({'schema':'plcidf.vendor-main-source.v1','globals':globals_map}).encode()",
        "    result = compiler.parse_probe(source, declarations, profile=profile)",
        "    ir = compiler.emit_ir(result)",
        "    assert b'define void @MAIN()' in ir and result['initial_value'] is None",
        "    parsed.append(result['profile'])",
        "print(json.dumps({'modules': {name:str(pathlib.Path(module.__file__)) for name,module in modules.items()},",
        "    'parsed_profiles':parsed,'native_compilation_executed':False,'device_access':False,'windows_access':False}))",
    ])
    result = json.loads(run([str(python), "-c", code, str(directory),
                            json.dumps(NATIVE_APPLICATION_TOOLS)], cwd=cwd, env=env).stdout)
    if (set(result.get("modules", {})) != set(NATIVE_APPLICATION_TOOLS)
            or any(not Path(path).is_relative_to(directory) for path in result["modules"].values())
            or result.get("parsed_profiles") != ["counter-dint-increment-v1", "bess-pcmd-real-increment-v1"]
            or any(result.get(key) is not False for key in
                   ("native_compilation_executed", "device_access", "windows_access"))):
        raise RuntimeError("Installed native application dependency closure/import contract failed")
    return result


def write_bess_engineering_fixture(directory: Path) -> tuple[Path, Path, dict[str, float]]:
    """Write a purely mathematical commissioning profile and seven inputs.

    ``directory`` is a temporary user project outside the checkout. The 80 V,
    40 W and 20 var bases are arbitrary software test quantities, never device
    ratings or mappings. Returns profile/input paths and expected pu values.
    Local writes may raise OSError; no installed code or transport is invoked.
    """
    rules = {
        "Vpu": {"unit": "V", "base": 80, "base_unit": "V"},
        "loading": {"unit": "percent"}, "SOC": {"unit": "percent"},
    }
    for name in ("Pline", "Qline", "Pess", "Qess"):
        active = name.startswith("P")
        unit = "W" if active else "var"
        rules[name] = {"unit": unit, "base": 40 if active else 20,
                       "base_unit": unit, "sign": -1 if name == "Pline" else 1,
                       "source_positive": "arbitrary mathematical source direction",
                       "controller_positive": "arbitrary mathematical target direction"}
    sections = []
    for name, rule in rules.items():
        sections.append(f"[commissioning.{name}]")
        sections.extend(f"{key} = {json.dumps(value)}" for key, value in rule.items())
    profile, measurements = directory / "mathematical-profile.toml", directory / "engineering.json"
    profile.write_text("\n".join(sections) + "\n", encoding="utf-8")
    measurements.write_text(json.dumps({"Vpu": 80, "Pline": 20, "Qline": 4,
                                       "loading": 125, "SOC": 37.5,
                                       "Pess": 10, "Qess": -5}) + "\n", encoding="utf-8")
    return profile, measurements, {"Vpu": 1., "Pline": -.5, "Qline": .2,
                                   "loading": 1.25, "SOC": .375,
                                   "Pess": .25, "Qess": -.25}


def check_bess_cli(python: Path, *, cwd: Path, env: dict[str, str]) -> dict:
    """Exercise installed prepare/observe CLI routing with transport forbidden.

    ``python`` identifies the fresh venv; cwd/env isolate it from the repository.
    Returns offline JSON evidence, including the intentional template rejection.
    Raises RuntimeError/AssertionError for a failed contract or an attempted
    socket, subprocess or Modbus operation. The one child process may read local
    bundled resources and save result JSON. It never connects or writes devices;
    no native compilation, deployment, identity or hardware is verified here.
    """
    profile, measurements, expected = write_bess_engineering_fixture(cwd)
    code = "\n".join([
        "import contextlib, io, json, math, pathlib, socket, struct, subprocess, sys, tomllib",
        "sys.dont_write_bytecode = True",
        "def forbidden(*args, **kwargs):",
        "    raise AssertionError('installed BESS offline CLI attempted external access')",
        "subprocess.run = subprocess.Popen = forbidden",
        "socket.socket = socket.create_connection = socket.getaddrinfo = forbidden",
        "def audit(event, arguments):",
        "    if event.startswith('socket.') or event in ('subprocess.Popen', 'os.system', 'os.posix_spawn'):",
        "        forbidden()",
        "sys.addaudithook(audit)",
        "from plc_idf import cli",
        "from plc_idf.config import runtime_asset",
        "from plc_idf.bess.modbus import _Session",
        "_Session.connect = _Session.request = _Session.read = _Session.write = forbidden",
        "package = pathlib.Path(cli.__file__).resolve().parent",
        "assets = {name: runtime_asset(pathlib.Path.cwd(), name) for name in json.loads(sys.argv[4])}",
        "assert all(path.is_file() and path.is_relative_to(package) for path in assets.values())",
        "def invoke(arguments):",
        "    stdout, stderr = io.StringIO(), io.StringIO()",
        "    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):",
        "        status = cli.main(arguments)",
        "    return status, stdout.getvalue(), stderr.getvalue()",
        "profile, measurements = sys.argv[1:3]",
        "expected = json.loads(sys.argv[3])",
        "prepared_path = pathlib.Path('bess-prepared/preview.json')",
        "status, printed, errors = invoke(['bess', 'prepare', '--profile', profile,",
        "    '--input', measurements, '--sequence', '257', '--output', str(prepared_path)])",
        "assert status == 0 and not errors, (status, errors)",
        "assert prepared_path.read_text(encoding='utf-8') == printed",
        "prepared = json.loads(printed)",
        "assert prepared['schema'] == 'plcidf.bess-commissioning-preview.v1'",
        "assert prepared['ok'] is True and prepared['status'] == 'preview'",
        "assert set(prepared['measurements_pu']) == set(expected)",
        "assert all(math.isclose(prepared['measurements_pu'][key], value, abs_tol=1e-9) for key, value in expected.items())",
        "mailbox = prepared['mailbox']",
        "assert mailbox['contract'] == 'plcidf.bess-mailbox.v1' and mailbox['sequence'] == 257",
        "assert mailbox['enable'] is False and mailbox['reset'] is False and mailbox['valid'] is True",
        "assert mailbox['input_address'] is None and mailbox['flags'] == 4",
        "words = mailbox['words']",
        "assert len(words) == 19 and all(type(word) is int and 0 <= word <= 65535 for word in words)",
        "assert words[:2] == words[-2:] == [0, 257] and words[2] == 4",
        "values = struct.unpack('>7f', struct.pack('>14H', *words[3:17]))",
        "assert all(math.isclose(actual, value, rel_tol=1e-6, abs_tol=1e-7) for actual, value in zip(values, expected.values()))",
        "assert prepared['application'] == {'status': 'not-performed', 'device_write_attempts': 0}",
        "template = assets['projects/bess_supervisor/config/commissioning.example.toml']",
        "rejected_path = pathlib.Path('bess-unconfigured.json')",
        "status, printed, errors = invoke(['bess', 'prepare', '--profile', str(template),",
        "    '--input', measurements, '--sequence', '257', '--output', str(rejected_path)])",
        "assert status == 2 and not printed and not rejected_path.exists(), (status, printed, errors)",
        "assert 'commissioning profile requires configuration' in errors",
        "template_rejection = {'returncode': status, 'stderr': errors, 'output_created': False}",
        "bench = assets['projects/bess_supervisor/config/bench.loopback.example.toml']",
        "configuration = tomllib.loads(bench.read_text(encoding='utf-8'))['bess']",
        "assert configuration.get('binding_verified', False) is False",
        "assert configuration['mailbox'].get('binding_verified', False) is False",
        "observed_path = pathlib.Path('bess-observed/preview.json')",
        "status, printed, errors = invoke(['bess', 'observe', '--endpoint-config', str(bench),",
        "    '--samples', '3', '--interval', '0.01', '--preview', '--output', str(observed_path)])",
        "assert status == 0 and not errors, (status, errors)",
        "assert observed_path.read_text(encoding='utf-8') == printed",
        "observed = json.loads(printed)",
        "assert observed['schema'] == 'plcidf.bess-mailbox-observe.v1'",
        "assert observed['ok'] is True and observed['status'] == 'preview'",
        "assert observed['samples_requested'] == 3 and observed['interval_s'] == 0.01",
        "assert observed['connection'] == {'attempts': 0, 'established': False}",
        "assert observed['read']['attempts'] == observed['read']['responses'] == 0",
        "assert observed['write'] == {'attempts': 0, 'status': 'not-performed'}",
        "assert observed['packets'] == observed['observations'] == []",
        "assert observed['mailbox']['binding_verified_operator_declaration'] is False",
        "assert observed['assurance']['register_binding'] == 'unknown'",
        "print(json.dumps({'module': str(package), 'installed_assets': {name: str(path) for name, path in assets.items()},",
        "    'prepare': prepared, 'prepare_output_matches_stdout': True,",
        "    'unconfigured_template_rejected': template_rejection, 'observe_preview': observed,",
        "    'observe_output_matches_stdout': True, 'verified_binding_required': False,",
        "    'guarded_access': ['socket', 'subprocess', 'Modbus connect/read/write/request'],",
        "    'native_compilation_executed': False, 'hardware_accessed': False}))",
    ])
    result = json.loads(run([str(python), "-c", code, str(profile), str(measurements),
                            json.dumps(expected), json.dumps(BESS_COMMISSIONING_ASSETS)],
                           cwd=cwd, env=env, timeout=30).stdout)
    if Path(result["module"]).is_relative_to(ROOT):
        raise RuntimeError("BESS CLI distribution check accidentally imported the checkout")
    return result


def check_usb_cli_previews(python: Path, *, cwd: Path, env: dict[str, str]) -> dict:
    """Verify installed USB plans and native previews without host operations.

    The fresh interpreter may read its own package/config only. Guarded Windows
    commands, Linux discovery, libusb and subprocess calls must stay unused.
    Returns plan/import evidence; this is not Windows installation or PLC I/O.
    """
    code = "\n".join([
        "import contextlib, ctypes, io, json, pathlib, socket, subprocess",
        "def forbidden(*args, **kwargs): raise AssertionError('USB preview performed host/device access')",
        "socket.socket = socket.create_connection = subprocess.run = subprocess.Popen = ctypes.CDLL = forbidden",
        "from plc_idf import cli, interop, usb_automation, usb_linux",
        "from plc_idf.config import runtime_asset",
        "interop.run_command = usb_linux.discover_easy521 = usb_linux.execute_udev_plan = forbidden",
        "usb_automation.discover_easy521 = usb_automation.load_config = forbidden",
        "plans = {}",
        "for action in ('setup', 'ensure'):",
        "    out = io.StringIO()",
        "    with contextlib.redirect_stdout(out): status = cli.main(['usb', action, '--json'])",
        "    plan = json.loads(out.getvalue())",
        "    assert status == 0 and plan['ok'] is True and plan['status'] == 'preview'",
        "    assert plan['events'] == [] and plan['device_access'] is False and plan['host_change_possible'] is False",
        "    plans[action] = plan['status']",
        "def operation(**options):",
        "    assert options == {'execute': False, 'linux_device': None}",
        "    return {'ok': True, 'status': 'preview'}",
        "assert usb_automation.automatic_native_operation(operation, execute=False) == {'ok': True, 'status': 'preview'}",
        "package = pathlib.Path(cli.__file__).resolve().parent",
        "helper = runtime_asset(pathlib.Path.cwd(), 'plc/tools/setup_easy521_usb_host.ps1')",
        "assert helper.is_file() and helper.is_relative_to(package)",
        "print(json.dumps({'plans': plans, 'helper': str(helper), 'guarded_native_preview': True, 'hardware_accessed': False}))",
    ])
    return json.loads(run([str(python), '-c', code], cwd=cwd, env=env, timeout=30).stdout)


def check_model_cli(python: Path, *, cwd: Path, env: dict[str, str]) -> dict:
    """Inspect/export a synthetic SLX with the installed CLI, without engines.

    Only fixture/report files inside the temporary user project are written.
    Socket, libusb and subprocess access is forbidden inside the child. The
    result proves installed static tooling and source preservation, not model
    simulation, numerical equivalence or PLC timing.
    """
    code = "\n".join([
        "import contextlib, ctypes, hashlib, io, json, pathlib, socket, subprocess, xml.etree.ElementTree as ET",
        "from zipfile import ZipFile",
        "def forbidden(*args, **kwargs): raise AssertionError('model/timing CLI attempted external execution')",
        "socket.socket = socket.create_connection = subprocess.run = subprocess.Popen = ctypes.CDLL = forbidden",
        "from plc_idf import cli",
        "source = pathlib.Path('source-fixture.slx')",
        "root = ET.Element('ModelInformation'); model = ET.SubElement(root, 'Model')",
        "ET.SubElement(model, 'P', Name='InitFcn').text = 'error(\"must not execute\")'",
        "ET.SubElement(model, 'System')",
        "sf = ET.Element('Stateflow'); chart = ET.SubElement(sf, 'chart', id='7')",
        "script = 'function y = controller(u)\\ny = min(1.0, u);\\nend'",
        "ET.SubElement(chart, 'P', Name='script').text = script",
        "with ZipFile(source, 'w') as archive:",
        "    archive.writestr('simulink/blockdiagram.xml', ET.tostring(root))",
        "    archive.writestr('simulink/stateflow/chart_7.xml', ET.tostring(sf))",
        "digest = hashlib.sha256(source.read_bytes()).hexdigest()",
        "out = io.StringIO()",
        "with contextlib.redirect_stdout(out):",
        "    status = cli.main(['model', 'inspect', str(source), '--json', '--output', 'model-report.json', '--extract-dir', 'model-source'])",
        "report = json.loads(out.getvalue())",
        "assert status == 0 and report['evidence_scope'] == 'static-only' and report['source_sha256'] == digest",
        "assert pathlib.Path('model-report.json').read_text() == out.getvalue()",
        "assert hashlib.sha256(source.read_bytes()).hexdigest() == digest",
        "manifest = json.loads(pathlib.Path('model-source/manifest.json').read_text())",
        "assert manifest['model_executed'] is manifest['matlab_used'] is manifest['device_access'] is False",
        "assert len(manifest['files']) == 1",
        "assert (pathlib.Path('model-source') / manifest['files'][0]['path']).read_text() == script",
        "out = io.StringIO()",
        "with contextlib.redirect_stdout(out):",
        "    status = cli.main(['bess', 'timing-check', '--task-ms', '5', '--measurement-ms', '20', '--window-scans', '10', '--dwell-scans', '10', '--recover-scans', '10', '--timeout-scans', '20'])",
        "timing = json.loads(out.getvalue())",
        "assert status == 0 and timing['status'] == 'assessed' and timing['hard_real_time_proved'] is False",
        "assert all(value is None for value in timing['measured'].values())",
        "assert any(risk['code'] == 'MEASUREMENT_SLOWER_THAN_TASK' for risk in timing['risks'])",
        "print(json.dumps({'static_model_inspection': 'passed', 'source_export': 'passed', 'input_unchanged': True, 'timing_contract': 'passed', 'matlab_used': False, 'device_access': False}))",
    ])
    return json.loads(run([str(python), '-c', code], cwd=cwd, env=env, timeout=30).stdout)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--report", type=Path)
    parser.add_argument("--dist-dir", type=Path,
                        help="Keep the built wheel and sdist in this directory")
    parser.add_argument("--toolchain-dir", type=Path,
                        help="Use this existing local MatIEC toolchain to verify the installed motor project; never downloads a toolchain")
    parser.add_argument("--skip-git-metadata", action="store_true",
                        help="Do not invoke Git; report source revision and worktree status as unknown")
    args = parser.parse_args()
    toolchain_dir = args.toolchain_dir.expanduser().resolve() if args.toolchain_dir else None
    env = dict(os.environ)
    for key in ("PYTHONPATH", "PLCIDF_ROOT", "PLCIDF_CONFIG", "PY2PLC_ROOT",
                "PY2PLC_CONFIG", "PLCIDF_OPEN_LINUX_TOOLCHAIN", "PLCIDF_OPEN_LINUX_STATE"):
        env.pop(key, None)
    env["PYTHONNOUSERSITE"] = "1"
    with tempfile.TemporaryDirectory(prefix="plcidf-distribution-") as temp:
        work = Path(temp)
        artifacts = work / "artifacts"
        artifacts.mkdir()
        # Default pypa/build flow creates the sdist first, then builds its wheel.
        run([sys.executable, "-m", "build", "--outdir", str(artifacts), str(ROOT)],
            cwd=work, env=env)
        wheel, = artifacts.glob("*.whl")
        sdist, = artifacts.glob("*.tar.gz")
        asset_hashes = {}
        sdist_asset_hashes = {}
        with tarfile.open(sdist, "r:gz") as archive:
            members = {member.name.split("/", 1)[1]: member for member in archive.getmembers()
                       if member.isfile() and "/" in member.name}
            project_resources = sorted(name for name in members
                                       if name.startswith("projects/bess_supervisor/"))
            if project_resources != sorted(BESS_COMMISSIONING_ASSETS):
                raise RuntimeError(f"sdist must bundle only the four BESS commissioning resources: {project_resources}")
            for asset in ASSETS:
                with archive.extractfile(members[asset]) as source:
                    bundled = source.read()
                if bundled != (ROOT / asset).read_bytes():
                    raise RuntimeError(f"sdist resource differs from source: {asset}")
                sdist_asset_hashes[asset] = hashlib.sha256(bundled).hexdigest()
        with zipfile.ZipFile(wheel) as archive:
            resource_prefix = "plc_idf/_resources/"
            project_resources = sorted(name.removeprefix(resource_prefix) for name in archive.namelist()
                                       if name.startswith(resource_prefix + "projects/bess_supervisor/"))
            if project_resources != sorted(BESS_COMMISSIONING_ASSETS):
                raise RuntimeError(f"Wheel must bundle only the four BESS commissioning resources: {project_resources}")
            templates = sorted(name for name in archive.namelist()
                               if name.startswith("plc_idf/_resources/")
                               and name.lower().endswith(".st"))
            if templates != sorted("plc_idf/_resources/" + item for item in (*OPEN_LINUX_SOURCES, *EASY521_SOURCES)):
                raise RuntimeError(f"Wheel must contain each canonical ST source exactly once: {templates}")
            for asset in ASSETS:
                source = (ROOT / asset).read_bytes()
                bundled = archive.read("plc_idf/_resources/" + asset)
                if source != bundled:
                    raise RuntimeError(f"Wheel resource differs from source: {asset}")
                asset_hashes[asset] = hashlib.sha256(bundled).hexdigest()
        venv = work / "venv"
        run([sys.executable, "-m", "venv", str(venv)], cwd=work, env=env)
        python = venv / "bin/python"
        run([str(python), "-m", "pip", "install", str(wheel)], cwd=work, env=env)
        project = work / "user-project"
        project.mkdir()
        probe = run([str(python), "-c", "\n".join([
            "import json, pathlib, plc_idf, pymodbus, serial",
            "from plc_idf.config import load_config, runtime_asset, evidence_path",
            "from plc_idf.autoshop_online import SCRIPT as online_reader",
            "from plc_idf.autoshop_vendor import AutoShopVendorAdapter",
            "from plc_idf.easy521_probe import PROBE_DIRECTORY, inspect_probe",
            "cfg = load_config()",
            "vendor_metadata = AutoShopVendorAdapter(cfg).describe()",
            "assert isinstance(vendor_metadata, dict) and vendor_metadata.get('name')",
            "assert isinstance(vendor_metadata.get('capabilities'), dict)",
            "root = pathlib.Path(cfg.paths.project_root)",
            "bridge = runtime_asset(root, 'plc/tools/autoshop_ui.ps1')",
            "vendor_compiler = runtime_asset(root, 'plc/tools/compile_vendor_st.ps1')",
            "prepare_worker = runtime_asset(root, 'tools/prepare_vendor_st.py')",
            "compile_worker = runtime_asset(root, 'tools/compile_vendor_st.py')",
            "memory_reader = runtime_asset(root, 'tools/read_easy521_usb_memory.py')",
            "memory_codec = runtime_asset(root, 'tools/easy521_memory_protocol.py')",
            "memory_helper = runtime_asset(root, 'plc/tools/read_easy521_usb_memory.ps1')",
            "runtime_reader = runtime_asset(root, 'tools/read_easy521_usb_runtime.py')",
            "runtime_codec = runtime_asset(root, 'tools/easy521_protocol.py')",
            "runtime_helper = runtime_asset(root, 'plc/tools/read_easy521_usb_runtime.ps1')",
            "native_usb = runtime_asset(root, 'tools/easy521_linux_usb.py')",
            "native_application_assets = {name: runtime_asset(root, 'tools/' + name) for name in "
                + repr(NATIVE_APPLICATION_TOOLS) + "}",
            "bootstrap = runtime_asset(root, 'tools/bootstrap_open_linux.py')",
            "template = runtime_asset(root, 'examples/open_linux/counter/main.st')",
            "motor = runtime_asset(root, 'examples/open_linux/motor/main.st').parent",
            "analog = runtime_asset(root, 'examples/open_linux/analog_hysteresis/main.st').parent",
            "bess = runtime_asset(root, 'examples/open_linux/bess_supervisor/main.st').parent",
            "bess_mailbox = runtime_asset(root, 'examples/open_linux/bess_supervisor/mailbox/main.st').parent",
            "package = pathlib.Path(plc_idf.__file__).resolve().parent",
            "installed_templates = sorted(p for p in (package / '_resources').rglob('*')",
            "    if p.is_file() and p.suffix.lower() == '.st')",
            "assert bridge.is_file()",
            "assert online_reader.is_file() and online_reader.is_relative_to(package)",
            "assert vendor_compiler.is_file() and vendor_compiler.is_relative_to(package)",
            "assert all(p.is_file() and p.is_relative_to(package) for p in (prepare_worker, compile_worker))",
            "assert all(p.is_file() and p.is_relative_to(package) for p in (memory_reader, memory_codec, memory_helper))",
            "assert memory_codec == memory_reader.with_name('easy521_memory_protocol.py')",
            "assert all(p.is_file() and p.is_relative_to(package) for p in (runtime_reader, runtime_codec, runtime_helper, native_usb))",
            "assert runtime_codec == runtime_reader.with_name('easy521_protocol.py')",
            "assert native_usb == memory_reader.with_name('easy521_linux_usb.py') == runtime_reader.with_name('easy521_linux_usb.py')",
            "assert all(p.is_file() and p.is_relative_to(package) and p.parent == native_usb.parent for p in native_application_assets.values())",
            "assert runtime_asset(memory_reader.parents[1], 'plc/tools/read_easy521_usb_memory.ps1') == memory_helper",
            "assert bootstrap.is_file() and bootstrap.is_relative_to(package)",
            "assert template.is_file() and template.is_relative_to(package)",
            "probe_templates = [PROBE_DIRECTORY / ('MAIN_plus' + str(i) + '_body.st') for i in (1, 2)]",
            "assert installed_templates == sorted([template, motor / 'main.st', analog / 'main.st', bess / 'main.st', bess_mailbox / 'main.st', *probe_templates])",
            "assert PROBE_DIRECTORY.is_relative_to(package)",
            "assert all(inspect_probe(path, i)['ok'] for i, path in enumerate(probe_templates, 1))",
            "for example in (motor, analog):",
            "    assert example.is_relative_to(package)",
            "    assert all((example / name).is_file() for name in ('main.st', 'plcidf.json', 'scenarios.json', 'README.md', 'AGENTS.md'))",
            "for example in (bess, bess_mailbox):",
            "    assert example.is_relative_to(package)",
            "    assert all((example / name).is_file() for name in ('main.st', 'plcidf.json', 'scenarios.json'))",
            "from plc_idf.bess.modbus import Endpoint, perform",
            "import socket",
            "saved_socket = socket.socket",
            "def no_network(*args, **kwargs): raise AssertionError('installed BESS preview accessed network')",
            "socket.socket = no_network",
            "try:",
            "    bess_preview = perform('write', Endpoint('127.0.0.1'), pcmd=-0.2, qcmd=0.0)",
            "    assert bess_preview['ok'] and bess_preview['status'] == 'preview'",
            "finally:",
            "    socket.socket = saved_socket",
            "assert root == pathlib.Path.cwd()",
            "print(json.dumps({'module': plc_idf.__file__, 'root': str(root),",
            "'monitor_dir': cfg.paths.wsl_tools, 'bridge': str(bridge),",
            "'online_reader': str(online_reader), 'vendor_compiler': str(vendor_compiler),",
            "'prepare_vendor_worker': str(prepare_worker), 'compile_vendor_worker': str(compile_worker),",
            "'usb_memory_reader': str(memory_reader), 'usb_memory_codec': str(memory_codec),",
            "'usb_memory_helper': str(memory_helper),",
            "'usb_runtime_reader': str(runtime_reader), 'usb_runtime_codec': str(runtime_codec),",
            "'usb_runtime_helper': str(runtime_helper), 'native_usb': str(native_usb),",
            "'native_application_assets': {name:str(path) for name,path in native_application_assets.items()},",
            "'vendor_adapter_metadata': vendor_metadata,",
            "'bridge_windows': cfg.bridge.tools_ps1_windows,",
            "'evidence_path': str(evidence_path(cfg)),",
            "'bootstrap': str(bootstrap), 'st_template': str(template),",
            "'installed_st_templates': [str(p) for p in installed_templates],",
            "'control_examples': {'motor': str(motor), 'analog_hysteresis': str(analog), 'bess_supervisor': str(bess), 'bess_mailbox': str(bess_mailbox)},",
            "'bess_preview_without_network': bess_preview['status'] == 'preview',",
            "'pymodbus': pymodbus.__version__, 'pyserial': serial.__version__}))",
        ])], cwd=project, env=env)
        paths = json.loads(probe.stdout)
        if Path(paths["module"]).is_relative_to(ROOT):
            raise RuntimeError("Distribution test accidentally imported the checkout")
        memory_preview = preview_usb_memory_reader(
            python, Path(paths["usb_memory_reader"]), cwd=project, env=env)
        native_memory_preview = preview_usb_memory_reader(
            python, Path(paths["usb_memory_reader"]), cwd=project, env=env,
            transport="linux-native")
        runtime_previews = {
            transport: preview_usb_runtime_reader(
                python, Path(paths["usb_runtime_reader"]), cwd=project, env=env,
                transport=transport)
            for transport in ("windows", "linux-native")
        }
        for preview in (native_memory_preview, runtime_previews["linux-native"]):
            if (preview.get("transport_kind") != "linux-native-libusb1"
                    or preview.get("linux_native_usb") is not True):
                raise RuntimeError("Installed native USB preview chose a different backend")
        application_imports = check_native_application_imports(
            python, Path(paths["native_usb"]).parent, cwd=project, env=env)
        application_preview = preview_usb_application_reader(
            python, Path(paths["native_application_assets"]["easy521_application_usb.py"]),
            cwd=project, env=env)
        cli = venv / "bin/plcidf"
        usb_cli_checks = check_usb_cli_previews(python, cwd=project, env=env)
        model_cli_checks = check_model_cli(python, cwd=project, env=env)
        run([str(cli), 'model', 'inspect', '--help'], cwd=project, env=env)
        run([str(cli), 'bess', 'timing-check', '--help'], cwd=project, env=env)
        for action in ('status', 'setup', 'ensure'):
            run([str(cli), 'usb', action, '--help'], cwd=project, env=env)
        for action in ("prepare", "observe"):
            run([str(cli), "bess", action, "--help"], cwd=project, env=env, timeout=30)
        bess_cli_checks = check_bess_cli(python, cwd=project, env=env)
        bess_cli_checks["help_checked"] = ["plcidf bess prepare", "plcidf bess observe"]
        for worker in ("prepare_vendor_worker", "compile_vendor_worker"):
            run([str(python), paths[worker], "--help"], cwd=project, env=env)
        for name in ("compile_easy521_native_probe.py", "bind_native_application.py",
                     "prepare_easy521_application.py", "inspect_easy521_live_application.py",
                     "compile_easy521_matiec_probe.py", "compile_easy521_io_probe.py"):
            run([str(python), paths["native_application_assets"][name], "--help"], cwd=project, env=env)
        body, globals_file = project / "counter.st", project / "globals.json"
        body.write_text("COUNTER := COUNTER + 1;\n", encoding="utf-8")
        globals_file.write_text(json.dumps({"schema": "plcidf.vendor-main-source.v1",
                                           "globals": {"COUNTER": "DINT"}}), encoding="utf-8")
        prepared = json.loads(run([str(python), paths["prepare_vendor_worker"], "--source", str(body),
                                   "--globals", str(globals_file), "--output-dir", str(project / "vendor-input")],
                                  cwd=project, env=env).stdout)
        if (prepared.get("ok") is not True or prepared.get("status") != "prepared"
                or prepared.get("scope") != "vendor-main-intermediate-only"):
            raise RuntimeError("Installed vendor input preparation did not produce an intermediate-only result")
        for item in prepared.get("files", []):
            if hashlib.sha256(Path(item["path"]).read_bytes()).hexdigest() != item["sha256"]:
                raise RuntimeError("Installed vendor intermediate file differs from its reported hash")
        easy_doctor = json.loads(run([str(cli), "doctor", "--target", "easy521", "--json"],
                                     cwd=project, env=env).stdout)
        if (easy_doctor.get("hardware_checked") is not False
                or easy_doctor.get("easy521", {}).get("schema") != "plcidf.easy521-capability-diagnostics.v1"
                or easy_doctor["easy521"]["verification_levels"]["binary"] != "unverified"
                or easy_doctor["easy521"].get("device_actions_performed") != []):
            raise RuntimeError("Installed Easy521 doctor did not preserve its offline verification boundaries")
        simulation = run([str(cli), "sim", "--with-monitor", "--once", "--quiet"],
                         cwd=project, env=env, timeout=45)
        if "Easy521 监测" not in simulation.stdout or "Vpu" not in simulation.stdout:
            raise RuntimeError("Installed simulator did not produce contract measurements")
        for scenario in ("low_voltage", "overload"):
            run([str(cli), "sim", "--with-monitor", "--once", "--quiet",
                 "--scenario", scenario], cwd=project, env=env, timeout=45)
        # Argument parsing and resource imports are exercised; no device opened.
        run([str(python), str(Path(paths["monitor_dir"]) / "e521_monitor.py"),
             "--help"], cwd=project, env=env)
        run([str(cli), "build"], cwd=project, env=env)
        alias = run([str(venv / "bin/py2plc"), "--version"], cwd=project, env=env)
        # Multi-target commands must work from only the installed distribution.
        targets = json.loads(run([str(cli), "targets", "--json"],
                                 cwd=project, env=env).stdout)
        profiles = {profile["id"]: profile for profile in targets.get("profiles", [])}
        if (targets.get("schema_version") != 2 or targets.get("ok") is not True
                or targets.get("hardware_checked") is not False
                or not {"easy521", "open-linux"}.issubset(profiles)
                or profiles["open-linux"].get("host_platform") != "Linux"):
            raise RuntimeError("Installed target listing does not describe the Linux profile")
        open_project = project / "open_counter"
        created = json.loads(run([str(cli), "new", str(open_project),
                                  "--target", "open-linux", "--json"],
                                 cwd=project, env=env).stdout)
        checked = json.loads(run([str(cli), "check", str(open_project), "--json"],
                                 cwd=open_project, env=env).stdout)
        for name, result in (("new", created), ("check", checked)):
            if (result.get("schema_version") != 2 or result.get("profile") != "open-linux"
                    or result.get("ok") is not True or result.get("compiled") is not False):
                raise RuntimeError(f"Installed {name} did not return the v2 uncompiled project contract")
        open_manifest = json.loads((open_project / "plcidf.json").read_text(encoding="utf-8"))
        if (open_manifest.get("schema_version") != 2
                or open_manifest.get("profile_id") != "open-linux"
                or "windows_project" in open_manifest or "busid" in open_manifest):
            raise RuntimeError("Installed new produced a Windows/USB-coupled project manifest")
        if (open_project / "main.st").read_bytes() != Path(paths["st_template"]).read_bytes():
            raise RuntimeError("Installed new did not use the canonical bundled ST template")
        if "signals" in open_manifest or (open_project / "scenarios.json").exists():
            raise RuntimeError("Default counter lost its legacy contract")
        if not (open_project / "AGENTS.md").is_file():
            raise RuntimeError("Installed new did not create project-local AI instructions")
        control_checks = {}
        for name, location in paths["control_examples"].items():
            result = json.loads(run([str(cli), "check", location, "--json"],
                                    cwd=open_project, env=env).stdout)
            if result.get("ok") is not True or result.get("schema_version") != 2:
                raise RuntimeError(f"Installed complete control example failed check: {name}")
            control_checks[name] = result
        motor_project = project / "motor_project"
        motor_created = json.loads(run([str(cli), "new", str(motor_project),
            "--target", "open-linux", "--template", "motor", "--json"],
            cwd=project, env=env).stdout)
        if motor_created.get("ok") is not True or not (motor_project / "AGENTS.md").is_file():
            raise RuntimeError("Installed motor template failed to create a complete AI project")
        motor_manifest = json.loads((motor_project / "plcidf.json").read_text())
        if (motor_manifest.get("signals", {}).get("outputs") != motor_manifest.get("observables")
                or "MOTOR" not in motor_manifest.get("observables", {})):
            raise RuntimeError("Installed motor template lost its typed signal contract")
        motor_scenarios = json.loads((motor_project / "scenarios.json").read_text())
        if len(motor_scenarios.get("scenarios", [])) != 6:
            raise RuntimeError("Installed motor template lost its six acceptance scenarios")
        motor_verification = None
        if toolchain_dir is not None:
            motor_verification = json.loads(run([str(cli), "verify", str(motor_project),
                "--toolchain-dir", str(toolchain_dir), "--state-dir", str(work / "verified_motor_state"),
                "--json"], cwd=motor_project, env=env, timeout=180).stdout)
            summary = motor_verification.get("summary", {})
            if (motor_verification.get("ok") is not True
                    or motor_verification.get("status") != "verified"
                    or summary.get("scenarios") != 6 or summary.get("passed") != 6
                    or summary.get("failed") != 0 or summary.get("skipped") != 0
                    or summary.get("assertions") != 56 or summary.get("assertions_passed") != 56
                    or summary.get("assertions_failed") != 0):
                raise RuntimeError("Installed motor workflow did not verify all six scenarios and 56 assertions")
        # --help exercises the installed bootstrap entry without downloading or
        # constructing a toolchain; actual ST compilation has its own CI job.
        run([str(python), paths["bootstrap"], "--help"], cwd=open_project, env=env)
        unavailable_toolchain = work / "deliberately_absent_toolchain"
        local_state = work / "local_runtime_state"
        no_windows = work / "no_windows.toml"
        no_windows.write_text(
            '[bridge]\npowershell_exe = "/intentionally/absent/powershell.exe"\n'
            '[device]\nusbipd_exe = "/intentionally/absent/usbipd.exe"\n', encoding="utf-8")
        doctor_process = run([str(cli), "doctor", "--target", "open-linux", "--json",
                              "--toolchain-dir", str(unavailable_toolchain),
                              "--state-dir", str(local_state), "--config", str(no_windows)],
                             cwd=open_project, env=env, expected_returncode=1)
        doctor = json.loads(doctor_process.stdout)
        if (doctor.get("schema_version") != 2 or doctor.get("target") != "open-linux"
                or doctor.get("command") != "doctor" or doctor.get("ok") is not False
                or doctor.get("status") != "unavailable"
                or doctor.get("hardware_checked") is not False
                or doctor.get("toolchain_dir") != str(unavailable_toolchain)
                or not isinstance(doctor.get("error"), str) or not doctor["error"]
                or doctor.get("target_profile", {}).get("host_platform") != "Linux"):
            raise RuntimeError("Missing Linux toolchain did not produce structured unavailable diagnostics")
        if unavailable_toolchain.exists() or local_state.exists():
            raise RuntimeError("Read-only Linux doctor unexpectedly created toolchain/runtime state")
        evidence = project / "logs/evidence.jsonl"
        rows = [json.loads(line) for line in evidence.read_text().splitlines()]
        report = {
            "schema_version": 1,
            "result": "passed",
            "timestamp_utc": datetime.now(timezone.utc).isoformat(),
            "source_revision": None if args.skip_git_metadata else run(
                ["git", "rev-parse", "HEAD"], cwd=ROOT, env=env).stdout.strip(),
            "working_tree_dirty": None if args.skip_git_metadata else bool(run(
                ["git", "status", "--porcelain"], cwd=ROOT, env=env).stdout.strip()),
            "git_metadata_queried": not args.skip_git_metadata,
            "python_version": sys.version,
            "wheel": wheel.name,
            "wheel_sha256": hashlib.sha256(wheel.read_bytes()).hexdigest(),
            "sdist": sdist.name,
            "sdist_sha256": hashlib.sha256(sdist.read_bytes()).hexdigest(),
            "runtime_asset_sha256": asset_hashes,
            "sdist_runtime_asset_sha256": sdist_asset_hashes,
            "installed_paths": paths,
            "alias_version": alias.stdout.strip(),
            "usb_cli_checks": usb_cli_checks,
            "model_cli_checks": model_cli_checks,
            "tested_scenarios": ["steady", "low_voltage", "overload"],
            "vendor_intermediate_preparation": prepared,
            "vendor_windows_compilation_executed": False,
            "bess_cli_checks": bess_cli_checks,
            "easy521_offline_doctor": easy_doctor,
            "usb_memory_preview": {
                "result": memory_preview,
                "guarded_access": ["subprocess", "socket", "interop", "device_lease",
                                   "random_sequence", "libusb_load", "library_discovery"],
                "windows_transport_executed": False,
            },
            "usb_native_previews": {
                "memory": native_memory_preview,
                "runtime": runtime_previews,
                "guarded_access": ["subprocess", "socket", "interop", "device_lease",
                                   "random_sequence", "libusb_load", "library_discovery"],
                "hardware_accessed": False,
            },
            "native_application_resources": {
                "imports": application_imports,
                "upload_preview": application_preview,
                "worker_help_checked": ["compile_easy521_native_probe.py", "bind_native_application.py",
                                         "prepare_easy521_application.py", "inspect_easy521_live_application.py",
                                         "compile_easy521_matiec_probe.py", "compile_easy521_io_probe.py"],
                "guarded_access": ["subprocess", "socket", "interop", "device_lease", "random_sequence",
                                   "libusb_load", "library_discovery", "output_path_probe", "filesystem_mutation"],
                "native_compilation_executed": False,
                "hardware_accessed": False,
            },
            "open_linux_checks": {
                "targets": targets, "new": created, "check": checked,
                "complete_control_examples": control_checks,
                "motor_new": motor_created, "motor_verification": motor_verification,
                "project_manifest": open_manifest,
                "template_sha256": hashlib.sha256((open_project / "main.st").read_bytes()).hexdigest(),
                "doctor_missing_toolchain": {"returncode": doctor_process.returncode,
                                              "expected_returncode": 1, "result": doctor},
                "bootstrap_help_checked": True,
                "toolchain_downloaded": False,
                "native_compilation_executed": motor_verification is not None,
                "local_runtime_started": motor_verification is not None,
            },
            "monitor_output": simulation.stdout,
            "evidence_events": len(rows),
            "hardware_accessed": False,
            "note": "Temporary installation paths are removed after validation.",
        }
        if args.report:
            args.report.parent.mkdir(parents=True, exist_ok=True)
            args.report.write_text(json.dumps(report, ensure_ascii=False, indent=2)
                                   + "\n", encoding="utf-8")
        if args.dist_dir:
            args.dist_dir.mkdir(parents=True, exist_ok=True)
            for artifact in (wheel, sdist):
                shutil.copy2(artifact, args.dist_dir / artifact.name)
        print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
