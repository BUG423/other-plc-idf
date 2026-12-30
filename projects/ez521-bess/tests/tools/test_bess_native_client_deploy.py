"""Synthetic ARM/FOID provenance and mocked one-shot USB boundaries; no PLC I/O."""
import copy
import json
import os
from pathlib import Path
import struct

import pytest

from tools import bess_native_client_deploy as tool
from tests.tools.test_easy521_raw_tcp_bindings import baseline as symbol_baseline, d_map
from tests.tools.test_prepare_easy521_application import synthetic_interface, envelope


def arm(*, client=False, bound=False, extra=(), storage=False):
    """ELF metadata fixture, not executable evidence or a compiler simulation."""
    names = b'\0.shstrtab\0.strtab\0.symtab\0.text\0'
    strings, symbols = bytearray(b'\0'), bytearray(16)
    rows = [('MAIN', 1, 0x12, 4), ('SBR_001', 3, 0x12, 4)]
    rows += [(name, value if bound else 0, 24 if bound else 16, 0)
             for name, value in tool.BINDINGS.items()] if client else []
    rows += [(name, 0, 16, 0) for name in sorted(tool.IMPORTS) + list(extra)]
    for name, value, info, section in rows:
        offset = len(strings)
        strings.extend(name.encode() + b'\0')
        symbols.extend(struct.pack('<IIIBBH', offset, value, 0, info, 0, section))
    data, headers = bytearray(52), [bytes(40)]
    for index, (name, payload, kind) in enumerate((('.shstrtab', names, 3), ('.strtab', strings, 3),
                                                  ('.symtab', symbols, 2), ('.text', b'\x70\x47' * 2, 1)), 1):
        data.extend(bytes(-len(data) % 4))
        offset = len(data)
        data.extend(payload)
        headers.append(struct.pack('<10I', names.index(name.encode()), kind,
                       (7 if storage else 6) if index == 4 else 0, 0, offset, len(payload),
                       2 if index == 3 else 0, 1 if index == 3 else 0, 4, 16 if index == 3 else 0))
    data.extend(bytes(-len(data) % 4))
    offset = len(data)
    data.extend(b''.join(headers))
    data[:16] = b'\x7fELF\1\1\1' + bytes(9)
    struct.pack_into('<HHIIIIIHHHHHH', data, 16, 1, 40, 1, 0, 0, offset, 0x05000000, 52, 0, 0, 40, 5, 1)
    return bytes(data)


def record(path, role):
    data = path.read_bytes()
    return dict(path=str(path), role=role, size=len(data), sha256=tool.sha(data))


@pytest.fixture
def fixture(tmp_path):
    base, source = tmp_path / 'baseline', tmp_path / 'build'
    base.mkdir(); source.mkdir()
    wrappers = synthetic_interface()
    for name in tool.READBACK_ORDER:
        data = (wrappers['Temp/' + name] if name in ('userprog.foid', 'varsinfo.foid')
                else symbol_baseline() if name == 'symbol.sym'
                else arm() if name.endswith('.o') else envelope(b'synthetic'))
        (base / name).write_bytes(data)
    (base / 'modbus.foid').write_bytes(envelope(tool.EMPTY_MODBUS))
    symbol, binding = tool.metadata.bind_raw_tcp((base / 'symbol.sym').read_bytes(), d_map())
    files = {}
    def write(name, data):
        path = source / name
        path.write_bytes(data)
        files[name] = path
        return path
    write('symbol.sym', symbol)
    write('bindings.json', json.dumps(binding).encode())
    write('vendor.o', arm())
    for role in tool.SOURCE_ROLES:
        data = (tool.metadata.render_header(binding) if role == 'raw-tcp-bindings-header'
                else b'#define PLCIDF_BUILD_BINDINGS_HEADER 1\n#define PLCIDF_CLIENT_ENABLE 1\n#define PLCIDF_CLIENT_MAX_CYCLES 1u\n'
                if role == 'build-config.h' else ('synthetic ' + role).encode())
        write(role, data)
    write('main-object.o', arm(client=True))
    write('stuserprog.o', arm(client=True, bound=True))
    write('stprog.o', arm(client=True, bound=True))
    report = dict(schema=tool.BUILD_SCHEMA, profile=tool.PROFILE, ok=True,
                  source_compiled=True, status='linked-native-client-candidate',
                  native_bindings=tool.BINDINGS, runtime_abi_verified=False, device_executed=False,
                  flags=dict(business_enable=True, max_cycles=1, nominal_scan_ms=5),
                  source_sha256=tool.sha(files['source.st'].read_bytes()),
                  source_chain=[record(files[role], role) for role in sorted(tool.SOURCE_ROLES)],
                  inputs=[record(base / 'stprog.o', 'baseline-stprog'),
                          record(base / 'stuserprog.o', 'baseline-stuserprog'),
                          record(files['vendor.o'], 'vendor-sbr'),
                          record(files['symbol.sym'], 'new-symbol-metadata'),
                          record(files['bindings.json'], 'metadata-bindings-report')],
                  outputs=[record(files[role + '.o'], role) for role in ('main-object', 'stuserprog', 'stprog')],
                  symbol_metadata=dict(path=str(files['symbol.sym']), sha256=tool.sha(symbol),
                                       bindings_report_path=str(files['bindings.json']),
                                       bindings_report_sha256=tool.sha(files['bindings.json'].read_bytes())))
    report_path = source / 'build-report.json'
    def save():
        report_path.write_text(json.dumps(report))
    save()
    output = tmp_path / 'candidate'
    return dict(base=base, report=report, report_path=report_path, save=save, output=output, files=files)


