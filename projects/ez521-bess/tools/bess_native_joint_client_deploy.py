#!/usr/bin/env python3
"""Strict native joint-P/Q bench candidate deployment, separate from legacy.

Target is this Easy521 rawTCP profile and an explicitly provisioned PC-server
zero setpoint state. Zero provisioning is NOT a PLC write acknowledgement.
Every public preparation/validation/action requires explicit selection; source
composition, the fixed provisioning header and original native association
checks are retained. Default actions preview only. Download and independent
readback remain bounded, separate operations, with no automatic retry or RUN.
System firmware replacement and a general-purpose field startup are not
implemented. Root coordinates actual device identity and server-state proof.
"""
from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
if str(ROOT / 'python') not in sys.path:
    sys.path.insert(0, str(ROOT / 'python'))

PROFILE = 'bess-easy521-rawtcp-joint-client-v1'
PROVISION_SCOPE = 'plc-zero-command-ACK-before-optimizer'
ROLE_REMOVE = {'bess_native_client_main.c', 'bess_native_client_control_adapter.c',
               'bess_native_client_control_adapter.h'}
ROLE_ADD = {'bess_native_joint_client_main.c', 'bess_native_joint_control_adapter.c',
            'bess_native_joint_control_adapter.h', 'bess_native_joint_bench_provision.h',
            'joint-native-builder', 'joint-controller-st', 'joint-safety-st'}


def _selected(value):
    if value is not True:
        raise ValueError('joint bench requires explicit bench_initial_zero_provisioned=True; this is not a field ACK')


