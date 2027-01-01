#!/usr/bin/env python3
"""Offline ARM build for the explicit Easy521 rawTCP client candidate profile.

Compiles the original ST through the existing pinned MatIEC, then compiles the
protocol engine, rawTCP HAL, actual-ST adapter and native MAIN with Linux Clang.
Only four fixed D-area storage bindings and four metadata-backed TCP imports
extend the previous native runtime contract. No Windows compiler, OS syscall,
device access, download or firmware replacement is performed here.

The output is an ARM relocatable application candidate, not proof of target ABI
or execution. Nominal time remains scan-derived5ms; strict build provenance and
physical timing/communication acceptance are independent evidence.
"""
from __future__ import annotations
# This application owns vendor/BESS packages; the SDK stays a separate project.
from pathlib import Path as _ProjectPath
import sys as _project_sys
_project_sys.path.insert(0, str(_ProjectPath(__file__).resolve().parents[1]))
from tools._project_paths import configure as _configure_project
_configure_project()


import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path
import subprocess
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'python'))
from plc_idf.backends.open_linux import OpenLinuxBackend


def module(name):
    spec = importlib.util.spec_from_file_location('_client_build_' + name, Path(__file__).with_name(name + '.py'))
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


native = module('compile_bess_native_application')
metadata = module('easy521_raw_tcp_bindings')
SCHEMA = 'plcidf.bess.native-client-build.v1'
PROFILE = 'bess-easy521-rawtcp-client-v1'
BINDINGS = {'PLCIDF_CLIENT_STORE': 0x00407D00, 'PLCIDF_CLIENT_IO': 0x00403E80,
            'PLCIDF_CLIENT_PUBLISH': 0x00400C80, 'PLCIDF_CLIENT_DIAG': 0x00400DC0}
IMPORTS = {'TCP_CONNECT', 'TCP_SEND', 'TCP_RECEIVE', 'TCP_CLOSE',
           '_HC_LD_DEV_MEM_READ_BITS', '_HC_INTERRUPTFCBYST'}
C_FILES = ('bess_native_client_main.c', 'bess_native_modbus_client.c',
           'bess_native_raw_tcp_hal.c', 'bess_native_client_control_adapter.c',
           'bess_native_bess_model.c')
H_FILES = ('bess_native_modbus_client.h', 'bess_native_raw_tcp_hal.h',
           'bess_native_client_control_adapter.h', 'bess_native_bess_model.h')


def digest(data):
    return hashlib.sha256(data).hexdigest()


def record(path, role):
    path = Path(path).absolute()
    data = native._read(path, 256 * 1024 * 1024)
    return dict(role=role, path=str(path), size=len(data), sha256=digest(data))