def prepare(fixture, **options):
    tool.prepare(fixture['report_path'], fixture['base'], fixture['output'], **options)
    return fixture['output'] / 'application-candidate.json'


def continuous_build(fixture):
    """Change both declared permissions and their hash-associated source config."""
    fixture['report']['flags']['max_cycles'] = 0
    path = fixture['files']['build-config.h']
    path.write_bytes(path.read_bytes().replace(b'MAX_CYCLES 1u', b'MAX_CYCLES 0u'))
    fixture['report']['source_chain'] = [record(fixture['files'][r], r) for r in sorted(tool.SOURCE_ROLES)]
    fixture['save']()


def probe_build(fixture):
    fixture['report']['flags'] = dict(business_enable=False, max_cycles=1,
                                    nominal_scan_ms=5, read_only_probe=True)
    path = fixture['files']['build-config.h']
    path.write_bytes(path.read_bytes().replace(b'CLIENT_ENABLE 1', b'CLIENT_ENABLE 0')
                     + b'#define PLCIDF_CLIENT_READ_ONLY_PROBE 1\n')
    fixture['report']['source_chain'] = [record(fixture['files'][r], r) for r in sorted(tool.SOURCE_ROLES)]
    fixture['save']()


def rewrite(path, data):
    path.chmod(0o644)
    path.write_bytes(data)
    path.chmod(0o444)


def test_prepare_and_preview_are_offline_and_preserve_originals(fixture, monkeypatch):
    before = {p: p.read_bytes() for p in fixture['base'].iterdir()}
    monkeypatch.setattr(tool.native, 'download_native', lambda **kw: pytest.fail('USB accessed'))
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('host prep accessed'))
    manifest = prepare(fixture)
    checked = tool.validate_candidate(manifest)
    assert [i['remote_name'] for i in checked['files']] == list(tool.FILE_ORDER)
    assert checked['files'][0]['data'] == b'Empty'
    assert all(p.read_bytes() == data for p, data in before.items())
    assert not checked['manifest']['runtime_abi_verified']
    result = tool.perform('download', manifest_path=manifest, credential=bytes(8))
    assert result['ok'] and result['status'] == 'preview' and not result['device_access']
    assert not result['transaction_invoked']
    assert result['elapsed_s'] >= 0 and result['finished_at_utc']


@pytest.mark.parametrize('mutation,match', [
    (lambda r: r.update(schema='plcidf.bess.native-application-build.v1'), 'profile'),
    (lambda r: r['flags'].update(max_cycles=0), 'max_cycles'),
    (lambda r: r['flags'].update(max_cycles=True), 'max_cycles'),
    (lambda r: r.update(runtime_abi_verified=True), 'unverified'),
    (lambda r: r['source_chain'].pop(), 'source chain'),
    (lambda r: r['outputs'][0].update(sha256='0' * 64), 'hash'),
])
def test_rejects_build_policy_or_association_drift_before_output(fixture, mutation, match):
    mutation(fixture['report']); fixture['save']()
    with pytest.raises(ValueError, match=match):
        prepare(fixture)
    assert not fixture['output'].exists()


