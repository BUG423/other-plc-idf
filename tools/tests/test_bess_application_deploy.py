"""Strict BESS transfer/readback with synthetic candidates and mock native APIs."""
import json
from pathlib import Path
import shutil
from unittest.mock import Mock

import pytest

from tools import bess_application_deploy as deploy
from tools.tests import test_prepare_bess_native_application as candidate_fixture


@pytest.fixture
def candidate():
    case = candidate_fixture.CandidateTests(methodName='runTest')
    case.setUp()
    try:
        manifest = case.prepare()
        yield case, manifest, case.output / 'application-candidate.json'
    finally:
        case.doCleanups()


def update(path, value):
    path.chmod(0o644)
    path.write_text(json.dumps(value))
    path.chmod(0o444)


def test_preview_validates_all_bytes_with_no_native_lease_network_or_local_output(candidate, monkeypatch):
    case, manifest, path = candidate
    download, upload = Mock(side_effect=AssertionError('device writer called')), Mock(side_effect=AssertionError('reader called'))
    monkeypatch.setattr(deploy.native, 'download_native', download)
    monkeypatch.setattr(deploy.native, 'upload_native', upload)
    result = deploy.perform('download', manifest_path=path, credential=b'\0'*8)
    assert result['ok'], result
    assert result['status'] == 'preview' and result['device_access'] is False
    assert result['target']['identity'] is None and result['deployment_id'] is None
    assert result['source_sha256'] == manifest['source_sha256']
    assert result['build_sha256'] == manifest['build_sha256']
    assert result['checked_snapshot_count'] > 18
    output = case.root / 'not-created'
    result = deploy.perform('readback', manifest_path=path, credential=b'\0'*8, readback_dir=output)
    assert result['ok'] and len(result['readback_order']) == 17
    assert result['excluded_remote_files'] == ['project.hcpp'] and not output.exists()
    download.assert_not_called(); upload.assert_not_called()


@pytest.mark.parametrize('mutation', ['missing', 'order', 'hash', 'writable', 'symlink', 'traversal', 'source', 'build', 'schema'])
def test_tampered_incomplete_or_unfrozen_candidate_never_reaches_writer(candidate, monkeypatch, mutation):
    case, manifest, path = candidate
    writer = Mock(side_effect=AssertionError('must not write'))
    monkeypatch.setattr(deploy.native, 'download_native', writer)
    payload = case.output / 'files/stprog.o'
    if mutation == 'missing': payload.unlink()
    elif mutation == 'order':
        manifest['files'][2], manifest['files'][3] = manifest['files'][3], manifest['files'][2]; update(path, manifest)
    elif mutation == 'hash':
        payload.chmod(0o644); payload.write_bytes(b'tampered'); payload.chmod(0o444)
    elif mutation == 'writable': payload.chmod(0o644)
    elif mutation == 'symlink':
        payload.unlink(); payload.symlink_to(case.objects['stprog'])
    elif mutation == 'traversal':
        manifest['files'][2]['path'] = str(case.output / 'files/../files/stprog.o'); update(path, manifest)
    elif mutation == 'source': case.source.write_bytes(b'changed original source')
    elif mutation == 'build': case.report_path.write_text('{}')
    else:
        manifest['schema'] = 'plcidf.easy521-fixed-application-candidate.v1'; update(path, manifest)
    result = deploy.perform('download', manifest_path=path, credential=b'\0'*8,
                            execute=True, linux_device='001:004')
    assert result['status'] == 'failed' and not result['transaction_invoked'], result
    writer.assert_not_called()


def test_explicit_execute_one_frozen_writer_call_no_readback_or_cpu_operation(candidate, monkeypatch):
    case, manifest, path = candidate
    writer = Mock(return_value={'ok': True, 'status': 'transfer-acknowledged', 'device_access': True,
                                'request_outcome': 'all_transfer_requests_acknowledged', 'plc_change_possible': True})
    reader = Mock(side_effect=AssertionError('download must not read back'))
    monkeypatch.setattr(deploy.native, 'download_native', writer)
    monkeypatch.setattr(deploy.native, 'upload_native', reader)
    result = deploy.perform('download', manifest_path=path, credential=b'\0'*8,
                            execute=True, linux_device='001:004', timeout_ms=2000, session_timeout_s=50)
    assert result['ok'] and result['status'] == 'transfer-acknowledged'
    assert not result['file_verified'] and not result['application_execution_verified']
    writer.assert_called_once(); reader.assert_not_called()
    options = writer.call_args.kwargs
    assert options['source_sha256'] == manifest['source_sha256']
    assert options['build_sha256'] == manifest['build_sha256']
    assert [x['remote_name'] for x in options['files']] == list(deploy.FILE_ORDER)
    assert all(type(x['data']) is bytes for x in options['files'])
    assert options['timeout_ms'] == 2000 and options['session_timeout_s'] == 50


