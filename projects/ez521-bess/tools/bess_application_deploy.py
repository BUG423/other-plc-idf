#!/usr/bin/env python3
"""Strict BESS application-candidate preview, one-shot transfer and readback.

Consumes only plcidf.bess.native-application-candidate.v1, independently of the
older fixed-probe manifest guard. The 18-file order comes from the BESS packager
and the observed vendor transfer ordering (firmware report16). Local validation
reopens immutable candidate payloads/input snapshots, their original sources,
and the associated build report/source chain. Hash association is not compiler
or target authentication; unknown target/deployment fields remain null.

Default download/readback are offline previews: no USB, network, lease, libusb
initialization, random sequence or output-directory creation. Explicit execute
calls the existing native transaction API once for a download. Its raw2/raw3
transfer handshake is not an independent CPU STOP/RUN operation. No automatic
RUN, STOP, firmware operation, retry, reconnect, replay or rollback is added.
Readback is a separately invoked bounded read-only upload of the 17 execution/
configuration files, stopping on its first failure/mismatch. project.hcpp is
explicitly excluded; archive verification is not silently claimed.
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
import json
import math
import os
from pathlib import Path
import re
import stat
import sys
import time

try:
    from tools import easy521_application_usb as native
    from tools import prepare_bess_native_application as packager
    from tools import bess_native_mailbox as mailbox
except ImportError:
    import easy521_application_usb as native
    import prepare_bess_native_application as packager
    import bess_native_mailbox as mailbox

SCHEMA = 'plcidf.bess.application-deployment.v1'
FILE_ORDER = ('project.hcpp', 'userprog.foid', 'stprog.o', 'stuserprog.o',
              'symbol.sym', 'varsinfo.foid', *packager.CONFIG_ORDER)
READBACK_ORDER = FILE_ORDER[1:]
MAX_FILE = 8 * 1024 * 1024
MAX_TOTAL = 128 * 1024 * 1024
MAX_RECORDS = 256
_DIGEST = re.compile(r'[0-9a-f]{64}\Z')


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _json(raw):
    def pairs(items):
        result = {}
        for key, value in items:
            if key in result:
                raise ValueError('duplicate JSON key: ' + key)
            result[key] = value
        return result
    value = json.loads(raw.decode('utf-8-sig'), object_pairs_hook=pairs,
                       parse_constant=lambda x: (_ for _ in ()).throw(ValueError('nonfinite JSON: ' + x)))
    if not isinstance(value, dict):
        raise ValueError('JSON must be an object')
    return value


def _digest(value, label):
    if not isinstance(value, str) or not _DIGEST.fullmatch(value):
        raise ValueError(label + ' must be a lowercase SHA256')
    return value


def _ordinary_path(value, base=None):
    if not isinstance(value, (str, Path)) or not str(value):
        raise ValueError('expected a nonempty ordinary file path')
    text = str(value)
    if '\\' in text or '\0' in text or '..' in text.split('/') or '.' in text.split('/'):
        raise ValueError('path must have ordinary components without traversal')
    path = Path(value)
    if not path.is_absolute():
        path = (Path(base) if base is not None else Path.cwd()) / path
    for component in (path, *path.parents):
        if component.is_symlink():
            raise ValueError('candidate/source paths cannot contain symlinks: ' + str(path))
    return path


class _Snapshot:
    """Bounded ordinary-file snapshots with identity/permissions rechecks."""
    def __init__(self):
        self.records = {}
        self.total = 0

    def read(self, path, *, immutable=False, limit=MAX_FILE, allow_empty=False):
        path = _ordinary_path(path)
        if path in self.records:
            data, identity, prior_immutable, _ = self.records[path]
            if len(data) > limit or (not data and not allow_empty):
                raise ValueError('cached file exceeds the requested bounds')
            if immutable and not prior_immutable:
                if identity[2] & 0o222:
                    raise ValueError('candidate artifact must be immutable/read-only: ' + str(path))
                self.records[path] = (data, identity, True, limit)
            return data
        before = path.lstat()
        if (not stat.S_ISREG(before.st_mode) or before.st_size > limit
                or (before.st_size == 0 and not allow_empty)):
            raise ValueError('expected bounded ordinary file: ' + str(path))
        if immutable and before.st_mode & 0o222:
            raise ValueError('candidate artifact must be immutable/read-only: ' + str(path))
        if self.total + before.st_size > MAX_TOTAL:
            raise ValueError('candidate input snapshot exceeds128MiB')
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, 'rb') as stream:
            opened = os.fstat(stream.fileno())
            identity = self._identity(opened)
            if self._identity(before) != identity or not stat.S_ISREG(opened.st_mode):
                raise ValueError('file identity changed before read')
            data = stream.read(limit + 1)
            if (len(data) != before.st_size or identity != self._identity(os.fstat(stream.fileno()))
                    or identity != self._identity(path.lstat())):
                raise ValueError('file changed during snapshot')
        self.total += len(data)
        self.records[path] = (data, identity, immutable, limit)
        return data

    @staticmethod
    def _identity(info):
        return (info.st_dev, info.st_ino, info.st_mode, info.st_size,
                info.st_mtime_ns, info.st_ctime_ns)

    def recheck(self):
        for path, (data, identity, immutable, limit) in self.records.items():
            fresh = _Snapshot()
            after = fresh.read(path, immutable=immutable, limit=limit, allow_empty=not data)
            if after != data or fresh.records[path][1] != identity:
                raise ValueError('candidate/source drift after snapshot: ' + str(path))


def validate_candidate(manifest_path, *, expected_source_sha256=None,
                       expected_build_sha256=None) -> dict:
    """Validate a frozen 18-file BESS candidate, returning immutable payloads.

    manifest_path may be relative to cwd. File/snapshot references may be
    absolute (packager format) or relative to its root; they must land exactly
    under files/ or inputs/, contain no traversal/symlinks, and be read-only.
    Original input paths are reopened and compared to frozen snapshots. Build
    inputs/source_chain/outputs must all appear in that checked snapshot set.
    Optional expected hashes assert the caller's source/build selection.

    Raises OSError/ValueError/TypeError on invalid or drifting local inputs.
    No output, random, USB, network, process or lease side effects occur.
    Returned payload bytes have been copied and cannot be mutated by a caller.
    """
    snapshot = _Snapshot()
    manifest_path = _ordinary_path(manifest_path)
    raw = snapshot.read(manifest_path, immutable=True, limit=1024 * 1024)
    manifest = _json(raw)
    if (manifest.get('schema') != packager.SCHEMA
            or manifest.get('profile') != 'bess-native-existing-allocation-v1'
            or manifest.get('ok') is not True or manifest.get('status') != 'candidate-prepared'
            or manifest.get('candidate_file_set_complete') is not True
            or type(manifest.get('file_count')) is not int or manifest['file_count'] != 18):
        raise ValueError('requires a complete prepared BESS18 candidate with its own schema/profile')
    source_hash = _digest(manifest.get('source_sha256'), 'candidate source')
    build_hash = _digest(manifest.get('build_sha256'), 'candidate build')
    for expected, actual, label in ((expected_source_sha256, source_hash, 'source'),
                                    (expected_build_sha256, build_hash, 'build')):
        if expected is not None and _digest(expected, label) != actual:
            raise ValueError('selected ' + label + ' hash differs from candidate')
    for key in ('downloadable', 'runtime_abi_verified', 'device_accepted', 'device_executed'):
        if manifest.get(key) is not False:
            raise ValueError('candidate must preserve unverified ' + key)
    if (manifest.get('native_build_association_checked') is not True
            or manifest.get('source_recovery_archive') != 'vendor-Empty-marker'):
        raise ValueError('candidate source/build association or archive policy is absent')
    root = manifest_path.parent
    records = manifest.get('files')
    if not isinstance(records, list) or len(records) != 18:
        raise ValueError('candidate must contain exactly18 ordered files')
    payloads, files = [], {}
    for index, (name, record) in enumerate(zip(FILE_ORDER, records)):
        if (not isinstance(record, dict) or type(record.get('index')) is not int
                or record['index'] != index or record.get('remote_name') != name
                or type(record.get('size')) is not int or not 1 <= record['size'] <= MAX_FILE):
            raise ValueError('candidate file order/index/name/size differs from BESS18')
        digest = _digest(record.get('sha256'), 'candidate file')
        path = _ordinary_path(record.get('path'), root)
        if path != root / 'files' / name:
            raise ValueError('payload path must be exactly files/<remote_name>')
        data = snapshot.read(path, immutable=True)
        if len(data) != record['size'] or _sha(data) != digest:
            raise ValueError('candidate file size/hash differs: ' + name)
        if name == 'project.hcpp' and data != b'Empty':
            raise ValueError('project.hcpp must contain exactly the vendor Empty marker')
        payloads.append({'remote_name': name, 'data': data, 'sha256': digest})
        files[name] = data
    if sum(len(p['data']) for p in payloads) > 32 * 1024 * 1024:
        raise ValueError('transfer payloads exceed32MiB')
    origins = manifest.get('inputs')
    if not isinstance(origins, list) or not 1 <= len(origins) <= MAX_RECORDS:
        raise ValueError('candidate requires bounded frozen input records')
    by_source, snapshot_paths = {}, set()
    for record in origins:
        if (not isinstance(record, dict) or type(record.get('size')) is not int
                or not 0 <= record['size'] <= MAX_FILE):
            raise ValueError('malformed candidate frozen input')
        original = _ordinary_path(record.get('source_path'))
        frozen = _ordinary_path(record.get('snapshot_path'), root)
        if frozen.parent != root / 'inputs' or frozen in snapshot_paths or original in by_source:
            raise ValueError('input snapshots must be unique files directly under inputs/')
        if original == root or root in original.parents:
            raise ValueError('original source paths must be outside the candidate directory')
        snapshot_paths.add(frozen)
        digest = _digest(record.get('sha256'), 'candidate input')
        data = snapshot.read(frozen, immutable=True, allow_empty=True)
        actual = snapshot.read(original, allow_empty=True)
        if (len(data) != record['size'] or _sha(data) != digest or actual != data):
            raise ValueError('frozen input/source identity differs: ' + str(original))
        by_source[original] = {'record': record, 'data': data}
    report_path = _ordinary_path(manifest.get('native_build_report'))
    if report_path not in by_source:
        raise ValueError('native build report has no checked frozen snapshot')
    report_raw = by_source[report_path]['data']
    if _sha(report_raw) != build_hash:
        raise ValueError('native build report differs from build_sha256')
    report = _json(report_raw)
    if (report.get('schema') != packager.BUILD_SCHEMA or report.get('ok') is not True
            or report.get('source_compiled') is not True or report.get('source_sha256') != source_hash):
        raise ValueError('native build/source compilation association differs')
    groups = {}
    for group in ('inputs', 'source_chain', 'outputs'):
        items = report.get(group)
        if not isinstance(items, list) or not 1 <= len(items) <= MAX_RECORDS:
            raise ValueError('build ' + group + ' must contain bounded association records')
        selected = {}
        for item in items:
            if (not isinstance(item, dict) or not isinstance(item.get('role'), str) or not item['role']
                    or type(item.get('size', item.get('bytes'))) is not int):
                raise ValueError('malformed build ' + group + ' association')
            size = item.get('size', item.get('bytes'))
            if 'size' in item and 'bytes' in item and item['size'] != item['bytes']:
                raise ValueError('build record size/bytes disagree')
            path = _ordinary_path(item.get('path'))
            if path in selected or path not in by_source:
                raise ValueError('build record absent from unique checked frozen inputs')
            digest = _digest(item.get('sha256'), 'build record')
            data = by_source[path]['data']
            if len(data) != size or _sha(data) != digest:
                raise ValueError('build association size/hash differs')
            selected[path] = item
        groups[group] = selected
    sources = groups['source_chain']
    if source_hash not in {item['sha256'] for item in sources.values()}:
        raise ValueError('primary source is absent from source_chain')
    identity = sorted(({'role': item['role'], 'sha256': item['sha256'],
                        'size': len(by_source[path]['data'])} for path, item in sources.items()),
                      key=lambda item: (item['role'], item['sha256']))
    tree_hash = _sha(json.dumps(identity, sort_keys=True, separators=(',', ':')).encode())
    if tree_hash != manifest.get('source_tree_sha256'):
        raise ValueError('source tree identity differs')
    outputs = {item['role']: by_source[path]['data'] for path, item in groups['outputs'].items()}
    if len(outputs) != len(groups['outputs']) or set(outputs) != {'main-object', 'stuserprog', 'stprog'}:
        raise ValueError('build output roles must be main-object/stuserprog/stprog')
    if files['stprog.o'] != outputs['stprog'] or files['stuserprog.o'] != outputs['stuserprog']:
        raise ValueError('transfer objects differ from source-associated build outputs')
    project_inputs = groups['inputs']
    gvt = [path for path, item in project_inputs.items() if item['role'] == '变量表.gvt']
    if len(gvt) != 1:
        raise ValueError('build must identify one project GVT allocation')
    project_root = gvt[0].parent
    project = {}
    for name in packager.PROJECT_FILES:
        path = project_root / name
        if path not in project_inputs or project_inputs[path]['role'] != name:
            raise ValueError('project allocation input is missing or misassociated: ' + name)
        project[name] = by_source[path]['data']
    configuration = _ordinary_path(manifest.get('configuration_source'))
    for name in packager.CONFIG_ORDER:
        path = configuration / name
        if path not in by_source or by_source[path]['data'] != files[name]:
            raise ValueError('configuration payload differs from checked source: ' + name)
        packager.fixed.inspect_foid(files[name])
    kind = manifest.get('configuration_source_kind')
    if kind not in ('explicit-application-snapshot', 'explicit-config-directory'):
        raise ValueError('unsupported configuration source kind')
    for name in ('userprog.foid', 'varsinfo.foid', 'symbol.sym'):
        path = configuration / name if kind == 'explicit-application-snapshot' else project_root / 'Temp' / name
        if path not in by_source or by_source[path]['data'] != files[name]:
            raise ValueError('application wrapper differs from checked source: ' + name)
    interface = manifest.get('interface')
    if not isinstance(interface, dict):
        raise ValueError('candidate interface evidence is missing')
    inspected = packager.inspect_interface(project, files, index_policy=interface.get('index_policy', 'exact'))
    if interface != inspected:
        raise ValueError('candidate interface evidence differs from local inspection')
    for role, data in outputs.items():
        elf = packager.fixed.parse_elf(data)
        if ((elf['class_bits'], elf['endianness'], elf['machine_id'], elf['type_id'], elf['arm_eabi_version'])
                != (32, 'little', 40, 1, 5)):
            raise ValueError('build output is not an ARM EABI5 relocatable object')
        required = {'MAIN'} if role == 'main-object' else {'MAIN', 'SBR_001'}
        if not required.issubset(elf['defined_global_weak']['names']):
            raise ValueError('build output entry names differ')
    binding_paths = [path for path, item in project_inputs.items() if item['role'] == 'mailbox-bindings-report']
    if len(binding_paths) != 1:
        raise ValueError('build requires one checked mailbox-bindings-report')
    binding_path = binding_paths[0]
    binding_report = _json(by_source[binding_path]['data'])
    metadata = manifest.get('native_mailbox_binding')
    if (not isinstance(metadata, dict) or metadata.get('report_path') != str(binding_path)
            or metadata.get('report_sha256') != _sha(by_source[binding_path]['data'])
            or metadata.get('symbol_count') != 31 or metadata.get('final_object_symbols_checked') is not True
            or metadata.get('physical_D_aliasing_verified') is not False
            or binding_report.get('schema') != mailbox.SCHEMA or binding_report.get('ok') is not True):
        raise ValueError('native mailbox binding evidence differs from the new experimental contract')
    listed_bindings = binding_report.get('symbol_bindings')
    if not isinstance(listed_bindings, list) or len(listed_bindings) != 31:
        raise ValueError('mailbox requires31 experimental bindings')
    for entry, expected in zip(listed_bindings, mailbox.candidate_bindings()):
        if (not isinstance(entry, dict) or any(entry.get(key) != expected[key]
                for key in ('name', 'd_number', 'st_value', 'st_info', 'section_index'))
                or entry.get('physical_verified', False) is not False):
            raise ValueError('mailbox binding differs from candidate D inference')
    adapter = binding_report.get('adapter')
    if not isinstance(adapter, dict):
        raise ValueError('mailbox adapter identity is absent')
    adapter_path = _ordinary_path(adapter.get('path'))
    if (adapter_path not in project_inputs or adapter.get('sha256') != project_inputs[adapter_path]['sha256']
            or metadata.get('adapter_sha256') != adapter['sha256']
            or adapter['sha256'] not in {item['sha256'] for item in sources.values()}):
        raise ValueError('mailbox adapter is not associated with compiled sources')
    for name in ('stprog', 'stuserprog'):
        bound = mailbox.symbols(outputs[name])
        for binding in mailbox.candidate_bindings():
            actual = bound.get(binding['name'], {})
            if (actual.get('value'), actual.get('info'), actual.get('section_index')) != (
                    binding['st_value'], binding['st_info'], 0):
                raise ValueError('final object D binding differs: ' + binding['name'])
    snapshot.recheck()
    return {'manifest': manifest, 'manifest_path': str(manifest_path), 'manifest_sha256': _sha(raw),
            'files': payloads, 'source_sha256': source_hash, 'build_sha256': build_hash,
            'source_tree_sha256': tree_hash, 'checked_snapshot_count': len(snapshot.records),
            'local_snapshot_bytes': snapshot.total}


def perform(action, *, manifest_path, credential, execute=False, linux_device=None,
            target_identity=None, deployment_id=None, expected_source_sha256=None,
            expected_build_sha256=None, timeout_ms=2500, session_timeout_s=120.0,
            readback_dir=None, lease_directory=None, detach_kernel_driver=False) -> dict:
    """Preview or execute one candidate download or independent readback.

    credential is exactly8 bytes; timeout_ms is1..10000 per USB transfer and
    session_timeout_s is a finite (0,120] whole-operation bound. linux_device
    is an explicit Linux BUS:ADDRESS for execution. target_identity and
    deployment_id are optional unverified caller labels; unknown stays null.
    Download invokes the native writer once; independent readback uploads17
    files into a new private directory and compares exact bytes. It stops on
    first unknown/failure/mismatch and never follows a download automatically.
    detach_kernel_driver explicitly permits one scoped CDC control0 release
    and restoration in each native session; its default leaves drivers alone.

    Returns JSON-compatible preview/transfer-acknowledged/file-verified/failed/
    unknown evidence. No ACK or byte comparison becomes application-execution
    evidence. Exceptions are captured and unsuccessful write calls retain an
    unknown outcome unless the raw API establishes no request was sent.
    """
    result = {'schema': SCHEMA, 'action': action, 'ok': False, 'status': 'failed',
              'stage': 'arguments', 'timestamp_utc': datetime.now(timezone.utc).isoformat(),
              'device_access': False, 'request_outcome': 'not_sent', 'plc_change_possible': False,
              'application_execution_verified': False, 'file_verified': False,
              'automatic_retries': 0, 'automatic_reconnect': False,
              'target': {'linux_device': linux_device, 'identity': target_identity,
                         'identity_authenticated': False}, 'deployment_id': deployment_id,
              'readback_results': [], 'transaction_invoked': False,
              'assurance': {'transfer_ack': False, 'file_bytes_verified': False,
                            'application_execution': 'unknown', 'cpu_run_stop': 'not-performed',
                            'system_firmware': 'not-performed'}}
    download_invoked = False
    try:
        if action not in ('download', 'readback'):
            raise ValueError('action must be download or readback')
        if type(execute) is not bool or type(credential) is not bytes or len(credential) != 8:
            raise ValueError('execute must be boolean and credential exactly8 immutable bytes')
        if type(detach_kernel_driver) is not bool:
            raise ValueError('detach_kernel_driver must be an explicit boolean')
        if type(timeout_ms) is not int or not 1 <= timeout_ms <= 10000:
            raise ValueError('timeout_ms must be integer1..10000')
        if type(session_timeout_s) not in (int, float) or not math.isfinite(session_timeout_s) or not 0 < session_timeout_s <= 120:
            raise ValueError('session_timeout_s must be finite in (0,120] seconds')
        if any(value is not None and (not isinstance(value, str) or not value.strip())
               for value in (target_identity, deployment_id)):
            raise ValueError('identity/deployment labels must be nonempty strings or unknown/null')
        if linux_device is not None or execute:
            native.native._location(linux_device)
        if action == 'download' and readback_dir is not None:
            raise ValueError('download does not automatically read back files')
        result.update(timeout_ms=timeout_ms, session_timeout_s=session_timeout_s,
                      credential_sha256=_sha(credential))
        result['stage'] = 'validate-candidate'
        checked = validate_candidate(manifest_path, expected_source_sha256=expected_source_sha256,
                                     expected_build_sha256=expected_build_sha256)
        result.update(candidate_manifest_path=checked['manifest_path'],
                      candidate_manifest_sha256=checked['manifest_sha256'],
                      source_sha256=checked['source_sha256'], build_sha256=checked['build_sha256'],
                      build_sha256_kind='native-build-report', source_tree_sha256=checked['source_tree_sha256'],
                      checked_snapshot_count=checked['checked_snapshot_count'],
                      candidate_metadata={key: value for key, value in checked['manifest'].items()
                                          if key not in ('files', 'inputs')},
                      files=[{'remote_name': f['remote_name'], 'size': len(f['data']), 'sha256': f['sha256']}
                             for f in checked['files']])
        if action == 'readback':
            result.update(readback_order=list(READBACK_ORDER),
                          excluded_remote_files=['project.hcpp'],
                          readback_scope='17 execution/configuration files; no archive or atomic device snapshot claim')
        if not execute:
            result.update(ok=True, status='preview', stage='preview')
            return result
        if action == 'download':
            result['stage'] = 'download'
            result['transaction_invoked'] = True
            download_invoked = True
            result.update(device_access=None, request_outcome='unknown', plc_change_possible=True)
            transaction = native.download_native(files=checked['files'], credential=credential,
                source_sha256=checked['source_sha256'], build_sha256=checked['build_sha256'],
                execute=True, linux_device=linux_device, timeout_ms=timeout_ms,
                session_timeout_s=session_timeout_s, lease_directory=lease_directory,
                **({'detach_kernel_driver': True} if detach_kernel_driver else {}))
            result['transaction'] = transaction
            result.update(device_access=transaction.get('device_access'),
                          request_outcome=transaction.get('request_outcome', 'unknown'),
                          plc_change_possible=transaction.get('plc_change_possible', True))
            if transaction.get('ok') is True and transaction.get('status') == 'transfer-acknowledged':
                result.update(ok=True, status='transfer-acknowledged', stage='complete')
                result['assurance']['transfer_ack'] = True
            else:
                result['status'] = ('unknown' if result['request_outcome'] == 'unknown'
                                    or result['plc_change_possible'] else 'failed')
            return result
        result['stage'] = 'prepare-readback'
        if readback_dir is None:
            raise ValueError('readback execution requires an explicit new private readback_dir')
        output = _ordinary_path(readback_dir)
        if output.exists() or not output.parent.is_dir():
            raise ValueError('readback_dir must be absent with an existing parent')
        output.mkdir(mode=0o700)
        result['readback_dir'] = str(output)
        result['transaction_invoked'] = True
        deadline = time.monotonic() + session_timeout_s
        for item in checked['files'][1:]:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise TimeoutError('readback overall deadline expired; no next request sent')
            result['stage'] = 'readback-' + item['remote_name']
            prior_device_access = result['device_access']
            result['device_access'] = True if prior_device_access is True else None
            transaction = native.upload_native(remote_name=item['remote_name'], credential=credential,
                execute=True, linux_device=linux_device, output_path=output / item['remote_name'],
                timeout_ms=timeout_ms, session_timeout_s=remaining,
                max_file_bytes=len(item['data']), lease_directory=lease_directory,
                **({'detach_kernel_driver': True} if detach_kernel_driver else {}))
            observation = {'remote_name': item['remote_name'], 'transaction': transaction, 'file_verified': False}
            result['readback_results'].append(observation)
            result['device_access'] = True if prior_device_access is True else transaction.get('device_access')
            if transaction.get('ok') is not True or transaction.get('status') != 'file-read':
                result.update(status='unknown' if transaction.get('request_outcome') == 'unknown' else 'failed',
                              request_outcome=transaction.get('request_outcome', 'unknown'))
                return result
            observed = _Snapshot().read(output / item['remote_name'])
            observation.update(bytes=len(observed), sha256=_sha(observed))
            if observed != item['data'] or transaction.get('sha256') != _sha(observed):
                result.update(status='failed', request_outcome='file-data-different')
                observation['reason'] = 'independent remote bytes differ from this candidate'
                return result
            observation['file_verified'] = True
        result.update(ok=True, status='file-verified', stage='complete', file_verified=True,
                      request_outcome='17-independent-files-equal')
        result['assurance']['file_bytes_verified'] = True
        return result
    except (Exception, KeyboardInterrupt) as exc:
        result.update(status='unknown' if download_invoked else 'failed',
                      error={'type': type(exc).__name__, 'message': str(exc)})
        if download_invoked:
            result.update(request_outcome='unknown', plc_change_possible=True)
        return result
    finally:
        result['finished_at_utc'] = datetime.now(timezone.utc).isoformat()


def main(argv=None) -> int:
    """CLI: save optional new JSON evidence and return0/1 for success/failure."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('download', 'readback'))
    parser.add_argument('--manifest', required=True, type=Path)
    parser.add_argument('--credential-hex', required=True, help='exact8B application credential; never inferred')
    parser.add_argument('--linux-device', help='native BUS:ADDRESS; omitted/auto prepares USB automatically')
    parser.add_argument('--target-identity', help='unverified operator label; omitted means unknown')
    parser.add_argument('--deployment-id')
    parser.add_argument('--expected-source-sha256')
    parser.add_argument('--expected-build-sha256')
    parser.add_argument('--timeout-ms', type=int, default=2500)
    parser.add_argument('--session-timeout-s', type=float, default=120.)
    parser.add_argument('--readback-dir', type=Path)
    parser.add_argument('--execute', action='store_true')
    parser.add_argument('--output', type=Path, help='new JSON evidence file; never overwrite an old record')
    args = parser.parse_args(argv)
    if args.execute and args.action == 'readback':
        try:
            if args.readback_dir is None:
                raise ValueError('readback execution requires an explicit new private readback_dir')
            destination = _ordinary_path(args.readback_dir)
            if destination.exists() or not destination.parent.is_dir():
                raise ValueError('readback_dir must be absent with an existing parent')
        except (OSError, ValueError) as exc:
            parser.error(str(exc))
    try:
        credential = bytes.fromhex(args.credential_hex)
    except ValueError as exc:
        parser.error(str(exc))
    options = vars(args).copy()
    output = options.pop('output')
    options.pop('credential_hex')
    manifest = options.pop('manifest')
    action = options.pop('action')
    execute = options.pop('execute')
    linux_device = options.pop('linux_device')
    def operation(**session_options):
        return perform(action, manifest_path=manifest, credential=credential, **options, **session_options)
    from ez521_adapter.usb_automation import automatic_native_operation
    result = automatic_native_operation(operation, execute=execute, linux_device=linux_device)
    rendered = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + '\n'
    sys.stdout.write(rendered)
    if output:
        output.parent.mkdir(parents=True, exist_ok=True)
        with output.open('x', encoding='utf-8') as stream:
            stream.write(rendered)
    return 0 if result['ok'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