@pytest.mark.parametrize('change,match', [('import', '10-symbol'), ('storage', 'storage'), ('binding', 'D binding')])
def test_independent_arm_check_not_report_claim(fixture, change, match):
    role = 'stprog' if change == 'binding' else 'main-object'
    path = fixture['files'][role + '.o']
    path.write_bytes(arm(client=True, bound=change != 'binding' and role != 'main-object',
                         extra=('OS_SOCKET',) if change == 'import' else (), storage=change == 'storage'))
    fixture['report']['outputs'] = [record(fixture['files'][r + '.o'], r)
                                     for r in ('main-object', 'stuserprog', 'stprog')]
    fixture['save']()
    with pytest.raises(ValueError, match=match):
        prepare(fixture)


def test_nonempty_master_config_is_not_silently_cleared(fixture):
    (fixture['base'] / 'modbus.foid').write_bytes(envelope(tool.EMPTY_MODBUS + b'x'))
    with pytest.raises(ValueError, match='empty9-byte'):
        prepare(fixture)
    assert not fixture['output'].exists()


def test_compiled_header_cannot_disagree_with_metadata(fixture):
    path = fixture['files']['raw-tcp-bindings-header']
    path.write_bytes(path.read_bytes().replace(b'1020', b'1029'))
    fixture['report']['source_chain'] = [record(fixture['files'][r], r) for r in sorted(tool.SOURCE_ROLES)]
    fixture['save']()
    with pytest.raises(ValueError, match='header differs'):
        prepare(fixture)


@pytest.mark.parametrize('change', ['order', 'schema', 'traversal', 'source', 'build', 'mutable', 'symlink', 'hardlink'])
def test_frozen_candidate_rejects_aliases_and_drift(fixture, change, tmp_path):
    manifest = prepare(fixture)
    data = json.loads(manifest.read_bytes())
    if change == 'source':
        fixture['files']['source.st'].write_bytes(b'drift')
    elif change == 'build':
        fixture['report_path'].write_bytes(b'{}')
    elif change == 'mutable':
        (fixture['output'] / 'files/stprog.o').chmod(0o644)
    elif change in ('symlink', 'hardlink'):
        path = fixture['output'] / 'files/stprog.o'
        saved = tmp_path / 'alias-source'
        saved.write_bytes(path.read_bytes()); saved.chmod(0o444)
        path.unlink()
        if change == 'symlink':
            path.symlink_to(saved)
        else:
            os.link(saved, path)
    else:
        if change == 'order':
            data['files'][0], data['files'][1] = data['files'][1], data['files'][0]
        elif change == 'schema':
            data['schema'] = 'plcidf.bess.native-application-candidate.v1'
        else:
            data['files'][0]['path'] = 'files/../files/project.hcpp'
        rewrite(manifest, json.dumps(data).encode())
    with pytest.raises(ValueError):
        tool.validate_candidate(manifest)


def automatic(operation, **kwargs):
    assert operation(execute=False, linux_device=None)['status'] == 'preview'
    return operation(execute=True, linux_device='1:2', detach_kernel_driver=True)


@pytest.mark.parametrize('failure', ['unknown', 'exception', 'ack'])
def test_download_one_call_stops_after_uncertain_outcome(fixture, monkeypatch, failure):
    manifest, calls = prepare(fixture), []
    def download(**kwargs):
        calls.append(kwargs)
        assert kwargs['timeout_ms'] <= kwargs['session_timeout_s'] * 500
        if failure == 'exception':
            raise OSError('after possible write')
        return dict(ok=failure == 'ack', status='transfer-acknowledged' if failure == 'ack' else 'unknown',
                    device_access=True, request_outcome='acknowledged' if failure == 'ack' else 'unknown',
                    plc_change_possible=True)
    monkeypatch.setattr(tool, 'automatic_native_operation', automatic)
    monkeypatch.setattr(tool.native, 'download_native', download)
    monkeypatch.setattr(tool.native, 'upload_native', lambda **kw: pytest.fail('automatic readback'))
    result = tool.perform('download', manifest_path=manifest, credential=bytes(8), execute=True)
    assert len(calls) == 1
    assert result['status'] == ('transfer-acknowledged' if failure == 'ack' else 'unknown')
    assert not result['file_verified'] and not result['application_execution_verified']