def test_unknown_write_failure_propagates_without_retry_or_readback(candidate, monkeypatch):
    case, manifest, path = candidate
    writer = Mock(return_value={'ok': False, 'status': 'failed', 'device_access': True,
                                'request_outcome': 'unknown', 'plc_change_possible': True})
    reader = Mock(side_effect=AssertionError('unknown must stop'))
    monkeypatch.setattr(deploy.native, 'download_native', writer)
    monkeypatch.setattr(deploy.native, 'upload_native', reader)
    result = deploy.perform('download', manifest_path=path, credential=b'\0'*8,
                            execute=True, linux_device='001:004')
    assert not result['ok'] and result['status'] == 'unknown'
    assert result['request_outcome'] == 'unknown' and result['plc_change_possible']
    writer.assert_called_once(); reader.assert_not_called()


@pytest.mark.parametrize('timeout', [0, -1, float('nan'), float('inf'), 121])
def test_unbounded_or_invalid_timeout_is_rejected_before_candidate_device_access(candidate, monkeypatch, timeout):
    case, manifest, path = candidate
    writer = Mock()
    monkeypatch.setattr(deploy.native, 'download_native', writer)
    result = deploy.perform('download', manifest_path=path, credential=b'\0'*8,
                            execute=True, linux_device='001:004', session_timeout_s=timeout)
    assert not result['ok'] and result['stage'] == 'arguments'
    writer.assert_not_called()


def test_independent_readback_compares17_exact_files_and_preserves_execution_unknown(candidate, monkeypatch):
    case, manifest, path = candidate
    calls = []
    def upload(**options):
        calls.append(options)
        raw = (case.output / 'files' / options['remote_name']).read_bytes()
        options['output_path'].write_bytes(raw)
        return {'ok': True, 'status': 'file-read', 'device_access': True,
                'sha256': deploy._sha(raw), 'request_outcome': 'correlated_file_data'}
    monkeypatch.setattr(deploy.native, 'upload_native', upload)
    monkeypatch.setattr(deploy.native, 'download_native', Mock(side_effect=AssertionError('readback writes')))
    result = deploy.perform('readback', manifest_path=path, credential=b'\0'*8,
                            execute=True, linux_device='001:004', readback_dir=case.root/'readback')
    assert result['ok'] and result['status'] == 'file-verified', result
    assert len(calls) == 17 and all(record['file_verified'] for record in result['readback_results'])
    assert [x['remote_name'] for x in calls] == list(deploy.READBACK_ORDER)
    assert all(0 < x['session_timeout_s'] <= 120 for x in calls)
    assert not result['application_execution_verified']


@pytest.mark.parametrize('failure', ['unknown', 'mismatch'])
def test_independent_readback_stops_at_first_failure_without_followup(candidate, monkeypatch, failure):
    case, manifest, path = candidate
    calls = []
    def upload(**options):
        calls.append(options)
        if failure == 'unknown':
            return {'ok': False, 'status': 'failed', 'device_access': True, 'request_outcome': 'unknown'}
        raw = b'different remote data'
        options['output_path'].write_bytes(raw)
        return {'ok': True, 'status': 'file-read', 'device_access': True, 'sha256': deploy._sha(raw)}
    monkeypatch.setattr(deploy.native, 'upload_native', upload)
    result = deploy.perform('readback', manifest_path=path, credential=b'\0'*8,
                            execute=True, linux_device='001:004', readback_dir=case.root/'readback')
    assert not result['ok'] and len(calls) == 1 and not result['file_verified']
    assert result['status'] == ('unknown' if failure == 'unknown' else 'failed')