def build(*, source, project_dir, baseline_bundle, symbol_metadata, bindings_report,
          output_dir, matiec_root, enable_control=False, max_cycles=1, read_only_probe=False,
          target_dispatch_return=0, slx_bess_model=False, startup_reconnect=False):
    """Build once in a fresh directory, preserving explicit source/hash evidence.

    enable_control is bool; max_cycles0 means continuous, positive values stop
    locally after that many P/Q ACK pairs. This is a build-time permission and
    finite acceptance bound, not a command sent to any device. Every process
    has a30s timeout; all original inputs are rechecked before success.
    slx_bess_model explicitly supplies missing SOC/Pess/Qess from chart58's
    nominal5ms estimate (SOC initial .6), never a measured BMS value.
    startup_reconnect selects unlimited bounded read-side reconnect attempts;
    unresolved writes still latch and cannot be retried. Both default false.
    Raises before construction on malformed arguments; failed builds preserve
    their own artifacts. No old compiler/validator profile is weakened.
    """
    if type(enable_control) is not bool or type(max_cycles) is not int or not 0 <= max_cycles <= 1000000:
        raise ValueError('explicit business permission and max_cycles0..1000000 required')
    if type(read_only_probe) is not bool or (read_only_probe and (enable_control or max_cycles != 1)):
        raise ValueError('read-only probe requires business disabled and max_cycles=1')
    if type(target_dispatch_return) is not int or target_dispatch_return not in (0, 1):
        raise ValueError('target_dispatch_return must explicitly select integer0 or1')
    if type(slx_bess_model) is not bool or type(startup_reconnect) is not bool:
        raise ValueError('model feedback and startup recovery must be explicit booleans')
    if read_only_probe and slx_bess_model:
        raise ValueError('read-only probe cannot select model-based control')
    output, project, matiec = map(lambda p: Path(p).absolute(), (output_dir, project_dir, matiec_root))
    if output.exists() or not output.parent.is_dir():
        raise ValueError('output must be a fresh directory under an existing parent')
    verified = OpenLinuxBackend(matiec, output / 'unused-state').install()
    if not verified['ok']:
        raise ValueError('pinned existing MatIEC not verified')
    symbol_path, binding_path, baseline = map(lambda p: Path(p).absolute(),
                                               (symbol_metadata, bindings_report, baseline_bundle))
    binding = json.loads(native._read(binding_path))
    symbol_bytes = native._read(symbol_path)
    if (binding.get('schema') != 'plcidf.easy521-raw-tcp-bindings.v1'
            or binding.get('output_sha256') != digest(symbol_bytes)
            or binding.get('physical_binding_verified') is not False):
        raise ValueError('symbol metadata is not the checked rawTCP candidate')
    ids = {name: binding.get('bindings', {}).get(name, {}).get('call_id')
           for name in ('TCP_CONNECT', 'TCP_SEND', 'TCP_RECEIVE', 'TCP_CLOSE')}
    if list(ids.values()) != [0x62010001, 0x62010002, 0x62010003, 0x62010004]:
        raise ValueError('rawTCP IDs differ from the fixed native MAIN')
    old_bindings = native.original_bindings(project, native._read(baseline))
    generated_header = binding_path.parent / 'easy521_raw_tcp_bindings.h'
    if native._read(generated_header) != metadata.render_header(binding):
        raise ValueError('generated C binding header differs from the symbol metadata report')
    sources = [(Path(source).absolute(), 'source.st'), (Path(__file__).absolute(), 'native-client-builder'),
               (generated_header, 'raw-tcp-bindings-header')]
    sources += [(ROOT / 'tools' / name, name) for name in (*C_FILES, *H_FILES)
                if name != 'joint_symbols.h']
    inputs = [(project / name, name) for name in native.PROJECT_INPUTS if name != 'STTemp/SBR_001.o']
    inputs += [(baseline, 'baseline-stprog'), (project / 'Temp/stuserprog.o', 'baseline-stuserprog'),
               (project / 'STTemp/SBR_001.o', 'vendor-sbr'), (symbol_path, 'new-symbol-metadata'),
               (binding_path, 'metadata-bindings-report')]
    # LLVM's multicall linker dispatches by argv[0]. Keep ld.lld's invocation
    # name; resolve only its source identity when snapshotting the executable.
    tools = {name: Path(path).absolute() for name, path in (
        ('clang', '/usr/bin/clang-20'), ('lld', '/usr/bin/ld.lld-20'),
        ('objcopy', '/usr/lib/llvm-20/bin/llvm-objcopy'))}
    inputs += [(p.resolve(strict=True), name) for name, p in tools.items()]
    snapshots = {p: native._read(p, 256 * 1024 * 1024) for p, _ in sources + inputs}
    output.mkdir()
    frozen, generated = output / 'inputs', output / 'generated'
    frozen.mkdir(); generated.mkdir()
    report = dict(schema=SCHEMA, profile=PROFILE, ok=False, status='failed',
                  created_at_utc=datetime.now(timezone.utc).isoformat(), source_compiled=False,
                  source_sha256=digest(snapshots[Path(source).absolute()]),
                  inputs=[record(p, role) for p, role in inputs], source_chain=[], outputs=[], commands=[],
                  native_bindings=BINDINGS, flags=dict(business_enable=enable_control,
                                                      max_cycles=max_cycles, nominal_scan_ms=5),
                  symbol_metadata=dict(path=str(symbol_path), sha256=digest(symbol_bytes),
                                       bindings_report_path=str(binding_path), bindings_report_sha256=digest(snapshots[binding_path])),
                  device_access=False, windows_access=False, runtime_abi_verified=False,
                  device_executed=False, hard_realtime_verified=False,
                  timing_scope='scan-derived nominal5ms; no physical monotonic-clock binding')
    if read_only_probe:
        report['flags']['read_only_probe'] = True
    if target_dispatch_return:
        report['flags']['target_dispatch_return'] = target_dispatch_return
    if slx_bess_model:
        report['flags']['slx_bess_model'] = True
    if startup_reconnect:
        report['flags']['startup_reconnect'] = True

    def run(argv):
        proc = subprocess.run(list(map(str, argv)), cwd=output, capture_output=True,
                              text=True, timeout=30, check=False)
        report['commands'].append(dict(argv=list(map(str, argv)), returncode=proc.returncode,
                                       stdout=proc.stdout, stderr=proc.stderr, timeout_s=30))
        if proc.returncode:
            raise ValueError('native command failed: ' + str(argv[0]) + '\n' + proc.stderr[-2500:])
        return proc.stdout

    try:
        for path, _ in sources:
            (frozen / path.name).write_bytes(snapshots[path])
        if 'joint_symbols.h' in H_FILES:
            # Build from the same two frozen inputs used to check allocation.
            # Only the private candidate contains the site's compact map.
            from demo.runtime import directory_header
            symbols = frozen/'joint_symbols.h'
            content = directory_header(snapshots[project/'VarNameAndAddr.csv'],
                                       snapshots[project/'变量表.gvt']).encode('ascii')
            symbols.write_bytes(content)
            snapshots[symbols] = content
            sources.append((symbols,'joint_symbols.h'))
        config = frozen / 'build-config.h'
        config.write_text('#define PLCIDF_BUILD_BINDINGS_HEADER 1\n'
                          f'#define PLCIDF_CLIENT_ENABLE {int(enable_control)}\n'
                          f'#define PLCIDF_CLIENT_MAX_CYCLES {max_cycles}u\n')
        if read_only_probe:
            with config.open('a') as stream:
                stream.write('#define PLCIDF_CLIENT_READ_ONLY_PROBE 1\n')
        if target_dispatch_return:
            with config.open('a') as stream:
                stream.write('#define PLCIDF_CLIENT_TARGET_DISPATCH_RETURN 1\n')
        if slx_bess_model:
            with config.open('a') as stream:
                stream.write('#define PLCIDF_CLIENT_SLX_BESS_MODEL 1\n')
        if startup_reconnect:
            with config.open('a') as stream:
                stream.write('#define PLCIDF_CLIENT_STARTUP_RECONNECT 1\n')
        run([matiec / 'bin/iec2c', '-I', matiec / 'lib', '-T', generated, frozen / Path(source).name])
        target = [tools['clang'], '--target=armv7a-none-eabi', '-mthumb', '-mcpu=cortex-a8',
                  '-mfpu=neon', '-mfloat-abi=softfp', '-ffixed-r9', '-mno-unaligned-access', '-mlong-calls',
                  '-ffreestanding', '-fno-builtin', '-fno-pic', '-fno-math-errno', '-fno-unwind-tables',
                  '-fno-asynchronous-unwind-tables', '-fno-stack-protector', '-O2', '-std=c11', '-fstack-usage',
                  '-Werror=implicit-function-declaration', '-Werror=incompatible-pointer-types',
                  '-I', matiec / 'lib/C', '-I', generated, '-I', frozen, '-include', config]
        objects = []
        if 'joint_trace.h' in H_FILES:
            target.append('-DPLCIDF_TRACE_V3=1')
        if 'joint_symbols.h' in H_FILES:
            target.append('-DPLCIDF_SYMBOLS_V4=1')
        for name in C_FILES:
            obj = output / (Path(name).stem + '.o')
            run([*target, '-c', frozen / name, '-o', obj]); objects.append(obj)
        main = output / 'client-code.o'
        run([tools['lld'], '-relocatable', *objects, '-o', main])
        parsed = native.inspection.parse_elf(native._read(main))
        if set(parsed['undefined_global_weak']['names']) != IMPORTS | set(BINDINGS):
            raise ValueError('new MAIN unresolved symbols escape the fixed client contract: ' + repr(parsed['undefined_global_weak']['names']))
        if any(s['size'] and s['name'].startswith(('.data', '.bss')) for s in parsed['sections']):
            raise ValueError('native client requires only explicit D-area persistence')
        baseline_copy = frozen / 'baseline-stprog.o'
        baseline_copy.write_bytes(snapshots[baseline])
        run([tools['objcopy'], '--redefine-sym', 'MAIN=PLCIDF_VENDOR_MAIN_OLD',
             '--redefine-sym', 'SBR_001=PLCIDF_VENDOR_SBR_OLD', baseline_copy, output / 'vendor-bundle.o'])
        run([tools['lld'], '-relocatable', main, project / 'STTemp/SBR_001.o', '-o', output / 'stage1.o'])
        run([tools['lld'], '-relocatable', output / 'stage1.o', output / 'vendor-bundle.o', '-o', output / 'stage2.o'])
        for src, name in (('stage1.o', 'stuserprog.o'), ('stage2.o', 'stprog.o')):
            data, _ = native.bind_symbols(native._read(output / src), {**old_bindings, **BINDINGS})
            (output / name).write_bytes(data)
        for path, before in snapshots.items():
            if native._read(path, 256 * 1024 * 1024) != before:
                raise ValueError('source changed during native client build: ' + str(path))
        report['source_chain'] = [record(p, role) for p, role in sources]
        report['source_chain'] += [record(config, 'build-config.h'), record(generated / 'POUS.c', 'generated-POUS.c'),
                                   record(generated / 'POUS.h', 'generated-POUS.h')]
        report['outputs'] = [record(output / name, role) for name, role in (
            ('client-code.o', 'main-object'), ('stuserprog.o', 'stuserprog'), ('stprog.o', 'stprog'))]
        report.update(ok=True, status='linked-native-client-candidate', source_compiled=True)
    except (OSError, ValueError, subprocess.SubprocessError) as exc:
        report['error'] = str(exc)
    (output / 'build-report.json').write_text(json.dumps(report, ensure_ascii=False, indent=2) + '\n')
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('source', 'project-dir', 'baseline-bundle', 'symbol-metadata', 'bindings-report', 'output-dir', 'matiec-root'):
        parser.add_argument('--' + name, required=True)
    parser.add_argument('--enable-control', action='store_true')
    parser.add_argument('--max-cycles', type=int, default=1)
    parser.add_argument('--read-only-probe', action='store_true')
    parser.add_argument('--target-dispatch-return', type=int, choices=(0, 1), default=0,
                        help='explicit local wrapper convention; Done/Error remain authoritative')
    parser.add_argument('--slx-bess-model', action='store_true',
                        help='four grid inputs plus original chart58 estimated feedback, initial SOC=.6')
    parser.add_argument('--startup-reconnect', action='store_true',
                        help='wait/reconnect on read-side failure; never retry uncertain writes')
    try:
        report = build(**vars(parser.parse_args(argv)))
        print(json.dumps({k: report.get(k) for k in ('schema', 'ok', 'status', 'source_sha256', 'error', 'outputs')}, indent=2))
        return 0 if report['ok'] else 1
    except (OSError, ValueError) as exc:
        print(json.dumps(dict(schema=SCHEMA, ok=False, error=str(exc))))
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