@pytest.mark.parametrize('failure', [None, 'mismatch', 'unknown'])
def test_separate_readback_compares_17_and_stops_first_failure(fixture, monkeypatch, tmp_path, failure):
    manifest, calls = prepare(fixture), []
    payloads = {i['remote_name']: i['data'] for i in tool.validate_candidate(manifest)['files']}
    def upload(**kwargs):
        calls.append(kwargs)
        assert kwargs['timeout_ms'] <= kwargs['session_timeout_s'] * 500
        if failure == 'unknown':
            return dict(ok=False, status='unknown', request_outcome='unknown', device_access=True)
        raw = payloads[kwargs['remote_name']] + (b'!' if failure else b'')
        kwargs['output_path'].write_bytes(raw)
        return dict(ok=True, status='file-read', device_access=True, sha256=tool.sha(raw))
    monkeypatch.setattr(tool, 'automatic_native_operation', automatic)
    monkeypatch.setattr(tool.native, 'upload_native', upload)
    monkeypatch.setattr(tool.native, 'download_native', lambda **kw: pytest.fail('readback wrote'))
    result = tool.perform('readback', manifest_path=manifest, credential=bytes(8), execute=True,
                          readback_dir=tmp_path / 'readback')
    assert len(calls) == (1 if failure else 17)
    assert result['file_verified'] is (failure is None)
    assert [c['remote_name'] for c in calls] == list(tool.READBACK_ORDER)[:len(calls)]
    assert result['plc_change_possible'] is False


def test_host_preparation_drift_prevents_first_request(fixture, monkeypatch):
    manifest = prepare(fixture)
    def host(operation, **kwargs):
        assert operation(execute=False, linux_device=None)['ok']
        fixture['files']['source.st'].write_bytes(b'during host prep')
        return operation(execute=True, linux_device='1:2')
    monkeypatch.setattr(tool, 'automatic_native_operation', host)
    monkeypatch.setattr(tool.native, 'download_native', lambda **kw: pytest.fail('source drift reached USB'))
    result = tool.perform('download', manifest_path=manifest, credential=bytes(8), execute=True)
    assert not result['ok'] and not result['transaction_invoked']


def test_whole_deadline_includes_host_preparation(fixture, monkeypatch):
    manifest, clock = prepare(fixture), [0.0]
    monkeypatch.setattr(tool.time, 'monotonic', lambda: clock[0])
    def host(operation, **kwargs):
        assert operation(execute=False, linux_device=None)['ok']
        clock[0] = 91
        return operation(execute=True, linux_device='1:2')
    monkeypatch.setattr(tool, 'automatic_native_operation', host)
    monkeypatch.setattr(tool.native, 'download_native', lambda **kw: pytest.fail('expired operation reached USB'))
    result = tool.perform('download', manifest_path=manifest, credential=bytes(8), execute=True)
    assert not result['ok'] and not result['transaction_invoked']
    assert result['elapsed_s'] == 91


def test_readback_exception_retains_unknown_without_write_possible(fixture, monkeypatch, tmp_path):
    manifest, calls = prepare(fixture), []
    def upload(**kwargs):
        calls.append(kwargs)
        raise OSError('request sent; read result unavailable')
    monkeypatch.setattr(tool, 'automatic_native_operation', automatic)
    monkeypatch.setattr(tool.native, 'upload_native', upload)
    result = tool.perform('readback', manifest_path=manifest, credential=bytes(8), execute=True,
                          readback_dir=tmp_path / 'readback')
    assert len(calls) == 1 and result['status'] == 'unknown'
    assert result['request_outcome'] == 'unknown' and result['plc_change_possible'] is False


@pytest.mark.parametrize('seconds', [91, float('nan'), float('inf'), True, 0])
def test_whole_operation_budget_rejected_before_host_preparation(fixture, monkeypatch, seconds):
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('invalid budget prepared host'))
    result = tool.perform('download', manifest_path='unused', credential=bytes(8), execute=True,
                          session_timeout_s=seconds)
    assert not result['ok'] and not result['transaction_invoked']


def test_cli_existing_evidence_rejected_before_any_operation(tmp_path, monkeypatch):
    output = tmp_path / 'evidence.json'
    output.write_text('history')
    monkeypatch.setattr(tool, 'perform', lambda *a, **kw: pytest.fail('old output reached operation'))
    assert tool.main(['download', '--manifest', 'unused', '--credential-hex', '00' * 8,
                      '--execute', '--output', str(output)]) == 1
    assert output.read_text() == 'history'


