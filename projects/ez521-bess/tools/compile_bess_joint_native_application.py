#!/usr/bin/env python3
"""Build the explicitly provisioned Easy521 joint-QP bench application.

Reuses a private loaded instance of the checked legacy native builder, retaining
its original ARM/import/bundle/source-drift checks. Only the new MAIN/adapter and
source-role/profile lists differ. Both original ST files and the exact combined
source are frozen. This tool does not access USB, Windows or any network.

The provision flag is mandatory: independent bench orchestration must first
select the explicit zero-initialization profile. The PLC reads fresh data and
confirms zero P/Q writes before the optimizer uses zero command history.
"""
from __future__ import annotations
import argparse
from datetime import datetime, timezone
import hashlib
import importlib.util
import json
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
PROFILE='bess-easy521-rawtcp-joint-client-v1'
C_FILES=('bess_native_joint_client_main.c','bess_native_modbus_client.c',
         'bess_native_raw_tcp_hal.c','bess_native_joint_control_adapter.c',
         'bess_native_bess_model.c')
H_FILES=('bess_native_modbus_client.h','bess_native_raw_tcp_hal.h',
         'bess_native_joint_control_adapter.h','bess_native_bess_model.h',
         'bess_native_joint_bench_provision.h')
EXTRA_ROLES={'joint-native-builder','joint-controller-st','joint-safety-st'}
PROVENANCE_SCOPE='plc-zero-command-ACK-before-optimizer'


def legacy_builder():
    """Load a PRIVATE module so its globals never mutate an existing builder."""
    spec=importlib.util.spec_from_file_location('_joint_private_native_builder',
        ROOT/'tools/compile_bess_native_client_application.py')
    module=importlib.util.module_from_spec(spec);spec.loader.exec_module(module)
    module.PROFILE=PROFILE;module.C_FILES=C_FILES;module.H_FILES=H_FILES
    return module


def build(*, source, safety_source, output_dir, bench_initial_zero_provisioned=False,
          trace_st=False, debug_symbols=False, **options):
    """Build one fresh candidate, explicitly requiring zero-state bench provision.

    source/safety_source identify original checked ST; output_dir must be new.
    A sibling immutable combined source is retained as source.st provenance.
    debug_symbols includes trace_st and a v4 directory in the reserved STORE.
    All inherited flags/timeouts/permissions remain explicit. Failed artifacts
    are preserved, never reused. No zero write or confirmation is synthesized.
    """
    if bench_initial_zero_provisioned is not True:
        raise ValueError('explicit zero-initialization profile required')
    compiler=legacy_builder()
    if type(debug_symbols) is not bool or type(trace_st) is not bool:
        raise ValueError("debug options must be boolean")
    if debug_symbols:
        # The private builder generates the directory in its frozen inputs
        # using the same address export and GVT as the native binder.
        compiler.H_FILES += ('joint_symbols.h',)
        trace_st = True
    if trace_st:
        from demo.points import snapshot_header
        if (ROOT/'tools/joint_trace.h').read_text() != snapshot_header():
            raise ValueError('trace field layout changed')
        compiler.H_FILES += ('joint_trace.h',)
    control,safety,output=map(lambda p:Path(p).absolute(),(source,safety_source,output_dir))
    if output.exists() or not output.parent.is_dir():
        raise ValueError('joint output must be fresh under existing parent')
    control_raw=compiler.native._read(control);safety_raw=compiler.native._read(safety)
    if trace_st:
        from demo.points import SOURCE
        if control_raw != (SOURCE/'main.st').read_bytes() or safety_raw != (SOURCE/'safety.st').read_bytes():
            raise ValueError('trace only supports the current joint FB pair')
    combined_raw=safety_raw+b'\n'+control_raw
    combined=output.parent/(output.name+'-combined-source.st')
    with combined.open('xb') as stream:stream.write(combined_raw)
    combined.chmod(0o444)
    report=compiler.build(source=combined,output_dir=output,**options)
    report['trace_st']=trace_st
    report['debug_symbols']=debug_symbols
    report['bench_initial_zero_provisioned']=True
    report['provenance_scope']=PROVENANCE_SCOPE
    report['joint_source_composition']={'parts':['joint-safety-st','joint-controller-st'],
        'separator_hex':'0a','combined_role':'source.st'}
    if report.get('ok'):
        if compiler.native._read(control)!=control_raw or compiler.native._read(safety)!=safety_raw:
            report.update(ok=False,status='failed',error='original joint ST changed during construction')
        else:
            report['source_chain'] += [compiler.record(Path(__file__).absolute(),'joint-native-builder'),
                compiler.record(control,'joint-controller-st'),compiler.record(safety,'joint-safety-st')]
    (output/'build-report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2)+'\n')
    return report


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    for name in ('source','safety-source','project-dir','baseline-bundle','symbol-metadata',
                 'bindings-report','output-dir','matiec-root'):
        p.add_argument('--'+name,required=True)
    p.add_argument('--bench-initial-zero-provisioned',action='store_true')
    p.add_argument('--trace-st',action='store_true')
    p.add_argument('--debug-symbols',action='store_true',help='v4 on-device symbol directory and v3 value slots')
    p.add_argument('--enable-control',action='store_true');p.add_argument('--max-cycles',type=int,default=1)
    p.add_argument('--read-only-probe',action='store_true')
    p.add_argument('--target-dispatch-return',type=int,choices=(0,1),default=0)
    p.add_argument('--slx-bess-model',action='store_true');p.add_argument('--startup-reconnect',action='store_true')
    try:
        report=build(**vars(p.parse_args(argv)))
        print(json.dumps({k:report.get(k) for k in ('schema','profile','ok','status','source_sha256','error','outputs')},indent=2))
        return 0 if report['ok'] else 1
    except (OSError,ValueError) as exc:
        print(json.dumps({'ok':False,'profile':PROFILE,'error':str(exc)}));return 1
if __name__=='__main__':raise SystemExit(main())
