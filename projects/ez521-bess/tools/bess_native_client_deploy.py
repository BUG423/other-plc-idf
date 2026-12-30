#!/usr/bin/env python3
"""Freeze and transfer the explicit Easy521 rawTCP client candidate, on Linux.

This profile independently checks ARM imports, D bindings, generated metadata,
source/build associations and an inherited17-file baseline. Its Modbus master
configuration must be empty; project.hcpp uses the vendor Empty marker. These
are static checks, not firmware ABI, CPU execution or physical I/O evidence.
Default actions are offline previews and accept only the single-cycle build.
Continuous and read-only probe builds each require an explicit selection at
preparation and each action. Those two selections are mutually exclusive.
The observed ARM dispatch-return1 candidate also requires explicit selection
at preparation/download/readback. Default0 preserves the static-reference
contract; neither selected value establishes a network ACK or target ABI.
Explicit download is one native USB
transaction; readback is a separate17-file comparison. Neither action starts
the CPU, retries, rolls back or follows an uncertain write with another write.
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
import json
import math
import os
from pathlib import Path
import stat
import sys
import time

if __package__ in (None, ''):
    sys.path.insert(0, str(Path(__file__).absolute().parents[1]))
    sys.path.insert(0, str(Path(__file__).absolute().parents[1] / 'python'))
from tools import bess_application_deploy as old
from tools import easy521_raw_tcp_bindings as metadata
from tools import inspect_easy521_live_application as live
from tools import inspect_vendor_application as inspection
from ez521_adapter.usb_automation import automatic_native_operation

native = old.native
SCHEMA = 'plcidf.bess.native-client-candidate.v1'
BUILD_SCHEMA = 'plcidf.bess.native-client-build.v1'
DEPLOY_SCHEMA = 'plcidf.bess.native-client-deployment.v1'
PROFILE = 'bess-easy521-rawtcp-client-v1'
FILE_ORDER = old.FILE_ORDER
READBACK_ORDER = FILE_ORDER[1:]
BINDINGS = {'PLCIDF_CLIENT_STORE': 0x00407d00, 'PLCIDF_CLIENT_IO': 0x00403e80,
            'PLCIDF_CLIENT_PUBLISH': 0x00400c80, 'PLCIDF_CLIENT_DIAG': 0x00400dc0}
IMPORTS = {'TCP_CONNECT', 'TCP_SEND', 'TCP_RECEIVE', 'TCP_CLOSE',
           '_HC_LD_DEV_MEM_READ_BITS', '_HC_INTERRUPTFCBYST'}
EMPTY_MODBUS = bytes.fromhex('000020000100000000')
SOURCE_ROLES = {'source.st', 'native-client-builder', 'raw-tcp-bindings-header',
                'bess_native_client_main.c', 'bess_native_modbus_client.c',
                'bess_native_raw_tcp_hal.c', 'bess_native_client_control_adapter.c',
                'bess_native_modbus_client.h', 'bess_native_raw_tcp_hal.h',
                'bess_native_client_control_adapter.h', 'bess_native_bess_model.c',
                'bess_native_bess_model.h', 'build-config.h',
                'generated-POUS.c', 'generated-POUS.h'}
sha = old._sha
ordinary = old._ordinary_path


class _Snapshot(old._Snapshot):
    """Reject aliases as well as symlinks and retain identity/content checks."""
    def read(self, path, **options):
        path = ordinary(path)
        if path.lstat().st_nlink != 1:
            raise ValueError('hardlinked input/candidate is forbidden: ' + str(path))
        data = super().read(path, **options)
        if path.lstat().st_nlink != 1:
            raise ValueError('file acquired a hardlink during read: ' + str(path))
        return data

    def recheck(self):
        for path, (data, identity, immutable, limit) in self.records.items():
            fresh = _Snapshot()
            after = fresh.read(path, immutable=immutable, limit=limit, allow_empty=not data)
            if after != data or fresh.records[path][1] != identity:
                raise ValueError('candidate/source drift after snapshot: ' + str(path))


def _json(data):
    value = old._json(data)
    def finite(item):
        if isinstance(item, float) and not math.isfinite(item):
            raise ValueError('nonfinite JSON number')
        if isinstance(item, dict):
            for part in item.values():
                finite(part)
        if isinstance(item, list):
            for part in item:
                finite(part)
    finite(value)
    return value


def _arm(data):
    parsed = inspection.parse_elf(data)
    if tuple(parsed[k] for k in ('class_bits', 'endianness', 'machine_id', 'type_id', 'arm_eabi_version')) != (32, 'little', 40, 1, 5):
        raise ValueError('requires ARM32 little-endian EABI5 relocatable objects')
    return parsed


def _wrappers(files):
    """Check inherited raw/compressed wrappers and their shared UUID, offline."""
    user, variables = files['userprog.foid'], files['varsinfo.foid']
    try:
        u = live.records(user, (0x100, 0x200, 0x201, 0x40000, 0x40100, 0x280))
        live._header(user)
        uid = u[-1]['value']
    except ValueError:
        uid = live.normalize_userprog(user)['uuid']
    try:
        v = live.records(variables, (0x28000, 0x100, 0x200, 0x201, 0x30000, 0x3000f, 0x30020))
        live._header(variables[v[1]['offset']:])
        vid = v[0]['value']
    except ValueError:
        vid = live.normalize_varsinfo(variables)['uuid']
    if not uid or uid != vid:
        raise ValueError('userprog/varsinfo UUID association differs')
    for name in old.packager.CONFIG_ORDER:
        old.packager.fixed.inspect_foid(files[name])
    if files['modbus.foid'][64:] != EMPTY_MODBUS:
        raise ValueError('modbus.foid must contain the exact empty9-byte master payload')


def _expected_flags(continuous, read_only_probe=False, target_dispatch_return=0,
                    slx_bess_model=False, startup_reconnect=False):
    if type(continuous) is not bool or type(read_only_probe) is not bool:
        raise ValueError('continuous and read_only_probe must be explicit booleans')
    if continuous and read_only_probe:
        raise ValueError('continuous and read_only_probe are mutually exclusive')
    if type(target_dispatch_return) is not int or target_dispatch_return not in (0, 1):
        raise ValueError('target_dispatch_return must explicitly select integer0 or1')
    if type(slx_bess_model) is not bool or type(startup_reconnect) is not bool:
        raise ValueError('model feedback and startup recovery must be explicit booleans')
    if read_only_probe and slx_bess_model:
        raise ValueError('read-only probe cannot select model-based control')
    if read_only_probe:
        flags = dict(business_enable=False, max_cycles=1, nominal_scan_ms=5, read_only_probe=True)
    else:
        flags = dict(business_enable=True, max_cycles=0 if continuous else 1, nominal_scan_ms=5)
    if target_dispatch_return:
        flags['target_dispatch_return'] = target_dispatch_return
    if slx_bess_model:
        flags['slx_bess_model'] = True
    if startup_reconnect:
        flags['startup_reconnect'] = True
    return flags


def _flags_match(flags, expected):
    return (isinstance(flags, dict) and flags.keys() == expected.keys()
            and all(type(flags[key]) is type(value) and flags[key] == value
                    for key, value in expected.items()))


def _run_mode(continuous, read_only_probe):
    return 'read-only-probe' if read_only_probe else 'continuous' if continuous else 'single-cycle'


def _association(report_raw, read, baseline, *, continuous=False, read_only_probe=False,
                 target_dispatch_return=0, slx_bess_model=False, startup_reconnect=False):
    """Reconstruct the profile from checked bytes, rather than trusting claims."""
    report = _json(report_raw)
    if (report.get('schema') != BUILD_SCHEMA or report.get('profile') != PROFILE
            or report.get('ok') is not True or report.get('source_compiled') is not True
            or report.get('status') != 'linked-native-client-candidate'
            or report.get('native_bindings') != BINDINGS):
        raise ValueError('requires the new source-compiled rawTCP client build profile')
    expected_flags = _expected_flags(continuous, read_only_probe, target_dispatch_return,
                                     slx_bess_model, startup_reconnect)
    flags = report.get('flags')
    if not _flags_match(flags, expected_flags):
        raise ValueError('selected run mode requires business_enable=' + str(expected_flags['business_enable'])
                         + ', max_cycles' + str(expected_flags['max_cycles'])
                         + ' and nominal5ms; continuous/probe/target dispatch requires explicit selection and exact flags')
    for key in ('runtime_abi_verified', 'device_executed'):
        if report.get(key) is not False:
            raise ValueError('build must retain unverified ' + key)
    source_hash = old._digest(report.get('source_sha256'), 'build source')
    groups, records = {}, []
    for group in ('inputs', 'source_chain', 'outputs'):
        items = report.get(group)
        if not isinstance(items, list) or not 1 <= len(items) <= old.MAX_RECORDS:
            raise ValueError('build requires bounded ' + group)
        roles = {}
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get('role'), str) or not item['role']
                    or item['role'] in roles or type(item.get('size')) is not int
                    or not 0 <= item['size'] <= old.MAX_FILE):
                raise ValueError('invalid/duplicate build association role or size')
            path = ordinary(item.get('path'))
            data = read(path)
            if len(data) != item['size'] or sha(data) != old._digest(item.get('sha256'), 'build input'):
                raise ValueError('build association size/hash differs: ' + item['role'])
            roles[item['role']] = data
            records.append(item)
        groups[group] = roles
    sources, inputs, outputs = groups['source_chain'], groups['inputs'], groups['outputs']
    if set(sources) != SOURCE_ROLES or sha(sources['source.st']) != source_hash:
        raise ValueError('source chain must identify the complete rawTCP client sources')
    config = (b'#define PLCIDF_BUILD_BINDINGS_HEADER 1\n'
              + f'#define PLCIDF_CLIENT_ENABLE {int(expected_flags["business_enable"])}\n'.encode()
              + f'#define PLCIDF_CLIENT_MAX_CYCLES {expected_flags["max_cycles"]}u\n'.encode())
    if read_only_probe:
        config += b'#define PLCIDF_CLIENT_READ_ONLY_PROBE 1\n'
    if target_dispatch_return:
        config += b'#define PLCIDF_CLIENT_TARGET_DISPATCH_RETURN 1\n'
    if slx_bess_model:
        config += b'#define PLCIDF_CLIENT_SLX_BESS_MODEL 1\n'
    if startup_reconnect:
        config += b'#define PLCIDF_CLIENT_STARTUP_RECONNECT 1\n'
    if sources['build-config.h'] != config:
        raise ValueError('compiled build-config differs from explicit enable/cycle permissions')
    if set(outputs) != {'main-object', 'stuserprog', 'stprog'}:
        raise ValueError('build output roles differ')
    for role in ('baseline-stprog', 'baseline-stuserprog', 'vendor-sbr', 'metadata-bindings-report', 'new-symbol-metadata'):
        if role not in inputs:
            raise ValueError('missing build input role: ' + role)
    if inputs['baseline-stprog'] != baseline['stprog.o']:
        raise ValueError('build baseline-stprog differs from selected17-file baseline')
    symbol_info = report.get('symbol_metadata')
    if not isinstance(symbol_info, dict):
        raise ValueError('missing symbol_metadata association')
    for name, role in (('path', 'new-symbol-metadata'), ('bindings_report_path', 'metadata-bindings-report')):
        data = read(ordinary(symbol_info.get(name)))
        key = 'sha256' if name == 'path' else 'bindings_report_sha256'
        if data != inputs[role] or sha(data) != old._digest(symbol_info.get(key), key):
            raise ValueError('symbol metadata report/path/hash association differs')
    binding = _json(inputs['metadata-bindings-report'])
    if (binding.get('schema') != metadata.SCHEMA or binding.get('profile') != metadata.PROFILE
            or binding.get('physical_binding_verified') is not False or binding.get('deployed') is not False):
        raise ValueError('metadata must retain its own unverified offline profile')
    regenerated, facts = metadata.bind_raw_tcp(baseline['symbol.sym'], binding.get('d_map'))
    if regenerated != inputs['new-symbol-metadata']:
        raise ValueError('new symbol metadata differs from independently regenerated records')
    for key in ('input_sha256', 'output_sha256', 'bindings', 'segment_versions', 'd_map'):
        if binding.get(key) != facts.get(key):
            raise ValueError('metadata binding evidence differs: ' + key)
    if sources['raw-tcp-bindings-header'] != metadata.render_header(binding):
        raise ValueError('compiled rawTCP header differs from metadata records')
    elf = _arm(outputs['main-object'])
    if set(elf['undefined_global_weak']['names']) != IMPORTS | set(BINDINGS):
        raise ValueError('MAIN imports escape the fixed10-symbol client contract')
    if any(s['size'] and s['flags'] & 1 and s['flags'] & 2 for s in elf['sections']):
        raise ValueError('new client object allocates writable persistent storage')
    # Retained vendor imports are derived from the actual three input objects.
    allowed = IMPORTS | set(BINDINGS)
    baseline_symbols = old.mailbox.symbols(inputs['baseline-stprog'])
    for role in ('baseline-stprog', 'baseline-stuserprog', 'vendor-sbr'):
        allowed.update(_arm(inputs[role])['undefined_global_weak']['names'])
    for role, data in outputs.items():
        parsed, symbols = _arm(data), old.mailbox.symbols(data)
        entry = symbols.get('MAIN', {})
        section = entry.get('section_index', 0)
        if (entry.get('info', 0) & 15 != 2 or entry.get('value', 0) & 1 != 1
                or not 0 < section < len(parsed['sections']) or not parsed['sections'][section]['flags'] & 4):
            raise ValueError('build MAIN must remain a defined Thumb function')
        if role == 'main-object':
            continue
        if not {'MAIN', 'SBR_001'}.issubset(parsed['defined_global_weak']['names']):
            raise ValueError('final ARM object entry names differ')
        if not set(parsed['undefined_global_weak']['names']).issubset(allowed):
            raise ValueError('final object introduces unknown imports')
        for name, address in BINDINGS.items():
            actual = symbols.get(name, {})
            if (actual.get('value'), actual.get('info'), actual.get('section_index')) != (address, 24, 0):
                raise ValueError('final object client D binding differs: ' + name)
        for name, expected in baseline_symbols.items():
            if expected['info'] == 24 and expected['section_index'] == 0 and name in symbols:
                actual = symbols[name]
                if (actual['value'], actual['info'], actual['section_index']) != (expected['value'], 24, 0):
                    raise ValueError('retained vendor D binding differs: ' + name)
    identity = sorted((dict(role=i['role'], size=i['size'], sha256=i['sha256'])
                       for i in records if i in report['source_chain']), key=lambda i: i['role'])
    tree = sha(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode())
    return dict(report=report, source_sha256=source_hash, build_sha256=sha(report_raw),
                source_tree_sha256=tree, symbol=regenerated, outputs=outputs)


def prepare(build_report, baseline_dir, output_dir, *, continuous=False, read_only_probe=False,
            target_dispatch_return=0, slx_bess_model=False, startup_reconnect=False):
    """Create a new read-only18-file candidate and frozen provenance snapshots.

    Paths identify an existing build JSON, a17-file baseline and a new directory
    under an existing parent. Original files are read/rechecked, never changed.
    continuous=False requires a one-cycle build. True explicitly selects a
    continuous max_cycles=0 build; its compiled config and manifest must agree.
    read_only_probe=True instead requires the business-disabled probe build.
    Both mode selections must be booleans and cannot be combined.
    target_dispatch_return is strict integer0/1 and must match the compiled
    config;1 requires this explicit selection at every later action as well.
    slx_bess_model/startup_reconnect are strict booleans matching the compiled
    estimated-feedback/read-side-recovery profiles at every later action.
    Returns the manifest; invalid or drifting inputs raise before any transfer.
    Partial local artifacts are retained if filesystem creation fails.
    """
    expected_flags = _expected_flags(continuous, read_only_probe, target_dispatch_return,
                                     slx_bess_model, startup_reconnect)
    snapshot = _Snapshot()
    report_path, baseline_dir, output = map(ordinary, (build_report, baseline_dir, output_dir))
    if output.exists() or not output.parent.is_dir():
        raise ValueError('output must be a new directory with an existing parent')
    report_raw = snapshot.read(report_path, limit=1024 * 1024)
    baseline = {name: snapshot.read(baseline_dir / name) for name in READBACK_ORDER}
    _wrappers(baseline)
    association = _association(report_raw, lambda p: snapshot.read(p, allow_empty=True), baseline,
                               continuous=continuous, read_only_probe=read_only_probe,
                               target_dispatch_return=target_dispatch_return,
                               slx_bess_model=slx_bess_model, startup_reconnect=startup_reconnect)
    payload = dict(baseline)
    payload.update({'project.hcpp': b'Empty', 'stprog.o': association['outputs']['stprog'],
                    'stuserprog.o': association['outputs']['stuserprog'], 'symbol.sym': association['symbol']})
    if sum(map(len, payload.values())) > 32 * 1024 * 1024:
        raise ValueError('transfer payload exceeds32MiB')
    if any(path == output or output in path.parents for path in snapshot.records):
        raise ValueError('original input cannot be inside the candidate directory')
    snapshot.recheck()
    output.mkdir(mode=0o700)
    (output / 'files').mkdir(); (output / 'inputs').mkdir()
    files, inputs = [], []
    def freeze(path, data):
        with path.open('xb') as stream:
            stream.write(data)
        path.chmod(0o444)
    for index, name in enumerate(FILE_ORDER):
        data = payload[name]
        freeze(output / 'files' / name, data)
        files.append(dict(index=index, remote_name=name, path='files/' + name, size=len(data), sha256=sha(data)))
    for index, (path, (data, _, _, _)) in enumerate(snapshot.records.items()):
        relative = 'inputs/' + f'{index:03d}-' + path.name
        freeze(output / relative, data)
        inputs.append(dict(source_path=str(path), snapshot_path=relative, size=len(data), sha256=sha(data)))
    result = dict(schema=SCHEMA, profile=PROFILE, ok=True, status='candidate-prepared',
                  candidate_file_set_complete=True, file_count=18,
                  created_at_utc=datetime.now(timezone.utc).isoformat(),
                  source_sha256=association['source_sha256'], build_sha256=association['build_sha256'],
                  source_tree_sha256=association['source_tree_sha256'], native_build_report=str(report_path),
                  baseline_dir=str(baseline_dir), files=files, inputs=inputs,
                  run_mode=_run_mode(continuous, read_only_probe), flags=expected_flags,
                  source_recovery_archive='vendor-Empty-marker', runtime_abi_verified=False,
                  device_accepted=False, device_executed=False, downloadable=False,
                  native_build_association_checked=True, modbus_master_configuration='exact-empty9-byte-payload')
    freeze(output / 'application-candidate.json', (json.dumps(result, ensure_ascii=False, indent=2) + '\n').encode())
    snapshot.recheck()
    validate_candidate(output / 'application-candidate.json', continuous=continuous, read_only_probe=read_only_probe,
                       target_dispatch_return=target_dispatch_return,
                               slx_bess_model=slx_bess_model, startup_reconnect=startup_reconnect)
    return result


def validate_candidate(manifest_path, *, expected_source_sha256=None, expected_build_sha256=None,
                       continuous=False, read_only_probe=False, target_dispatch_return=0,
                       slx_bess_model=False, startup_reconnect=False):
    """Independently reopen candidate, snapshots and originals without side effects.

    continuous must explicitly match the selected compiled run mode; the
    manifest never opts the caller into continuous operation on its own.
    read_only_probe explicitly selects the mutually exclusive disabled-business
    probe; its source config and exact four build flags are also checked.
    A return1 candidate requires explicit target_dispatch_return=1; default0
    accepts historical single-cycle manifests without new display fields.
    slx_bess_model/startup_reconnect must independently match the exact source
    config; a manifest cannot silently enable either model feedback or retries.
    Returns checked immutable payload bytes and an internal snapshot for a final
    pre-transport recheck. Rejects schema substitution, mutable/aliased payloads,
    path traversal, hash drift and unsupported imports. This proves static
    association only; it does not authenticate a compiler or target application.
    """
    expected_flags = _expected_flags(continuous, read_only_probe, target_dispatch_return,
                                     slx_bess_model, startup_reconnect)
    snapshot, path = _Snapshot(), ordinary(manifest_path)
    raw = snapshot.read(path, immutable=True, limit=1024 * 1024)
    manifest, root = _json(raw), path.parent
    if (manifest.get('schema') != SCHEMA or manifest.get('profile') != PROFILE
            or manifest.get('ok') is not True or manifest.get('status') != 'candidate-prepared'
            or manifest.get('candidate_file_set_complete') is not True
            or type(manifest.get('file_count')) is not int or manifest['file_count'] != 18):
        raise ValueError('requires the complete new native-client18 candidate profile')
    # Original single-cycle candidates predate these display fields. Their
    # checked build/config still enforces1; continuous candidates must carry
    # explicit mode/flags as well as matching the caller's explicit selection.
    mode = _run_mode(continuous, read_only_probe)
    if manifest.get('run_mode', 'single-cycle') != mode:
        raise ValueError('candidate run_mode differs from explicit continuous selection/probe selection')
    candidate_flags = manifest.get('flags', None if continuous or read_only_probe or target_dispatch_return else expected_flags)
    if not _flags_match(candidate_flags, expected_flags):
        raise ValueError('candidate flags differ from explicit selected run mode')
    for key in ('downloadable', 'runtime_abi_verified', 'device_accepted', 'device_executed'):
        if manifest.get(key) is not False:
            raise ValueError('candidate must retain unverified ' + key)
    if (manifest.get('source_recovery_archive') != 'vendor-Empty-marker'
            or manifest.get('native_build_association_checked') is not True
            or manifest.get('modbus_master_configuration') != 'exact-empty9-byte-payload'):
        raise ValueError('candidate source/archive/configuration policy differs')
    source_hash = old._digest(manifest.get('source_sha256'), 'candidate source')
    build_hash = old._digest(manifest.get('build_sha256'), 'candidate build')
    for expected, actual in ((expected_source_sha256, source_hash), (expected_build_sha256, build_hash)):
        if expected is not None and old._digest(expected, 'selected hash') != actual:
            raise ValueError('selected source/build hash differs from candidate')
    origins = manifest.get('inputs')
    if not isinstance(origins, list) or not 1 <= len(origins) <= old.MAX_RECORDS:
        raise ValueError('requires bounded frozen inputs')
    by_source, frozen_paths = {}, set()
    for record in origins:
        if not isinstance(record, dict) or type(record.get('size')) is not int or not 0 <= record['size'] <= old.MAX_FILE:
            raise ValueError('invalid frozen input size/record')
        original, frozen = ordinary(record.get('source_path')), ordinary(record.get('snapshot_path'), root)
        if (original in by_source or frozen in frozen_paths or frozen.parent != root / 'inputs'
                or original == root or root in original.parents):
            raise ValueError('frozen input paths must be unique and originals outside candidate')
        data = snapshot.read(frozen, immutable=True, allow_empty=True)
        if (len(data) != record['size'] or sha(data) != old._digest(record.get('sha256'), 'frozen input')
                or snapshot.read(original, allow_empty=True) != data):
            raise ValueError('frozen input/source size/hash differs: ' + str(original))
        by_source[original] = data
        frozen_paths.add(frozen)
    def read(original):
        original = ordinary(original)
        if original not in by_source:
            raise ValueError('build or baseline source has no frozen snapshot: ' + str(original))
        return by_source[original]
    baseline_dir = ordinary(manifest.get('baseline_dir'))
    baseline = {name: read(baseline_dir / name) for name in READBACK_ORDER}
    _wrappers(baseline)
    association = _association(read(manifest.get('native_build_report')), read, baseline,
                               continuous=continuous, read_only_probe=read_only_probe,
                               target_dispatch_return=target_dispatch_return,
                               slx_bess_model=slx_bess_model, startup_reconnect=startup_reconnect)
    if any(manifest.get(key) != association[key] for key in ('source_sha256', 'build_sha256', 'source_tree_sha256')):
        raise ValueError('candidate source/build/tree association differs')
    expected_files = dict(baseline)
    expected_files.update({'project.hcpp': b'Empty', 'stprog.o': association['outputs']['stprog'],
                           'stuserprog.o': association['outputs']['stuserprog'], 'symbol.sym': association['symbol']})
    records, payloads = manifest.get('files'), []
    if not isinstance(records, list) or len(records) != 18:
        raise ValueError('candidate requires exactly18 ordered files')
    for index, (name, record) in enumerate(zip(FILE_ORDER, records)):
        if (not isinstance(record, dict) or type(record.get('index')) is not int or record['index'] != index
                or record.get('remote_name') != name or type(record.get('size')) is not int
                or not 1 <= record['size'] <= old.MAX_FILE):
            raise ValueError('candidate file order/index/name/size differs')
        file_path = ordinary(record.get('path'), root)
        if file_path != root / 'files' / name:
            raise ValueError('candidate file path must be exactly files/<remote_name>')
        data = snapshot.read(file_path, immutable=True)
        if (data != expected_files[name] or len(data) != record['size']
                or sha(data) != old._digest(record.get('sha256'), 'candidate file')):
            raise ValueError('candidate payload differs from checked build/baseline: ' + name)
        payloads.append(dict(remote_name=name, data=data, sha256=sha(data)))
    if sum(len(item['data']) for item in payloads) > 32 * 1024 * 1024:
        raise ValueError('transfer payload exceeds32MiB')
    snapshot.recheck()
    return dict(manifest=manifest, manifest_path=str(path), manifest_sha256=sha(raw), files=payloads,
                source_sha256=source_hash, build_sha256=build_hash,
                run_mode=mode, flags=expected_flags,
                source_tree_sha256=association['source_tree_sha256'], checked_snapshot_count=len(snapshot.records),
                local_snapshot_bytes=snapshot.total, _snapshot=snapshot)


def perform(action, *, manifest_path, credential, execute=False, linux_device=None,
            timeout_ms=2500, session_timeout_s=90, readback_dir=None,
            expected_source_sha256=None, expected_build_sha256=None, target_identity=None,
            deployment_id=None, lease_directory=None, detach_kernel_driver=False, continuous=False,
            read_only_probe=False, target_dispatch_return=0,
            slx_bess_model=False, startup_reconnect=False):
    """Preview, download once, or independently compare17 uploaded files.

    credential is exactly8 immutable bytes; timeout_ms is1..10000ms. The total
    deadline is finite(0,90] seconds including validation and automatic USB host
    preparation. Each transport timeout is at most half the remaining budget.
    Execution uses existing native per-device leases; stop monitors before a
    download. No background monitor, CPU command or retry is created. Original
    transport reports are retained. An uncertain download stops as unknown.
    continuous=False selects only max_cycles1; True explicitly selects0 and
    must agree with the candidate, frozen build report and compiled config.
    read_only_probe=True selects a business-disabled single-read probe instead;
    it cannot be combined with continuous. Neither selection changes retries.
    target_dispatch_return is strict integer0/1, chosen for this action rather
    than inferred from the manifest;1 must match all frozen flags/config.
    slx_bess_model/startup_reconnect must explicitly match the prepared profile;
    neither option permits replay of unresolved application/control writes.
    """
    started = time.monotonic()
    result = dict(schema=DEPLOY_SCHEMA, profile=PROFILE, action=action, ok=False, status='failed',
                  device_access=False, request_outcome='not_sent', plc_change_possible=False,
                  transaction_invoked=False, automatic_retries=0, automatic_reconnect=False,
                  file_verified=False, application_execution_verified=False, runtime_abi_verified=False,
                  cpu_run_stop='not-performed', system_firmware='not-performed',
                  target=dict(linux_device=linux_device, identity=target_identity, identity_authenticated=False),
                  deployment_id=deployment_id, readback_results=[], timestamp_utc=datetime.now(timezone.utc).isoformat())
    invoked, active_read = False, False
    try:
        _expected_flags(continuous, read_only_probe, target_dispatch_return,
                                     slx_bess_model, startup_reconnect)
        if action not in ('download', 'readback') or type(execute) is not bool:
            raise ValueError('requires download/readback action and boolean execute')
        if type(credential) is not bytes or len(credential) != 8:
            raise ValueError('credential must be exactly8 immutable bytes')
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 10000:
            raise ValueError('timeout_ms must be integer1..10000')
        if (type(session_timeout_s) not in (int, float) or not math.isfinite(session_timeout_s)
                or not 0 < session_timeout_s <= 90 or type(detach_kernel_driver) is not bool):
            raise ValueError('session_timeout_s must be finite(0,90], detach must be boolean')
        if any(v is not None and (not isinstance(v, str) or not v.strip()) for v in (target_identity, deployment_id)):
            raise ValueError('identity labels must be nonempty strings or null')
        if linux_device not in (None, 'auto'):
            native.native._location(linux_device)
        if action == 'download' and readback_dir is not None:
            raise ValueError('download does not automatically read back')
        output = ordinary(readback_dir) if readback_dir is not None else None
        if execute and action == 'readback' and (output is None or output.exists() or not output.parent.is_dir()):
            raise ValueError('readback needs a new directory under an existing parent')
        checked = validate_candidate(manifest_path, expected_source_sha256=expected_source_sha256,
                                     expected_build_sha256=expected_build_sha256, continuous=continuous,
                                     read_only_probe=read_only_probe,
                                     target_dispatch_return=target_dispatch_return,
                               slx_bess_model=slx_bess_model, startup_reconnect=startup_reconnect)
        result.update({key: checked[key] for key in ('manifest_path', 'manifest_sha256', 'source_sha256',
                       'build_sha256', 'source_tree_sha256', 'checked_snapshot_count', 'run_mode', 'flags')})
        result['files'] = [dict(remote_name=i['remote_name'], size=len(i['data']), sha256=i['sha256']) for i in checked['files']]
        result['credential_sha256'] = sha(credential)
        if action == 'readback':
            result.update(readback_order=list(READBACK_ORDER), excluded_remote_files=['project.hcpp'],
                          readback_scope='17 independent files; no atomic snapshot or archive verification')
        deadline = started + session_timeout_s
        def remaining():
            budget = deadline - time.monotonic()
            if budget < .004:
                raise TimeoutError('whole-operation deadline exhausted; no next request started')
            return budget
        def limits():
            budget = remaining()
            return dict(timeout_ms=min(timeout_ms, int(budget * 500)), session_timeout_s=budget)
        def operation(*, execute, linux_device, detach_kernel_driver=detach_kernel_driver):
            nonlocal invoked, active_read
            if not execute:
                return {**result, 'ok': True, 'status': 'preview'}
            checked['_snapshot'].recheck()
            limits()
            result['target']['linux_device'] = linux_device
            common = dict(credential=credential, execute=True, linux_device=linux_device,
                          lease_directory=lease_directory, detach_kernel_driver=detach_kernel_driver)
            if action == 'download':
                bounds = limits()
                invoked = True
                result.update(transaction_invoked=True, request_outcome='unknown', plc_change_possible=True,
                              device_access=None)
                transaction = native.download_native(files=checked['files'], source_sha256=checked['source_sha256'],
                                  build_sha256=checked['build_sha256'], **common, **bounds)
                result['transaction'] = transaction
                result.update(device_access=transaction.get('device_access'),
                              request_outcome=transaction.get('request_outcome', 'unknown'),
                              plc_change_possible=transaction.get('plc_change_possible', True))
                if transaction.get('ok') is True and transaction.get('status') == 'transfer-acknowledged':
                    result.update(ok=True, status='transfer-acknowledged')
                else:
                    result['status'] = 'unknown' if result['request_outcome'] == 'unknown' or result['plc_change_possible'] else 'failed'
                return result
            output.mkdir(mode=0o700)
            result['readback_dir'] = str(output)
            for item in checked['files'][1:]:
                checked['_snapshot'].recheck()
                bounds = limits()
                result['transaction_invoked'] = True
                active_read = True
                transaction = native.upload_native(remote_name=item['remote_name'], output_path=output / item['remote_name'],
                                  max_file_bytes=len(item['data']), **common, **bounds)
                active_read = False
                record = dict(remote_name=item['remote_name'], transaction=transaction, file_verified=False)
                result['readback_results'].append(record)
                result['device_access'] = result['device_access'] is True or transaction.get('device_access')
                if transaction.get('ok') is not True or transaction.get('status') != 'file-read':
                    result.update(status='unknown' if transaction.get('request_outcome') == 'unknown' else 'failed',
                                  request_outcome=transaction.get('request_outcome', 'unknown'))
                    return result
                data = _Snapshot().read(output / item['remote_name'])
                record.update(size=len(data), sha256=sha(data))
                if data != item['data'] or transaction.get('sha256') != sha(data):
                    result.update(status='failed', request_outcome='file-data-different')
                    return result
                record['file_verified'] = True
            result.update(ok=True, status='file-verified', file_verified=True, request_outcome='17-independent-files-equal')
            return result
        if not execute:
            result.update(operation(execute=False, linux_device=linux_device))
            return result
        budget = remaining()
        if linux_device in (None, 'auto') and budget < 1:
            raise TimeoutError('insufficient total budget for automatic host preparation')
        result.update(automatic_native_operation(operation, execute=True, linux_device=linux_device,
                                                 timeout_s=min(60, budget)))
        return result
    except (Exception, KeyboardInterrupt) as exc:
        result.update(ok=False, status='unknown' if invoked or active_read else 'failed',
                      error=dict(type=type(exc).__name__, message=str(exc)))
        if invoked:
            result.update(request_outcome='unknown', plc_change_possible=True)
        elif active_read:
            result.update(request_outcome='unknown')
        return result
    finally:
        result.update(elapsed_s=time.monotonic() - started, finished_at_utc=datetime.now(timezone.utc).isoformat())


def main(argv=None):
    """CLI writes optional evidence only to a new file; default remains preview."""
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest='action', required=True)
    prep = sub.add_parser('prepare')
    for flag in ('build-report', 'baseline-dir', 'output-dir'):
        prep.add_argument('--' + flag, required=True)
    modes = prep.add_mutually_exclusive_group()
    modes.add_argument('--continuous', action='store_true', help='explicitly select a max_cycles=0 build')
    modes.add_argument('--read-only-probe', action='store_true', help='explicitly select a business-disabled read probe')
    prep.add_argument('--target-dispatch-return', type=int, choices=(0, 1), default=0,
                      help='explicit raw wrapper local-success value; not network completion')
    prep.add_argument('--slx-bess-model', action='store_true', help='explicit chart58 estimated feedback profile')
    prep.add_argument('--startup-reconnect', action='store_true', help='explicit unlimited read-side recovery')
    for action in ('download', 'readback'):
        cmd = sub.add_parser(action)
        cmd.add_argument('--manifest', required=True)
        cmd.add_argument('--credential-hex', required=True)
        cmd.add_argument('--execute', action='store_true')
        modes = cmd.add_mutually_exclusive_group()
        modes.add_argument('--continuous', action='store_true', help='explicitly select the continuous candidate')
        modes.add_argument('--read-only-probe', action='store_true', help='explicitly select the business-disabled read probe')
        cmd.add_argument('--target-dispatch-return', type=int, choices=(0, 1), default=0,
                         help='must explicitly match the prepared raw wrapper contract')
        cmd.add_argument('--slx-bess-model', action='store_true', help='must match compiled feedback selection')
        cmd.add_argument('--startup-reconnect', action='store_true', help='must match compiled recovery selection')
        cmd.add_argument('--linux-device')
        cmd.add_argument('--timeout-ms', type=int, default=2500)
        cmd.add_argument('--session-timeout-s', type=float, default=90)
        cmd.add_argument('--expected-source-sha256')
        cmd.add_argument('--expected-build-sha256')
        cmd.add_argument('--target-identity')
        cmd.add_argument('--deployment-id')
        cmd.add_argument('--readback-dir')
        cmd.add_argument('--output', help='new evidence JSON; existing paths are rejected before device access')
    args = vars(parser.parse_args(argv))
    action, stream = args.pop('action'), None
    try:
        if action == 'prepare':
            report = prepare(**args)
        else:
            output = args.pop('output')
            if output is not None:
                stream = ordinary(output).open('x', encoding='utf-8')
            args['credential'] = bytes.fromhex(args.pop('credential_hex'))
            args['manifest_path'] = args.pop('manifest')
            report = perform(action, **args)
        rendered = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
        if stream is not None:
            stream.write(rendered)
        sys.stdout.write(rendered)
        return 0 if report['ok'] else 1
    except (OSError, ValueError, TypeError) as exc:
        sys.stdout.write(json.dumps(dict(schema=DEPLOY_SCHEMA, ok=False, error=str(exc))) + '\n')
        return 1
    finally:
        if stream is not None:
            stream.close()


if __name__ == '__main__':
    raise SystemExit(main())