def test_continuous_build_requires_explicit_prepare_selection(fixture):
    continuous_build(fixture)
    with pytest.raises(ValueError, match='max_cycles1'):
        prepare(fixture)
    assert not fixture['output'].exists()
    manifest = prepare(fixture, continuous=True)
    checked = tool.validate_candidate(manifest, continuous=True)
    assert checked['run_mode'] == 'continuous' and checked['flags']['max_cycles'] == 0
    assert checked['manifest']['flags'] == checked['flags']
    with pytest.raises(ValueError, match='continuous selection'):
        tool.validate_candidate(manifest)


def test_continuous_selection_rejects_single_cycle_build(fixture):
    with pytest.raises(ValueError, match='max_cycles0'):
        prepare(fixture, continuous=True)
    assert not fixture['output'].exists()


def test_continuous_requires_real_compiled_config_macro_not_just_flags(fixture):
    fixture['report']['flags']['max_cycles'] = 0
    fixture['save']()
    with pytest.raises(ValueError, match='compiled build-config'):
        prepare(fixture, continuous=True)


@pytest.mark.parametrize('action', ['download', 'readback'])
def test_continuous_each_action_requires_explicit_selection(fixture, monkeypatch, action):
    continuous_build(fixture)
    manifest = prepare(fixture, continuous=True)
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('preview prepared host'))
    for selected, expected in ((False, False), (True, True)):
        result = tool.perform(action, manifest_path=manifest, credential=bytes(8), continuous=selected)
        assert result['ok'] is expected and result['transaction_invoked'] is False
        if expected:
            assert result['status'] == 'preview' and result['run_mode'] == 'continuous'
            assert result['flags']['max_cycles'] == 0


def test_continuous_unknown_download_remains_one_shot(fixture, monkeypatch):
    continuous_build(fixture)
    manifest, calls = prepare(fixture, continuous=True), []
    def download(**kwargs):
        calls.append(kwargs)
        return dict(ok=False, status='unknown', request_outcome='unknown', plc_change_possible=True)
    monkeypatch.setattr(tool, 'automatic_native_operation', automatic)
    monkeypatch.setattr(tool.native, 'download_native', download)
    monkeypatch.setattr(tool.native, 'upload_native', lambda **kw: pytest.fail('unknown followed by readback'))
    result = tool.perform('download', manifest_path=manifest, credential=bytes(8), execute=True, continuous=True)
    assert result['status'] == 'unknown' and len(calls) == 1
    assert result['plc_change_possible'] and result['automatic_retries'] == 0


@pytest.mark.parametrize('change', ['missing-mode', 'wrong-flags', 'bool-cycles'])
def test_continuous_manifest_preserves_explicit_mode_and_strict_flags(fixture, change):
    continuous_build(fixture)
    manifest = prepare(fixture, continuous=True)
    data = json.loads(manifest.read_bytes())
    if change == 'missing-mode':
        data.pop('run_mode')
    elif change == 'bool-cycles':
        data['flags']['max_cycles'] = False
    else:
        data['flags']['max_cycles'] = 1
    rewrite(manifest, json.dumps(data).encode())
    with pytest.raises(ValueError, match='continuous selection|flags differ'):
        tool.validate_candidate(manifest, continuous=True)


def test_original_single_cycle_manifest_remains_valid_by_default(fixture):
    manifest = prepare(fixture)
    data = json.loads(manifest.read_bytes())
    data.pop('flags'); data.pop('run_mode')
    rewrite(manifest, json.dumps(data).encode())
    checked = tool.validate_candidate(manifest)
    assert checked['flags']['max_cycles'] == 1 and checked['run_mode'] == 'single-cycle'


@pytest.mark.parametrize('value', [0, 1, 'true', None])
def test_continuous_selector_is_strict_boolean_before_preparation(fixture, value):
    with pytest.raises(ValueError, match='explicit boolean'):
        prepare(fixture, continuous=value)
    assert not fixture['output'].exists()