def _core():
    # An isolated module instance owns the altered profile/role set. Existing
    # imported legacy tools and their original profile are never mutated.
    path = ROOT / 'tools/bess_native_client_deploy.py'
    spec = importlib.util.spec_from_file_location('_joint_private_native_deploy', path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    module.PROFILE = PROFILE
    module.SOURCE_ROLES = (module.SOURCE_ROLES - ROLE_REMOVE) | ROLE_ADD
    original_association = module._association

    def association(report_raw, read, baseline, **options):
        report = module._json(report_raw)
        if (report.get('bench_initial_zero_provisioned') is not True or
                report.get('provenance_scope') != PROVISION_SCOPE):
            raise ValueError('joint build lacks explicit PLC zero-ACK startup scope')
        trace = report.get("trace_st", False)
        directory = report.get("debug_symbols", False)
        if type(trace) is not bool or type(directory) is not bool or (directory and not trace):
            raise ValueError("invalid joint debug options")
        roles = module.SOURCE_ROLES
        try:
            # This isolated validator must also bind the debug headers. Never
            # allow a debug-only extra role for a normal v2 image.
            module.SOURCE_ROLES = roles | ({"joint_trace.h"} if trace else set()) | (
                {"joint_symbols.h"} if directory else set())
            checked = original_association(report_raw, read, baseline, **options)
        finally:
            module.SOURCE_ROLES = roles
        sources = {item['role']: read(item['path']) for item in report['source_chain']}
        if trace:
            from demo import points, runtime
            if directory:
                inputs = {item['role']: item['path'] for item in report['inputs']}
                if not {'VarNameAndAddr.csv','变量表.gvt'} <= inputs.keys():
                    raise ValueError("missing joint debug symbol inputs")
                expected = runtime.directory_header(read(inputs["VarNameAndAddr.csv"]),
                                                    read(inputs["变量表.gvt"])).encode('ascii')
            if (sources["joint_trace.h"] != points.snapshot_header().encode()
                    or report["source_sha256"] != runtime.source_hash().hex()
                    or (directory and sources["joint_symbols.h"] != expected)):
                raise ValueError("joint debug layout or source hash differs")
        composition = report.get('joint_source_composition')
        if (not isinstance(composition, dict) or
                composition.get('parts') != ['joint-safety-st', 'joint-controller-st'] or
                composition.get('separator_hex') != '0a'):
            raise ValueError('joint ST composition differs from checked safety/controller order')
        if sources['source.st'] != sources['joint-safety-st'] + b'\n' + sources['joint-controller-st']:
            raise ValueError('compiled joint source does not match original two ST inputs')
        header = sources['bess_native_joint_bench_provision.h']
        # This header is deliberately a fixed bench contract, never an inferred
        # capability. Exact source bytes remain hash-associated by base checks.
        lines = [line.strip() for line in header.decode('ascii').splitlines()]
        required = '#define PLCIDF_JOINT_INITIAL_ZERO_PROVISIONED 1'
        definitions = [line for line in lines if line.startswith('#define PLCIDF_JOINT_INITIAL_ZERO_PROVISIONED')]
        if definitions != [required] or any(line.startswith('#undef PLCIDF_JOINT_INITIAL_ZERO_PROVISIONED') for line in lines):
            raise ValueError('joint bench provisioning header macro differs')
        return checked

    module._association = association
    return module


def prepare(build_report, baseline_dir, output_dir, *, bench_initial_zero_provisioned=False, **options):
    """Freeze a complete candidate only after explicit bench-state selection.

    Server zero state and safe PLC write state must be separately observed by
    the coordinator before this selection. Inputs/outputs are local paths;
    errors raise before USB. Provenance snapshots and original hashes stay
    enforced by the native deployment implementation.
    """
    _selected(bench_initial_zero_provisioned)
    return _core().prepare(build_report, baseline_dir, output_dir, **options)


def validate_candidate(manifest_path, *, bench_initial_zero_provisioned=False, **options):
    """Read and independently validate a joint candidate, without device I/O."""
    _selected(bench_initial_zero_provisioned)
    return _core().validate_candidate(manifest_path, **options)


def perform(action, *, bench_initial_zero_provisioned=False, **options):
    """Preview or execute one download/readback; never retry uncertain writes.

    Other keyword arguments have the legacy bounded native interface semantics.
    No CPU RUN/STOP, server reset, physical routing assertion or firmware write
    is performed here. Provisioning refusal has no host/device side effects.
    """
    try:
        _selected(bench_initial_zero_provisioned)
    except ValueError as exc:
        return dict(schema='plcidf.bess.native-client-deployment.v1', profile=PROFILE,
                    action=action, ok=False, status='failed', device_access=False,
                    request_outcome='not_sent', transaction_invoked=False,
                    plc_change_possible=False, error=dict(message=str(exc)))
    return _core().perform(action, **options)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    prep = sub.add_parser('prepare')
    for flag in ('build-report', 'baseline-dir', 'output-dir'):
        prep.add_argument('--' + flag, required=True)
    for command in (prep,):
        modes = command.add_mutually_exclusive_group()
        modes.add_argument('--continuous', action='store_true')
        modes.add_argument('--read-only-probe', action='store_true')
        command.add_argument('--target-dispatch-return', type=int, choices=(0, 1), default=0)
        command.add_argument('--slx-bess-model', action='store_true')
        command.add_argument('--startup-reconnect', action='store_true')
        command.add_argument('--bench-initial-zero-provisioned', action='store_true')
    for action in ('download', 'readback'):
        command = sub.add_parser(action)
        command.add_argument('--manifest', required=True)
        command.add_argument('--credential-hex', required=True)
        command.add_argument('--execute', action='store_true')
        modes = command.add_mutually_exclusive_group()
        modes.add_argument('--continuous', action='store_true')
        modes.add_argument('--read-only-probe', action='store_true')
        command.add_argument('--target-dispatch-return', type=int, choices=(0, 1), default=0)
        command.add_argument('--slx-bess-model', action='store_true')
        command.add_argument('--startup-reconnect', action='store_true')
        command.add_argument('--bench-initial-zero-provisioned', action='store_true')
        command.add_argument('--linux-device')
        command.add_argument('--timeout-ms', type=int, default=1000)
        command.add_argument('--session-timeout-s', type=float, default=90)
        command.add_argument('--readback-dir')
        command.add_argument('--expected-source-sha256')
        command.add_argument('--expected-build-sha256')
        command.add_argument('--target-identity')
        command.add_argument('--deployment-id')
        command.add_argument('--output')
    args = vars(parser.parse_args(argv))
    action = args.pop('action')
    stream = None
    try:
        if action == 'prepare':
            report = prepare(**args)
        else:
            output = args.pop('output')
            if output:
                stream = Path(output).open('x', encoding='utf-8')
            args['manifest_path'] = args.pop('manifest')
            args['credential'] = bytes.fromhex(args.pop('credential_hex'))
            report = perform(action, **args)
        rendered = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        if stream:
            stream.write(rendered)
        print(rendered, end='')
        return 0 if report.get('ok') else 1
    except (ValueError, TypeError, OSError) as exc:
        print(json.dumps(dict(ok=False, error=str(exc)), ensure_ascii=False))
        return 1
    finally:
        if stream:
            stream.close()


if __name__ == '__main__':
    raise SystemExit(main())