def test_continuous_cli_prepare_then_preview(fixture, monkeypatch, capsys):
    continuous_build(fixture)
    assert tool.main(['prepare', '--build-report', str(fixture['report_path']),
                      '--baseline-dir', str(fixture['base']), '--output-dir', str(fixture['output']),
                      '--continuous']) == 0
    assert json.loads(capsys.readouterr().out)['flags']['max_cycles'] == 0
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('preview prepared host'))
    assert tool.main(['download', '--manifest', str(fixture['output'] / 'application-candidate.json'),
                      '--credential-hex', '00' * 8, '--continuous']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['status'] == 'preview' and report['run_mode'] == 'continuous'


def test_probe_requires_explicit_prepare_and_exact_business_disabled_flags(fixture):
    probe_build(fixture)
    with pytest.raises(ValueError, match='exact flags'):
        prepare(fixture)
    assert not fixture['output'].exists()
    manifest = prepare(fixture, read_only_probe=True)
    checked = tool.validate_candidate(manifest, read_only_probe=True)
    assert checked['run_mode'] == 'read-only-probe'
    assert checked['flags'] == dict(business_enable=False, max_cycles=1, nominal_scan_ms=5, read_only_probe=True)
    with pytest.raises(ValueError, match='probe selection'):
        tool.validate_candidate(manifest)


@pytest.mark.parametrize('change', ['enabled', 'missing-macro', 'numeric-probe-flag'])
def test_probe_rejects_flags_or_compiled_config_disagreement(fixture, change):
    probe_build(fixture)
    if change == 'numeric-probe-flag':
        fixture['report']['flags']['read_only_probe'] = 1
        fixture['save']()
    else:
        path = fixture['files']['build-config.h']
        data = path.read_bytes()
        data = (data.replace(b'CLIENT_ENABLE 0', b'CLIENT_ENABLE 1') if change == 'enabled'
                else data.replace(b'#define PLCIDF_CLIENT_READ_ONLY_PROBE 1\n', b''))
        path.write_bytes(data)
        fixture['report']['source_chain'] = [record(fixture['files'][r], r) for r in sorted(tool.SOURCE_ROLES)]
        fixture['save']()
    with pytest.raises(ValueError, match='compiled build-config|exact flags'):
        prepare(fixture, read_only_probe=True)
    assert not fixture['output'].exists()


@pytest.mark.parametrize('action', ['download', 'readback'])
def test_probe_actions_require_explicit_selector_and_reject_combination(fixture, monkeypatch, action):
    probe_build(fixture)
    manifest = prepare(fixture, read_only_probe=True)
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('preview prepared host'))
    rejected = tool.perform(action, manifest_path=manifest, credential=bytes(8))
    assert rejected['ok'] is False and rejected['transaction_invoked'] is False
    combined = tool.perform(action, manifest_path=manifest, credential=bytes(8),
                            read_only_probe=True, continuous=True)
    assert combined['ok'] is False and 'mutually exclusive' in combined['error']['message']
    selected = tool.perform(action, manifest_path=manifest, credential=bytes(8), read_only_probe=True)
    assert selected['ok'] and selected['status'] == 'preview'
    assert selected['flags']['business_enable'] is False and selected['flags']['read_only_probe'] is True


def test_probe_unknown_download_never_retries_or_follows_with_write(fixture, monkeypatch):
    probe_build(fixture)
    manifest, calls = prepare(fixture, read_only_probe=True), []
    def download(**kwargs):
        calls.append(kwargs)
        raise TimeoutError('download result unknown')
    monkeypatch.setattr(tool, 'automatic_native_operation', automatic)
    monkeypatch.setattr(tool.native, 'download_native', download)
    monkeypatch.setattr(tool.native, 'upload_native', lambda **kw: pytest.fail('unknown followed by operation'))
    result = tool.perform('download', manifest_path=manifest, credential=bytes(8), execute=True, read_only_probe=True)
    assert len(calls) == 1 and result['status'] == 'unknown'
    assert result['plc_change_possible'] and result['automatic_retries'] == 0


def test_probe_cli_prepare_preview_and_mutual_exclusion(fixture, monkeypatch, capsys):
    probe_build(fixture)
    assert tool.main(['prepare', '--build-report', str(fixture['report_path']),
                      '--baseline-dir', str(fixture['base']), '--output-dir', str(fixture['output']),
                      '--read-only-probe']) == 0
    assert json.loads(capsys.readouterr().out)['run_mode'] == 'read-only-probe'
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('preview prepared host'))
    assert tool.main(['download', '--manifest', str(fixture['output'] / 'application-candidate.json'),
                      '--credential-hex', '00' * 8, '--read-only-probe']) == 0
    assert json.loads(capsys.readouterr().out)['flags']['business_enable'] is False
    with pytest.raises(SystemExit):
        tool.main(['prepare', '--build-report', 'unused', '--baseline-dir', 'unused',
                   '--output-dir', 'unused', '--continuous', '--read-only-probe'])


@pytest.mark.parametrize('value', [0, 1, 'true', None])
def test_probe_selector_requires_boolean_before_any_output(fixture, value):
    with pytest.raises(ValueError, match='explicit boolean'):
        prepare(fixture, read_only_probe=value)
    assert not fixture['output'].exists()


def target_one_build(fixture):
    """Pin the selected return in both the report and the compiled config."""
    fixture['report']['flags']['target_dispatch_return'] = 1
    path = fixture['files']['build-config.h']
    path.write_bytes(path.read_bytes() + b'#define PLCIDF_CLIENT_TARGET_DISPATCH_RETURN 1\n')
    fixture['report']['source_chain'] = [record(fixture['files'][r], r) for r in sorted(tool.SOURCE_ROLES)]
    fixture['save']()


@pytest.mark.parametrize('mode', ['single-cycle', 'continuous', 'read-only-probe'])
def test_target_one_is_explicit_and_preserves_each_run_mode(fixture, mode):
    options = dict(continuous=mode == 'continuous', read_only_probe=mode == 'read-only-probe')
    if options['continuous']:
        continuous_build(fixture)
    if options['read_only_probe']:
        probe_build(fixture)
    target_one_build(fixture)
    with pytest.raises(ValueError, match='exact flags'):
        prepare(fixture, **options)
    assert not fixture['output'].exists()
    manifest = prepare(fixture, target_dispatch_return=1, **options)
    checked = tool.validate_candidate(manifest, target_dispatch_return=1, **options)
    assert checked['run_mode'] == mode
    assert checked['flags']['target_dispatch_return'] == 1
    with pytest.raises(ValueError, match='flags differ'):
        tool.validate_candidate(manifest, **options)


@pytest.mark.parametrize('action', ['download', 'readback'])
def test_target_one_each_action_rejects_default_before_any_device_or_host_access(fixture, monkeypatch, tmp_path, action):
    target_one_build(fixture)
    manifest = prepare(fixture, target_dispatch_return=1)
    def forbidden(*args, **kwargs):
        pytest.fail('mismatched or preview target accessed external resources')
    monkeypatch.setattr(tool, 'automatic_native_operation', forbidden)
    monkeypatch.setattr(tool.native, 'download_native', forbidden)
    monkeypatch.setattr(tool.native, 'upload_native', forbidden)
    options = dict(readback_dir=tmp_path / 'readback') if action == 'readback' else {}
    rejected = tool.perform(action, manifest_path=manifest, credential=bytes(8), execute=True, **options)
    assert not rejected['ok'] and not rejected['transaction_invoked']
    assert rejected['device_access'] is False
    assert not (tmp_path / 'readback').exists()
    preview = tool.perform(action, manifest_path=manifest, credential=bytes(8), target_dispatch_return=1)
    assert preview['ok'] and preview['status'] == 'preview'
    assert preview['flags']['target_dispatch_return'] == 1


def test_default_zero_candidate_cannot_be_opted_into_one_by_caller(fixture):
    with pytest.raises(ValueError, match='exact flags'):
        prepare(fixture, target_dispatch_return=1)
    assert not fixture['output'].exists()
    manifest = prepare(fixture)
    with pytest.raises(ValueError, match='flags differ'):
        tool.validate_candidate(manifest, target_dispatch_return=1)


@pytest.mark.parametrize('change', ['missing-macro', 'wrong-value', 'wrong-order', 'bool-flag'])
def test_target_one_rejects_claim_without_exact_compiled_macro(fixture, change):
    probe_build(fixture)
    target_one_build(fixture)
    path = fixture['files']['build-config.h']
    data = path.read_bytes()
    if change == 'bool-flag':
        fixture['report']['flags']['target_dispatch_return'] = True
    else:
        target = b'#define PLCIDF_CLIENT_TARGET_DISPATCH_RETURN 1\n'
        if change == 'missing-macro':
            data = data.replace(target, b'')
        elif change == 'wrong-value':
            data = data.replace(target, target.replace(b'RETURN 1', b'RETURN 0'))
        else:
            probe = b'#define PLCIDF_CLIENT_READ_ONLY_PROBE 1\n'
            data = data.replace(probe + target, target + probe)
        path.write_bytes(data)
        fixture['report']['source_chain'] = [record(fixture['files'][r], r) for r in sorted(tool.SOURCE_ROLES)]
    fixture['save']()
    with pytest.raises(ValueError, match='compiled build-config|exact flags'):
        prepare(fixture, read_only_probe=True, target_dispatch_return=1)
    assert not fixture['output'].exists()


@pytest.mark.parametrize('change', ['missing-flags', 'missing-return', 'bool-return'])
def test_target_one_manifest_cannot_drop_or_change_explicit_flags(fixture, change):
    target_one_build(fixture)
    manifest = prepare(fixture, target_dispatch_return=1)
    data = json.loads(manifest.read_bytes())
    if change == 'missing-flags':
        del data['flags']
    elif change == 'missing-return':
        del data['flags']['target_dispatch_return']
    else:
        data['flags']['target_dispatch_return'] = True
    rewrite(manifest, json.dumps(data).encode())
    with pytest.raises(ValueError, match='flags differ'):
        tool.validate_candidate(manifest, target_dispatch_return=1)


@pytest.mark.parametrize('value', [True, False, 1.0, '1', None, -1, 2])
def test_target_selector_is_strict_integer_before_output_or_transport(fixture, monkeypatch, value):
    def forbidden(*args, **kwargs):
        pytest.fail('invalid target selector touched host or transport')
    monkeypatch.setattr(tool, 'automatic_native_operation', forbidden)
    with pytest.raises(ValueError, match='integer0 or1'):
        prepare(fixture, target_dispatch_return=value)
    assert not fixture['output'].exists()
    result = tool.perform('download', manifest_path='unused', credential=bytes(8),
                          execute=True, target_dispatch_return=value)
    assert result['ok'] is False and result['transaction_invoked'] is False
    assert 'integer0 or1' in result['error']['message']


def test_target_one_cli_prepare_and_both_action_previews(fixture, monkeypatch, capsys):
    target_one_build(fixture)
    assert tool.main(['prepare', '--build-report', str(fixture['report_path']),
                      '--baseline-dir', str(fixture['base']), '--output-dir', str(fixture['output']),
                      '--target-dispatch-return', '1']) == 0
    assert json.loads(capsys.readouterr().out)['flags']['target_dispatch_return'] == 1
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('preview prepared host'))
    for action in ('download', 'readback'):
        assert tool.main([action, '--manifest', str(fixture['output'] / 'application-candidate.json'),
                          '--credential-hex', '00' * 8, '--target-dispatch-return', '1']) == 0
        report = json.loads(capsys.readouterr().out)
        assert report['status'] == 'preview' and report['flags']['target_dispatch_return'] == 1


@pytest.mark.parametrize('model,reconnect', [(True, False), (False, True), (True, True)])
def test_model_and_reconnect_require_exact_build_and_each_action_selection(fixture, monkeypatch, model, reconnect):
    flags = dict(slx_bess_model=model, startup_reconnect=reconnect)
    config = fixture['files']['build-config.h']
    data = config.read_bytes()
    for name, selected in flags.items():
        if selected:
            fixture['report']['flags'][name] = True
            data += f'#define PLCIDF_CLIENT_{name.upper()} 1\n'.encode()
    config.write_bytes(data)
    fixture['report']['source_chain'] = [record(fixture['files'][r], r) for r in sorted(tool.SOURCE_ROLES)]
    fixture['save']()
    with pytest.raises(ValueError, match='exact flags'):
        prepare(fixture)
    manifest = prepare(fixture, **flags)
    checked = tool.validate_candidate(manifest, **flags)
    assert all(checked['flags'].get(k, False) == v for k, v in flags.items())
    monkeypatch.setattr(tool, 'automatic_native_operation', lambda *a, **kw: pytest.fail('preview touched USB'))
    for action in ('download', 'readback'):
        rejected = tool.perform(action, manifest_path=manifest, credential=bytes(8), execute=True)
        assert not rejected['ok'] and not rejected['transaction_invoked']
        preview = tool.perform(action, manifest_path=manifest, credential=bytes(8), **flags)
        assert preview['ok'] and preview['status']=='preview'


def test_model_claim_without_compiled_macro_is_rejected(fixture):
    fixture['report']['flags']['slx_bess_model'] = True
    fixture['save']()
    with pytest.raises(ValueError, match='compiled build-config'):
        prepare(fixture, slx_bess_model=True)
